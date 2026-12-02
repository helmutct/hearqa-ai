"""Quais destes artistas são de OUTRA cena? — a pergunta que ninguém fazia.

O DEFEITO QUE ISTO FECHA
========================
`Xangai` é cantor de forró. A busca por ele no YouTube devolve **Shanghai**, e
três faixas entraram no pool de forró e foram servidas ao fundador:

    Orange Caramel · (오렌지캬라멜) _ Shanghai Romance   <- K-POP
    Lee Marrow · Shanghai (1985) Italo Disco Classic   <- ITALO DISCO
    Nicki Minaj · Shanghai                             <- RAP

Nenhum degrau da fila pergunta "esta faixa é da cena pedida?". `genre_share`
existe só como MEDIDA em `scorecard.py`, e `scripts/relatorio.py` imprime a
lacuna em voz alta: *"'é do gênero?' não é perguntada: o único sinal julga o
ARTISTA, não a faixa — leia os títulos, é a pergunta que só o ouvido responde"*.

POR QUE O MODELO SOZINHO NÃO SERVE, E FOI MEDIDO
================================================
Perguntado sem evidência, o modelo acerta 7 de 8 — mata os três Shanghai — mas
**recusa `Xangai`**, dizendo *"Xangai é MPB e folk, não forró"*. Não é
confusão de nome: é opinião sobre artista de fronteira. E recusar Xangai
apagaria da cena de forró justamente o artista cuja busca causou o problema.

POR QUE O CATÁLOGO SOZINHO TAMBÉM NÃO SERVE
===========================================
`lastfm.cenas_do_artista` já mediu isso e deixou o aviso: *"JAMAIS COMO
FILTRO (…) em `qawwali` ela não confirma Sukhwinder Singh nem Saeen Zahoor, que
são legítimos e têm poucos ouvintes marcando tags. Cortar por ausência apagaria
a cauda de toda cena pouco catalogada"*.

A JUNÇÃO É QUE FUNCIONA — o catálogo é EVIDÊNCIA, o modelo é o JUIZ
===================================================================
O catálogo lista `Xangai` em **`mpb` E `Forro`**. Dando as etiquetas ao modelo,
ele decide com dado em vez de memória. Medido, **33 de 33** num lote por cena:

    forró          mantém Xangai, Luiz Gonzaga, Falamansa, Dominguinhos,
                   Alceu Valença, Trio Forrozão, Zabé da Loca, Pabllo Vittar
                   marca  Orange Caramel, Lee Marrow, Nicki Minaj
    classic rock   mantém Queen, The Animals, Steve Miller Band, Boston,
                   America, Aerosmith · marca Orange Caramel, Nicki Minaj
    fado           mantém Amália, Mariza, Carlos Paredes, Ana Moura, Grupo de
                   Fados do ISEP · marca ROSALÍA, Metallica
    enka           mantém 氷川きよし, 美空ひばり · marca BTS, Drake
    qawwali        mantém Nusrat Fateh Ali Khan, Abida Parveen · marca Drake

⚠️ NÃO É OVERFIT, e a prova é o mesmo artista mudando de lado: `Orange Caramel`
é marcado em forró e MANTIDO em k-pop. Testado um-por-um em 9 cenas e 6
línguas — enka, qawwali, k-pop, tango, chanson, samba, maracatu, fado, forró —
**34 de 34**. Nenhum nome de artista ou de cena aparece no prompt.

⚠️ AUSÊNCIA DE ETIQUETA NUNCA MARCA, e esta linha do prompt foi medida: sem
ela o lote marcou `Zabé da Loca` (forró de pífano real, etiquetas só de região)
como de fora. É a mesma disciplina de `cenas_do_artista` — quem se cala é a
fonte, nunca o app.

⚠️ UM LOTE POR CENA, e também medido: `recording_judge` registra que julgar em
lista custou 23 músicas reais de 152, então batelada não se presume. Aqui a
cena é a MESMA para todos os artistas do lote, que é o caso em que a lista não
confunde — e a medida de 33/33 em lote bate com a de 34/34 um-por-um.

⚠️ E FALHA ABERTO. Sem modelo, ninguém é marcado: um juiz que não rodou lê
igual a um que aprovou tudo, e é assim que uma estação errada já foi chamada de
boa. Marcar por silêncio seria apagar a cena inteira.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Artistas por pergunta. O mesmo lote de `reconhecimento` e `classify`, pela
#: mesma razão: é o que cabe numa resposta estruturada sem o modelo truncar.
LOTE = 25

#: Quantas etiquetas do catálogo vão como evidência. As primeiras são as mais
#: votadas; a cauda é ruído ("seen live", "favorites").
_ETIQUETAS = 12

_PROMPT = (
    "Uma pessoa pediu uma estação de uma CENA musical, e você recebe os "
    "artistas que entraram na fila, numerados, cada um com as ETIQUETAS que "
    "um catálogo de música dá a ele.\n"
    "\n"
    "Devolva os números dos que NÃO são da cena pedida.\n"
    "\n"
    "As etiquetas são EVIDÊNCIA: se a cena pedida está entre elas, o artista é "
    "da cena, mesmo que você o associe primeiro a outro gênero — um artista "
    "pertence a várias cenas.\n"
    "\n"
    "⚠️ ETIQUETA QUE NÃO NOMEIA A CENA NÃO É PROVA CONTRA. O catálogo etiqueta "
    "de forma irregular: um artista pequeno costuma ter só etiquetas de país "
    "ou região. Marque alguém APENAS quando você souber, por conta própria, "
    "que ele é de outra cena — nunca por ausência de etiqueta.\n"
    "\n"
    "Marque quem claramente é de outra cena — inclusive quando o nome se "
    "parece com algo da cena pedida."
)


class _Veredicto(BaseModel):
    de_fora: list[int]


def _agente():
    from hearqa_ai.shared.agents import judge_agent

    # Cacheado por (provider, model, prompt, output type) — um agente para todo
    # o processo, não um por lote.
    return judge_agent(system_prompt=_PROMPT, output_type=_Veredicto)


async def _etiquetas_de(artistas: list[str]) -> dict[str, list[str]]:
    """`{artista: etiquetas do catálogo}`. Cacheado 30 dias, zero cota."""
    from hearqa_ai.home.providers.lastfm import cenas_do_artista

    porta = asyncio.Semaphore(6)

    async def _um(nome: str) -> tuple[str, list[str]]:
        async with porta:
            try:
                return nome, sorted(await cenas_do_artista(nome))[:_ETIQUETAS]
            except Exception:  # uma etiqueta ausente não custa as outras
                return nome, []

    pares = await asyncio.gather(
        *(_um(a) for a in artistas), return_exceptions=True
    )
    return {
        nome: tags for r in pares
        if not isinstance(r, BaseException) for nome, tags in [r]
    }


async def de_outra_cena(cena: str, artistas: list[str]) -> set[str]:
    """Os artistas que NÃO são da `cena` pedida, pelo juiz com evidência.

    Devolve um conjunto dos nomes CRUS marcados. Vazio quando a cena é vazia,
    quando não há artistas, ou **quando o modelo não respondeu** — ver o aviso
    de falha aberta no cabeçalho.
    """
    cena = (cena or "").strip()
    nomes = [a.strip() for a in dict.fromkeys(artistas) if a and a.strip()]
    if not cena or not nomes:
        return set()

    etiquetas = await _etiquetas_de(nomes[:LOTE])
    lote = nomes[:LOTE]
    listagem = "\n".join(
        f"{i}. {nome} — etiquetas: "
        + (", ".join(etiquetas.get(nome) or []) or "(nenhuma)")
        for i, nome in enumerate(lote)
    )

    try:
        r = await _agente().run(f"Cena pedida: {cena}\n\nArtistas:\n{listagem}")
    except Exception as exc:  # ver o cabeçalho: falha ABERTA, ninguém é marcado
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("cena_do_artista", exc)
        log.info("cena_do_artista_indisponivel", erro=type(exc).__name__)
        return set()

    fora = {
        lote[i] for i in (r.output.de_fora or [])
        if isinstance(i, int) and 0 <= i < len(lote)
    }
    log.info(
        "cena_do_artista",
        cena=cena[:40], perguntados=len(lote), de_fora=len(fora),
    )
    return fora


__all__ = ["LOTE", "de_outra_cena"]
