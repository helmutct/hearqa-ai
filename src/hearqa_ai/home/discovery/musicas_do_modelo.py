"""Quando a FONTE não responde, o modelo nomeia as músicas — e a fonte confere.

O BURACO QUE ISTO FECHA
=======================
Um pedido por ATIVIDADE ("musica pra correr", "musica pra dormir") tem tags no
Last.fm — `running`, `workout`, `sleep music` existem — e o topo delas é
obscuro, porque ninguém taggeia "Eye of the Tiger" como `running`. As pessoas
taggeiam por GÊNERO. MEDIDO, o topo dessas tags:

    musica pra correr    Farben Lehre, Gidropony, Azealia Banks (live)
    musica pra dormir    mewithoutYou, Anugama, C418
    musica pra festa     Roscoe Dash, Black Coffee, Chalie Boy

Nenhuma é o que alguém toca para correr. O pedido é legítimo e comum, e a fonte
simplesmente não tem essa forma de dado.

⚠️ O MODELO TEM. Perguntado por MÚSICAS em vez de tags, ele devolve o que as
pessoas de fato tocam:

    musica pra correr  -> Eye of the Tiger, Lose Yourself, Stronger
    musica pra dormir  -> Clair de Lune, Gymnopédie No. 1, Weightless
    musica pra festa   -> I Gotta Feeling, Uptown Funk, Despacito
    como trocar um pneu -> NADA, e está certo

⚠️ E A FONTE CONFIRMA CADA UMA. Medido nas 15 propostas acima: 15 de 15 existem
no Last.fm, de 61 mil a 2,9 milhões de ouvintes. O modelo não inventou — mas a
verificação fica, porque este projeto já registra que ele inventa em outros
lugares, e uma música que não existe é uma busca paga por nada.

⚠️ SÓ ONDE A FONTE NÃO RESPONDE, E ISTO É O PONTO INTEIRO
==========================================================
Onde a tag cobre a cena, o modelo é PIOR. MEDIDO em `fado`, comparando o que
cada um escolhe pela audiência da própria música:

    MODELO   Amália "Estrada da Vida"        0 ouvintes
             Amália "O Mar"                  0
             Amália "Lisboa"                 3
    FONTE    Amália "Uma Casa Portuguesa"   30.241
             Mariza "Barco Negro"           14.987
             Dulce Pontes "Canção do Mar"   17.642

Ele aproxima de memória; a fonte TEM o dado. Chamá-lo onde a tag responde
trocaria o cânone de uma cena por lembranças — exatamente o defeito que este
projeto já registra em `a-thin-tag-is-still-the-answer`.

Por isso este módulo é o ÚLTIMO degrau, e o portão (`a_fonte_cataloga`)
pergunta pela NATUREZA DO PEDIDO — "isto é uma cena que as pessoas taggeiam?"
— e não pela qualidade do resultado. Ver a nota sobre os três sinais medidos e
reprovados antes dele. Nenhum gênero, país ou idioma aparece aqui.
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.home.discovery.target import Target
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantas músicas pedir. Doze é o tamanho de uma lista que o modelo sustenta
#: sem inventar a cauda — `conjunto.py` mediu o mesmo e registra a razão.
_MUSICAS = 12

#: Quantas confirmações correm em paralelo. O mesmo teto de `audiencia_de`,
#: pela mesma razão: um `gather` solto faz o Last.fm limitar a taxa, e a
#: resposta limitada volta VAZIA — indistinguível de "não existe".
_EM_PARALELO = 6

_PROMPT = (
    "A listener asked for music. Name up to 12 SPECIFIC SONGS that answer the "
    "ask — songs an ordinary person would instantly recognise, the ones that "
    "actually get played for that purpose.\n"
    "\n"
    "Give real, well-known recordings, one per line, as 'Artist - Title'. "
    "Never invent a song, and never name a deep album track: fame belongs to "
    "the SONG, not to whoever performs it.\n"
    "\n"
    "If the ask is not about music at all, answer with an empty string."
)


class _Musicas(BaseModel):
    """⚠️ UMA STRING, NÃO UMA LISTA — ver `musicas_do_pedido._Tags`, que mediu
    0/8 contra 6/8 para o mesmo modelo com `list[str]`."""

    musicas: str


def _agent():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(system_prompt=_PROMPT, output_type=_Musicas, retries=3)


def _separa(linha: str) -> tuple[str, str] | None:
    """`"Artist - Title"` -> `(artista, título)`. `None` se não separa.

    ⚠️ SÓ O HÍFEN CERCADO DE ESPAÇOS, que é o formato que o prompt pede. Uma
    regra mais esperta erraria "AC/DC - Back in Black" ou
    "Blue Öyster Cult - (Don't Fear) The Reaper" de maneiras difíceis de ver;
    aqui uma linha que não casa é DESCARTADA, e descartar é barato — o modelo
    devolve doze.
    """
    for sep in (" - ", " — ", " – "):
        if sep in linha:
            a, _, t = linha.partition(sep)
            a, t = a.strip(), t.strip()
            if a and t:
                return a, t
    return None


async def musicas_nomeadas(pedido: str) -> list[Target]:
    """As músicas que o modelo nomeia para este pedido, CONFIRMADAS na fonte.

    ⚠️ CONFIRMADAS, e é o que separa isto de uma alucinação cara. Cada nome
    passa por `audiencia_da_musica`; quem a fonte não reconhece não vira alvo,
    porque um alvo inexistente é uma das 100 buscas diárias gasta por nada —
    ver `lastfm-improvises-for-a-non-artist`, onde uma varredura comprou 15
    músicas/rodada que não existiam.

    ⚠️ ABSTENÇÃO NÃO REPROVA. `audiencia_da_musica` devolve `None` tanto para
    "não existe" quanto para "o provedor não respondeu agora", e este módulo
    trata os dois como "não sei" — a música fica de fora desta rodada e a
    próxima re-pergunta. Nunca se grava um veredito daqui.

    Nunca levanta: sem modelo, o chamador segue com o que a fonte deu.
    """
    import asyncio

    from hearqa_ai.home.providers.lastfm import audiencia_da_musica

    pedido = (pedido or "").strip()
    if not pedido:
        return []
    try:
        r = await _agent().run(f"ask={pedido!r}")
    except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("musicas_do_modelo", exc)
        return []

    propostas: list[tuple[str, str]] = []
    for linha in str(r.output.musicas or "").splitlines():
        par = _separa(linha.strip())
        if par and par not in propostas:
            propostas.append(par)
    propostas = propostas[:_MUSICAS]
    if not propostas:
        return []

    porta = asyncio.Semaphore(_EM_PARALELO)

    async def _existe(par: tuple[str, str]) -> bool:
        async with porta:
            try:
                ouvintes, _ = await audiencia_da_musica(par[0], par[1])
            except Exception:  # noqa: BLE001 - sem confirmação, não se aceita
                return False
        return bool(ouvintes)

    confere = await asyncio.gather(
        *(_existe(p) for p in propostas), return_exceptions=True
    )
    alvos = [
        Target(artist=a, title=t, rank=i, source="pedido")
        for i, ((a, t), ok) in enumerate(zip(propostas, confere, strict=True))
        if ok is True
    ]
    log.info(
        "musicas_do_modelo",
        pedido=pedido[:40], propostas=len(propostas), confirmadas=len(alvos),
    )
    return alvos


#: ⚠️ O PORTÃO, e ele pergunta a coisa CERTA: "isto é uma cena?".
#:
#: Três sinais foram medidos e reprovados antes deste:
#:
#:     CONTAGEM de alvos      as tags de atividade devolvem 20 — obscuros
#:     COBERTURA do banco     `enka` tem 1 e está correto
#:     AUDIÊNCIA do topo      `musica pra dormir` tem mediana 236.559,
#:                            acima de fado (24.085) e cumbia (56.910)
#:     RECONHECIMENTO do topo `enka` 0/10 (certo), `pra correr` 8/10 (errado)
#:
#: Todos medem a QUALIDADE do resultado, e a qualidade de uma cena de nicho é
#: legitimamente baixa nesses números — foi assim que cada um deles teria
#: chamado o modelo para o enka, onde ele não sabe nada.
#:
#: A pergunta que separa é sobre a NATUREZA DO PEDIDO, não sobre o resultado:
#: as pessoas taggeiam por gênero, nunca por atividade. MEDIDO em 18 pedidos,
#: 2 rodadas: 18/18 e 18/18, a 0,25s cada.
_PORTAO = (
    "A listener asked for music. Answer whether the ask names a musical SCENE "
    "— a genre, style, era or tradition that listeners tag music with "
    "('samba', 'enka', 'classic rock', 'canzone napoletana', 'rock nacional "
    "dos anos 90') — or whether it names an ACTIVITY, mood or occasion "
    "('music for running', 'music to sleep to', 'party music'), which people "
    "do NOT tag songs with.\n"
    "\n"
    "true = a scene. false = an activity, mood or occasion."
)


class _Natureza(BaseModel):
    e_cena: bool


async def a_fonte_cataloga(pedido: str) -> bool:
    """O Last.fm tem esta forma de dado, ou o pedido é uma ATIVIDADE?

    ⚠️ FALHA FECHADA — devolve `True` em qualquer erro, e a direção é
    deliberada. `True` significa "a fonte responde", que mantém o
    comportamento de sempre; um erro que devolvesse `False` chamaria o modelo
    para TODA cena numa queda de provedor, e ele escolheria Amália "O Mar"
    (0 ouvintes) no lugar de "Uma Casa Portuguesa" (30.241).
    """
    from hearqa_ai.shared.agents import judge_agent

    pedido = (pedido or "").strip()
    if not pedido:
        return True
    try:
        r = await judge_agent(
            system_prompt=_PORTAO, output_type=_Natureza, retries=3
        ).run(f"ask={pedido!r}")
    except Exception as exc:  # noqa: BLE001 - sem resposta, nada muda
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("musicas_do_modelo_portao", exc)
        return True
    cena = bool(r.output.e_cena)
    log.info("musicas_do_modelo_portao", pedido=pedido[:40], e_cena=cena)
    return cena


__all__ = ["a_fonte_cataloga", "musicas_nomeadas"]
