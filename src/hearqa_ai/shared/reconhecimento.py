"""Uma pessoa da cultura DESTA música a reconheceria?

O QUE ISTO SUBSTITUI
====================
A régua anterior contava em quantas CENAS do Last.fm a música aparecia. Isso
mede quanto o intérprete é taggeado, e não se alguém canta a música. MEDIDO
num corpus de 18 (12 que todo mundo conhece, 6 cauda dos MESMOS artistas):

    contagem de cenas   4/18 acertos, 6 abstenções

Ela reprovava "Asa Branca", "Uma Casa Portuguesa", "Por una Cabeza" e
"Libertango" como FUNDAS, e aprovava "Have a Cigar" e "What Goes On" como
FAMOSAS. Invertida exatamente onde importa.

⚠️ E O NÚMERO DE OUVINTES NÃO SERVE — não como piso, não como ordem. Ele mede
a penetração do Last.fm num mercado, nunca o quanto a música é conhecida:

    Michael Jackson — Billie Jean            3.451.087
    Luiz Gonzaga — Asa Branca                  109.162
    Chitãozinho & Xororó — Evidências            1.709
    Roberto Murolo — Funiculì Funiculà              15

São quatro músicas que qualquer um do país delas canta, e a escala varia
200.000x. Um piso absoluto é um filtro de idioma disfarçado — apaga a Itália,
Portugal, o Brasil e a Grécia antes de tocar num único lado-B americano. Este
projeto já registra a mesma conclusão em `named_seeds` e em `radio`.

⚠️ A PERGUNTA CERTA É COMPARATIVA, e é o que faz uma régua só valer para o
mundo todo: não "quantos ouvem", mas "as pessoas de ONDE esta música nasceu a
reconhecem?". "Evidências" no Brasil é o que "Billie Jean" é nos EUA — a
frase está no prompt porque calibra a ESCALA sem nomear país nenhum como
regra. MEDIDO, 3 rodadas no corpus de 18: 18/18, 18/18, 18/18.

⚠️ NENHUM GÊNERO, PAÍS OU IDIOMA APARECE COMO CONDIÇÃO. O app busca qualquer
coisa; uma lista de mercados seria overfit com prazo de validade, que é o que
`classify.py` já registra ao deletar a lista de palavras dele ("do not
reintroduce a word list"). Os dois exemplos do prompt calibram a escala, e não
enumeram o que vale.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Títulos por chamada. O mesmo lote de `classify`, pela mesma razão: é o que
#: o modelo responde com precisão, e `judge_titles` já registra que perguntar
#: sobre uma LISTA numerada grande custa acerto.
_MAX_LOTE = 25

#: ⚠️ OITO SEGUNDOS, e a régua é a fila: `/play` tem 2,5s para a fila inteira,
#: então quem chama isto no caminho quente já perdeu. Este juiz roda na
#: ESCRITA, onde o veredito é gravado e relido de graça para sempre.
_TIMEOUT_S = 8.0

#: ⚠️ "TODAY" E "AGE IS NOT EVIDENCE" ANDAM JUNTOS, e separá-los quebra os dois
#: lados. Medido em 5 rodadas sobre 10 clássicos de 8 culturas e 6 faixas de
#: cauda:
#:
#:     sem "today"   clássicos 10,10,8,9,10   cauda que passou 4,0,4,0,0
#:     com "today"   clássicos 10,10,10,10,10 cauda que passou 0,0,0,0,1
#:
#: O prompt antigo aprovava quatro sucessos de rádio dos anos 80 que ninguém
#: mais toca — `Absyntho — Lobo`, `Rádio Taxi — Um Amor de Verão`,
#: `Dr. Silvana — Eh! Oh!`, `Metrô — Beat Acelerado` — e APAGAVA `Allah Hoo`
#: duas vezes e `Funiculì Funiculà` uma. Era instável nas duas pontas.
#:
#: ⚠️ E "AGE IS NOT EVIDENCE" É O QUE IMPEDE UM FILTRO DE DÉCADA. Sem essa
#: linha, "ainda se canta hoje" leria como "é recente" e apagaria Amália
#: Rodrigues, Carlos Gardel, Luiz Gonzaga e Cartola — que são canônicos
#: justamente por serem antigos. Com ela, 10 de 10 em 5 rodadas.
#:
#: ⚠️ NENHUMA CONTAGEM ENTRA AQUI, e a medição é o argumento: o fundador
#: apontou três faixas como não famosas e o Last.fm as contradizia nos dois
#: sentidos — 26 ouvintes para o clássico de uma banda, 510.487 para outro
#: hit da mesma década. Contagem mede penetração do Last.fm num mercado, e a
#: pergunta é de RECONHECIMENTO. Ver `decisoes-medidas §4.44`.
_PROMPT = (
    "For each numbered song, decide whether an ordinary person from the "
    "culture that music belongs to would RECOGNISE it TODAY — a song people "
    "still sing at parties, still hear on the radio, or know from childhood.\n"
    "\n"
    "Judge recognition INSIDE its own culture, never global popularity. A song "
    "can be universally known in its own country and almost unheard of "
    "elsewhere, and that song IS famous: 'Evidencias' is as recognised in "
    "Brazil as 'Billie Jean' is in the United States. Never treat a language, "
    "a country or a genre as evidence either way.\n"
    "\n"
    "AGE IS NOT EVIDENCE EITHER WAY. A song from the 1930s can be fully "
    "recognised today ('Por una Cabeza', 'Asa Branca', 'Uma Casa Portuguesa'), "
    "and a song from last decade can be forgotten. What matters is whether "
    "people still know it, never when it was released.\n"
    "\n"
    "A song that charted once but that people no longer play or name is NOT "
    "recognised today, even if it was a hit in its year. A deep album track by "
    "a famous artist is NOT recognised — most people cannot name it even when "
    "they know the band well. Fame belongs to the SONG, never to whoever "
    "performs it.\n"
    "\n"
    "Return the indexes of the songs that are STILL widely recognised. When "
    "you do not know the song at all, leave it out."
)


class _Veredito(BaseModel):
    conhecidas: list[int] = Field(default_factory=list)


def _agent():
    from hearqa_ai.shared.agents import judge_agent

    return judge_agent(system_prompt=_PROMPT, output_type=_Veredito, retries=3)


async def conhecidas(musicas: list[tuple[str, str]]) -> set[int]:
    """Índices das músicas que a própria cultura reconhece.

    ⚠️ FALHA ABERTA, como todo juiz deste projeto — mas para o lado oposto do
    de `classify`, e a diferença é deliberada. Lá um erro DELETA uma música do
    índice, então o silêncio precisa manter. Aqui o veredito só PROMOVE: um
    conjunto vazio significa "não sei", a música segue na fila sem o empurrão,
    e nada é apagado. Abstenção nunca vira reprovação — é o que preservaria
    enka, qawwali e fado se este juiz um dia ficar mudo.
    """
    if not musicas:
        return set()
    return (await conhecidas_ou_queda(musicas))[0]


async def conhecidas_ou_queda(
    musicas: list[tuple[str, str]],
) -> tuple[set[int], bool]:
    """`(índices reconhecidos, o juiz RESPONDEU?)`.

    ⚠️ DOIS FATOS, DOIS VALORES — e colapsá-los custou o pool inteiro do
    forró. `conhecidas` devolve um conjunto vazio para duas coisas opostas:

        "o modelo caiu"          nenhuma resposta
        "nenhuma é conhecida"    uma resposta, e das mais úteis

    O chamador (`fame._pelo_reconhecimento`) tratava vazio como queda e
    devolvia `{}`, então TODAS as faixas viravam abstenção. MEDIDO no pool de
    `forro`: 31 faixas, 0 reconhecidas, 31 vereditos `None` — e o juiz estava
    CERTO nas 31 ("Manim Vaqueiro — Forró e Desmantelo", "Alemão do Forró —
    Fica Amor"; nenhuma é famosa). A recusa correta virava silêncio, o score
    ficava neutro para o pool todo, e a fila saía na ordem de gravação.

    Mesma forma que este projeto já registra em `one-return-value-two-facts`.
    """
    if not musicas:
        return set(), True

    lote = musicas[:_MAX_LOTE]
    listagem = "\n".join(
        f"{i}. {(a or '').strip()} — {(t or '').strip()}"[:160]
        for i, (a, t) in enumerate(lote)
    )
    try:
        r = await asyncio.wait_for(_agent().run(listagem), timeout=_TIMEOUT_S)
        marcadas = {int(i) for i in r.output.conhecidas}
    except Exception as exc:  # noqa: BLE001 - o juiz falha, a fila não
        # ⚠️ WARNING, e não info: "o modelo caiu" e "nenhuma é conhecida"
        # devolvem o mesmo conjunto vazio daqui, e essa ambiguidade já escondeu
        # uma queda de um dia inteiro neste projeto. `note_unavailable` é o
        # único sinal que separa os dois.
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("reconhecimento", exc)
        log.info("reconhecimento_indisponivel", n=len(lote), erro=str(exc)[:80])
        return set(), False

    fora = {i for i in marcadas if 0 <= i < len(lote)}
    log.info("reconhecimento", conhecidas=len(fora), de=len(lote))
    return fora, True


async def julga_todas(musicas: list[tuple[str, str]]) -> set[int]:
    """Como `conhecidas`, mas sem teto — quebra em lotes e junta os índices.

    Os lotes correm em SÉRIE de propósito: este juiz roda em escrita e sweep,
    onde a latência não custa nada e um `gather` solto sobre um lote grande é
    como este projeto já derrubou o Last.fm em `audiencia_de`.
    """
    return (await julga_todas_ou_queda(musicas))[0]


async def julga_todas_ou_queda(
    musicas: list[tuple[str, str]],
) -> tuple[set[int], bool]:
    """Como `julga_todas`, mas diz se o juiz RESPONDEU — ver
    `conhecidas_ou_queda`.

    ⚠️ UM LOTE MUDO TORNA A RODADA TODA MUDA. Um veredito parcial é pior que
    nenhum: as faixas do lote que respondeu seriam rebaixadas contra as do
    lote que caiu, por um acidente de rede.
    """
    fora: set[int] = set()
    respondeu_tudo = True
    for inicio in range(0, len(musicas), _MAX_LOTE):
        bloco = musicas[inicio:inicio + _MAX_LOTE]
        vistos, ok = await conhecidas_ou_queda(bloco)
        if not ok:
            respondeu_tudo = False
            continue
        for i in vistos:
            fora.add(inicio + i)
    return fora, respondeu_tudo


__all__ = [
    "conhecidas",
    "conhecidas_ou_queda",
    "julga_todas",
    "julga_todas_ou_queda",
]
