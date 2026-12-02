"""QUE MÚSICAS tocar numa estação: a escada de fontes, em um lugar só.

⚠️ O OBJETIVO É MÚSICA FAMOSA, E O INTÉRPRETE É UM ATRIBUTO DELA. Esta escada
devolve NOMES, e isso é uma etapa — nunca o alvo. O que vai ao YouTube são
alvos "intérprete + música", montados em `radio._seeds_do_gap` a partir do que
o banco não cobre.

A distinção custou caro. MEDIDO, quando as sementes iam cruas para a busca:

    samba              12 sementes, 1 com título  ("Jorge Ben", "Cartola")
    enka                6 sementes, 0 com título
    queen               4 sementes, 1 com título  ("queen", "best queen songs")

O app perguntava "queen" e aceitava o que voltasse — daí "It's Late",
"Innuendo" e "Rocket Queen do Slash" numa estação do Queen. E havia 174 alvos
por música disponíveis de graça, 134 fora do banco, enquanto as quatro buscas
pagas do lote eram gastas em nomes.


Um pedido de estação é aberto — "sertanejo moderno", "rock internacional",
"música para dormir", "80년대 록". Nenhuma fonte cobre esse espaço sozinha, e
cada uma falha onde a outra acerta. Esta é a ordem, e cada degrau existe porque
o anterior foi medido falhando:

    1. NOME  — `tag_canonical`: o Last.fm indexa cada cena sob UM nome, e as
               variações em volta são lixo ou vazio.
    2. TAG   — `tag_top_artists`: onde ela responde, é dado real e ganha de
               qualquer modelo.
    3. FILTRO— `tag_fits`: mas "responder" não é "responder bem" — uma frase
               descritiva casa lixo.
    4. MODELO— `station_plan`: quando nenhuma tag serve, só o modelo cobre.
    5. PARTES— `_decompose_tag`: rede para compostos que o modelo não pegou.
    6. LOCAL — `_blend_local`: tempero nacional num gênero global.

O QUE CADA DEGRAU CUSTOU PARA SER DESCOBERTO
============================================
Os números vêm de medição em produção; o histórico completo está nos módulos.

    degrau  sem ele                              com ele
    NOME    rock classics -> tag VAZIA           Fleetwood Mac, Beatles, Queen
            post punk     -> Miyagi              The Cure, The Smiths
    FILTRO  rock internacional -> 1 desconhecido Beatles, Zeppelin, Pink Floyd
    MODELO  sertanejo moderno  -> nada           Zé Neto, Gusttavo Lima
            mpb antiga -> Duarte Lôbo (séc. XVI) Caetano, Gilberto Gil

TRÊS REGRAS QUE VOLTAM SOZINHAS, E TODAS ESTÃO ERRADAS
======================================================
Cada uma foi implementada, medida e revertida. Antes de tentar de novo, leia:

  * "Tag pequena não é resposta" — um piso de TAMANHO. `n=1` aparece dos dois
    lados: `catira` e `bollywood 90s` estão certas, `rock britanico` não.
  * "Filtrar artista obscuro" — um piso de OUVINTES. Rejeita Amália Rodrigues
    (30.208) e 氷川きよし (1.721) e aceita `Dildo` (8.362). A audiência do
    Last.fm é anglófona, então todo piso absoluto é um filtro de idioma.
  * "Uma chamada de modelo em vez de três" — pedir tag e artistas na mesma
    resposta degrada as duas: 4 de 16 falham (ciranda, catira, carimbó, frevo)
    e `sertanejo raiz` volta alucinado.

ONDE O MODELO ENTRA, E POR QUÊ
==============================
Três perguntas, todas de SIGNIFICADO — nenhuma é uma propriedade contável, que
é o critério para o trabalho ser dele e não de código:

    tag_canonical   "como o Last.fm chama esta cena?"
    tag_fits        "isto nomeia música, ou descreve música de fora?"
    station_plan    "quem toca isto, no mercado de quem pediu?"

Custo: zero quota do YouTube — o recurso escasso — e ~0,3s. Só correm quando o
pool não respondeu, que é a minoria dos pedidos.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

#: Quantos artistas ler de uma tag.
#:
#: A chamada busca e cacheia 100 independentemente deste número — um pedido
#: estreito já envenenou a linha compartilhada para UM artista — então uma
#: fatia larga é de graça, e é ela que faz a rotação por página ser infinita:
#: a 4 artistas por refill, 100 dão vinte e cinco páginas antes de repetir.
POOL_DE_ARTISTAS = 100


async def _topo_melhora(
    atual: list[str], candidata: list[str]
) -> bool:
    """A candidata abre com um artista mais reconhecível que a atual?

    Falha para o LADO DE FICAR: sem os dois números não há comparação, e
    manter o que já respondia é a escolha conservadora — a tradução é um bônus,
    nunca um requisito.
    """
    if not atual:
        return True
    if not candidata:
        return False

    from hearqa_ai.home.providers.lastfm import artist_top_tracks, track_listeners

    async def _fama(nome: str) -> int:
        try:
            top = await artist_top_tracks(nome, limit=1)
            return await track_listeners(nome, top[0]) if top else 0
        except Exception:  # noqa: BLE001 - um desempate não pode quebrar a estação
            return -1

    a, b = await _fama(atual[0]), await _fama(candidata[0])
    if a < 0 or b < 0:
        return False
    return b > a


async def artists_for_genre(
    seed: str,
    tag: str,
    *,
    country: str | None,
    lang: str | None,
    tag_top_artists: Callable[..., Awaitable[list[str]]],
) -> tuple[list[str], bool, bool]:
    """Os artistas que semeiam esta estação, de onde vieram, e se é música.

    `seed` é o que o usuário pediu; `tag` é o mesmo já normalizado por
    `radio._clean_tag`. Os dois entram porque os degraus os usam para coisas
    diferentes: o modelo lê o PEDIDO original, a Last.fm consulta a TAG.

    `tag_top_artists` é RECEBIDA em vez de importada, e isso não é cerimônia:
    importá-la criaria um segundo lugar onde ela pode ser substituída, e um
    teste que troca a de `radio` continuaria vendo a rede de verdade por aqui.
    Um ponto de substituição, o de sempre.

    Os dois booleanos não são detalhe de implementação vazando — cada um
    decide o que o chamador ainda pode fazer:

    `do_modelo`: uma lista da Last.fm é uma tag global e aceita a mistura local
    por cima; uma lista do modelo já foi respondida de DENTRO do mercado do
    ouvinte, e misturar acrescentaria `democratas` e `Duarte Lôbo
    (c.1565-1646)` a uma estação de MPB.

    `e_musica`: FALSO só quando as duas fontes concordam que o pedido não é
    sobre música. Sem isso, "como fazer bolo" caía na decomposição, que quebra
    a frase, busca "bolo" como tag e devolve `Susan Bobadilla` e `TRIPFI` — o
    modelo tinha se recusado corretamente e a recusa era descartada.

    Lista vazia com `e_musica=True` é uma resposta legítima e diferente:
    ninguém reconheceu o pedido, mas ele é musical, então a expansão por
    variações ainda é o caminho certo.
    """
    from hearqa_ai.home import station_plan, tag_canonical, tag_fits

    artistas = await tag_top_artists(tag, limit=POOL_DE_ARTISTAS)

    # 1. NOME. Uma cena tem um nome canônico, e o pedido raramente é ele.
    canonica = await tag_canonical.canonical_tag(seed)
    if canonica:
        alternativa = await tag_top_artists(canonica, limit=POOL_DE_ARTISTAS)
        # SÓ TROCA SE O TOPO MELHORAR, e sem isso a tradução é uma aposta.
        #
        # Medido nas 14 sementes do app: dez não são traduzidas, DUAS melhoram
        # e DUAS pioram — e a pior perda é cara:
        #
        #     rock argentino  Soda Stereo (239.628) -> La Beriso (16.611)
        #     rock italiano   Caterina Caselli (34.519) -> Le Vibrazioni (32.968)
        #     rock brasileiro Titãs (293.080) -> Charlie Brown Jr. (353.145) ✓
        #     rock mexicano   La Gusana Ciega (71.804) -> Chingon (102.786) ✓
        #
        # ⚠️ ISTO NÃO É UM PISO DE FAMA. A pergunta é "qual DAS DUAS" para o
        # MESMO pedido — uma comparação entre candidatas, que nunca rejeita uma
        # cena por ser pequena. Um piso absoluto reprovaria Amália Rodrigues
        # (30.208) e 氷川きよし (1.721); uma comparação só decide desempate.
        if alternativa and await _topo_melhora(artistas, alternativa):
            tag, artistas = canonica, alternativa

    # 3. FILTRO. O Last.fm casa uma frase descritiva com o que tiver.
    nomeia_musica = await tag_fits.tag_answers(seed)
    if artistas and not nomeia_musica:
        artistas = []

    # 4. MODELO. Nenhuma tag serve — e é aqui que mora metade dos pedidos reais.
    if not artistas:
        planejados, respondeu = await station_plan.plano_para(
            seed, country=country, lang=lang
        )
        if planejados:
            log.info(
                "seeds_planned_by_model",
                seed=seed[:40], artists=len(planejados),
            )
            return planejados[:POOL_DE_ARTISTAS], True, True

        # AS DUAS FONTES SE RECUSARAM. `tag_fits` disse que o pedido não nomeia
        # música e o modelo devolveu vazio — que é o que ele faz quando o
        # pedido não é sobre música. Duas recusas independentes concordando é
        # o sinal mais forte disponível de que não há estação a montar.
        #
        # ⚠️ E DUAS RECUSAS SÃO DUAS RESPOSTAS, NUNCA UM SILÊNCIO. Enquanto
        # `artists_for` devolvia só `[]`, um provedor MUDO era contado como a
        # segunda recusa — e o app abortava a estação inteira. MEDIDO: "trilha
        # sonora de vingadores" falhou 6 de 6 no modelo e o usuário recebeu
        # ZERO faixas, embora o mesmo modelo, quando responde, devolva Alan
        # Silvestri. Este produto não se abstém: sem resposta, a cadeia SEGUE.
        if not nomeia_musica and respondeu:
            return [], False, False

    return artistas, False, True


__all__ = ["artists_for_genre", "POOL_DE_ARTISTAS"]
