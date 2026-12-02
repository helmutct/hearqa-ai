"""Quais sementes esta requisição vai gastar — e por que essas.

POR QUE ESTE MÓDULO EXISTE
==========================
Escolher a semente é a decisão mais cara do produto: cada uma vira uma busca de
100 unidades, de um balde de ~100 CHAMADAS por dia para o produto INTEIRO. Essa
decisão morava no meio de `radio.py`, junto com ordenação de fila, pool quente,
colheita e publicação — 7.085 linhas em que era preciso saber de cor onde a
pergunta começava.

Aqui ela é um módulo com um nome: **o que perguntar ao mundo lá fora**.

⚠️ O TETO É PARÂMETRO, E ISSO É DELIBERADO. `_MAX_SEED_SET` continua em
`radio.py` porque `discovery/policy.py` registra a razão por escrito — é
"orçamento de COTA, não de conteúdo", e trazê-lo para perto das regras de
playlist convidaria a "melhorar a fila" subindo o número que gasta o recurso
mais escasso que existe aqui. Recebê-lo como argumento diz a mesma coisa no
código: o teto é de quem chama.

⚠️ A DIREÇÃO DAS CAMADAS É ÚNICA: `radio` conhece este módulo; este módulo
NUNCA importa `radio`. `tests/home/test_as_camadas.py` prende a regra.
"""

from __future__ import annotations

import asyncio

from hearqa_ai.home import conjunto
from hearqa_ai.home import seeds as seed_sources
from hearqa_ai.home.discovery import (
    identity,
    musicas_do_pedido,
    policy,
    song_key,
    song_store,
)
from hearqa_ai.home.providers.lastfm import (
    artist_top_tracks,
    similar_seeds,
    tag_top_artists,
    track_listeners,
)
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


# How many "what's playing now" drift seeds to expand on a refill, and the hard
# cap on the total seed set per batch. The drift seeds (the currently-playing
# artist + its neighbours) are what make the station ENDLESS and YouTube-autoplay-
# like: each refill explores a fresh region of the similarity graph, while the
# original station seed keeps it on-genre. Both caps bound per-refill search cost.
_EVOLVE_CAP = 3
#: Quantas músicas o gap nomeia por requisição, antes dos sufixos.
#:
#: ⚠️ METADE DO ORÇAMENTO PARA MÚSICAS NOMEADAS, e a razão está medida no
#: cabeçalho de `named_seeds`:
#:
#:     find_all("Jorge Ben")                 25 resultados, ~1 canônica
#:     find_all("Jorge Ben Mas, Que Nada!")  o alvo, e o resto é bônus
#:
#: Buscar o NOME DO ARTISTA desperdiça 24 de 25 — o YouTube devolve o que o
#: algoritmo dele achar do artista, não a música famosa que o pedido precisa.
#: O produto é "só música famosa", então a busca tem de pedir MÚSICA.
#:
#: ⚠️ ERA 1, E O NÚMERO ESTAVA JUSTIFICADO POR UM DIAGNÓSTICO ERRADO. Eu
#: escrevi que "as vagas restantes fazem a estação alcançar artistas novos" e
#: que `test_a_long_listen_keeps_reaching_new_artists` provava isso. Aquele
#: teste conta SEMENTES DISTINTAS, e uma música serve tão bem quanto um
#: artista — ele ficou vermelho porque `_musicas_que_faltam` devolvia SEMPRE
#: A MESMA MÚSICA (medido: três chamadas seguidas, "Fleetwood Mac Landslide"
#: nas três). O defeito era a repetição, não a quantidade; com a rotação por
#: página, duas nomeadas alcançam tanto quanto dois artistas.
#:
#: Duas por visita fecham os 20 de um pedido em dez visitas orgânicas, e
#: deixam duas vagas para os artistas — que continuam alimentando a colheita e
#: descobrindo o que o pedido ainda não nomeou.
_MUSICAS_NOMEADAS = 2
#: Quantas faixas do catálogo do ato considerar. Doze cobre o cânone de quase
#: qualquer intérprete — `artist_top_tracks` já vem ordenado por audiência, e
#: além disso é cauda.
_CANONE_DO_ATO = 12
#: De quantas músicas do pedido o gap escolhe. É a fila — as 20 que respondem,
#: ver `named_seeds._MUSICAS_QUE_RESPONDEM`.
_ALVOS_QUE_RESPONDEM = 20
# How many of a genre's top artists to rotate through across refills. Free:
# `tag_top_artists` already fetches and caches this many for ANY caller, so a
# wide slice costs no extra call — it only decides how many pages a station can
# serve before it comes back to an artist it has already played.
_TAG_ARTIST_POOL = 100
# A bare "play music" / "songs" carries no taste signal — start a broad popular
# station instead of literally searching the word "music". Deterministic (no
# random.sample) so refills hit the find_all cache; variety comes from history
# exclusion, not from rotating the seed set.
_GENERIC_SEED_TOKENS = frozenset(
    {
        "music", "songs", "song", "tunes", "tune", "a song", "some music",
        "anything", "stuff", "whatever", "música", "musica", "canção", "cancao",
    }
)
def looks_generic(seed: str) -> bool:
    return seed.strip().lower() in _GENERIC_SEED_TOKENS
# Light normaliser to a bare Last.fm TAG. The chips and the LLM already pass clean
# tags ("rock", "jazz", "sertanejo"), so this only strips a trailing UNIVERSAL
# qualifier ("rock music" → "rock", "axé music" → "axé") — it is NOT a keyword
# lexicon (those are gone). "music"/"música"/"songs" are near-universal loanwords.
#
# "hits"/"classics"/"essentials" were added after measuring every station seed
# against Last.fm: ELEVEN stations resolved to NO artists at all because the
# decorative word made the phrase a non-tag. The bare tag works for nine of
# them, and the difference is what a user hears:
#
#   'rock classics' -> []                    -> station searched the phrase and
#                                               served 24/7 livestreams and
#                                               Shorts ("Silent Rain Nights",
#                                               "Rock FM"): 6 of 9 tracks under
#                                               60 seconds, one real song.
#   'rock'          -> Radiohead, Paramore, Linkin Park, Red Hot Chili Peppers
#   'pop'           -> Ariana Grande, Sabrina Carpenter, Olivia Rodrigo
#   'soul'          -> Frank Ocean, Sade, Marvin Gaye
#   '80s'           -> Michael Jackson, Hall & Oates, Tears for Fears
#
# ⚠️ "classic" E "classics" SAÍRAM DAQUI, e a razão é que a cura virou doença.
# Elas entraram porque `rock classics` é uma tag VAZIA e `rock` não é. Mas a
# remoção é cega ao lado esquerdo: ela transforma `classic rock` — um gênero
# real, com 100 artistas liderados por Fleetwood Mac, Beatles e Queen — no
# `rock` genérico, e daí o `_blend_local` entrega Titãs a quem pediu a era do
# Led Zeppelin.
#
# Quem resolve isso agora é `tag_canonical`, que sabe que `rock classics` se
# chama `classic rock` em vez de apagar a palavra e torcer.
_TAG_QUALIFIERS = frozenset({
    "music", "música", "musica", "songs", "song", "tracks",
    "hits", "essentials", "best",
})
# A few seeds are not tags in ANY form. Measured: '2010s' returns 洛天育 and
# Rodrigo Amarante, '2000s hits' returns "Eksund Incest" — decade tags exist on
# Last.fm but are scrobbled so sparsely that the top artists are noise. Mapping
# them to the DECADE TAG people actually use fixes it ('00s' -> Sandy e Junior,
# Girls Aloud). Kept tiny and evidence-based rather than a lexicon.
_TAG_ALIASES = {
    "2000s": "00s",
    "2010s": "10s",
    "2020s": "20s",
    "r&b": "rnb",
}
# "NACIONAL" IS RELATIVE, and without a country it resolves to whoever happens
# to dominate the tag. Measured on the live Last.fm tag:
#
#   'rock nacional'  -> Callejeros, Viejas Locas, Patricio Rey  (ARGENTINE)
#
# So a Brazilian asking for "rock nacional" gets Argentine rock. The word means
# "my country's", and the only listener it currently serves is an Argentine one.
#
# The demonym is the reliable form — one substitution and the tag is right:
#
#   rock brasileiro -> Titãs, Biquini Cavadão, Barão Vermelho, RPM
#   rock argentino  -> Soda Stereo, Calamaro, Cerati, Charly García
#   rock español    -> Fito Y Fitipaldis, Extremoduro
#
# A TABLE, which this codebase normally deletes — justified here because a
# demonym is a LINGUISTIC FACT that does not drift, unlike the taste-shaped
# lists that kept going stale. Kept to the markets the product actually ships
# (`_MARKET_LANGUAGE` in providers/youtube.py); an unknown market falls through
# untouched rather than guessing.
#
# DELIBERATELY NOT SENT TO THE INTENT MODEL. The founder's concern, and it is
# the right one: that model answers "is this a station, and what did they ask
# for?" — it already returns `query: "rock nacional"` correctly, scoring 20/20.
# Resolving what *nacional* means is a SEED-LOOKUP question, one layer down.
# Widening a temperature-0, cached-forever prompt with a country would also key
# its cache on (utterance, country), re-paying every phrasing once per market.
# PLURALS ARE NOT TYPOS. "rock nacionais" (pt) and "rock nacionales" (es) are
# correct spelling, and both return an EMPTY Last.fm tag — so a user who writes
# their own language properly got the degraded path. Genuine misspellings
# ("naciona", "nacionau") are deliberately NOT listed: they also return empty,
# so they are already degraded rather than wrong, and the intent model repairs
# some of them on the way in (measured: "rock nacinal" -> "rock nacional").
_NATIONAL_WORDS = frozenset({
    "nacional", "nacionais", "nacionales",
    "national", "nationals",
    "nazionale", "nazionali",
    "nationale", "nationaux",
})
# (demonym, demonym_goes_AFTER_the_genre). The position is not cosmetic — it
# decides whether the tag exists at all, verified one market at a time against
# the live API:
#
#   rock brasileiro  -> Titãs, Barão Vermelho          japanese rock -> ONE OK ROCK
#   rock japanese    -> EMPTY                          rock korean   -> EMPTY
#
# Romance languages postfix, Germanic and Asian ones prefix. Getting it backwards
# yields an empty tag, which silently routes the station to the variation path —
# a miss that looks like "Last.fm doesn't have it" rather than a bug here.
#
# PT IS DELIBERATELY ABSENT: `rock português` returns nothing, so Portugal falls
# through to today's behaviour instead of being handed an empty station. A market
# only earns a row here once its tag is measured to return artists.
_MARKET_DEMONYM = {
    "BR": ("brasileiro", True),
    "AR": ("argentino", True),
    "ES": ("español", True),
    "MX": ("mexicano", True),
    "CO": ("colombiano", True),
    "CL": ("chileno", True),
    "PE": ("peruano", True),
    "IT": ("italiano", True),
    "FR": ("français", True),
    "DE": ("german", False),
    "JP": ("japanese", False),
    "KR": ("korean", False),
    "RU": ("russian", False),
    "NL": ("dutch", False),
    "US": ("american", False),
    "GB": ("british", False),
}
def localise_national(tag: str, country: str | None) -> str:
    """Replace a bare "nacional" with the listener's own demonym.

    A NO-OP for everything else, and that is the whole safety argument: a seed
    that never says "nacional" is returned byte-identical, so "rock", "samba",
    "sertanejo" and every artist or song ask are untouched. It can only change a
    query that is already ambiguous — and today that query is simply wrong.

    Falls through unchanged when the market is unknown or unmeasured, so those
    listeners keep exactly today's behaviour rather than being handed some other
    nation's canon, or an empty tag, by a guess.
    """
    if not tag or not country:
        return tag
    words = tag.split()
    hits = _NATIONAL_WORDS.intersection(words)
    if not hits:
        return tag
    entry = _MARKET_DEMONYM.get(country.strip().upper())
    if not entry:
        return tag
    demonym, postfix = entry
    rest = [w for w in words if w not in _NATIONAL_WORDS]
    # ALREADY LOCALISED BY THE USER. "rock nacional brasileiro" and "rock
    # brasileiro" both name the same thing; substituting would double the word
    # into "rock brasileiro brasileiro", which is an empty tag.
    if demonym in rest:
        return " ".join(rest)
    if not rest:
        # "musica nacional" strips to nothing but the demonym, which is not a
        # genre tag. Leave it alone; the variation path handles a bare vibe.
        return tag
    return " ".join(rest + [demonym] if postfix else [demonym] + rest)
def clean_tag(seed: str, country: str | None = None) -> str:
    """Normalise a station seed to a bare Last.fm tag.

    Strips decorative qualifiers, applies the small alias map, then resolves a
    relative "nacional" against the listener's market. Returns "" when nothing
    survives, which routes the caller to the variation path — the same
    behaviour as an unknown tag.

    `country` is optional so every existing caller and test keeps working; the
    localisation simply does not happen without it.
    """
    bare = " ".join(
        w for w in (seed or "").lower().split() if w not in _TAG_QUALIFIERS
    ).strip()
    return localise_national(_TAG_ALIASES.get(bare, bare), country)
# How many seed VARIATIONS to search per batch, and the rotation stride. Each
# refill advances ``page`` so a fresh window of variations is searched — this is
# what makes a station ENDLESS even for compilation-heavy genres where the
# "drift from the current track" signal is weak (a "Best Jazz 2024" mix has no
# single artist to drift from). All variations are popularity-leaning queries so
# the station stays mainstream.
_VARIATION_WINDOW = 2
# ── Familiarity knob ─────────────────────────────────────────────────────────
# A genre station's character (mirrors Pandora's Crowd-Faves/Discovery/Deep-Cuts
# and Spotify's Familiar↔Discover): re-weight the SAME machinery toward
# recognizable hits, the balanced default, or deeper/newer cuts. Implemented
# purely as different variation ladders + similar/evolve weights — no new engine.
FAMILIARITY_FAMILIAR = "familiar"
FAMILIARITY_BALANCED = "balanced"
FAMILIARITY_DISCOVER = "discover"
# Generic ("just music") variation ladders per familiarity.
_GENERIC_VARIATIONS = [  # balanced default
    "top hits", "popular songs", "greatest hits", "viral hits",
    "new music", "2010s hits",
    "2000s hits", "90s hits", "party anthems", "feel good songs",
]
# Lead with the highest-traffic queries so page 0 is a cache HIT even when the
# shared YouTube quota is tripped (then only cached searches return anything).
_GENERIC_FAMILIAR = [
    "top hits", "popular songs", "greatest hits",
    "all time favorites", "classic hits", "feel good songs",
]
_GENERIC_DISCOVER = [
    "new music", "fresh finds", "indie hits",
    "underrated songs", "2010s hits", "2000s hits",
]
async def _do_catalogo_do_ato(
    pedido: str, *, page: int = 0
) -> list[tuple[str, tuple[str, str]]]:
    """As músicas do ATO que este pedido nomeia — o cânone dele, não vizinhos.

    ⚠️ TRÊS DOS QUATRO JEITOS DE PESQUISAR CAEM AQUI: uma música específica,
    um artista, e qualquer coisa que não seja gênero. Nenhum deles é uma CENA,
    então `musicas_do_pedido` responde mal — ele trata o nome como tag, e
    medido, `bohemian rhapsody` virava a tag `bohemian rhapsody` e devolvia
    Pink Floyd, Black Sabbath e Rockabye Baby.

    O que ocupava estas vagas era `similar_seeds`, que devolve ARTISTA:

        similar_seeds("bohemian rhapsody") -> Freddie Mercury, Roger Taylor
        similar_seeds("asa branca")        -> Cindy Ray, Anunciação

    Quem pede "queen" quer "Bohemian Rhapsody", não Brian May.

    ⚠️ E O ATO SE DESCOBRE DA MÚSICA, quando o pedido é uma. `canonical_artist`
    já faz isso e é a mesma peça que a busca usa:

        "asa branca"  -> Luiz Gonzaga -> Asa Branca, O Xote das Meninas
        "evidencias"  -> Chitãozinho & Xororó -> Evidências, Sinônimos

    Nunca levanta: sem resposta, o chamador segue com as variações de sempre.
    Zero cota do YouTube — Last.fm cacheado e uma leitura em lote do índice.
    """
    from hearqa_ai.home.providers.lastfm import (
        artist_top_tracks,
        cached_canonical_artist,
        nome_canonico_do_ato,
    )

    pedido = (pedido or "").strip()
    # ⚠️ UM PEDIDO GENÉRICO NÃO NOMEIA ATO NENHUM, e perguntar custa uma
    # chamada por um absurdo: MEDIDO, "music" fez o Last.fm devolver um ato
    # chamado *Music* e o degrau comprou o catálogo dele.
    # `test_a_generic_ask_starts_a_broad_station_without_calling_lastfm` existe
    # exatamente para isso e pegou na hora.
    if not pedido or looks_generic(pedido):
        return []
    ato = identity.nome_do_ato(pedido)
    try:
        # ⚠️ O PEDIDO PODE SER A MÚSICA, e aí o ato vem dela. Um nome de
        # artista devolve ele mesmo, então esta chamada serve os dois casos.
        # ⚠️ O NOME CANÔNICO, e ele é o que a fonte escreve: quem digita
        # "queen" ou "legiao urbana" recebe "Queen" e "Legião Urbana". Gravar
        # a linha sob o texto CRU do usuário criaria uma segunda chave para o
        # mesmo ato — o defeito que `identity` existe para impedir.
        # ⚠️ DUAS PERGUNTAS DIFERENTES, e nesta ordem. `cached_canonical_artist`
        # responde "QUEM TOCA esta música?" — devolve o ato quando o pedido é
        # uma MÚSICA, e `None` quando é um artista (corretamente: um artista
        # não é uma música). `nome_canonico_do_ato` responde "como se escreve
        # este ARTISTA?", que é o caso restante.
        #
        # MEDIDO, sem a segunda: `queen` gravava sob "queen" e `bohemian
        # rhapsody` sob "Queen" — dois atos onde há um.
        canonico = await cached_canonical_artist(ato)
        nome = canonico or await nome_canonico_do_ato(ato) or ato
        faixas = await artist_top_tracks(nome, limit=_CANONE_DO_ATO)
    except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
        log.info("radio_catalogo_do_ato_falhou", error=type(exc).__name__)
        return []
    if not faixas:
        return []

    # ⚠️ UMA VAGA POR MÚSICA, e não por GRAVAÇÃO. `artist_top_tracks` lista a
    # mesma faixa em várias grafias — medido, "Killer Queen" e "Killer Queen -
    # Remastered 2011" ocupavam as DUAS vagas de busca do pedido `queen`, e a
    # cota comprava duas vezes a mesma música. `clean_title` é a chave de
    # identidade que o resto do app já usa para essa pergunta.
    fora: list[tuple[str, tuple[str, str]]] = []
    vistos: set[str] = set()
    for t in faixas:
        t = (t or "").strip()
        if not t:
            continue
        k = identity.clean_title(t, artist=nome)
        if k in vistos:
            continue
        vistos.add(k)
        fora.append((f"{nome} {t}".strip(), (nome, t)))
    # ⚠️ SÓ AS QUE FALTAM, e gira com a página — ver `_musicas_que_faltam`,
    # que documenta as duas razões.
    try:
        chaves = [song_key.parts(nome, t) for _, (_, t) in fora]
        linhas = await song_store.get_many([k for k in chaves if k])
        fora = [
            f for f, k in zip(fora, chaves, strict=True)
            if k and k.sk not in linhas
        ]
    except Exception:  # noqa: BLE001 - sem banco, compra tudo
        pass
    if fora:
        giro = (page * _MUSICAS_NOMEADAS) % len(fora)
        fora = fora[giro:] + fora[:giro]
    log.info(
        "radio_catalogo_do_ato",
        pedido=pedido[:40], ato=nome[:30], faltam=len(fora),
    )
    return fora[:_MUSICAS_NOMEADAS]
async def _musicas_que_faltam(
    pedido: str, *, page: int = 0
) -> list[tuple[str, tuple[str, str]]]:
    """As músicas deste pedido que o índice NÃO tem, como consultas nomeadas.

    ⚠️ CONSULTA DIRIGIDA EM VEZ DE SORTEADA, e é a mesma lição que
    `named_seeds` registra no cabeçalho: `find_all("Jorge Ben")` devolve 25
    resultados e ~1 canônica, enquanto `find_all("Jorge Ben Mas, Que Nada!")`
    devolve o alvo e o resto é bônus. Mesma unidade de cota.

    ⚠️ ORDEM DA FONTE, e é o cânone: `musicas_do_pedido` devolve a cena
    ordenada, então as primeiras que faltam são as mais conhecidas que faltam.
    Ver `named_seeds._MUSICAS_QUE_RESPONDEM`.

    Nunca levanta: sem alvos, o chamador cai nos sufixos de sempre. Zero cota
    do YouTube — Last.fm cacheado e uma leitura em lote do índice.
    """
    try:
        # ⚠️ OS 20 QUE RESPONDEM, e não `_MUSICAS_NOMEADAS * 5`. A lista vem
        # ordenada por fama, então pedir 10 e comprar o que falta comprava o
        # 9º e o 10º — a cauda dos 10. MEDIDO, `hits de 2010` nomeava "Kanye
        # West Devil in a New Dress" e "Chase Atlantic Meddle About".
        #
        # Pedindo os 20 que respondem o pedido, o que falta é escolhido de
        # todo o cânone e não do fundo de uma janela pequena.
        alvos = await musicas_do_pedido.musicas_do_pedido(
            pedido, limite=_ALVOS_QUE_RESPONDEM
        )
        if not alvos:
            return []
        chaves = [a.key for a in alvos if a.key]
        linhas = await song_store.get_many(chaves[:100]) if chaves else {}
    except Exception as exc:  # noqa: BLE001 - o degrau falha, o pedido não
        log.info("radio_musicas_que_faltam_falhou", error=type(exc).__name__)
        return []
    faltam = [
        a for a in alvos
        if a.key and a.key.sk not in linhas and a.artist and a.title
    ]
    # ⚠️ SÓ COMPRA O QUE A CULTURA RECONHECE, e este é o degrau que impede a
    # cota escassa de comprar o intruso e a cauda. MEDIDO:
    #
    #     forro          "Lady Gaga Fun Tonight"        -> Gilberto Gil
    #     hits de 2010   "Kanye West Devil in a New..." -> Rihanna "Only Girl"
    #     classic rock   inalterado (já era cânone)
    #
    # Custa ~1,5s de modelo e nenhuma cota do YouTube — contra `search.list`,
    # que são 100 chamadas por dia no produto INTEIRO. Comprar errado custa
    # mais que perguntar.
    #
    # ⚠️ ABSTENÇÃO MANTÉM. Um conjunto vazio significa "o modelo não
    # respondeu" tanto quanto "nenhuma é conhecida" — ver
    # `reconhecimento.conhecidas`, que falha aberto. Nesse caso compra-se o
    # que a fonte ordenou, que é a evidência que resta.
    try:
        from hearqa_ai.shared import reconhecimento

        conhecidas = await reconhecimento.julga_todas(
            [(a.artist, a.title) for a in faltam]
        )
        if conhecidas:
            faltam = [faltam[i] for i in sorted(conhecidas)]
    except Exception as exc:  # noqa: BLE001 - o juiz falha, a compra não
        log.info("radio_reconhecimento_do_gap_falhou", error=type(exc).__name__)
    # ⚠️ DEVOLVE O PAR, e não só a string. A consulta é o que se pergunta ao
    # YouTube; a ATRIBUIÇÃO é o que a escrita grava. Devolver só a string fazia
    # `_dual_write_song` tentar redescobrir o artista a partir dela — e
    # `cached_canonical_artist` devolve `None` para toda consulta dirigida.
    fora = [(f"{a.artist} {a.title}".strip(), (a.artist, a.title)) for a in faltam]
    # ⚠️ GIRA COM A PÁGINA, e sem isto o refil compra SEMPRE A MESMA MÚSICA.
    #
    # MEDIDO em `classic rock`: três chamadas seguidas devolviam "Fleetwood
    # Mac Landslide" nas três. A lista de faltantes só muda quando a compra
    # anterior é gravada, então uma estação em escuta longa gastava a busca
    # dirigida no mesmo alvo repetidamente — e as sementes fixas ainda
    # derrubavam o alcance, que é o que faz a fila variar entre dois cliques.
    #
    # ⚠️ ISTO NÃO É UM SORTEIO. `page` já é derivada do ouvinte e do dia (ver
    # `rotation.window_start`), então a janela é estável dentro de uma visita
    # e anda entre elas — a mesma mecânica que rotaciona os artistas logo
    # abaixo, pelas mesmas razões.
    if fora:
        giro = (page * _MUSICAS_NOMEADAS) % len(fora)
        fora = fora[giro:] + fora[:giro]
    log.info(
        "radio_musicas_que_faltam",
        pedido=pedido[:40], alvos=len(alvos), faltam=len(fora),
    )
    return fora[:_MUSICAS_NOMEADAS]
def _seed_variations(seed: str, familiarity: str = FAMILIARITY_BALANCED) -> list[str]:
    """Variations of a seed — an effectively endless supply of distinct YouTube
    searches. Deterministic so each variation's search is cached + shareable.
    ``familiarity`` slants the ladder: FAMILIAR = recognizable hits; DISCOVER =
    deeper/newer cuts; BALANCED = the full mix. Generic seed → broad pools."""
    s = seed.strip()
    if not s or looks_generic(s):
        if familiarity == FAMILIARITY_FAMILIAR:
            return list(_GENERIC_FAMILIAR)
        if familiarity == FAMILIARITY_DISCOVER:
            return list(_GENERIC_DISCOVER)
        return list(_GENERIC_VARIATIONS)
    if familiarity == FAMILIARITY_FAMILIAR:
        # Raw seed FIRST, then the highest-traffic hits query: page 0 starts with
        # what the user asked, and "top {s} hits"/"best {s} songs" are the most
        # broadly-cached hits searches — so a familiar station still fills from
        # cache even when the shared YouTube quota is tripped (only cached
        # searches return then). All hits-leaning, for the recognizable character.
        return [
            s,
            f"top {s} hits",
            f"best {s} songs",
            f"{s} greatest hits",
            f"popular {s}",
            f"{s} classics",
        ]
    if familiarity == FAMILIARITY_DISCOVER:
        # "{s} new" carries the recency in the PARAMETER, not the words — see
        # `_DISCOVER_RECENCY_DAYS`. It replaced "{s} 2024" / "{s} 2023", which
        # were correct only in the year they were written.
        return [
            f"{s} essentials",
            f"{s} playlist",
            f"{s} new",
            f"underrated {s}",
            f"{s} deep cuts",
            f"{s} 2020s",
            s,
        ]
    return [
        s,
        f"best {s} songs",
        f"top {s} hits",
        f"popular {s}",
        f"{s} greatest hits",
        f"{s} new",
        f"{s} 2020s",
        f"{s} 2010s",
        f"{s} classics",
        f"{s} essentials",
        f"{s} playlist",
        f"{s} hits mix",
    ]
def _variation_window(seed: str, page: int, familiarity: str = FAMILIARITY_BALANCED) -> list[str]:
    """A rotating window of ``_VARIATION_WINDOW`` variations for this refill.
    Page 0 starts with the most on-character variation; later pages rotate
    through fresh popularity/era variations."""
    variations = _seed_variations(seed, familiarity)
    if not variations:
        return []
    start = (max(0, page) * _VARIATION_WINDOW) % len(variations)
    # Wrap-around slice so we always return a full window.
    window = (variations + variations)[start : start + _VARIATION_WINDOW]
    return window
#: How many artists a localised tag must return to be worth checking at all.
_LOCAL_TAG_MIN = 6
#: Listeners the localised tag's LEADING artist must have before its artists are
#: allowed into a station.
#:
#: COUNTING ARTISTS WAS NOT ENOUGH, and this is the measurement that proved it.
#: `american rock` and `dutch rock` both return a full ten artists — every one
#: of them a self-published act nobody has heard of. A US listener asking for
#: rock got Max Navarro, Chuxx Morris and Federal Duck ahead of the canon,
#: which is the opposite of the fix. Listener counts separate them cleanly and
#: in any language:
#:
#:     Titãs           292,719        Max Navarro     3,676
#:     Soda Stereo     239,311        Want Want       4,477
#:     Barão Vermelho  198,539        No Clue           163
#:
#: 50k sits in the empty gap between those two populations rather than at
#: either edge, so it is not tuned to any one market. It is a measure of
#: whether a scene EXISTS on Last.fm, not of whether it is good.
_LOCAL_TAG_MIN_LISTENERS = 50_000
#: One local artist per this many global ones. The global canon is what most
#: people mean by a genre, so it stays the majority; at a window of 12 this is
#: 4 local + 8 global — enough that a Brazilian hears Titãs and Barão Vermelho
#: in every rock batch without the station stopping being "rock".
#: DELIBERATELY UNIFORM ACROSS MARKETS: a per-country ratio would be a
#: hand-tuned table, and there is no measurement that would justify one.
_LOCAL_BLEND_EVERY = 3
#: Words that carry no genre of their own — they only qualify one. Stripped when
#: decomposing so "rock anos 80" is tried as "rock" and "80s", not as "anos".
_TAG_CONNECTORS = frozenset({"anos", "dos", "das", "de", "do", "da", "the", "of"})
#: Decade words written the way people SAY them, mapped to the tag Last.fm
#: actually indexes. "anos 80" scrobbles as "80s"; without this the decade half
#: of a compound phrase is thrown away.
_DECADE_TAGS = {
    "50": "50s", "60": "60s", "70": "70s", "80": "80s", "90": "90s",
    "2000": "00s", "2010": "10s", "2020": "20s",
}
async def _decompose_tag(tag: str) -> list[str]:
    """Rescue a COMPOUND phrase Last.fm does not index, from its parts.

    THE FAILURE THIS FIXES, straight from a production log:

        "seed": "rock anos 80", "country": null, "seeds": 2

    Two seeds where a genre station should get twelve, because Last.fm returns
    ZERO artists for "rock anos 80" — it is not a tag. The seed then fell
    through to the VARIATION path, whose own comment warns that artist
    similarity on a genre PHRASE returns junk. That is where a listener asking
    for eighties rock got Clube da Esquina tracks and an autoplay that wandered.

    IT IS A SHAPE, NOT ONE QUERY. Every compound tried fails whole and is
    rescued by its parts:

        rock anos 80   -> 0    "rock"  -> Radiohead, Paramore, Linkin Park
        samba anos 70  -> 0    "samba" -> Arlindo Cruz, Jorge Ben, Cartola
        pop anos 2000  -> 0    "pop"   -> Ariana Grande, Sabrina Carpenter
        jazz anos 60   -> 0    "jazz"  -> Frank Sinatra, Laufey

    BLENDED, NEVER INTERSECTED. "rock" and "80s" are DISJOINT populations on
    Last.fm — measured, the intersection is empty — so intersecting them would
    answer a valid request with silence. Alternating keeps both halves present.

    The genre half leads, because it is the noun: "rock anos 80" is rock, of a
    period. Returns [] when nothing is recoverable, which leaves the caller on
    exactly today's path.
    """
    words = [
        w for w in (tag or "").lower().split()
        if w and w not in _TAG_CONNECTORS
    ]
    if len(words) < 2:
        return []  # nothing to decompose — a single word already failed

    parts: list[str] = []
    for w in words:
        mapped = _DECADE_TAGS.get(w.rstrip("s"), w)
        if mapped not in parts:
            parts.append(mapped)

    found = await asyncio.gather(
        *(tag_top_artists(p, limit=_TAG_ARTIST_POOL) for p in parts),
        return_exceptions=True,
    )
    lists = [
        f for f in found
        if not isinstance(f, BaseException) and len(f) >= _LOCAL_TAG_MIN
    ]
    if not lists:
        return []

    # GENRE FIRST. `parts` preserves the phrase's own word order and the genre
    # noun leads it, so a plain round-robin already puts rock ahead of the
    # decade — and a decade-only phrase still works, it simply has one list.
    out: list[str] = []
    seen: set[str] = set()
    for i in range(max(len(x) for x in lists)):
        for lst in lists:
            if i < len(lst):
                key = lst[i].strip().lower()
                if key and key not in seen:
                    seen.add(key)
                    out.append(lst[i])

    log.info("radio_tag_decomposed", tag=tag[:30], parts=parts, artists=len(out))
    return out
async def _blend_local(tag: str, artists: list[str], country: str | None) -> list[str]:
    """Mix a market's own artists into a GLOBAL genre.

    THE PROBLEM. Last.fm's bare genre tags are Anglophone-biased for genres
    that exist everywhere: measured, "rock" returns Radiohead / Paramore /
    Linkin Park / Red Hot Chili Peppers whether the listener is in São Paulo,
    Buenos Aires or Chicago. A Brazilian asking for rock got ZERO Brazilian
    rock — no Titãs, no Legião Urbana, no Barão Vermelho — unless they happened
    to say the word "nacional".

    WHY THIS IS NOT A LIST OF SPECIAL GENRES. Blending is decided by MEASURING
    the localised tag, per (genre, country), at runtime:

        rock brasileiro   10 artists -> blend
        rock argentino    10         -> blend
        rock japanese      0         -> leave alone
        samba brasileiro   1         -> leave alone
        sertanejo bras.    0         -> leave alone

    Native genres already return local artists from the bare tag — the tag IS
    local — so blending them would swap a good station for an empty one. The
    threshold catches that without anyone maintaining a vocabulary, and it
    self-corrects if a tag's popularity shifts.

    The local artists go FIRST in each group so they survive the window
    truncation, but they stay the minority: `_LOCAL_BLEND_EVERY` keeps the
    global canon dominant, because that is what most people asking for a global
    genre mean.
    """
    entry = _MARKET_DEMONYM.get((country or "").strip().upper())
    if not entry or not artists:
        return artists

    demonym, after = entry
    localised = f"{tag} {demonym}" if after else f"{demonym} {tag}"
    if identity.normalise(localised) == identity.normalise(tag):
        return artists

    try:
        local = await tag_top_artists(localised, limit=_TAG_ARTIST_POOL)
    except Exception:  # noqa: BLE001 - a flavour hint must never break a station
        return artists

    if len(local) < _LOCAL_TAG_MIN:
        # NOT ENOUGH TO BE REAL. Returning the bare list unchanged is what
        # protects samba, sertanejo and pagode — and every market whose
        # demonym tag Last.fm does not index.
        return artists

    # AND THE SCENE MUST ACTUALLY EXIST. A tag can return ten artists and still
    # be ten strangers: `american rock` and `dutch rock` both do. Checking the
    # leading artist's real listener count is what tells a national scene
    # (Titãs, 292k) from a bucket of self-published uploads (No Clue, 163) —
    # one extra cached Last.fm call, and it needs no vocabulary.
    try:
        lead_top = await artist_top_tracks(local[0], limit=1)
        listeners = await track_listeners(local[0], lead_top[0]) if lead_top else 0
    except Exception:  # noqa: BLE001
        return artists
    if listeners < _LOCAL_TAG_MIN_LISTENERS:
        log.info(
            "radio_local_blend_skipped", tag=localised[:30], listeners=listeners
        )
        return artists

    seen = {a.strip().lower() for a in local}
    globals_ = [a for a in artists if a.strip().lower() not in seen]

    # O GLOBAL LIDERA, e a ordem importa muito mais do que parece: o consumidor
    # desta lista é uma JANELA DE 4 SEMENTES, então "quem vem primeiro" decide
    # a estação inteira e a razão 1:3 nunca chega a se cumprir.
    #
    # Medido com o local liderando, numa conta brasileira: o botão "Rock" do
    # app devolvia Titãs, Radiohead, Paramore, Biquini Cavadão — dois dos
    # quatro nacionais, num botão que é o rock global. Quem gosta de rock
    # internacional não tinha nenhuma entrada no app.
    #
    # Invertendo, as mesmas 4 primeiras viram 3 globais + 1 local: o brasileiro
    # continua ouvindo Titãs em toda leva de rock — que é a razão de existir
    # desta função — sem que a estação deixe de ser o que foi pedido.
    out: list[str] = []
    li = gi = 0
    while li < len(local) or gi < len(globals_):
        for _ in range(_LOCAL_BLEND_EVERY - 1):
            if gi < len(globals_):
                out.append(globals_[gi])
                gi += 1
        if li < len(local):
            out.append(local[li])
            li += 1

    log.info(
        "radio_local_blend", tag=tag[:30], country=country,
        local=len(local), globals=len(globals_),
    )
    return out
async def _index_first(
    artists: list[str], *, teto_de_sementes: int
) -> list[str]:
    """Keep every artist we already hold tracks for; admit only a few new ones.

    THE QUOTA RULE THIS ENFORCES. Each artist here becomes one `find_all`. On a
    cache miss that is one YouTube `search.list`, and the whole product gets
    100 of those PER DAY. But an artist already in the index resolves from
    DynamoDB — measured as `song_store_hit`, zero search calls — so breadth
    over banked artists is free while breadth over new ones is not.

    Probing costs one DynamoDB query per artist (parallel, single-digit ms,
    fractions of a cent). CLAUDE.md names this exact trade: spend DynamoDB to
    save YouTube quota.

    Never raises: a storage failure degrades every artist to "cold", which caps
    the set at today's `teto_de_sementes` and behaves exactly as before.
    """
    if not artists:
        return []

    async def _banked(name: str) -> bool:
        try:
            rows = await song_store.by_artist(identity.artist_key(name), limit=1)
            return bool(rows)
        except Exception:  # noqa: BLE001 - a probe failure means "treat as cold"
            return False

    flags = await asyncio.gather(*(_banked(a) for a in artists))

    out: list[str] = []
    cold = 0
    for name, is_banked in zip(artists, flags, strict=True):
        if is_banked:
            out.append(name)
        elif cold < teto_de_sementes:
            # ORDER IS PRESERVED rather than banked-first: `tag_top_artists`
            # returns them by popularity, and reordering would open a station
            # on whichever artist happened to be indexed rather than on the one
            # the genre is known for.
            out.append(name)
            cold += 1

    log.info("radio_seed_partition", total=len(artists), kept=len(out), cold=cold)
    return out
def _sementes_do_conjunto(faixas: list, seed: str) -> list[str]:
    """As faixas de um conjunto viram sementes "artista + título".

    ⚠️ ARTISTA **E** TÍTULO, e descartar o título custava a estação. MEDIDO
    com só o intérprete:

        "trilha sonora de vingadores" -> 6 faixas, quatro delas arranjos de
        banda escolar ("Hal Leonard Concert Band", "Contemporary Marching
        Band");
        "the dark side of the moon"   -> Syd Barrett "Terrapin", Roger Waters,
        David Gilmour — as carreiras SOLO dos membros, e não o álbum.

    Buscar "Pink Floyd" devolve Pink Floyd; buscar "Pink Floyd Money" devolve a
    MÚSICA. É a mesma razão pela qual `Target.query` existe e pela qual o gap
    busca por alvo nomeado — um conjunto é uma lista de músicas, e o app
    responde em músicas.
    """
    fora: list[str] = []
    for f in faixas:
        alvo = f"{f.artist.strip()} {f.title.strip()}".strip()
        if alvo and alvo not in fora:
            fora.append(alvo)
    log.info("radio_conjunto", seed=(seed or "")[:40], alvos=len(fora))
    return fora
async def build_seed_set(
    seed: str,
    evolve: list[str] | None,
    page: int,
    familiarity: str = FAMILIARITY_BALANCED,
    genre: bool = False,
    country: str | None = None,
    lang: str | None = None,
    #: Preenchido com `{consulta: (artista, título)}` para as sementes que
    #: vieram de um alvo NOMEADO — a escrita precisa disso para gravar sob a
    #: chave que o pedido consulta. Ver `_Batch.atribuicao_do_alvo`.
    atribuicoes: dict[str, tuple[str, str]] | None = None,
    *,
    #: Quantas sementes esta requisição pode comprar. OBRIGATÓRIO e sem default.
    #:
    #: ⚠️ UM DEFAULT AQUI RECRIARIA A CONSTANTE QUE `policy.py` MANDA FICAR NO
    #: `radio.py`. Ele registra a razão por escrito: `_MAX_SEED_SET` é
    #: "orçamento de COTA, não de conteúdo", e trazê-lo para perto das regras
    #: de playlist convidaria a "melhorar a fila" subindo o número que gasta o
    #: recurso mais escasso do produto — cada semente é uma busca de 100
    #: unidades de um balde de ~100 CHAMADAS/dia para a base inteira.
    #:
    #: Exigi-lo faz o orçamento aparecer em cada chamada, que é onde ele pode
    #: ser lido junto da decisão que o gasta.
    teto_de_sementes: int,
) -> list[str]:
    """The ordered set of search seeds for one batch.

    Three contributors, all popularity-leaning:
      1. A rotating window of seed VARIATIONS (page-indexed) — page 0 starts with
         the most on-character variation; later pages rotate through fresh
         popularity/era variations, which keeps the station ENDLESS even when the
         content is compilations with no single artist to drift on.
      2. Last.fm SIMILAR artists for the seed — cross-artist breadth.
      3. EVOLVE seeds — the currently-playing artist(s), so the station also
         drifts toward what's actually playing (YouTube-autoplay feel).
    ``familiarity`` re-weights contributors 2 & 3: FAMILIAR narrows similar +
    SUPPRESSES drift (stay on recognizable hits); DISCOVER widens similar +
    keeps drift (wander into new artists). De-duped, order preserved, capped.

    GENRE stations (``genre=True``) seed from the genre's TOP ARTISTS (Last.fm
    ``tag.gettopartists``) instead of the variation+similar mix: searching a real
    artist ("Miles Davis") returns clean on-genre tracks, whereas searching the
    genre phrase ("jazz") returns lofi-ambient livestreams + tutorials, and
    artist-similarity on a genre phrase returns junk. Rotates the artist window by
    page so the station is endless. Falls back to the variation path if the tag is
    unknown to Last.fm (e.g. an obscure mood)."""
    if genre and seed and not looks_generic(seed):
        tag = clean_tag(seed, country)
        try:
            artists, do_modelo, e_musica = await seed_sources.artists_for_genre(
                seed, tag, country=country, lang=lang,
                tag_top_artists=tag_top_artists,
            )
            if do_modelo:
                # ⚠️ MAS SERÁ QUE ERA UM CONJUNTO? O modelo do degrau 4 responde
                # "quem toca isto", e para um álbum ou trilha essa pergunta tem
                # resposta ERRADA: "album abbey road" devolve John Lennon e Paul
                # McCartney — as carreiras SOLO — em vez de Come Together e
                # Something. "the dark side of the moon" devolve Roger Waters e
                # David Gilmour pelo mesmo motivo.
                #
                # A pergunta certa é "o que está NELE", e o degrau de conjunto
                # a faz. Ele abstém em gênero ("jazz") e atividade ("musica pra
                # correr"), então perguntar aqui não desvia nenhum pedido normal
                # — só os que o outro degrau responderia mal.
                #
                # ⚠️ E SÓ DEPOIS DA TAG TER FALHADO. Este ramo já é o caminho em
                # que nenhuma tag serviu; um pedido de cena real nunca chega
                # aqui, e por isso o custo é uma chamada nos pedidos que hoje
                # saem errados, e zero nos demais.
                faixas, _ = await conjunto.faixas_de(
                    seed, country=country, lang=lang
                )
                if faixas:
                    # ⚠️ A ATRIBUIÇÃO VIAJA JUNTO, e sem ela a busca acerta e
                    # NÃO GUARDA. MEDIDO em `hits de 2010`: este degrau monta
                    # 12 sementes perfeitas (Ke$ha "Tik Tok", Lady Gaga "Bad
                    # Romance", Eminem "Love the Way You Lie") e devolvia só
                    # STRINGS — então `_dual_write_song` caía no nome do CANAL
                    # do YouTube e gravava numa chave que o pedido nunca
                    # consulta. O resultado: `confirmadas: 12, tocaveis: 0`,
                    # requisição após requisição.
                    if atribuicoes is not None:
                        atribuicoes.update(
                            {f"{f.artist.strip()} {f.title.strip()}".strip():
                             (f.artist.strip(), f.title.strip())
                             for f in faixas if f.artist and f.title}
                        )
                    return _sementes_do_conjunto(faixas, seed)
                # ⚠️ AS MÚSICAS QUE FALTAM VÊM ANTES DOS ARTISTAS — o TERCEIRO
                # ramo que precisava disto, e o que atende os pedidos
                # DESCRITIVOS ("musica romantica", "musica pra correr"), onde
                # `station_plan` responde com NOMES DE ARTISTA.
                #
                # MEDIDO: `musica romantica` planejava Ed Sheeran, Adele, John
                # Legend — e 19 das 20 músicas do topo faltavam no banco, então
                # a fila se enchia de obscuras (Uriel Lozano, Josi Cuen, Kris
                # R). Buscar o NOME de um artista devolve 25 resultados e ~1
                # canônica; buscar a MÚSICA devolve a música.
                nomeadas = await _musicas_que_faltam(seed, page=page)
                if nomeadas and atribuicoes is not None:
                    atribuicoes.update({q: par for q, par in nomeadas})
                # Ver o ramo da tag conhecida: o teto conta sementes FRIAS, e
                # `_index_first` é quem o aplica.
                return await _index_first(
            [q for q, _ in nomeadas] + artists,
            teto_de_sementes=teto_de_sementes,
        )
            if not e_musica:
                # DUAS RECUSAS INDEPENDENTES CONCORDANDO: nem `tag_fits` nem o
                # modelo reconheceram música aqui. Seguir custaria uma busca no
                # YouTube — o recurso escasso — por "best como fazer bolo
                # songs", e a decomposição ainda inventaria `Susan Bobadilla`
                # e `TRIPFI` quebrando a frase e buscando "bolo" como tag.
                return []
            if not artists:
                # ⚠️ O CONJUNTO ANTES DA DECOMPOSIÇÃO, e a ordem é o ponto.
                #
                # Um álbum, uma trilha ou uma coletânea não nomeia CENA
                # nenhuma: atravessa a escada inteira sem resposta, porque
                # `tag_fits` diz False com razão e `station_plan` pede
                # ARTISTAS — que um álbum não é. A pergunta certa é por
                # MÚSICAS, e o modelo a responde: "album abbey road" devolve
                # Come Together e Something.
                #
                # ⚠️ E `_decompose_tag` NÃO SERVE PARA ISTO. Medido, ele quebra
                # a frase e busca "sonora" como tag: devolve Abraham Cupeiro,
                # GRUPO LABERINTO e AccordTrio para uma trilha, e `user218`
                # para "album abbey road". Deixá-lo primeiro faz a estação
                # inteira sair errada em vez de vazia — pior que o defeito.
                faixas, _ = await conjunto.faixas_de(
                    seed, country=country, lang=lang
                )
                if faixas:
                    artists = _sementes_do_conjunto(faixas, seed)
            if not artists:
                artists = await _decompose_tag(tag)
            artists = await _blend_local(tag, artists, country)
        except Exception as exc:  # tag radio is a bonus — fall back to variations
            log.warning("radio_tag_expand_failed", error=str(exc))
            artists = []
        if artists:
            # A JANELA ALARGA SOBRE ARTISTAS JÁ BANCADOS, que são de graça.
            #
            # `search.list` são 100 CHAMADAS por dia para o produto inteiro,
            # mas uma semente cujo artista já está no índice resolve como
            # `song_store_hit` e não gasta nenhuma. Medido em dez gêneros, a
            # maioria já está meio quente: samba 18/20, sertanejo 16/20.
            # Artistas FRIOS continuam no teto de antes.
            window = min(policy.GENRE_ARTIST_WINDOW, len(artists))

            # Dropping the phrase also un-froze the THIN tags, at no extra
            # cost. `forró` returns 3 artists, and the old seed set was
            # ['A','B','C','best forró songs'] — identical on page 0, 1, 2 and
            # forever, because the window took all three artists and the phrase
            # padded the rest.
            #
            # A WIDER WINDOW REVIVES THAT FREEZE, which is why the stride is not
            # the window: with window=12 and 3 artists, `(page * 12) % 3` is 0
            # forever and forró would repeat identically on every page again.
            # Stepping by one artist per page keeps a thin tag genuinely
            # rotating no matter how wide the window is.
            stride = window if window < len(artists) else 1
            # ⚠️ A ROTAÇÃO GIRA DENTRO DO TOPO DA CENA, NÃO DESCE A LISTA.
            #
            # O módulo era `len(artists)` — a lista INTEIRA — e como cada
            # ouvinte começa numa página derivada do hash (25 delas) e os refis
            # SOMAM, o alcance chegava ao artista ~300 de uma tag com 13.557
            # nomes. Medido na estação do fundador: tocaram as posições 81-94
            # (The Sound, ABC, Molchat Doma, The Fixx) enquanto a-ha (13),
            # Spandau (19), Simple Minds (20) e Soft Cell (23) nunca entravam.
            #
            # Variar é rodar ENTRE OS BONS, não caminhar até a cauda. A tag já
            # vem ordenada por popularidade dentro da cena — um sinal relativo,
            # portanto neutro a idioma (verificado em 12 cenas: o topo é sempre
            # o cânone, de Mozart a Khaled a Marília Mendonça).
            #
            # `min(...)` porque uma cena menor que o teto não é afetada, e o
            # `stride` de 1 acima continua sendo o que protege as tags finas.
            # Ver `policy.GENRE_ROTATION_DEPTH` para os números medidos.
            alcance = min(policy.GENRE_ROTATION_DEPTH, len(artists))
            start = (max(0, page) * stride) % alcance
            # A JANELA É A JANELA. Uma versão anterior lia três vezes mais
            # candidatos para `_index_first` escolher, com o argumento de que
            # uma janela cujos artistas o índice não tem devolve fila curta.
            #
            # MEDIDO no laço real do app (6 rodadas até 20 faixas): a leitura
            # extra é uma sondagem no DynamoDB POR ARTISTA, e o custo empurrava
            # rodadas inteiras para além do teto de 15s do cliente — que
            # DESCARTA o lote. O segundo ouvinte terminava com 6 e 0 faixas
            # contra 26 e 19 sem ela. Uma janela pobre custa algumas faixas;
            # uma rodada estourada custa TODAS.
            #
            # A janela sozinha é um corte cego: `_index_first` ordena por quem
            # já está no índice, mas só pode ordenar o que recebe. Com a
            # rotação por ouvinte ligada, janelas mais fundas do ranking
            # devolviam filas curtas — e não por trazerem artistas ruins (uma
            # delas é Deep Purple, Tom Petty, Rod Stewart), mas porque o índice
            # ainda não os tem. Com `page` fixo em 0 isso ficava escondido,
            # porque todo mundo via só a primeira janela.
            #
            # Ler mais candidatos é uma sondagem no DynamoDB por artista
            # (paralela, milissegundos) — o mesmo trade que `_index_first` já
            # documenta: gastar DynamoDB para poupar YouTube. A ORDEM É
            # PRESERVADA, então a janela do ouvinte continua vindo primeiro e a
            # variedade não é desfeita; o excedente só entra onde ela não
            # conseguiu preencher.
            #
            rotated = (artists + artists)[start : start + window]

            out: list[str] = []
            seen: set[str] = set()
            for s in rotated:
                k = s.strip().lower()
                if k and k not in seen:
                    seen.add(k)
                    out.append(s)
            # ⚠️ AS MÚSICAS QUE FALTAM VÊM ANTES DOS ARTISTAS, e este ramo é o
            # que a MAIORIA dos pedidos toma — uma tag conhecida cai aqui.
            #
            # Buscar o nome de um artista devolve 25 resultados e ~1 canônica
            # (é o que `named_seeds` mede no próprio cabeçalho); buscar a
            # MÚSICA devolve a música. MEDIDO em `musica romantica`, a cena é
            # conhecida e o plano devolvia Ed Sheeran, Adele, John Legend —
            # nomes, não faixas — enquanto 19 das 20 do topo faltavam no banco
            # e a fila se enchia de obscuras (Uriel Lozano, Josi Cuen, Kris R).
            #
            # ⚠️ NÃO SUBSTITUI OS ARTISTAS: eles seguem logo atrás e continuam
            # alimentando a variedade e a colheita. `_MUSICAS_NOMEADAS` é 2 por
            # visita, de propósito — a cobertura cresce devagar, em buscas
            # orgânicas, sem tomar a janela inteira.
            nomeadas = await _musicas_que_faltam(seed, page=page)
            if nomeadas and atribuicoes is not None:
                atribuicoes.update({q: par for q, par in nomeadas})
            # ⚠️ A NOMEADA ATRAVESSA `_index_first` JUNTO COM OS ARTISTAS, e
            # NÃO é concatenada depois com um `[:teto_de_sementes]`.
            #
            # O teto de 4 nunca foi sobre o TAMANHO da lista — é sobre quantas
            # sementes FRIAS (que custam busca) ela contém. `_index_first`
            # deixa passar de graça tudo que já está no banco, e é por isso que
            # uma tag larga devolve 20 sementes sem gastar 20 buscas. Cortar a
            # lista inteira em 4 quebrava a rotação: medido,
            # `test_a_long_listen_keeps_reaching_new_artists` exige que 12
            # refis alcancem mais de 12 artistas, e
            # `test_a_wide_tag_uses_MORE_THAN_FOUR_artists` exige o oposto de
            # um corte em 4. Os dois passam quando o teto conta o FRIO.
            return await _index_first(
            [q for q, _ in nomeadas] + out,
            teto_de_sementes=teto_de_sementes,
        )
        # Unknown tag (e.g. a mood phrase Last.fm doesn't index) → VARIATIONS only.
        # Crucially NOT artist.getsimilar, which returns junk when fed a genre/mood
        # PHRASE — the whole reason genre stations route here. A vibe search
        # ("lofi chill beats" + "best lofi chill beats songs") is clean enough.
        # ⚠️ A MÚSICA NOMEADA VEM ANTES DO SUFIXO, e a diferença é a cota
        # inteira. Os sufixos (`greatest hits`, `playlist`, `essentials`) foram
        # desenhados para um ARTISTA — "Queen greatest hits" acha músicas do
        # Queen. Aplicados a uma CENA eles pedem ao YouTube, literalmente, um
        # vídeo de compilação. MEDIDO com a chave de dev, 12 resultados cada:
        #
        #     "hits de 2010 greatest hits"      12 de 12 NÃO-MÚSICA
        #     "hits de 2010 playlist"           12 de 12 NÃO-MÚSICA
        #     "Flo Rida Club Can't Handle Me"    0 de 12
        #     "Justin Bieber Baby"               0 de 12
        #
        # A cota comprava "Top 100 Songs From 2010 To 2020" e o filtro de
        # não-música jogava fora — busca gasta, fila curta. `musicas_do_pedido`
        # já sabe QUAIS músicas respondem o pedido; perguntar por elas pelo
        # nome é a mesma unidade de cota com resultado dirigido.
        #
        # ⚠️ E SÓ AS QUE FALTAM: comprar o que o índice já tem é gastar a
        # busca escassa para redescobrir o que está guardado.
        nomeadas = await _musicas_que_faltam(seed, page=page)
        if nomeadas and atribuicoes is not None:
            atribuicoes.update({q: par for q, par in nomeadas})
        win = _variation_window(seed, page, familiarity)
        return ([q for q, _ in nomeadas] + (win or [seed]))[:teto_de_sementes]

    base: list[str] = _variation_window(seed, page, familiarity)

    # Cross-artist similarity for a real (non-generic) seed — narrower when the
    # user wants familiar (stay near the genre's canon), wider for discovery.
    similar_cap = 1 if familiarity == FAMILIARITY_FAMILIAR else (4 if familiarity == FAMILIARITY_DISCOVER else 2)
    if seed and not looks_generic(seed):
        try:
            # "ARTISTA - FAIXA" PERGUNTA SOBRE A FAIXA, e a distincao muda a
            # estacao inteira. `similar_seeds` roteia para APIs diferentes do
            # Last.fm — `track.getsimilar` com faixa, `artist.getsimilar` sem —
            # e mandar a string junta faz a segunda responder. Medido:
            #
            #   similar_seeds("Radiohead", "Creep")  -> No Surprises, Let Down,
            #                                           Foo Fighters - Everlong
            #   similar_seeds("Radiohead - Creep")   -> Thom Yorke, Atoms for
            #                                           Peace, Jeff Buckley
            #
            # Ou seja: quem toca uma musica e pede "mais como esta" recebia o
            # ARTISTA e seus projetos paralelos, nunca musicas parecidas.
            #
            # A funcao morta `_expand_seeds` fazia esta separacao e
            # `_build_seed_set` a substituiu sem herda-la. O teste que provava
            # isso apontava para a funcao morta, entao a perda ficou invisivel
            # ate a limpeza deletar a morta e o teste migrar para a viva.
            # ⚠️ O `·` ANTES DO `-`, e a ordem importa. Três provedores COMPÕEM
            # o subtítulo de dois valores (`artista · álbum` no Jamendo,
            # `criador · ano` no Internet Archive), e o app usa esse campo como
            # nome da estação — então a string junta chega aqui como `seed`.
            #
            # MEDIDO contra a API real, os quatro casos que mais falharam em
            # produção (17 a 6 filas vazias cada):
            #
            #   "Carmem Borges · Forró gostoso"   similares 0, top-tracks 0
            #   "Carmem Borges"                   similares 4, top-tracks 8
            #
            # E `Mansur Samba Trio · Mansur Samba Trio - Ao Vivo` tem OS DOIS
            # separadores: cortar o `-` primeiro deixaria o `·` na string e a
            # busca continuaria vazia. Um nome inexistente devolve 0 de verdade
            # (verificado), então isto não é o Last.fm improvisando.
            #
            # `_build_seed_set` já limpava as sementes de EVOLVE assim; a
            # semente da PRÓPRIA estação escapava, que é o caminho `genre=false`.
            alvo = identity.nome_do_ato(seed)
            if " - " in alvo:
                artista, faixa = alvo.split(" - ", 1)
                achados = await similar_seeds(
                    artista.strip(), faixa.strip(), limit=similar_cap
                )
            else:
                achados = await similar_seeds(alvo, limit=similar_cap)

            # ⚠️ E SÓ SE O NOME CRU NÃO RESOLVEU, tenta separá-lo. O `subtitle`
            # de uma faixa do YouTube é o nome do CANAL, e canal não põe espaço:
            # `TurmadoPagode` devolve 0 similares e `Turma do Pagode` devolve 4.
            #
            # ⚠️ A ORDEM É A CORREÇÃO INTEIRA, não um detalhe de eficiência.
            # Separar sempre GANHA 2 E QUEBRA 3 (medido: `iPhone`, `SoundCloud`
            # e — pior — `DJ MorpheuZ`, que é a semente que mais falhou em
            # produção e resolve perfeitamente crua). Só como último recurso o
            # saldo medido é 2 ganhos e ZERO perdas. Ver
            # `identity.nome_colado_separado`.
            if not achados:
                separado = identity.nome_colado_separado(alvo)
                if separado != alvo:
                    achados = await similar_seeds(separado, limit=similar_cap)
                    if achados:
                        log.info(
                            "radio_seed_colado_separado",
                            de=alvo[:40], para=separado[:40], achou=len(achados),
                        )
            base += achados
        except Exception as exc:  # similarity is a bonus — never block the station
            log.warning("radio_seed_expand_failed", error=str(exc))

    # Drift toward what's playing now (search the artist directly — popular +
    # cheap). SUPPRESSED on FAMILIAR so a bare genre station stays recognizable
    # rather than wandering off the currently-playing track.
    evolve_seeds: list[str] = []
    if familiarity != FAMILIARITY_FAMILIAR:
        for ev in (evolve or [])[:_EVOLVE_CAP]:
            # ⚠️ SÓ O ATO, e não o subtítulo inteiro. O cliente manda o artista
            # tocando (`artistOf` = o `subtitle` cru), e três provedores COMPÕEM
            # esse campo de dois valores: `artista · álbum` no Jamendo,
            # `criador · ano` no Internet Archive. A string junta não resolve
            # nada no Last.fm — medido: 0 similares e 0 top-tracks para
            # "Carmem Borges · Forró gostoso", 5 para "Carmem Borges".
            #
            # Vinte e nove das 110 estações vazias de uma semana de produção
            # tinham semente nessa forma. Ver `identity.nome_do_ato`.
            ev = identity.nome_do_ato(ev)
            if ev and not looks_generic(ev):
                evolve_seeds.append(ev)

    # RESERVE slots for the drift seeds so the lowered teto_de_sementes doesn't
    # truncate them away (they come last) — that would silently kill the
    # YouTube-autoplay "drift toward what's playing" feel on every batch. Cap the
    # variations+similar at (MAX - reserve), then append the drift seeds.
    # ⚠️ AS MÚSICAS DO PEDIDO TAMBÉM AQUI, e este ramo atende TRÊS dos quatro
    # jeitos de pesquisar: música específica, artista, e qualquer coisa que
    # não seja gênero. Ele não tinha NENHUMA — medido, `bohemian rhapsody`,
    # `queen`, `asa branca` e `samba` saíam com 0 de 4 sementes sendo música.
    #
    # O que ocupava as vagas era `similar_seeds`, que devolve ARTISTA:
    #
    #     similar_seeds("bohemian rhapsody") -> Freddie Mercury, Roger Taylor
    #     similar_seeds("asa branca")        -> Cindy Ray, Anunciação
    #
    # Quem pede "queen" quer "Bohemian Rhapsody", não Brian May. E
    # `musicas_do_pedido` responde os três tipos em nível de MÚSICA:
    #
    #     queen         -> Bohemian Rhapsody, We Will Rock You
    #     luiz gonzaga  -> Asa Branca, O Xote das Meninas
    #     asa branca    -> a própria, e as versões que a cena reconhece
    #
    # ⚠️ DEPOIS DE `base[0]`, que é a semente CRUA. Quem pediu uma música
    # específica quer ELA primeiro — é a resposta imediata, e a playlist se
    # monta em volta. Ver `_MUSICAS_NOMEADAS`.
    nomeadas = await _do_catalogo_do_ato(seed, page=page)
    # ⚠️ E QUANDO O PEDIDO NÃO É UM ATO, quem responde é o PEDIDO. Os dois
    # degraus são complementares, e este ramo precisa dos dois porque atende
    # tudo que não está no catálogo de estações — MEDIDO:
    #
    #     queen, bohemian rhapsody      -> o ato responde
    #     hits de 2010, musica pra correr, rock nacional dos anos 90
    #                                   -> só o pedido responde
    #
    # Sem isto, um pedido fora do catálogo saía com DUAS sementes de sufixo
    # ("hits de 2010", "best hits de 2010 songs") e zero atribuição — e a
    # cota comprava megamix. `is_station_seed` decide o ramo, e ele diz `False`
    # para `hits de 2010`, `cumbia` e `rock nacional dos anos 90`, que são
    # cenas legítimas fora do catálogo local.
    # ⚠️ UM PEDIDO GENÉRICO NÃO NOMEIA MÚSICA NENHUMA, e perguntar custa uma
    # chamada por um absurdo — a mesma guarda de `_do_catalogo_do_ato`, e o
    # mesmo teste (`..._without_calling_lastfm`) pegou as duas vezes.
    if not nomeadas and not looks_generic(seed):
        nomeadas = await _musicas_que_faltam(seed, page=page)
    if nomeadas and atribuicoes is not None:
        atribuicoes.update({q: par for q, par in nomeadas})
    reserve = min(len(evolve_seeds), 2)
    cabem = max(1, teto_de_sementes - reserve)
    seed_set = (
        base[:1] + [q for q, _ in nomeadas] + base[1:]
    )[:cabem] + evolve_seeds

    # De-dup case-insensitively, preserve order, cap the total.
    out: list[str] = []
    seen: set[str] = set()
    for s in seed_set:
        k = s.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(s)
    return out[:teto_de_sementes]


__all__ = ["build_seed_set", "clean_tag", "looks_generic", "localise_national"]
