"""O pedido NOMEIA um gênero, ou DESCREVE música de fora dele? Zero quota.

O BURACO QUE ISTO FECHA
=======================
`tag_top_artists` responder não é o mesmo que responder BEM. Medido numa conta
brasileira pedindo rock internacional — um caso central do produto:

    rock internacional   -> Henrique de Oliveira        (tag n=1)
    rock britanico       -> Mike Score                  (tag n=1)

Nos dois o modelo sabia a resposta — The Beatles, The Rolling Stones, Led
Zeppelin — e perdia para uma tag que "respondeu". O Last.fm casa uma FRASE
DESCRITIVA com o que tiver, e uma frase descritiva descreve música de FORA
dela: quem escreve "rock internacional" numa tag do Last.fm é justamente quem
não é internacional.

DUAS TENTATIVAS ERRADAS ANTES DESTA, e ambas custaram medição
=============================================================
**1. Piso de TAMANHO da tag.** Não separa: `n=1` aparece dos dois lados.

    ESTRAGA                          ACERTA
    rock britanico     n=1           catira          n=1
    rock internacional n=1           bollywood 90s   n=1
    80s rock           n=41          ciranda         n=20

**2. Perguntar ao modelo se a LISTA responde o pedido.** Parecia certo e
acertou 14 de 16 numa amostra que eu mesmo escolhi. Contra 34 cenas legítimas
do mundo todo, **derrubou 9** — e todas erradas:

    frevo      -> Alceu Valença      (é frevo)
    carimbó    -> Dona Onete         (é a rainha do carimbó)
    piseiro    -> João Gomes         (é o piseiro)
    chorinho   -> Noel Rosa
    polka      -> Frankie Yankovic   (o "Polka King")

Mostrar a lista arrasta o julgamento para "esses artistas são famosos?", que é
a mesma armadilha do piso de ouvintes já reprovado duas vezes (ver
`hearqa-no-listener-threshold-separates-canon-from-junk`): a audiência do
Last.fm é anglófona, então toda avaliação de fama é um filtro de idioma
disfarçado.

A PERGUNTA QUE FUNCIONA
=======================
Julgar **só o pedido**, sem ver artista nenhum: ele nomeia música, ou descreve
música por origem/ranking? Medido no mesmo corpus: **1 erro em 34 cenas** e 10
de 12 frases detectadas.

Os 2 restantes — `80s rock` e `rock classico` — o modelo chama de gênero
nomeado, e tecnicamente está certo: "classic rock" É um gênero. Ficam como
falha aberta conhecida, do lado seguro (a tag é usada, como antes).
"""

from __future__ import annotations

from pydantic import BaseModel

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: A saída é UM booleano, bem mais estreita que os oito nomes do `station_plan`,
#: então o orçamento de retentativa aqui é menor.
_RETRIES_DE_SAIDA = 2

#: ⚠️ O PEDIDO SOZINHO, sem os artistas. Mostrar a lista derruba 9 de 34 cenas
#: legítimas (ver o cabeçalho) porque desloca a pergunta para fama.
_PROMPT = (
    "You are given a music request. Answer whether it NAMES a genre or scene "
    "(a word or phrase people use for the music itself: 'fado', 'piseiro', "
    "'bumba meu boi', 'classic rock', 'bollywood 90s'), as opposed to "
    "DESCRIBING music from outside it by origin or ranking ('rock "
    "internacional', 'rock britanico', 'melhores rocks', 'best 80s songs', "
    "'musica estrangeira'). Judge in any language."
)


class _Veredito(BaseModel):
    is_named_genre: bool


async def tag_answers(request: str) -> bool:
    """Este pedido é um nome de gênero, e portanto a tag pode respondê-lo?

    FALHA ABERTA POR CONSTRUÇÃO. Se o modelo não responder, devolve `True` e a
    tag é usada — o comportamento que existia antes deste módulo. Uma
    indisponibilidade não pode transformar uma estação boa em nenhuma estação.
    """
    pedido = (request or "").strip()
    if not pedido:
        return True

    # ⚠️ CACHEADO, E ESTE ERA O DEFEITO MAIS CARO DA ESTAÇÃO.
    #
    # Este portão decide entre a TAG do Last.fm e o MODELO, e sem cache cada
    # chamada era uma pergunta nova — com resposta diferente. Medido, cinco
    # chamadas seguidas idênticas:
    #
    #     tag_answers('80s rock') = True, False, True, False, False
    #
    # Para `80s rock` isso é a diferença entre duas estações opostas: a tag
    # devolve Universe, Lillian Axe e Egotrip; o modelo devolve Bon Jovi, Def
    # Leppard e Guns N' Roses. Medido, **64% das páginas serviam os obscuros**
    # — dependia de qual lado a moeda caía naquela chamada, e era isso que
    # fazia a mesma estação dar 4, 13 e 4 músicas conhecidas em três voltas.
    #
    # A resposta é propriedade do PEDIDO ("isto nomeia um gênero?"), não da
    # chamada. Sete dias é o mesmo TTL de `tag_canonical` e `artist_top_tracks`
    # — e o cache guarda a resposta NEGATIVA também, que é a que muda a
    # estação.
    from hearqa_ai.home.providers.lastfm import _cache_key, _read_cache, _write_cache

    chave = _cache_key("tagfits", pedido.casefold())
    guardado = await _read_cache(chave)
    if guardado is not None:
        return guardado == ["1"]

    from hearqa_ai.shared.agents import judge_agent

    try:
        r = await judge_agent(
            system_prompt=_PROMPT,
            output_type=_Veredito,
            retries=_RETRIES_DE_SAIDA,
        ).run(f"request={pedido!r}")
    except Exception as exc:  # noqa: BLE001
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("tag_fits", exc)
        return True

    veredito = bool(r.output.is_named_genre)
    if not veredito:
        log.info("tag_skipped_descriptive_request", request=pedido[:40])
    # ⚠️ GRAVA OS DOIS LADOS. Guardar só o `True` deixaria o caso que importa
    # — a tag que NÃO serve — sendo re-perguntado (e re-sorteado) para sempre.
    await _write_cache(chave, ["1" if veredito else "0"])
    return veredito


__all__ = ["tag_answers"]
