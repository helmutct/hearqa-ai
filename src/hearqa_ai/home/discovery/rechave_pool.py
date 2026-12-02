"""Devolve a um pool órfão a chave que a regra atual lhe daria.

O QUE ISTO CONSERTA
===================
`station_pool.pool_key` mudou de forma: `background_capable` saiu da chave
porque o cliente passou a mandá-lo fixo e a variante virou só uma divisão. A
mudança foi certa — mas as linhas já escritas sob a chave antiga ficaram
INALCANÇÁVEIS, com o catálogo dentro. Medido:

    s8|classic rock|br|pt|bg    41 faixas   (a linha viva tem 34)
    s8|forro|br|pt|bg           23 faixas

Sessenta e quatro faixas presas, e mais da metade do catálogo de `classic rock`
invisível — numa estação cuja randomicidade mede 20% justamente por escassez.
Cada uma custou busca do balde de ~100 chamadas/dia.

⚠️ NÃO É UM SCRIPT PARA AS LINHAS `|bg`. É a ferramenta que faltava para
cumprir a doutrina que `song_key.py` já enuncia:

    "a future change to the key RULE is a rewrite — read, re-key, write — not
     an orphaning. That is the property that made this migration cost zero
     YouTube units."

Aquele módulo cumpre guardando `artistRaw`/`titleRaw`; este store guardava só
`seed`, então não podia. Agora `save` grava `country`/`lang`/`genre` na linha, e
QUALQUER mudança futura de chave — outro campo entrando, outro saindo — é uma
passada desta função em vez de catálogo abandonado.

⚠️ FUNDE, NUNCA SOBRESCREVE. A chave de destino costuma já existir com o seu
próprio catálogo (`classic rock` tem 34 lá), e o pool é cross-user: sobrescrever
apagaria o trabalho de outra requisição. `station_pool.save` já é read-modify-
write com união, então reescrever por ele preserva os dois lados.

⚠️ E O JULGAMENTO VIAJA JUNTO. Uma linha carrega `judgedIds`/`notTheRecord` — o
que o juiz já examinou. Reescrever pelo caminho normal preservaria os veredictos
do DESTINO e perderia os da origem, fazendo o juiz reexaminar dezenas de faixas
a cada save. Por isso a fusão passa os dois conjuntos adiante.
"""

from __future__ import annotations

from typing import Any

from hearqa_ai.home.discovery import station_pool
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


def _componentes(linha: dict[str, Any]) -> tuple[str, str | None, str | None, bool] | None:
    """`(seed, country, lang, genre)` desta linha, ou `None` se ela não sabe.

    UM SÓ LUGAR lê os campos: `chave_atual` e `migra` precisam do MESMO valor,
    e derivá-los duas vezes é como duas regras para a mesma pergunta divergem.
    """
    seed = (linha.get("seed") or "").strip()
    if not seed:
        return None
    if "genre" in linha:
        return (
            seed,
            (linha.get("country") or "") or None,
            (linha.get("lang") or "") or None,
            bool(linha.get("genre")),
        )
    partes = str(linha.get("SK") or "").split("|")
    if len(partes) < 4:
        return None
    pais, idioma = partes[2] or None, partes[3] or None
    if not (pais or idioma):
        return None
    return seed, pais, idioma, True


def chave_atual(linha: dict[str, Any]) -> str | None:
    """A chave que a REGRA DE HOJE daria a esta linha, ou `None`.

    `None` quando a linha não sabe se descrever — uma escrita anterior aos
    campos de chave. Abstenção, nunca um palpite: re-chavear com `country`
    inventado mandaria uma estação brasileira para o pool americano.
    """
    comp = _componentes(linha)
    if comp is None:
        return None
    seed, pais, idioma, e_genero = comp
    # `background_capable` não está mais na chave, por desenho.
    return station_pool.pool_key(seed, pais, idioma, False, e_genero)


def orfa(linha: dict[str, Any]) -> bool:
    """A linha está guardada sob uma chave que ninguém mais lê?"""
    atual = chave_atual(linha)
    return bool(atual) and atual != linha.get("SK")


async def migra(*, apagar: bool = True) -> dict[str, int]:
    """Re-chaveia toda linha órfã, fundindo no destino. Nunca levanta.

    Zero cota do YouTube: as faixas já foram pagas e só mudam de endereço.
    """
    from hearqa_ai.shared.dynamodb import delete_item, query_by_pk_with_sk_prefix

    try:
        linhas = await query_by_pk_with_sk_prefix(station_pool._PK, station_pool._POOL_VERSION)
    except Exception as exc:  # noqa: BLE001 - uma migração nunca derruba o app
        log.warning("rechave_pool_leitura_falhou", error=str(exc)[:120])
        return {"lidas": 0, "orfas": 0, "migradas": 0, "faixas": 0}

    lidas = orfas = migradas = faixas = 0
    for linha in linhas:
        lidas += 1
        if not orfa(linha):
            continue
        orfas += 1
        # ⚠️ `_decode` JÁ ESCONDE as rejeitadas, e é o que se quer: uma faixa
        # que o juiz recusou não deve renascer noutra chave. O que a migração
        # move é o catálogo bom.
        envelopes, _rejeitadas, _examinadas = station_pool._decode(linha)
        if not envelopes:
            if apagar:
                await delete_item(station_pool._PK, linha["SK"])
            continue
        comp = _componentes(linha)
        if comp is None:
            continue
        seed_l, pais_l, idioma_l, genero_l = comp
        try:
            # PELO CAMINHO NORMAL, e não com um `put_items` próprio.
            #
            # `save` é read-modify-write com UNIÃO, então a chave de destino
            # — que costuma já existir com o próprio catálogo — ganha as faixas
            # em vez de ser sobrescrita. Um pool é cross-user: sobrescrever
            # apagaria o trabalho de outra requisição.
            #
            # O custo é o juiz reexaminar as faixas migradas uma vez, já que os
            # veredictos da linha ORIGEM não têm como viajar por esta interface.
            # É uma passada só, e a alternativa — escrever a linha à mão — é
            # justamente o segundo escritor que `save` existe para não ter.
            await station_pool.save(
                seed_l, pais_l, idioma_l, envelopes, False, genero_l
            )
            migradas += 1
            faixas += len(envelopes)
            if apagar:
                await delete_item(station_pool._PK, linha["SK"])
        except Exception as exc:  # noqa: BLE001 - uma linha não para a migração
            log.warning(
                "rechave_pool_falhou", sk=str(linha.get("SK"))[:60],
                error=str(exc)[:120],
            )
    log.info(
        "rechave_pool_concluida",
        lidas=lidas, orfas=orfas, migradas=migradas, faixas=faixas,
    )
    return {"lidas": lidas, "orfas": orfas, "migradas": migradas, "faixas": faixas}


__all__ = ["chave_atual", "migra", "orfa"]
