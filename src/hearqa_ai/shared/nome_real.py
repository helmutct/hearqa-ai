"""O nome REAL de uma música, a partir do que o YouTube deu.

O QUE ISTO RESOLVE
==================
O título de um upload não é o nome da música, e nem o nome do canal é o do
artista. Duas consequências, as duas medidas:

**1. O provedor não encontra a música.** O Last.fm cataloga o título como o
artista o escreveu, então a nossa grafia dobrada não casa:

    "chitaozinho xororo" / "Evidências"      ->        0 ouvintes
    "Chitãozinho & Xororó" / "Evidências"    ->  229.602

**2. O ouvinte lê um nome técnico.** "Cazuza - Exagerado (Clipe Oficial em
português)" e "PINK FLOYD - Topic" são o que o app mostrava.

POR QUE O MODELO, E NÃO MAIS UMA REGRA DE STRING
================================================
Foram tentadas três, todas nesta sessão, e cada uma resolveu um caso deixando
o seguinte:

    dobrar a chave        apaga a pontuação, e ela é parte do nome:
                          "old time rock roll"    ->      45 ouvintes
                          "Old Time Rock & Roll"  -> 362.581
    cortar o sufixo `()`  conserta "Xote dos Milagres (DVD Universos)" (1 ->
                          157.893) e destrói "Voodoo Child (Slight Return)",
                          que é o nome inteiro e vale 907.845
    tentar as duas        não alcança "Chitãozinho & Xororó", porque o acento
                          e o `&` nunca estiveram no que o YouTube deu

A diferença entre "(Slight Return)" e "(DVD Universos)" não é de forma, é de
SIGNIFICADO — um é parte do nome da música, o outro é a edição do upload.
Nenhuma regra de string separa os dois, e é a fronteira que este projeto já
registra em `mesma_musica`: **o modelo responde significado, o código responde
identidade**.

⚠️ E A RESPOSTA DELE É VERIFICADA, NUNCA ACEITA. Medido, ele devolveu
"Victor Leo" onde o catálogo diz "Victor & Leo" — 0 ouvintes contra 20.352.
Quem confirma é a fonte: se o nome proposto não é reconhecido, o original
vale. É a mesma disciplina de `tag_canonical` (propor-e-verificar).
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantos uploads por pergunta. O modelo lê a lista inteira de uma vez — uma
#: chamada por fila, não uma por faixa.
LOTE = 25

_PROMPT = (
    "You are given YouTube upload titles and their channel names. For each, "
    "return the REAL artist and the REAL song title, as a music catalogue "
    "would list them — not as the uploader typed them.\n"
    "\n"
    "Remove channel branding (VEVO, '- Topic', 'Official', 'Oficial') and "
    "upload decoration: '(Official Video)', '(Clipe Oficial)', '(Audio)', "
    "'(DVD ...)', '(Remastered 2020)', '(US Stereo Version)', '(Ao Vivo)'.\n"
    "\n"
    "KEEP any parenthetical that is part of the song's own name: "
    "'Voodoo Child (Slight Return)', '(Don't Fear) The Reaper', "
    "'(I Can't Get No) Satisfaction'.\n"
    "\n"
    "Use the artist's CANONICAL name with its real spelling, accents and "
    "punctuation — 'Chitãozinho & Xororó', not 'chitaozinho xororo'.\n"
    "\n"
    "Set is_song=false when the upload is NOT one song: a full album, a live "
    "DVD, a medley, an interview, a compilation, a channel trailer.\n"
    "\n"
    "Answer for every item, in the same order."
)


class Nome(BaseModel):
    artist: str
    title: str
    is_song: bool


class _Saida(BaseModel):
    faixas: list[Nome]


def _agent():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(system_prompt=_PROMPT, output_type=_Saida, retries=3)


async def nomes_reais(
    uploads: list[tuple[str, str]],
) -> list[Nome | None]:
    """`[(canal, título)] -> [Nome|None]`, na MESMA ordem.

    `None` numa posição significa "não sei" — nunca "não é música". Um modelo
    indisponível não pode apagar faixa nenhuma; o chamador segue com o que o
    YouTube deu.
    """
    if not uploads:
        return []
    linhas = "\n".join(
        f"{i + 1}. channel={c!r} title={t!r}"
        for i, (c, t) in enumerate(uploads[:LOTE])
    )
    try:
        r = await _agent().run(linhas)
    except Exception as exc:  # noqa: BLE001 - sem modelo, o app segue
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("nome_real", exc)
        return [None] * len(uploads)

    fora: list[Nome | None] = list(r.output.faixas or [])
    # ⚠️ ALINHAMENTO POR POSIÇÃO, e uma resposta curta não pode DESLOCAR o
    # resto. Se o modelo devolver menos itens que o pedido, o que falta é
    # "não sei" — nunca a resposta do vizinho.
    fora = fora[:len(uploads)] + [None] * max(0, len(uploads) - len(fora))
    log.info(
        "nome_real", pedidos=len(uploads),
        respondidos=sum(1 for f in fora if f is not None),
        nao_sao_musica=sum(1 for f in fora if f is not None and not f.is_song),
    )
    return fora


__all__ = ["LOTE", "Nome", "nomes_reais"]
