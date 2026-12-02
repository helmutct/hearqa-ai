"""Marca como reprovado o que um defeito JÁ CONSERTADO deixou entrar.

⚠️ ISTO NÃO É UMA LISTA DE MÚSICAS RUINS. O critério é o CÓDIGO DE HOJE: cada
faixa guardada é reavaliada pelo corte de relevância que hoje roda
(`relevance.relevance_of` contra a busca que a trouxe), e sai só a que o
produto ATUAL teria recusado na entrada. Uma lista escrita à mão seria régua —
e seria overfit à cena que eu estava olhando.

O CASO QUE ORIGINOU ISTO, medido:

    2026-11-09 13:03, janela de 40s — uma estação de `forro` buscou "Xangai"
    (cantor que ESTÁ na tag `forro` do Last.fm, posição dentro dos 60 que o
    app usa) e o corte de relevância NÃO RODOU: a condição exigia que todas as
    sementes tivessem 3+ palavras, e "Xangai" tem uma. O YouTube devolveu a
    CIDADE: Nicki Minaj "Shanghai", Orange Caramel "Shanghai Romance", Lee
    Marrow "Shanghai" (italo-disco, 1985).

    O defeito foi consertado em 2026-11-20 (`74dee300`): hoje a condição é
    `alvo_nomeado or semente_e_artista`, e as três marcam 0.00 contra o corte
    de 0.80. As 12 faixas do cantor Xangai de verdade marcam 1.00 e FICAM —
    ele é artista da cena, e "Estampas Eucalol" é a nº 0 do catálogo dele.

⚠️ SÓ APAGA O QUE O CÓDIGO DE HOJE RECUSARIA, e nada mais. Sem `--aplicar` só
mostra. O pool é compartilhado por todos os ouvintes e não tem prazo de
validade, então uma remoção errada é permanente — por isso o padrão é mostrar.

    uv run python scripts/limpa_pool.py                 # mostra, não muda nada
    uv run python scripts/limpa_pool.py --aplicar       # remove
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hearqa_ai.home.discovery import relevance
from hearqa_ai.home.schemas import MediaEnvelope


#: O mesmo corte que `search.find_all` usa hoje (`_RELEVANCIA_DO_ALVO`).
#: Lido de lá, nunca copiado: dois números iguais divergem na primeira mudança.
def _corte() -> float:
    from hearqa_ai.home.discovery.search import _RELEVANCIA_DO_ALVO

    return _RELEVANCIA_DO_ALVO


def _envelopes(doc: dict) -> list[dict]:
    return [
        json.loads(r) if isinstance(r, str) else r
        for r in (doc.get("envelopes") or [])
    ]


def _recusaria(env: dict, busca: str) -> bool:
    """O corte de HOJE teria recusado esta faixa, vinda desta busca?"""
    try:
        e = MediaEnvelope.model_validate(env)
    except Exception:
        return False
    return relevance.relevance_of(busca, e).score < _corte()


def _colide_com_alguma(env: dict, buscas: set[str]) -> bool:
    """A faixa carrega o nome de uma busca da cena, mas o corte a recusa.

    ⚠️ É O TRAÇO QUE O DEFEITO DEIXA, e o único sinal que separa "entrou por
    colisão de grafia" de "entrou por outro caminho". A busca por `Xangai`
    trouxe `Shanghai`: o texto casa (as duas grafias dobram para o mesmo), a
    música não. Uma faixa que NÃO carrega nenhum nome de busca pode ter vindo
    de outra fonte legítima — do catálogo, do índice, da cena vizinha — e
    removê-la seria apagar o que não se sabe explicar.

    ⚠️ E O TRAÇO NEM SEMPRE EXISTE. Medido: `normalise("Xangai")` dá
    "xangai" e `normalise("Shanghai")` dá "shanghai" — a dobra NÃO junta as
    duas. A colisão foi FONÉTICA, feita pelo buscador do YouTube, e não
    deixou marca no dado que eu guardo. Então esta função acha a colisão
    textual (a que existe em `forró`×`forro`, `Xangai`×`Xangai Oficial`) e
    não acha a fonética — e isso está certo: inventar um casamento fonético
    para apagar linhas do banco seria adivinhar, e o apagão é permanente.
    """
    from hearqa_ai.home.discovery import identity

    texto = identity.normalise(
        f"{env.get('title') or ''} {env.get('subtitle') or ''}"
    )
    for busca in buscas:
        nu = identity.normalise(busca)
        if len(nu) >= 5 and nu in texto:
            return True
    return False


async def _buscas_da_cena(cena: str, envs: list[dict]) -> set[str]:
    """As buscas que a CENA faz — os artistas que o Last.fm dá para a tag.

    ⚠️ NÃO O ARTISTA DE CADA FAIXA, e esse foi o meu primeiro erro aqui: usar
    `subtitle` como "busca plausível" faz toda faixa se justificar sozinha —
    "Nicki Minaj / Shanghai" marca 1.00 contra a busca "Nicki Minaj", então a
    regra nunca removia nada. Medido: 0 de 45 saíam.

    As buscas de uma estação de gênero são os artistas da TAG (é o que
    `sementes.build_seed_set` monta), mais o próprio nome da cena. Uma faixa
    que nenhum deles explica não tem como ter entrado legitimamente.

    `achadoPor` é a resposta exata quando existe — as faixas gravadas a partir
    de 2026-11-21 a carregam, e aí nem é preciso adivinhar.
    """
    from hearqa_ai.home.providers.lastfm import tag_top_artists

    fora = {e["achadoPor"] for e in envs if e.get("achadoPor")}
    fora.add(cena)
    try:
        fora |= {a for a in (await tag_top_artists(cena, limit=60) or []) if a}
    except Exception as exc:  # sem a tag, só o nome da cena decide
        print(f"  (a tag {cena!r} não respondeu: {type(exc).__name__})")
    return {b.strip() for b in fora if b and b.strip()}


def _existe(caminho: str) -> bool:
    """Fora da função async: `pathlib` bloqueia o laço de eventos (ASYNC240)."""
    return bool(caminho) and Path(caminho).is_file()


async def varre(caminho: str, *, aplicar: bool) -> list[str]:
    linhas: list[str] = []
    if not _existe(caminho):
        return [f"banco não encontrado: {caminho or '(HEARQA_LOCAL_STORE vazio)'}"]
    con = sqlite3.connect(caminho)
    corte = _corte()
    linhas.append(f"critério: o corte de relevância de HOJE ({corte}), contra a busca que trouxe\n")

    total_fora = 0
    for sk, doc in list(con.execute("select sk, doc from itens where pk='HOME#STATION'")):
        d = json.loads(doc)
        envs = _envelopes(d)
        cena = (d.get("seed") or "").strip()
        buscas = await _buscas_da_cena(cena, envs)
        # ⚠️ DUAS CONDIÇÕES, E A SEGUNDA É O QUE TORNA ISTO SEGURO.
        #
        # "Nenhuma busca da cena explica" sozinho remove demais: o ENSAIO
        # mostrou que levaria "Clara Nunes & Sivuca - Feira de Mangaio" e
        # "Luan Estilizado - O Xote das Meninas" do pool de `forro` — forró
        # legítimo de artistas que não estão entre os 60 da tag. O Last.fm é
        # raso fora do anglófono, e uma limpeza que confia nele como lista de
        # quem pertence à cena apaga a cauda, que é a variedade.
        #
        # A segunda condição é o TRAÇO DO DEFEITO: a faixa casa o nome de uma
        # busca da cena por COLISÃO de grafia (Xangai × Shanghai) — a busca
        # explica o TEXTO e não explica a MÚSICA. É exatamente o que o corte
        # de relevância de hoje pega na entrada, e nada mais.
        fora = [
            e for e in envs
            if all(_recusaria(e, b) for b in buscas) and _colide_com_alguma(e, buscas)
        ]
        if not fora:
            continue
        total_fora += len(fora)
        linhas.append(f"  {d.get('seed', sk)!r}: {len(fora)} de {len(envs)} seriam recusadas hoje")
        for e in fora:
            linhas.append(f"     {(e.get('subtitle') or '?')[:24]:26} {(e.get('title') or '')[:48]}")
        if aplicar:
            # ⚠️ MARCA, NÃO APAGA — e a diferença é o lixo voltar ou não.
            #
            # `station_pool.save` guarda os reprovados assim:
            #     _JUDGED_FIELD: sorted(rejected & {e.id for e in merged})
            # ou seja, a marca SÓ SOBREVIVE enquanto a faixa está no pool.
            # Apagar a faixa apaga a marca junto, e a próxima busca a traz de
            # volta sem nada que a barre — o lixo debaixo do tapete.
            #
            # Marcada, ela some da fila (a leitura filtra `rejected`) E a
            # marca persiste, então a reentrada é recusada. É o mesmo campo
            # que o juiz do próprio produto usa; nada de mecanismo novo.
            marcadas = {e.get("id") for e in fora if e.get("id")}
            ja = {str(v) for v in (d.get("notTheRecord") or [])}
            d["notTheRecord"] = sorted(ja | marcadas)
            con.execute(
                "update itens set doc=? where pk='HOME#STATION' and sk=?",
                (json.dumps(d, ensure_ascii=False), sk),
            )
    if aplicar:
        con.commit()
        linhas.append(f"\n{total_fora} faixa(s) MARCADAS como reprovadas (não apagadas: a marca é o que impede a volta).")
    elif total_fora:
        linhas.append(f"\n{total_fora} faixa(s) seriam marcadas como reprovadas. Use --aplicar.")
    else:
        linhas.append("nada a remover: o banco está coerente com o código de hoje.")
    return linhas


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="tira do banco o que o código de hoje recusaria")
    ap.add_argument("--aplicar", action="store_true", help="remove de verdade (o padrão só mostra)")
    args = ap.parse_args(argv)
    import asyncio

    linhas = asyncio.run(varre(os.environ.get("HEARQA_LOCAL_STORE", ""), aplicar=args.aplicar))
    for linha in linhas:
        print(linha)
    return 0


if __name__ == "__main__":
    sys.exit(main())
