"""Station taxonomy for the Music app's home shelves.

What this replaces
==================
The Java `MusicController` shipped a hardcoded 40-track `CATALOG` whose
`youtubeId` values were largely invented placeholders ("b1r1r1o1c1k"), so the
client always had to re-resolve them by scraping YouTube search HTML. That is
the wrong shape entirely.

The fix is a separation of concerns:

  * A **station** is metadata — an id, a label, and a SEED phrase. Static,
    cheap, cacheable forever, safe to serve anonymously.
  * **Tracks** are never stored here. They come from `/v1/home/radio`, which
    runs the seed through the real ranker (`discovery/search.py`) with live
    YouTube enrichment, dedup, and the official-version ladder.

So a shelf can never go stale, can never reference a dead video, and costs
nothing to serve. The expensive, quota-bearing work happens once per *play*,
behind the existing DynamoDB search cache.

Why static and not LLM-generated
================================
`hearqa_ai/music/taxonomy_agent.py` generated genres via Bedrock. A genre list
is not a reasoning problem — it changes a few times a year, and the LLM version
also invented YouTube IDs (the same defect as the Java catalog). A reviewed
constant is cheaper, faster, deterministic, and honest.

Labels are i18n KEYS, not display strings. The client resolves them against its
own locale catalog, so the backend never has to know the user's language.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class Station(BaseModel):
    """A tappable shelf entry. Tracks are fetched from /v1/home/radio."""

    id: str
    """Stable identifier — safe to persist in a user's recents/favourites."""
    labelKey: str
    """i18n key the client renders (e.g. 'station.genre.samba')."""
    seed: str
    """The search phrase handed to the ranker. This is the real payload."""
    genre: bool = True
    """True for a TAG (genre/mood/decade/regional) → the radio builder seeds
    from the tag's top ARTISTS. False for an artist/track station, where it
    walks the similarity graph instead."""
    group: str
    """Shelf grouping: 'genre' | 'rock' | 'metal' | 'mood' | 'decade' | 'regional'.

    `rock` é uma prateleira PRÓPRIA porque o rock é o gênero mais subdividido
    da música popular: classic, hard, punk, grunge, prog, alternative, new
    wave. Misturados em `genre` eles afogavam pop, jazz, soul e clássica — o
    fundador viu isso na tela: "todos os estilos de rock estão misturados aos
    outros estilos em genres".

    `metal` saiu de dentro de `rock` pela MESMA razão, um nível abaixo. Com os
    subgêneros medidos e adicionados, a prateleira de rock chegou a 26 cards,
    dos quais 10 eram metal — e metal afogava punk, shoegaze e ska exatamente
    como o rock inteiro afogava jazz e clássica antes. A sobreposição confirma
    que são famílias distintas e não um rótulo: contra `heavy metal`, black,
    folk, viking, symphonic, death e gothic têm ZERO artistas em comum em 50.
    """
    familiarity: str | None = None
    """'familiar' | 'balanced' | 'discover'. Genre/mood chips lean familiar —
    people picking a genre want recognizable songs, not deep cuts."""
    countries: list[str] = Field(default_factory=list)
    """ISO-3166-1 alpha-2 codes this station is surfaced for. Empty = global.
    Regional stations only appear for their own market."""
    market: str | None = None
    """Which of the CALLER's requested countries claimed this station, set by
    `stations_for_countries`. None for universal stations.

    Not derivable by the client, which is the whole reason it exists: reggaeton
    lists six countries in `countries`, so a client grouping by that field
    cannot know whether to draw it under Spain or Mexico. Only the function that
    assigned it knows."""


# Global genres — the universal spine of the home page.
_GENRES: list[Station] = [
    # `pop`, NÃO `pop hits` — ver o bloco em `_DECADES`. A tag colada devolvia
    # DOIS artistas, liderados por `djnelsinho.com.br`; a nua devolve Ariana
    # Grande, Sabrina Carpenter, Olivia Rodrigo, Michael Jackson.
    Station(id="g-pop", labelKey="station.genre.pop", seed="pop", group="genre", familiarity="familiar"),
    # A PORTA AMPLA DO ROCK, e a semente é `rock` justamente por ser ampla.
    # Era `rock classics`, que `tag_canonical` resolve para `classic rock` — o
    # mesmo destino de `g-rock-classic`, dois cards com a mesma estação. Aqui a
    # tag nua devolve Radiohead / Paramore / Linkin Park e o `_blend_local`
    # acrescenta o rock do país do ouvinte, que é o que uma porta de entrada
    # deve fazer: mostrar a largura, não uma década.
    Station(id="g-rock", labelKey="station.genre.rock", seed="rock", group="rock", familiarity="familiar"),
    # ROCK NÃO CABE NUMA CESTA SÓ, e a assimetria era gritante: 47 estações
    # regionais (o Brasil sozinho tem seis — sertanejo, samba, pagode, MPB,
    # forró, funk) contra UMA de rock, no gênero mais subdividido da música
    # popular. O usuário relatou exatamente isso: "rock está extremamente fraco
    # nas minhas categorias".
    #
    # Cada semente abaixo foi MEDIDA na tag viva: todas devolvem 100 artistas
    # com um líder canônico, e é por isso que são sementes e não invenções —
    #
    #     classic rock      Fleetwood Mac      punk         The Clash
    #     hard rock         Guns N' Roses      grunge       Nirvana
    #     progressive rock  Pink Floyd         new wave     The Cure
    #     alternative rock  Muse               post-punk    The Cure
    #
    # ⚠️ DÉCADAS DE ROCK FICARAM DE FORA: `80s rock` devolve 41 artistas
    # liderados por `Universe`, `90s rock` 40 e `70s rock` 72 — as ÚNICAS
    # fracas de vinte medidas. Um pedido por década é servido bem pelo modelo
    # (`station_plan`) no caminho de texto, e mal por essas tags.
    Station(id="g-rock-classic", labelKey="station.genre.rockClassic", seed="classic rock", group="rock", familiarity="familiar"),
    Station(id="g-rock-hard", labelKey="station.genre.rockHard", seed="hard rock", group="rock", familiarity="familiar"),
    Station(id="g-rock-punk", labelKey="station.genre.rockPunk", seed="punk", group="rock"),
    Station(id="g-rock-grunge", labelKey="station.genre.rockGrunge", seed="grunge", group="rock"),
    Station(id="g-rock-prog", labelKey="station.genre.rockProg", seed="progressive rock", group="rock"),
    Station(id="g-rock-alt", labelKey="station.genre.rockAlt", seed="alternative rock", group="rock"),
    Station(id="g-rock-newwave", labelKey="station.genre.rockNewWave", seed="new wave", group="rock"),
    # ── A SEGUNDA LEVA, e o teste não foi "a tag responde?" ────────────────
    #
    # `tag_fits` já reprovou o piso de TAMANHO duas vezes, e com razão: as três
    # décadas recentes devolvem 100 artistas que ninguém conhece. Então cada
    # card abaixo passou por QUATRO perguntas, todas medidas na API viva:
    #
    #   1. o TOPO é o cânone do gênero?      (não "são 100?")
    #   2. tem alcance MUNDIAL?              (`tag.getinfo.reach`)
    #   3. é DIFERENTE do que já existe?     (sobreposição com os 9 cards atuais)
    #   4. os artistas TÊM catálogo?         (senão a estação nasce vazia)
    #
    #   tag                topo                          reach   sobrepõe
    #   black metal        Mayhem, Darkthrone, Burzum    64.704    0%
    #   thrash metal       Metallica, Megadeth, Slayer   63.014    2% hard rock
    #   post-punk          The Cure, Joy Division        60.650   24% new wave
    #   ska                Sublime, No Doubt, Madness    53.153    4% punk
    #   power metal        Sabaton, DragonForce          50.538    0%
    #   psychedelic rock   Pink Floyd, The Doors         46.676    4% classic rock
    #   death metal        Death, Cannibal Corpse        73.054    0%
    #   gothic metal       Type O Negative, Lacuna Coil  46.584    0%
    #   symphonic metal    Nightwish, Within Temptation  44.786    0%
    #   shoegaze           Slowdive, my bloody valentine 42.641    2% grunge
    #   doom metal         Electric Wizard, Candlemass   42.004    1% heavy metal
    #   folk rock          Bob Dylan, CSNY, The Band     37.614    4% classic rock
    #   folk metal         Eluveitie, Korpiklaani, HU    34.262    0%
    #   glam rock          Bowie, T. Rex, Roxy Music     27.086    6% hard rock
    #   viking metal       Bathory, Amon Amarth          21.183    0%
    #   southern rock      Lynyrd Skynyrd, Allman Bros   21.182    6% classic rock
    #   new romantic       Spandau Ballet, Ultravox       4.936   12% new wave
    #
    # 8/8 artistas de topo com catálogo em TODAS, e nenhum par entre os novos
    # passa de 40% de sobreposição — não há dois cards para a mesma estação.
    #
    # ⚠️ `synthpop` FICOU DE FORA e era a escolha óbvia. A tag devolve Charli
    # xcx, Dua Lipa e Magdalena Bay: o nome diz anos 80, o conteúdo é pop de
    # 2024. Quem procura "rock oitentista de teclado" é servido por `new wave`
    # (Tears for Fears é o 2º artista) e por `new romantic`.
    #
    # `new romantic` entra APESAR do alcance baixo, e é o único assim: 44 dos
    # 50 artistas não estão em `new wave` — Ultravox, Visage, Japan, Heaven 17,
    # ABC, Kajagoogoo. Alcance pequeno aqui é precisão de cena, não fraqueza.
    Station(id="g-rock-postpunk", labelKey="station.genre.rockPostPunk", seed="post-punk", group="rock"),
    Station(id="g-rock-newromantic", labelKey="station.genre.rockNewRomantic", seed="new romantic", group="rock"),
    Station(id="g-rock-psych", labelKey="station.genre.rockPsych", seed="psychedelic rock", group="rock"),
    Station(id="g-rock-glam", labelKey="station.genre.rockGlam", seed="glam rock", group="rock"),
    Station(id="g-rock-folk", labelKey="station.genre.rockFolk", seed="folk rock", group="rock"),
    Station(id="g-rock-southern", labelKey="station.genre.rockSouthern", seed="southern rock", group="rock"),
    Station(id="g-rock-shoegaze", labelKey="station.genre.rockShoegaze", seed="shoegaze", group="rock", familiarity="discover"),
    Station(id="g-rock-ska", labelKey="station.genre.rockSka", seed="ska", group="rock"),
    Station(id="g-hiphop", labelKey="station.genre.hiphop", seed="hip hop", group="genre", familiarity="familiar"),
    Station(id="g-electronic", labelKey="station.genre.electronic", seed="electronic", group="genre"),
    # "soul", not "r&b soul": two tags glued together are not a tag, and
    # `tag.getTopArtists` returned NOTHING for the pair — which routed this
    # station to a literal phrase search and its compilation channels. Bare
    # "soul" returns Frank Ocean, Sade, Marvin Gaye, Daniel Caesar.
    Station(id="g-rnb", labelKey="station.genre.rnb", seed="soul", group="genre"),
    Station(id="g-jazz", labelKey="station.genre.jazz", seed="jazz", group="genre"),
    Station(id="g-classical", labelKey="station.genre.classical", seed="classical", group="genre"),
    Station(id="g-country", labelKey="station.genre.country", seed="country", group="genre"),
    # METAL TINHA UM CARD SÓ para a família mais subdividida que existe — a
    # mesma assimetria que o bloco do rock acima descreve, um nível abaixo.
    # Medida a sobreposição de cada um com `heavy metal` em 50 artistas:
    # black 0, folk 0, viking 0, symphonic 0, death 0, gothic 0, doom 1,
    # thrash 4, power 6. São nove estações diferentes, não nove nomes para uma.
    #
    # `black metal` traz Justin Bieber e NAV nas posições 1 e 4 — trollagem de
    # tag, que o ranqueador de fama já resolve (a tabela do Bieber não tem faixa
    # de black metal). Do 2º em diante é Mayhem, Darkthrone, Burzum, Immortal,
    # Bathory: o cânone inteiro.
    Station(id="g-metal", labelKey="station.genre.metal", seed="heavy metal", group="metal"),
    Station(id="g-metal-thrash", labelKey="station.genre.metalThrash", seed="thrash metal", group="metal"),
    Station(id="g-metal-black", labelKey="station.genre.metalBlack", seed="black metal", group="metal"),
    Station(id="g-metal-death", labelKey="station.genre.metalDeath", seed="death metal", group="metal"),
    Station(id="g-metal-power", labelKey="station.genre.metalPower", seed="power metal", group="metal"),
    Station(id="g-metal-doom", labelKey="station.genre.metalDoom", seed="doom metal", group="metal"),
    Station(id="g-metal-gothic", labelKey="station.genre.metalGothic", seed="gothic metal", group="metal"),
    Station(id="g-metal-symphonic", labelKey="station.genre.metalSymphonic", seed="symphonic metal", group="metal"),
    # O "folclórico europeu": Eluveitie (suíço), Korpiklaani (finlandês),
    # Amon Amarth e Bathory (suecos), Ensiferum, The HU (mongol). Duas cenas
    # distintas — folk metal é o instrumento, viking é o tema — e a
    # sobreposição entre elas fica abaixo do corte, então valem dois cards.
    Station(id="g-metal-folk", labelKey="station.genre.metalFolk", seed="folk metal", group="metal"),
    Station(id="g-metal-viking", labelKey="station.genre.metalViking", seed="viking metal", group="metal", familiarity="discover"),
    Station(id="g-indie", labelKey="station.genre.indie", seed="indie", group="genre", familiarity="discover"),
    Station(id="g-reggae", labelKey="station.genre.reggae", seed="reggae", group="genre"),
    Station(id="g-latin", labelKey="station.genre.latin", seed="latin", group="genre", familiarity="familiar"),
]

# Moods — the second-most-used entry point after genre in every music product.
_MOODS: list[Station] = [
    Station(id="m-chill", labelKey="station.mood.chill", seed="chill relaxing music", group="mood"),
    Station(id="m-focus", labelKey="station.mood.focus", seed="focus concentration music", group="mood"),
    Station(id="m-workout", labelKey="station.mood.workout", seed="workout energy music", group="mood", familiarity="familiar"),
    Station(id="m-party", labelKey="station.mood.party", seed="party dance hits", group="mood", familiarity="familiar"),
    Station(id="m-sleep", labelKey="station.mood.sleep", seed="sleep calm music", group="mood"),
    Station(id="m-romance", labelKey="station.mood.romance", seed="romantic love songs", group="mood", familiarity="familiar"),
    Station(id="m-sad", labelKey="station.mood.sad", seed="sad emotional songs", group="mood"),
    Station(id="m-happy", labelKey="station.mood.happy", seed="feel good happy songs", group="mood", familiarity="familiar"),
]

# ⚠️ O SUFIXO `hits` ERA UMA TAG MORTA — mas só as décadas ANTIGAS ganham a
# tag nua, e essa distinção foi medida, não suposta.
#
# `hits` colado é a mesma armadilha que `g-rnb` já documenta acima ("duas tags
# coladas não são uma tag"): `2020s hits`, `2010s hits`, `90s hits`, `80s hits`,
# `70s hits` e `latin hits` devolvem ZERO artistas, e `pop hits` devolve 2 (o
# líder é `djnelsinho.com.br`). Nada quebrava VISIVELMENTE — `artists_for_genre`
# cai no modelo quando a tag não responde — então o card funcionava pagando uma
# chamada de LLM por algo que uma tag entrega de graça.
#
# ⚠️ MAS TROCAR AS SEIS SERIA PIOR. A tag nua só é boa onde a década já é
# CÂNONE; nas recentes ela é um depósito de lançamentos. Medido:
#
#     80s    100 -> Michael Jackson, Tears for Fears, Hall & Oates   ✅
#     70s    100 -> Fleetwood Mac, ABBA, Carpenters                  ✅
#     90s    100 -> Ace of Base, Spice Girls, SWV, Goo Goo Dolls     ✅
#     2000s  100 -> Sugaarrbbaby, Repiola, Do You Think I Care?      ❌ ninguém
#     2010s  100 -> 洛天依, Rodrigo Amarante, Samantha Barks          ❌ ninguém
#     2020s  100 -> Mariah the Scientist, Joyce Alane, Peace Cult    ❌ ninguém
#
# Cem artistas não é o mesmo que cem artistas CERTOS — o piso de tamanho é
# exatamente o teste que `tag_fits` já reprovou duas vezes. Então as três
# antigas passam a ler a tag, e as três recentes ficam com o sufixo morto de
# propósito: cair no modelo é a MELHOR resposta que existe para elas.
_DECADES: list[Station] = [
    Station(id="d-2020s", labelKey="station.decade.2020s", seed="2020s hits", group="decade", familiarity="familiar"),
    Station(id="d-2010s", labelKey="station.decade.2010s", seed="2010s hits", group="decade", familiarity="familiar"),
    Station(id="d-2000s", labelKey="station.decade.2000s", seed="2000s hits", group="decade", familiarity="familiar"),
    Station(id="d-90s", labelKey="station.decade.90s", seed="90s", group="decade", familiarity="familiar"),
    Station(id="d-80s", labelKey="station.decade.80s", seed="80s", group="decade", familiarity="familiar"),
    Station(id="d-70s", labelKey="station.decade.70s", seed="70s", group="decade", familiarity="familiar"),
]

# Regional stations — surfaced ONLY in their own market. The seeds are
# deliberately in the local language: the ranker passes `lang` through to
# YouTube's relevanceLanguage, so "sertanejo" returns the authentic Brazilian
# catalog rather than an English-biased approximation.
# ⚠️ O ROCK NACIONAL DE CADA MERCADO USA O NOME DA CENA, NÃO UMA COMPOSIÇÃO.
#
# `radio._localise_national` monta `demônimo + gênero`, o que acerta nas
# línguas latinas e erra onde a cena tem nome próprio. Medido na tag viva,
# comparando as DUAS candidatas pela fama do líder:
#
#     deutschrock    Udo Lindenberg    59.801  |  german rock    No Clue      163
#     j-rock         ASIAN KUNG-FU    271.707  |  japanese rock  Baki      50.328
#     nederpop       Doe Maar          54.912  |  dutch rock     Want Want  4.478
#     spanish rock   Extremoduro       63.028  |  rock español   Romeo      4.901
#
# E NÃO HÁ REGRA: em francês e russo o COMPOSTO ganha (`french rock` → Kyo
# 65.180 contra `rock français` → IZIA 8.884). Por isso cada semente foi
# medida, uma a uma, em vez de derivada de um padrão.
#
# ⚠️ ISTO NÃO É UM PISO DE FAMA, que este projeto já reprovou duas vezes: a
# pergunta aqui é "qual DAS DUAS", uma comparação entre candidatas para o mesmo
# mercado, e a diferença medida vai de 100× a 150.000×. Um piso absoluto
# rejeitaria Amália Rodrigues; uma comparação nunca faz isso.
#
# COLÔMBIA E ÍNDIA FICARAM DE FORA de propósito: a melhor tag disponível é
# `rock colombiano` (n=50, líder com 6.953) e `indian rock` (líder com 3.946).
# Uma estação que abre com um artista que ninguém reconhece é pior que nenhuma
# estação — e o caminho de texto continua servindo quem pedir.
_REGIONAL: list[Station] = [
    # Brazil
    Station(id="r-br-sertanejo", labelKey="station.regional.sertanejo", seed="sertanejo", group="regional", countries=["BR"], familiarity="familiar"),
    Station(id="r-br-samba", labelKey="station.regional.samba", seed="samba", group="regional", countries=["BR"], familiarity="familiar"),
    Station(id="r-br-pagode", labelKey="station.regional.pagode", seed="pagode", group="regional", countries=["BR"], familiarity="familiar"),
    Station(id="r-br-mpb", labelKey="station.regional.mpb", seed="MPB", group="regional", countries=["BR"]),
    Station(id="r-br-forro", labelKey="station.regional.forro", seed="forró", group="regional", countries=["BR"]),
    Station(id="r-br-funk", labelKey="station.regional.funkbr", seed="funk brasileiro", group="regional", countries=["BR"]),
    Station(id="r-br-rock", labelKey="station.regional.rockBr", seed="rock brasileiro", group="regional", countries=["BR"], familiarity="familiar"),
    # Spanish-speaking markets
    Station(id="r-es-flamenco", labelKey="station.regional.flamenco", seed="flamenco", group="regional", countries=["ES"]),
    Station(id="r-es-rock", labelKey="station.regional.rockEs", seed="spanish rock", group="regional", countries=["ES"], familiarity="familiar"),
    Station(id="r-mx-regional", labelKey="station.regional.regionalmx", seed="regional mexicano", group="regional", countries=["MX"], familiarity="familiar"),
    Station(id="r-mx-rock", labelKey="station.regional.rockMx", seed="rock mexicano", group="regional", countries=["MX"], familiarity="familiar"),
    Station(id="r-latin-reggaeton", labelKey="station.regional.reggaeton", seed="reggaeton", group="regional", countries=["ES", "MX", "AR", "CO", "CL", "PE"], familiarity="familiar"),
    Station(id="r-latin-salsa", labelKey="station.regional.salsa", seed="salsa", group="regional", countries=["CO", "PE", "MX", "ES"]),
    Station(id="r-ar-tango", labelKey="station.regional.tango", seed="tango", group="regional", countries=["AR"]),
    Station(id="r-ar-rock", labelKey="station.regional.rockAr", seed="rock argentino", group="regional", countries=["AR"], familiarity="familiar"),
    # Other markets
    Station(id="r-in-bollywood", labelKey="station.regional.bollywood", seed="bollywood hits", group="regional", countries=["IN"], familiarity="familiar"),
    Station(id="r-jp-jpop", labelKey="station.regional.jpop", seed="J-Pop", group="regional", countries=["JP"], familiarity="familiar"),
    Station(id="r-jp-rock", labelKey="station.regional.rockJp", seed="j-rock", group="regional", countries=["JP"], familiarity="familiar"),
    Station(id="r-kr-kpop", labelKey="station.regional.kpop", seed="K-Pop", group="regional", countries=["KR"], familiarity="familiar"),
    Station(id="r-kr-rock", labelKey="station.regional.rockKr", seed="k-rock", group="regional", countries=["KR"], familiarity="familiar"),
    Station(id="r-fr-chanson", labelKey="station.regional.chanson", seed="chanson française", group="regional", countries=["FR"]),
    Station(id="r-fr-rock", labelKey="station.regional.rockFr", seed="french rock", group="regional", countries=["FR"], familiarity="familiar"),
    Station(id="r-de-schlager", labelKey="station.regional.schlager", seed="Schlager", group="regional", countries=["DE"]),
    Station(id="r-de-rock", labelKey="station.regional.rockDe", seed="deutschrock", group="regional", countries=["DE"], familiarity="familiar"),
    # --- Markets that had ZERO or ONE local shelf ---------------------------
    #
    # Measured 2026-08-02: Nigeria, Portugal and the United States had NO
    # regional station at all, while Brazil had six. That is not a data
    # problem — every seed below was validated against `tag.getTopArtists`
    # and returns real local artists, free and without YouTube quota:
    #
    #   fado      -> Amália Rodrigues, Ana Moura, Carminho, Mariza
    #   afrobeats -> Rema, Amaarae, Asake, Davido
    #   highlife  -> Sir Victor Uwaifo, Osita Osadebe, Ebo Taylor
    #   city pop  -> Miki Matsubara, Tomoko Aran, 杏里
    #   vallenato -> Silvestre Dangond, Carlos Vives, Binomio De Oro
    #
    # Three candidates were REJECTED for returning nothing usable rather than
    # being shipped on faith: "türkçe pop" (empty), "русский рок" (one obscure
    # act) and "variété française" (session singers, not the genre). A shelf
    # that opens onto junk is worse than an absent shelf.
    # Africa
    Station(id="r-ng-afrobeats", labelKey="station.regional.afrobeats", seed="afrobeats", group="regional", countries=["NG", "GH", "KE", "ZA"], familiarity="familiar"),
    Station(id="r-ng-afrobeat", labelKey="station.regional.afrobeat", seed="afrobeat", group="regional", countries=["NG", "GH"]),
    Station(id="r-ng-highlife", labelKey="station.regional.highlife", seed="highlife", group="regional", countries=["NG", "GH"]),
    Station(id="r-za-amapiano", labelKey="station.regional.amapiano", seed="amapiano", group="regional", countries=["ZA", "NG"], familiarity="familiar"),
    Station(id="r-za-kwaito", labelKey="station.regional.kwaito", seed="kwaito", group="regional", countries=["ZA"]),
    # Portugal
    Station(id="r-pt-fado", labelKey="station.regional.fado", seed="fado", group="regional", countries=["PT"], familiarity="familiar"),
    Station(id="r-pt-portuguesa", labelKey="station.regional.musicaportuguesa", seed="musica portuguesa", group="regional", countries=["PT"]),
    Station(id="r-pt-rock", labelKey="station.regional.rockPt", seed="portuguese rock", group="regional", countries=["PT"], familiarity="familiar"),
    # United States
    Station(id="r-us-americana", labelKey="station.regional.americana", seed="americana", group="regional", countries=["US", "CA"]),
    Station(id="r-us-bluegrass", labelKey="station.regional.bluegrass", seed="bluegrass", group="regional", countries=["US"]),
    Station(id="r-us-motown", labelKey="station.regional.motown", seed="motown", group="regional", countries=["US"], familiarity="familiar"),
    # India
    Station(id="r-in-punjabi", labelKey="station.regional.punjabi", seed="punjabi", group="regional", countries=["IN"], familiarity="familiar"),
    Station(id="r-in-carnatic", labelKey="station.regional.carnatic", seed="carnatic", group="regional", countries=["IN"]),
    Station(id="r-in-hindustani", labelKey="station.regional.hindustani", seed="hindustani classical", group="regional", countries=["IN"]),
    # Japan / Korea
    Station(id="r-jp-citypop", labelKey="station.regional.citypop", seed="city pop", group="regional", countries=["JP"], familiarity="familiar"),
    Station(id="r-jp-enka", labelKey="station.regional.enka", seed="enka", group="regional", countries=["JP"]),
    Station(id="r-jp-anime", labelKey="station.regional.anime", seed="anime", group="regional", countries=["JP"], familiarity="familiar"),
    Station(id="r-kr-khiphop", labelKey="station.regional.khiphop", seed="k-hip hop", group="regional", countries=["KR"]),
    Station(id="r-kr-trot", labelKey="station.regional.trot", seed="trot", group="regional", countries=["KR"]),
    # Europe
    Station(id="r-fr-rap", labelKey="station.regional.frenchrap", seed="french rap", group="regional", countries=["FR"], familiarity="familiar"),
    Station(id="r-de-deutschrap", labelKey="station.regional.deutschrap", seed="deutschrap", group="regional", countries=["DE"], familiarity="familiar"),
    Station(id="r-de-ndw", labelKey="station.regional.ndw", seed="neue deutsche welle", group="regional", countries=["DE"]),
    Station(id="r-it-italiana", labelKey="station.regional.musicaitaliana", seed="musica italiana", group="regional", countries=["IT"], familiarity="familiar"),
    Station(id="r-it-cantautori", labelKey="station.regional.cantautori", seed="cantautori", group="regional", countries=["IT"]),
    Station(id="r-it-rock", labelKey="station.regional.rockIt", seed="rock italiano", group="regional", countries=["IT"], familiarity="familiar"),
    Station(id="r-pl-rap", labelKey="station.regional.polskirap", seed="polski rap", group="regional", countries=["PL"]),
    Station(id="r-pl-rock", labelKey="station.regional.rockPl", seed="polish rock", group="regional", countries=["PL"], familiarity="familiar"),
    # Latin America / Caribbean
    Station(id="r-co-vallenato", labelKey="station.regional.vallenato", seed="vallenato", group="regional", countries=["CO", "VE"]),
    Station(id="r-cu-son", labelKey="station.regional.soncubano", seed="son cubano", group="regional", countries=["CU", "ES"]),
    Station(id="r-jm-dancehall", labelKey="station.regional.dancehall", seed="dancehall", group="regional", countries=["JM"], familiarity="familiar"),
    # Asia / MENA
    Station(id="r-id-dangdut", labelKey="station.regional.dangdut", seed="dangdut", group="regional", countries=["ID"], familiarity="familiar"),
    Station(id="r-id-rock", labelKey="station.regional.rockId", seed="indonesian rock", group="regional", countries=["ID"], familiarity="familiar"),
    Station(id="r-ph-opm", labelKey="station.regional.opm", seed="opm", group="regional", countries=["PH"], familiarity="familiar"),
    Station(id="r-ph-rock", labelKey="station.regional.rockPh", seed="opm rock", group="regional", countries=["PH"], familiarity="familiar"),
    Station(id="r-vn-vpop", labelKey="station.regional.vpop", seed="v-pop", group="regional", countries=["VN"], familiarity="familiar"),
    Station(id="r-eg-arabicpop", labelKey="station.regional.arabicpop", seed="arabic pop", group="regional", countries=["EG", "SA", "AE"], familiarity="familiar"),
]

ALL_STATIONS: list[Station] = _GENRES + _MOODS + _DECADES + _REGIONAL

# Regional seeds read best in the market's own language. Only set where the
# language is unambiguous for the market; otherwise the ranker's own
# country→language default applies.
_COUNTRY_LANG: dict[str, str] = {
    "BR": "pt",
    "PT": "pt",
    "ES": "es",
    "MX": "es",
    "AR": "es",
    "CO": "es",
    "CL": "es",
    "PE": "es",
    "FR": "fr",
    "DE": "de",
    "JP": "ja",
    "KR": "ko",
    "IN": "hi",
    # Markets added with their first local shelves. Without a language hint the
    # ranker's YouTube `relevanceLanguage` defaults toward English, which is
    # exactly how a "dangdut" or "v-pop" shelf ends up serving English-language
    # approximations of a local genre.
    "IT": "it",
    "PL": "pl",
    "ID": "id",
    "VN": "vi",
    "EG": "ar",
    "SA": "ar",
    "AE": "ar",
    "VE": "es",
    "CU": "es",
    # Deliberately absent: NG, GH, KE, ZA, PH, JM, US, CA. English is the
    # language of the recorded repertoire in those markets (Afrobeats, OPM and
    # dancehall are largely sung in English or English-based creole), so a
    # non-English hint would push the ranker AWAY from the real catalogue.
}


def stations_for(country: str | None) -> list[Station]:
    """Every station visible in `country`.

    Global stations always appear; regional ones only in their own market —
    a listener in Berlin has no use for a Forró shelf, and showing it dilutes
    the page. Regional stations sort FIRST because local repertoire is what a
    user in that market actually opens the app for.
    """
    code = (country or "").strip().upper()
    regional = [s for s in ALL_STATIONS if s.countries and code in s.countries]
    universal = [s for s in ALL_STATIONS if not s.countries]
    return regional + universal


#: ISO 3166-1 alpha-2. Todo país que o seletor pode oferecer.
_ISO_3166 = frozenset("""
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL
BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV
CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD
GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM
IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK
LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW
MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR
PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS
ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY
UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split())


ALL_MARKETS: list[str] = sorted({c for s in ALL_STATIONS for c in s.countries})
"""Markets with a HAND-WRITTEN regional shelf.

⚠️ NÃO É MAIS A LISTA QUE O SELETOR OFERECE, e a diferença é o produto: eram
22 países num mundo de duzentos, então um finlandês não conseguia nem
SELECIONAR a Finlândia — o país não estava vazio, estava invisível. Hoje o
seletor recebe `SELECTABLE_MARKETS`, e as cenas de um país sem prateleira
codificada são DESCOBERTAS (ver `scene_discovery`).

Esta lista continua existindo porque é o conjunto curado, medido a mão, e a
descoberta só roda para quem não está aqui — quem está tem uma resposta melhor.
"""


#: Todo país ISO-3166-1 que o seletor pode oferecer.
#:
#: Escolher qualquer um agora FAZ algo: `scene_discovery` nomeia as cenas e o
#: Last.fm confirma. Medido em 12 países não codificados, 10 renderam cenas —
#: `suomirock`, `disco polo`, `anadolu rock`, `rebetiko`, `ukrainian rock`.
#:
#: A lista vem do ISO 3166-1 alpha-2, NÃO escrita por mim: uma lista minha
#: teria os países de que eu lembrasse, que é exatamente o viés que isto
#: corrige — o fundador pegou esse viés no rock, onde cobri nove mercados
#: latinos e asiáticos e deixei treze de fora.
#:
#: Gerada de `_ISO_3166`, uma constante literal, em vez de uma dependência
#: nova: `pycountry` e `babel` não estão no ambiente, e acrescentar um pacote
#: a um Lambda por causa de uma lista estável desde 1974 é caro pelo que
#: entrega. O CLIENTE nomeia cada código com `Intl.DisplayNames`, então o
#: backend nunca precisa dos nomes — só dos códigos.
SELECTABLE_MARKETS: list[str] = sorted(_ISO_3166)


def stations_for_countries(countries: list[str] | None) -> list[Station]:
    """Every station visible across SEVERAL markets, in the caller's order.

    A person can want music from more than one place — someone Brazilian living
    in Spain, or simply someone who likes flamenco. The single-country
    `stations_for` stays: it is the anonymous default and what `/cold-rail` and
    `find_station` use.

    Two rules do the work:

      * **Caller order is section order.** Ask for ['BR','ES'] and every
        Brazilian shelf comes before every Spanish one, then the universal
        spine once. There is no separate "primary market" concept — the first
        entry simply is one.
      * **A station appears at most once.** ES and MX genuinely share reggaeton
        and salsa; CU and ES share son cubano. Emitting them twice would draw
        the same shelf in two sections. The earlier country claims it, which
        matches "the one you listed first is more yours".

    Costs nothing: list filtering over a module constant. No provider call, no
    DynamoDB, no LLM — the property this module is built on stays true.
    """
    codes: list[str] = []
    for raw in countries or []:
        code = (raw or "").strip().upper()
        if code and code not in codes:
            codes.append(code)
    if not codes:
        return stations_for(None)

    regional: list[Station] = []
    claimed: set[str] = set()
    for code in codes:
        for s in ALL_STATIONS:
            if s.countries and code in s.countries and s.id not in claimed:
                claimed.add(s.id)
                # A COPY per response. `ALL_STATIONS` is a module-level constant
                # shared by every request; mutating `market` on it would leak one
                # user's country selection into the next user's response.
                regional.append(s.model_copy(update={"market": code}))

    universal = [s for s in ALL_STATIONS if not s.countries]
    return regional + universal


def lang_for(country: str | None) -> str | None:
    """The relevanceLanguage hint for a market, or None to let the ranker decide."""
    return _COUNTRY_LANG.get((country or "").strip().upper())


def find_station(station_id: str) -> Station | None:
    """Look up one station by id (for a deep link into a shelf)."""
    for station in ALL_STATIONS:
        if station.id == station_id:
            return station
    return None


def is_station_seed(query: str) -> bool:
    """Does the CATALOG already call this query a station?

    `ALL_STATIONS` is the reviewed list of things that are a shelf rather than
    a track — "pop hits", "rock classics", "sertanejo". When a user types one
    of those they mean "start this station", and freezing it to a single video
    forever is the opposite of what they asked for.

    This exists because the relevance-based check could not see it: "pop hits"
    and "bohemian rhapsody" BOTH score 1.00 exact against their winner, so no
    threshold separates a genre from a named track. The catalog knows, because
    someone declared it. Measured on the live index — "80s rock", "pop hits",
    "rock classics" and "classical guitar" were each pinned to one video with
    zero alternatives.

    Matches only TAG stations (`genre=True`); an artist station's seed IS a
    name, and remembering "Coldplay" -> a Coldplay video is correct.

    ⚠️ DOBRA ACENTO, e é a MESMA dobra que a chave do pool usa.

    Duas regras para "é a mesma semente?" divergem, e estas divergiram: o
    catálogo diz `forró`, o app pede `forro`, e uma comparação por `.lower()`
    respondia `False` — enquanto `station_pool.pool_key` já normalizava e
    gravava a linha como `s8|forro|br|pt`. O pedido resolvia como ARTISTA e ia
    para `s8|forro||`, que é exatamente o defeito que esta função fecha.

    `identity.normalise` é a dobra que a chave usa; usá-la aqui é o mesmo
    remédio que `song_key.py` aplicou aos seus três strippers.
    """
    if not query:
        return False
    from hearqa_ai.home.discovery import identity

    needle = identity.normalise(query)
    return any(
        station.genre and identity.normalise(station.seed) == needle
        for station in ALL_STATIONS
    )


def semente_declarada(query: str) -> str:
    """A grafia que NÓS declaramos para esta cena, ou `""`.

    `is_station_seed` responde "isto é uma estação?" e joga o casamento fora.
    Esta devolve a grafia do catálogo — porque o provedor indexa a cena sob UM
    nome, e não é necessariamente o que o ouvinte digitou.

    ⚠️ O CATÁLOGO É A DECLARAÇÃO, E ELA VENCE O QUE FOI DIGITADO. Medido ao
    vivo no dia em que isto foi escrito:

        tag_top_artists("forró")  20   Calcinha Preta, Luiz Gonzaga, Falamansa
        tag_top_artists("forro")   0

    Com zero artistas a cena perde a autoridade e `seeds.artists_for_genre` cai
    no degrau do MODELO, que a inventa — `plano_para("forro")` devolveu Chico
    César, Fábio Jr. e Jorge & Mateus. O pool é cross-user e sem TTL, então
    isso é servido a toda a base, não a quem digitou sem acento.

    ⚠️ NÃO É SOBRE ACENTO. Nove das estações declaradas diferem da própria
    forma dobrada (`post-punk`, `J-Pop`, `k-hip hop`, `chanson française`…), e
    hoje oito delas empatam no provedor. O índice do Last.fm VIRA: este projeto
    registrou `forró 3 / forro 100` em agosto de 2026 e hoje é o inverso. Adotar
    a declaração protege as nove quando ele girar de novo; saber "forró"
    protegeria uma, e seria o overfit que o fundador proíbe.

    ⚠️ ABSTÉM FORA DO CATÁLOGO, e isso é o limite: sem declaração nossa não há
    o que adotar, e inventar uma grafia trocaria o pedido do ouvinte. `""` é a
    resposta, e o chamador segue com o que veio.

    ⚠️ E A DOBRA É A MESMA DA CHAVE DO POOL. Duas regras para "é a mesma
    semente?" já divergiram aqui — `pool_key` normalizava e `is_station_seed`
    comparava por `.lower()`, o que gravou `s8|forro||` em paralelo a
    `s8|forro|br|`. `identity.normalise` é a dobra que as duas usam.

    Local: sem rede, sem modelo, sem heurística — a mesma frase que
    `RadioRequest.is_genre` já ganhou, e a razão de ela caber nos 2,5s do
    `/play`.
    """
    if not query:
        return ""
    from hearqa_ai.home.discovery import identity

    needle = identity.normalise(query)
    for station in ALL_STATIONS:
        if station.genre and identity.normalise(station.seed) == needle:
            return station.seed
    return ""
