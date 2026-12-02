"""What makes two uploads the same song.

WHY THIS IS ONE MODULE AND NOT NINE
===================================
"Is this the same song?" was answered in at least nine places, and the answers
disagreed. Two of them were both called `_fold`, in `party/jukebox.py` and
`party/for_you.py`, and looked identical:

    "".join(c for c in text.lower() if c.isalnum())

They were not. One accent-folds and one does not, so on the live catalogue
**1,276 of 4,561 titles fold to different strings in the two modules** — 28% of
the index has two identities. `for_you`'s dedupe misses what the jukebox's
exclude list catches, and neither is wrong on its own terms; they simply never
agreed on the question.

Both also keep decoration that `normalise` (below) strips, so to them
"Creep" and "Creep (Official Video)" are different songs.

WHAT COUNTS AS IDENTITY
=======================
Neither the title alone nor the videoId alone:

  * TITLE alone merges different songs. Eight banked videos are called "Nothing
    Else Matters" and most are not Metallica's — Chris Stapleton, Marvin Sapp
    and Quando Rondo each have their own.
  * VIDEOID alone splits one song into many. The official video and the
    `- Topic` audio of one recording are two ids and one song.

So identity is (artist, cleaned title). Folded that way the catalogue holds
1,499 distinct songs, of which only 14 have more than one upload.

WHY THIS IS A REGEX AND NOT THE MODEL
=====================================
A fair question, since this codebase deleted a regex in favour of a model on
the same day. The rule that separates them:

    A model answers questions about MEANING. A regex answers questions about
    IDENTITY — and identity has to be reproducible.

`title_key` is one half of an EQUALITY TEST that spans two runtimes:
`foldTitle` in the Cloudflare Worker builds the room's `exclude` list, and this
side filters the catalogue against it. For that to work the two must produce
byte-identical output, forever. A model is not bit-identical across providers,
versions or retries — and the bug just fixed here was two DETERMINISTIC
implementations disagreeing. A model would have made that disagreement
permanent and undiagnosable.

The Worker also has no model access and a hard CPU budget, and this runs on
~2,000 candidates per idle gap.

Where the model DOES belong is `singalong.py` and `classify.py`: "is this the
artist's own recording?" is semantic, unbounded in language, and a keyword list
provably could not keep up — the regex it replaced missed 217 lyric cards in
Korean, Russian and bare "(Lyrics)" form.

Numbers are safe here, incidentally: the Unicode number class and `0-9` both KEEP digits, so
blink-182, Sum 41, U2, 2NE1 and 50 Cent all survive intact.

BUILT ON `normalise`, NOT BESIDE IT
===================================
`normalise` (below) already accent-folds, strips decoration and
collapses whitespace, and two permanent stores depend on it. Everything here
composes on top of it rather than reimplementing it — a second folder that
drifts from the first is the bug this module exists to remove.
"""

from __future__ import annotations

import re
import unicodedata

# THE branding pattern. One definition, because three existed.
#
# `harvest._CHANNEL_BRANDING_RX`, `search._CHANNEL_SUFFIX_RX` and
# `taste._CHANNEL_SUFFIX_RX` each stripped channel branding off an artist name,
# with different bodies, and a FOURTH was written for this module before anyone
# checked. That is the mechanism that makes this codebase hard to change:
# finding the existing one is harder than writing another, so the count grows
# and every fix has to be made in N places or it is not made at all.
#
# Compared on real artists they agreed everywhere that matters — "Queen
# Official" -> Queen, "AC/DC - Topic" -> AC/DC, "RihannaVEVO" -> Rihanna — and
# all correctly leave "Warner Music Brasil", "Motveland" and "Ashden" alone.
# That last part is the hard bit: a looser pattern eats "tv" inside "Motveland".
#
# `harvest`'s body is the one kept, because every alternative is anchored at the
# END of the string, which is what makes those false positives impossible.
#
# NOT merged in: `enrichment.normalize._CHANNEL_HINTS`. It answers a different
# question — "is this a live TV channel?" ("Pluto TV Cine Terror") rather than
# "what is this artist called" — and folding them would be false consolidation.
# Decoration that describes an UPLOAD rather than identifying the song, so
# "Queen - Bohemian Rhapsody (Official Video Remastered) [HD]" and
# "Bohemian Rhapsody - Queen" land on one key.
#
# Moved here from `resolution_store`, where it lived only because that module
# happened to need it first. It is a pure text rule with no storage in it, and
# 32 of its 71 call sites imported a STORAGE module purely to reach it — which
# is why deleting that module was hard. Identity is the right home.
_NOISE_PATTERNS = (
    r"\(.*?\)",           # (Official Video), (Remastered), (feat. X)
    r"\[.*?\]",           # [HD], [4K], [Official Audio]
    r"\b(?:official|oficial)\s+(?:music\s+)?(?:video|audio|lyric[s]?)\b",
    # O ANO VAI JUNTO COM O "REMASTER", nos dois lados. Sem isto a palavra
    # some e o ano fica órfão: "Fear of the Dark - 2015 remaster" virava
    # `fear of the dark 2015`, que não casa com `fear of the dark`.
    #
    # A assimetria era invisível porque a forma ENTRE PARÊNTESES já funcionava
    # (`\(.*?\)` come o grupo inteiro): "Run to the Hills (2015 Remaster)"
    # dobrava certo e "Wasted Years - 2015 Remaster" não. O top-30 do Iron
    # Maiden traz SEIS pares com traço, então uma varredura de compra gastaria
    # ~20% do orçamento diário comprando músicas que já tem.
    r"\b\d{4}\s*remaster(?:ed)?\b|\bremaster(?:ed)?\s*\d{4}\b",
    # ⚠️ E O MESMO VALE PARA TODA EDIÇÃO, NÃO SÓ PARA "REMASTER".
    #
    # O comentário acima conserta `remaster` nos dois lados e para aí — mas a
    # assimetria que ele descreve é da FORMA, não daquela palavra. Medido na
    # tabela viva do Tears for Fears, a mesma música em 13 grafias:
    #
    #     Shout (7" Edit)              -> shout            <- o parêntese dobra
    #     Shout - Extended             -> shout extended   <- o traço NÃO
    #     Shout - U.S. Single Edit     -> shout u s single edit
    #
    # E `_sem_grafias_repetidas` não salva: a regra dele ignora palavras
    # CURTAS, e "extended" não é curta. Resultado na fila do fundador —
    # "Shout" duas vezes e "A Forest" três, porque cada grafia virou uma
    # "música" diferente e o teto de versões as contou separadas.
    #
    # ⚠️ SÓ NO FIM DO TÍTULO, E SÓ DEPOIS DE TRAÇO. É o que separa a edição do
    # NOME: "Live and Let Die", "Radio Ga Ga", "Original Sin", "Album of the
    # Year" e "The Extended Family" ficam intactas porque a palavra não está
    # no fim atrás de um traço. Varrido em 2.400 entradas de 12 artistas em 6
    # escritas (árabe, japonês, português, inglês): **ZERO fusões falsas**.
    #
    # 20% da tabela do Tears for Fears tem esta forma; 6% na média.
    r"\s+[-–—]\s+(?:\d{4}\s+)?(?:(?:us|uk|u\.s\.|u\.k\.)\s+)?"
    r"(?:extended|edit|remix|single|album|alternative|instrumental|demo"
    r"|mono|stereo|radio|club|dance|original|live)"
    r"(?:\s+(?:version|edit|mix|remix|cut))?(?:\s+\d{4})?\s*$",
    r"\b(?:hd|4k|hq|remaster(?:ed)?|lyrics?|audio|video|full\s+album)\b",
    r"\bfeat\.?\b|\bft\.?\b",
    r"\bmv\b",
)
_NOISE_RE = re.compile("|".join(_NOISE_PATTERNS), re.IGNORECASE)
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Fold a title/artist to a stable comparison form.

    Accent-folds (so "Anitta – Envolver" matches "Anitta - Envolver"), strips
    decorative noise, drops punctuation, and collapses whitespace. Deliberately
    conservative: it must never merge two genuinely different songs, so it only
    removes tokens that are decoration by definition.

    THE BASE OF EVERY OTHER ANSWER IN THIS MODULE. `artist_key`, `clean_title`
    and `song_key` all compose on it, which is why it must stay conservative —
    a change here changes what every stored key MEANS.
    """
    if not text:
        return ""
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    folded = _NOISE_RE.sub(" ", folded.lower())
    folded = _PUNCT_RE.sub(" ", folded)
    return _WS_RE.sub(" ", folded).strip()


#: `&`, `e`, `y` e `and` sao a MESMA conjuncao — um simbolo e tres idiomas.
_CONJUNCAO_RX = re.compile(r"\b(?:e|y|and)\b")


def mesma_dupla(a: str, b: str) -> bool:
    """`a` aparece dentro de `b` ignorando como a conjuncao foi escrita?

    O CASO, visto na fila de `sertanejo`: "Chora Me Liga" quatro vezes, a MESMA
    gravacao de Joao Bosco & Vinicius subida por quatro canais. `artist_of` tem
    uma regra para isso — quando o canal aparece na metade "musica" do titulo, o
    upload e `MUSICA - ARTISTA` e o canal e quem canta — e ela falhava por UMA
    LETRA:

        canal   'Joao Bosco & Vinicius'    -> 'joao bosco vinicius'
        titulo  ' - Joao Bosco e Vinicius' -> 'joao bosco e vinicius'

    `normalise` transforma `&` em espaco e mantem o `e`. Sem casar, `artist_of`
    devolvia 'Chora Me Liga' — o TITULO como artista — e a dobra via quatro
    interpretes diferentes, que e repertorio legitimo pela regra.

    ⚠️ NAO E VOCABULARIO, e a distincao importa: nao ha aqui conhecimento sobre
    musica, so remocao de ruido de grafia — a mesma coisa que `normalise` ja faz
    com acentos e pontuacao.

    ⚠️ MEDIDO ANTES DE ESCOLHER, nas 1.100 faixas dos pools vivos: 63 nomes
    contem conjuncao, e ignora-las produz 8 colisoes — TODAS o mesmo artista
    (`queen and david bowie` / `queen david bowie`, `tom petty and the
    heartbreakers` / `tom petty the heartbreakers`, `crosby stills and nash` /
    `crosby stills nash`). Zero falsos positivos.

    ⚠️ SO NA COMPARACAO, nunca no nome guardado ou exibido: `Earth, Wind & Fire`
    continua sendo `Earth, Wind & Fire` em toda parte.
    """
    if not a or not b:
        return False
    limpa = lambda s: _WS_RE.sub(" ", _CONJUNCAO_RX.sub(" ", normalise(s))).strip()
    return limpa(a) in limpa(b)


#: O separador que os provedores usam para COMPOR um subtítulo a partir de dois
#: campos distintos. Não é pontuação de nome: é a junção que o código fez.
#:
#:     free_music_archive.py:83   " · ".join([artist, album])
#:     internet_archive.py:267    " · ".join([creator, year])
#:     harvest.py:42              o YouTube gera `Track · Artist` nos automáticos
#:
#: Sempre cercado de espaços, que é o que o distingue de um interpunto dentro de
#: um nome próprio (catalão `l·l`, por exemplo, vem colado).
_COMPOSICAO = " · "


#: Quebra ANTES de uma maiúscula que segue minúscula: `TurmadoPagode` vira
#: `Turmado Pagode`. Uma heurística, e por isso ela NUNCA roda sozinha — ver
#: `nome_colado_separado`.
_COLADO_RX = re.compile(r"(?<=[a-z])(?=[A-Z])")


def nome_colado_separado(nome: str) -> str:
    """O nome com espaços onde o canal os omitiu — SÓ COMO ÚLTIMO RECURSO.

    ⚠️ ESTA REGRA SÓ FUNCIONA PELA METADE, E ISSO ESTÁ MEDIDO. Contra o Last.fm
    real, aplicá-la a todo nome ganha 2 e QUEBRA 3:

        TurmadoPagude  -> Turmado Pagode    0 -> 2   ganhou
        GigantesDoSamba-> Gigantes Do Samba 0 -> 4   ganhou
        iPhone         -> i Phone           4 -> 0   PERDEU
        DJ MorpheuZ    -> DJ Morpheu Z      4 -> 0   PERDEU
        SoundCloud     -> Sound Cloud       4 -> 3   PERDEU

    E `DJ MorpheuZ` é a semente que MAIS falhou em produção (8 filas vazias) —
    ou seja, a regra aplicada às cegas piora exatamente o caso que motivou
    procurá-la. Nem o acerto é limpo: o certo seria `Turma do Pagode`, e a
    quebra por maiúscula dá `Turmado Pagode`.

    ⚠️ POR ISSO O CHAMADOR TEM DE TENTAR O NOME CRU PRIMEIRO e só cair aqui
    quando a resposta vier VAZIA. Nessa forma o resultado medido é 2 ganhos e
    ZERO perdas, porque um nome que já resolve nunca chega a ser separado.

    Devolve o próprio nome quando não há o que separar.
    """
    return _COLADO_RX.sub(" ", nome or "")


def nome_do_ato(subtitle: str) -> str:
    """Só o ATO, de um subtítulo que o provedor compôs de dois campos.

    ⚠️ O DEFEITO QUE ISTO CONSERTA, medido no log de produção. O cliente manda
    o artista tocando como semente de continuação (`evolve`), e para uma faixa
    do Jamendo o `subtitle` é `artista · álbum`. Essa string ia inteira para o
    Last.fm:

        similar_seeds("Marcus Rasseli · Guitar Works by Marcus")  -> 0
        artist_top_tracks("Carmem Borges · Forró gostoso")        -> 0
        artist_top_tracks("Carmem Borges")                        -> 5 ✅

    Vinte e nove das 110 estações vazias de uma semana tinham semente nessa
    forma. O provedor juntou dois campos; quem pergunta "quem é este artista?"
    precisa do primeiro.

    ⚠️ E A REGRA É SOBRE A JUNÇÃO, NÃO SOBRE O CASO. `radio._build_seed_set` já
    faz exatamente isto para `"ARTISTA - FAIXA"` — mandar a string junta faz o
    Last.fm responder a pergunta errada. Mesmo defeito, outro separador; esta é
    a mesma correção, não uma regra nova.

    ⚠️ NÃO QUEBRA NOME PRÓPRIO. Só corta em `" · "` COM espaços, que é como os
    três provedores compõem. `Earth, Wind & Fire`, `AC/DC`, `Emerson, Lake &
    Palmer` e `Panic! At The Disco` passam intactos — medido, junto com 8
    idiomas (árabe, japonês, qawwali, cabo-verdiano).

    ⚠️ E NÃO TOCA O CATÁLOGO GUARDADO: medido nas 1.779 faixas dos 33 pools de
    produção, ZERO mudariam. A composição só existe nas fontes que não são o
    YouTube, que é justamente quando elas entram na fila.
    """
    return (subtitle or "").split(_COMPOSICAO)[0].strip()


#: ⚠️ `Oficial` (pt) ENTROU EM 2026-11-01, e a ausência era assimetria e não
#: decisão: `_TITLE_NOISE` desta mesma classe já conhecia `official|oficial`,
#: só o de CANAL não — e pt-BR é locale do produto. Medido antes: "Ato Oficial"
#: e "Ato" davam chaves DIFERENTES, então o mesmo ato ganhava dois orçamentos
#: de faixas no teto por artista do pool.
#:
#: ⚠️ E O SUFIXO COLADO exige uma MINÚSCULA antes (`(?<=[a-z])`). É o que
#: separa "NomeOficial" (marca colada ao nome) de `MTV`, `Rede TV` e
#: `KBS WORLD TV`, que são NOMES — um stripper ganancioso faria `MTV` → "M".
#: O `VEVO` colado já funcionava sem essa guarda porque "VEVO" não é palavra
#: que termine nome de artista; "Official" é.
#:
#: ⚠️ `TV` NÃO ESTÁ AQUI E NÃO PODE ESTAR, e camelCase NÃO é separado:
#: separá-lo resolveria "TheBeachBoysVEVO" e mutilaria 10 de 20 nomes reais
#: testados (`KoRn`, `OutKast`, `DaBaby`, `LiSA`, `iLe`…). Preso por
#: `tests/home/test_a_marca_do_canal_sai_da_identidade.py`.
_CHANNEL_BRANDING_RX = re.compile(
    r"(?:\s*[-–—]\s*Topic\s*$)|(?:VEVO\s*$)"
    r"|(?:\s+(?:Official|Oficial)(?:\s+(?:Channel|Music|Video))?\s*$)"
    r"|(?:(?<=[a-z])(?:Official|Oficial)(?:\s+(?:Channel|Music|Video))?\s*$)",
    re.IGNORECASE,
)


def strip_channel_branding(name: str) -> str:
    """A channel name with its branding removed. "Queen Official" -> "Queen".

    CONSERVATIVE, because this feeds IDENTITY. Getting it wrong merges two acts
    into one row that can never be told apart again, so it only removes what is
    branding by definition and leaves "KBS WORLD TV" intact — "TV" is part of
    that broadcaster's name.

    `search._MATCH_SUFFIX_RX` deliberately strips more, and should: it feeds
    entity MATCHING, where both "kbs world" and "kbs world tv" ought to find the
    same channel. A looser fold is right for asking "did the user mean this?"
    and wrong for asking "is this the same thing?" — that is why the two are
    not merged.
    """
    return _CHANNEL_BRANDING_RX.sub("", (name or "").strip()).strip()


# PRODUCTION NOISE in a title — the parenthetical that describes the UPLOAD
# rather than the recording.
#
# DELIBERATELY NARROW, and it must stay that way. `search._SONG_NOISE_RX`
# strips every bracket, which is right for MATCHING ("is this the same song?")
# and wrong for DISPLAY: "Evidências (Ao Vivo)" and "Evidências" are different
# recordings, and a singer who queued the live version must see that they got
# it. So this enumerates what is noise instead of assuming brackets are.
#
# Enumerated in the languages the product ships in, because "(Videoclipe)" and
# "(Vídeo Oficial)" are as common in a Brazilian catalogue as "(Official
# Video)" is in an English one, and a fold that only knows English cleans half
# a party's queue.
#
# SEVERAL NOISE TERMS IN ONE PARENTHESIS. The first version matched exactly one
# term between the brackets, so it cleaned "(Official Video)" and "(Remastered)"
# but not "(Official Video Remastered)" — which is Queen's actual title format
# on their own channel, and what a listener saw on the live app:
#
#     Queen – Bohemian Rhapsody (Official Video Remastered)
#
# Repeating the SAME alternation rather than adding vocabulary: nothing new is
# recognised as noise, so a real variant is no more at risk than before. A
# parenthesis is only removed when EVERY word in it is already on this list,
# which is why "(Live at Wembley)" and "(Ao Vivo)" still survive.
_TITLE_NOISE_TERM = (
    r"(?:"
    r"remaster(?:ed)?(?:\s*\d{4})?"
    r"|\d{4}\s*remaster(?:ed)?"
    r"|official\s*(?:music\s*)?video|official\s*audio|official\s*lyric[s]?\s*video"
    r"|video\s*clipe|videoclipe|v[ií]deo\s*oficial|clipe\s*oficial"
    r"|v[ií]deo\s*official|audio\s*oficial"
    r"|lyric[s]?(?:\s*video)?|letra|com\s*letra"
    r"|hd|hq|4k|full\s*hd"
    r"|audio|áudio"
    r"|official"
    r")"
)
_TITLE_NOISE_RX = re.compile(
    rf"\s*[\(\[]\s*{_TITLE_NOISE_TERM}(?:\s*[-–—,]?\s*{_TITLE_NOISE_TERM})*\s*[\)\]]",
    re.IGNORECASE,
)


def clean_display_title(title: str) -> str:
    """A title as a PERSON should read it on a phone or a television.

    Removes what describes the upload — "(Remastered 2020)", "(Videoclipe)",
    "(Official Video)" — and keeps what describes the RECORDING, so "Ao Vivo",
    "Acústico" and "Remix" survive. Those are different performances, and a
    guest who queued the live cut has to be able to see that they got it.

    FOR DISPLAY ONLY. Never use this as an identity or cache key: two titles
    that clean to the same string are not necessarily the same recording, and
    `song_key`/`clean_title` already own that question.
    """
    if not title:
        return ""
    out = _TITLE_NOISE_RX.sub("", title)
    # A title that was ENTIRELY noise keeps its original text: better a clumsy
    # label than a blank row where a song should be.
    out = re.sub(r"\s{2,}", " ", out).strip(" -–—·|")
    return out or title.strip()


def clean_display_artist(artist: str) -> str:
    """An artist as a PERSON should read it: channel branding removed.

    The same `strip_channel_branding` the rest of the pipeline uses, named for
    the display case so call sites read as intent rather than as a fold. A
    guest sees "Chitãozinho & Xororó", not "Chitãozinho & Xororó - Topic".

    Falls back to the original when stripping empties it — an artist literally
    called "VEVO" is meaningless, but a blank line under a song title is worse.
    """
    if not artist:
        return ""
    return strip_channel_branding(artist) or artist.strip()


def artist_key(artist: str) -> str:
    """An artist folded to what makes two spellings the same act.

    Channel branding goes; everything else is left to `normalise`. Never
    returns the empty string when the input had content — "VEVO" as an entire
    artist name is meaningless but collapsing it to "" would merge every such
    row into one bucket.
    """
    if not artist:
        return ""
    stripped = strip_channel_branding(artist)
    folded = normalise(stripped)
    return folded or normalise(artist)


def clean_title(title: str, *, artist: str = "") -> str:
    """A title folded to the song, with the artist's own name removed.

    YouTube titles repeat the artist in several shapes — "Metallica: Nothing
    Else Matters", "Nothing Else Matters - Metallica", "Metallica - Nothing
    Else Matters" — and each produced a different key. Stripping the artist
    from all three collapses them.

    Refuses to strip down to nothing: for a self-titled song ("Radiohead —
    Radiohead") the artist IS the title, and an empty key would merge it with
    every other empty one.
    """
    folded = normalise(title)
    if not artist or not folded:
        return folded

    a = artist_key(artist)
    if not a:
        return folded
    for candidate in (
        # "Artist Song" and "Song Artist" — the separator is already gone,
        # `normalise` having reduced ":", "-", "–" and "|" to whitespace.
        folded[len(a) :].strip() if folded.startswith(a + " ") else "",
        folded[: -len(a)].strip() if folded.endswith(" " + a) else "",
    ):
        if candidate:
            return candidate
    return folded


#: Quanto duas tabelas de hits precisam coincidir para serem a MESMA pessoa.
#: Medido em `nomes_canonicos`: `Fagner`/`Raimundo Fagner` 100%,
#: `Jackson Do Pandeiro`/`Jackson do Pandeiro` 100%, `Zeca`/`Zeca Pagodinho` 7%
#: — e os dois últimos são artistas DIFERENTES, que é o motivo de isto não ser
#: uma regra de prefixo.
_MESMO_REPERTORIO = 0.5


def mesmo_ato(a: str, b: str, tabelas: dict[str, dict[str, int]] | None = None) -> bool:
    """Dois créditos são o MESMO artista?

    ⚠️ UMA REGRA, PARA AS TRÊS PERGUNTAS QUE A FAZIAM SEPARADAMENTE. Ela nasceu
    em `scorecard._mesmo_ato` (medição) enquanto a FILA (`radio._dup_song`) e o
    POOL (`station_pool._uma_musica_por_artista`) deduplicavam por
    `artista|título` cru. O resultado, medido em `cumbia`:

        2x 'paloma ajena'   Los Ecos de Beto Cuestas  /  Los Ecos

    O mesmo ato ocupando duas das vinte vagas, com a métrica sabendo e a fila
    não. Consertar a métrica não consertava a fila — que é o defeito de
    manutenção que `test_one_rule_per_question` (⚠️ APAGADO em `03f4d632` — sem guarda hoje) existe para impedir.

    Duas provas, e nenhuma é palpite sobre grafia:

    1. um nome contém o outro por TOKENS (`prince` ⊂ `prince and the
       revolution`, `los panchos` ⊂ `trio los panchos`);
    2. as tabelas de hits coincidem — o sinal que `nomes_canonicos` já usa, e
       que separa `Fagner`/`Raimundo Fagner` (100%) de `Zeca`/`Zeca Pagodinho`
       (7%, artistas diferentes).

    ⚠️ A regra 1 sozinha fundiria `Zeca` com `Zeca Pagodinho`, então ela só vale
    quando as tabelas NÃO contradizem. Sem tabela nenhuma, o subconjunto por
    token decide — é o que sobra, e erra para o lado de chamar de variante o
    que tem nome contido.

    ⚠️ E O QUE ELA NÃO PODE FUNDIR é tão importante quanto o que funde. Medido
    em `cumbia`, dois dos três pares repetidos são intérpretes DIFERENTES —
    `La Tropa Vallenata`/`La Tropa Colombiana` e `Grupo 5`/`Américo` — e são
    repertório legítimo, a mesma regra que mantém "Windows" por Chick Corea E
    por Joe Pass numa estação de jazz.
    """
    if not a or not b or a == b:
        return a == b
    tabelas = tabelas or {}
    ta, tb = tabelas.get(a) or {}, tabelas.get(b) or {}
    # ⚠️ REPERTÓRIO CONTRA REPERTÓRIO, não nome contra nome. É a mesma medição
    # que `nomes_canonicos` faz, e o motivo de ela não ser uma regra de grafia:
    # `Zeca` está contido em `Zeca Pagodinho` e é outro artista.
    if ta and tb:
        A, B = set(ta), set(tb)
        return len(A & B) / max(len(A | B), 1) >= _MESMO_REPERTORIO
    toks_a, toks_b = set(a.split()), set(b.split())
    return toks_a < toks_b or toks_b < toks_a


def song_key(artist: str, title: str) -> str:
    """The canonical identity: "artist|song".

    Keyed on BOTH so two different songs sharing a title stay apart — "Adele -
    Hello" and "Lionel Richie - Hello" are not one song — while the official
    video and the `- Topic` audio of one recording collapse together.

    ⚠️ NÃO TIRE O ARTISTA DA CHAVE, e a tentação aparece na música CLÁSSICA:
    uma estação de Beethoven traz "Für Elise" quatro vezes e "Moonlight
    Sonata" três, por intérpretes diferentes, e agrupar só pelo título
    resolveria isso numa linha.

    Resolveria, e apagaria variedade real em todo o resto. Medido no
    catálogo: 279 títulos aparecem sob 2 ou mais artistas, e a maioria são
    MÚSICAS DIFERENTES com nome igual —

        "All of Me"      21 Savage, Oscar Peterson, Frank Sinatra
        "Stand By Me"    Seal, SHINee, Fridayy
        "Sweet Caroline" Elvis Presley, Waylon Jennings

    O caso clássico é real e é minoria absoluta: 30 das 5.798 linhas do
    índice (0,5%), e 25 delas vieram de uma única busca de teste. Tratamento
    especial para clássica seria complexidade permanente por 0,5% do uso, com
    risco de estragar os 99,5% — então a duplicata de intérprete fica, de
    propósito, e esta nota existe para a decisão não ser refeita do zero.
    """
    a = artist_key(artist)
    t = clean_title(title, artist=artist)
    if not t:
        return ""
    return f"{a}|{t}"[:100]


def title_key(text: str) -> str:
    """A title reduced to alphanumerics, ACCENT-FOLDED.

    THIS IS A WIRE CONTRACT. `hearqa-asr-cf/src/songKey.ts::foldTitle` must
    produce the same string: the karaoke room builds its `exclude` list with
    that function and this side filters the catalogue with this one. They
    disagreed once — the Worker dropped accents via `[^a-z0-9]` while Python
    kept them through `isalnum()` — and "Evidências" silently failed to match
    for 1,137 of 4,561 banked entries, a quarter of the catalogue, in a product
    whose first market is Brazil.

    Deliberately NOT `song_key`: this is title-only, because the room has no
    artist to offer when it says "we have already heard this one".

    RECOMPOSED at the end, and that is not cosmetic. NFKD decomposition splits
    Hangul into jamo and leaves it that way, so "티아라" came out as decomposed
    codepoints while every other source produces the composed form — the same
    Korean title from two paths would not have matched, which is precisely the
    two-identities bug this module exists to remove. Latin accents are already
    gone by then (the combining marks are dropped), so recomposing only affects
    scripts where the decomposition was never wanted.
    """
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    folded = "".join(c for c in stripped.lower() if c.isalnum())
    return unicodedata.normalize("NFC", folded)


_ARTIST_SPLIT_RX = re.compile(r"^(.{2,60}?)\s+[-–—]\s+\S")
_FEAT_RX = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)


#: Quantas faixas uma tabela precisa ter para IDENTIFICAR uma pessoa.
#:
#: Duas tabelas de uma musica so coincidem por acaso — Ivete Sangalo e Silvanno
#: Salles tem ambos "Quando a Chuva Passar", e funde-los apagaria repertorio.
#: Medido nos pools reais, as colisoes de repertorio sao TODAS a mesma pessoa e
#: todas com tabela grande: `fagner`/`raimundo fagner` 185, `jorge ben`/`jorge
#: ben jor` 156, `the rolling stones`/`rolling stones` 181.
REPERTORIO_QUE_IDENTIFICA = 20


#: Que fração do repertório menor dois nomes precisam dividir para serem a
#: MESMA pessoa.
#:
#: MEDIDO NOS DOIS LADOS, e a folga é o que faz disto uma medição:
#:
#:     MESMA pessoa          55%  78%  100%  100%  100%
#:     artistas DIFERENTES    0%   0%    1%    3%   13%
#:
#: `Zeca` / `Zeca Pagodinho` é o caso mais próximo do lado errado, em 13%. Meio
#: caminho entre os dois grupos, e qualquer valor entre 0,2 e 0,5 dá a mesma
#: resposta em todos os dez pares.
_MESMO_REPERTORIO = 0.35


def nomes_canonicos(
    fame_tables: dict[str, dict[str, int]],
) -> dict[str, str]:
    """`{chave: chave_canonica}` para nomes que sao a MESMA pessoa.

    O SINAL E O REPERTORIO, nao o nome: quando dois nomes tem a mesma tabela de
    hits, sao a mesma pessoa. Medido — `Zeca` e `Zeca Pagodinho` compartilham 7%
    e sao artistas DIFERENTES, entao uma regra de prefixo os fundiria.

    ⚠️ AQUI, E NAO DUPLICADA EM DOIS MODULOS. Esta regra nasceu em `radio.py` e
    o `station_pool` nao a tinha — resultado: o pool guardava `Rolling Stones` e
    `The Rolling Stones` como dois artistas, cada um com seu teto por musica, e
    a fila de `rock internacional` saiu com TRES "Wild Horses". Duas
    implementacoes de uma regra divergem; e o que `test_one_rule_per_question` (⚠️ APAGADO em `03f4d632` — sem guarda hoje)
    documenta.
    """
    canonico: dict[str, str] = {}
    grandes = [
        (chave, frozenset(tabela))
        for chave, tabela in fame_tables.items()
        if chave and len(tabela) >= REPERTORIO_QUE_IDENTIFICA
    ]
    for i, (chave, tabela) in enumerate(grandes):
        # ⚠️ QUASE A MESMA TABELA, e não a MESMA — a igualdade exata era forte
        # demais e deixava passar o caso mais comum.
        #
        # `frozenset(a) == frozenset(b)` só funde quando o Last.fm devolve as
        # duas listas idênticas. Isso acontece para `Fagner`/`Raimundo Fagner`
        # (100%) e falha para as DUPLAS, onde a grafia da conjunção muda a
        # ordem dos hits. Visto na fila de `sertanejo`:
        #
        #     Chrystian & Ralf   / Chrystian e Ralf     78% em comum
        #     Chico Rey e Paraná / Chico Rey & Paraná   55%
        #
        # As duas viravam artistas distintos, cada uma com seu teto de versões,
        # e a fila saiu com "Cheiro de Shampoo" e "Canarinho Prisioneiro" duas
        # vezes cada.
        #
        # ⚠️ E A SEPARAÇÃO É LARGA, medida nos dois lados antes de escolher:
        #
        #     MESMA pessoa       55%, 78%, 100%, 100%, 100%
        #     artistas DIFERENTES  0%, 0%, 1%, 3%, 13%   (Zeca/Zeca Pagodinho)
        #
        # Entre 13% e 55% não há nada, então o limiar não precisa ser apertado
        # — o que o torna uma medição e não um ajuste.
        for anterior, ja_vista in grandes[:i]:
            comuns = len(tabela & ja_vista)
            if comuns >= _MESMO_REPERTORIO * min(len(tabela), len(ja_vista)):
                canonico[chave] = canonico.get(anterior, anterior)
                break
        else:
            canonico[chave] = chave
    return canonico


def artist_of(env: MediaEnvelope) -> str:
    """Best artist name for a track: the 'Artist - Song' title prefix (YouTube's
    near-universal convention), else the channel name minus VEVO/Topic/Official."""
    title = (env.title or "").strip()
    channel = strip_channel_branding(env.subtitle or "")

    m = _ARTIST_SPLIT_RX.match(title)
    artist = _FEAT_RX.sub("", (m.group(1) if m else "")).strip()
    if len(artist) < 2:
        return channel

    # THE CONVENTION INVERTS, and trusting the prefix blindly turns a SONG into
    # an ARTIST. Measured on a real 14 Bis station:
    #
    #     "Pele de Verão - 14 Bis Acústico Ao Vivo"   -> artist "Pele de Verão"
    #     "Linda Juventude - 14 Bis Acústico Ao Vivo" -> artist "Linda Juventude"
    #
    # Both are 14 Bis songs, uploaded "SONG - ARTIST". Read as artists they
    # inflate the variety count, escape the per-artist cap, and get no fame
    # table — so the station looks varied while playing one act, and its
    # best-known songs rank neutral.
    #
    # THE CHANNEL BREAKS THE TIE. When the channel name appears in what the prefix
    # calls the "song" half, the upload is SONG - ARTIST and the channel is the
    # real performer. Only used to overrule; a title with no channel mention
    # keeps the prefix exactly as before, so nothing that worked changes.
    if channel and len(channel) >= 2:
        rest = title[m.end(1):] if m else ""
        if mesma_dupla(channel, rest):
            return channel

        # E O PREFIXO PODE SER O PROPRIO CANAL COM ENFEITE. Um comentario antes
        # afirmava que procurar o titulo inteiro era equivalente — "when the
        # channel appears in the artist prefix, the prefix IS the channel, so
        # both routes return the same string". A medicao mostra que nao: o
        # prefixo CONTEM o canal sem ser igual a ele, e a diferenca e o lixo.
        # Medido na fila viva, com o `subtitle` JA reparado e correto:
        #
        #     subtitle                        prefixo lido como artista
        #     Van Morrison                    1977 Van Morrison
        #     Styx                            Styx In Concert 2021
        #     Tom Petty & The Heartbreakers   Mary Jane's Last Dance (by ...)
        #
        # Os quatro tem 200 hits na Last.fm; o nome inventado nao acha tabela
        # nenhuma, entao a faixa pontuava NEUTRO e entrava sem verificacao. O
        # sintoma era "faixa nao famosa"; a causa era um nome deduzido de um
        # titulo sujo por cima de um nome correto que ja estava na linha.
        #
        # Mesma forma de `_musica_do_titulo` e sem vocabulario nenhum: um
        # prefixo que nomeia OUTRO artista nao contem o canal, entao
        # `Lo Borges` no canal do Milton continua ganhando.
        if mesma_dupla(channel, artist):
            return channel
    return artist


#: Os separadores que anunciam uma COLABORAÇÃO. `feat`/`ft`/`part` são
#: inequívocos; vírgula, `&`, `e`, `y` e `and` são ambíguos DE PROPÓSITO, e é
#: por isso que quem chama tem de tentar o nome inteiro PRIMEIRO.
_SEPARADORES = r"\s+(?:feat|ft|part)\b\.?\s+|,|\s+&\s+|\s+e\s+|\s+y\s+|\s+and\s+"


def hit_que_contem(titulo: str, na_tabela: set[str]) -> str | None:
    """A DIREÇÃO INVERSA: qual hit da tabela CONTÉM este título?

    `musica_do_titulo` procura o hit dentro do título ("mr roboto sub espanol"
    → "mr roboto"), que é o caso do YouTube enfeitando o nome. Esta função
    responde o oposto: o POOL tem o nome curto e o PROVEDOR lista o longo.

    ⚠️ E ISSO É A CENA NÃO-ANGLÓFONA, MEDIDO. O Last.fm lista
    "Lag Ja Gale Se Phir" e o pool guarda "Lag Ja Gale"; lista "Le Beirut" e a
    faixa é "Li Beirut". Sem esta direção, o maior sucesso de Lata Mangeshkar e
    de Fairuz era reprovado como faixa funda — e é exatamente o tipo de cena
    que este app não pode tratar pior que o rock anglófono.

    ⚠️ SÓ QUANDO A RESPOSTA É ÚNICA. Se dois hits contêm o título, ele é
    ambíguo ("help" dentro de "help" e "help me rhonda") e a resposta é None —
    a mesma prudência que faz `musica_do_titulo` preferir o maior candidato.
    Medido em 8 artistas de 4 cenas: ZERO tabelas têm um título que é prefixo
    de outro, então na prática a guarda quase nunca dispara; ela existe para o
    caso em que dispararia.

    ⚠️ E O TÍTULO PRECISA TER SUBSTÂNCIA. Um título de uma palavra curta casa
    com qualquer coisa — por isso o piso de comprimento.
    """
    alvo = (titulo or "").strip()
    if len(alvo) < _MINIMO_PARA_CONTER:
        return None
    if alvo in na_tabela:
        return alvo
    achados = [h for h in na_tabela if h.startswith(alvo + " ")]
    if len(achados) == 1:
        return achados[0]
    return None


#: Quantos caracteres um título precisa ter para casar por contenção inversa.
#: Abaixo disso ele casaria com meio catálogo — "one" dentro de "one more time".
_MINIMO_PARA_CONTER = 8


def musica_do_titulo(titulo: str, na_tabela: set[str]) -> str | None:
    """Qual MÚSICA conhecida deste artista está dentro deste título?

    O TÍTULO DO YOUTUBE NÃO É O NOME DA MÚSICA, e medir isso mudou o conserto
    inteiro. No pool de `classic rock` gravado em produção, 48 de 87 faixas
    "não famosas" CONTÊM uma música reconhecida — só 7 não casam de jeito
    nenhum:

        mr roboto sub espanol e ingles      <- "Mr. Roboto" ESTÁ na tabela
        mr roboto full version
        in concert 2021 mr roboto live      <- o ruído vem ANTES do título
        kilroy was here film plus mr roboto

    Ou seja, a maioria do que parecia lixo é a MESMA música famosa embrulhada
    de quatro jeitos. Uma regra de prefixo pega três dessas quatro; conter
    pega as quatro, em qualquer posição.

    ⚠️ O MAIOR CANDIDATO É O CERTO, e isso já basta — uma guarda explícita
    "se o título já é um hit, é ele mesmo" foi escrita, mutada e DELETADA por
    ser redundante: um título que está na tabela é sempre o maior hit contido
    em si próprio. É o que protege "love me do" de virar "love", "help me
    rhonda" de virar "help", "yesterday once more" de virar "yesterday" — todas
    músicas genuinamente diferentes que a tabela lista separadamente.

    ⚠️ E NÃO HÁ PISO DE COMPRIMENTO, o que foi medido e não presumido. A
    tentação é exigir que o hit seja longo, ou uma fração grande do título — e
    as duas apagam catálogo real: `39` do Queen e `扇` do 氷川きよし são músicas
    de 1-2 caracteres, e a proporção não separa nada (30% deve dobrar em
    "in concert 2021 mr roboto live", 29% não deve em "help me rhonda"). A
    guarda da primeira linha é suficiente sozinha.

    Devolve `None` quando nada casa — e aí o título fica como está. É o caso do
    lixo de verdade ("TODOS OS GRITOS DE GUERRA DE JAMELÃO", "Musica Falada
    2008"), que continua sendo tratado pelo filtro de ouvintes.
    """
    if not titulo or not na_tabela:
        return None
    candidatos = [h for h in na_tabela if h and h in titulo]
    if candidatos:
        return max(candidatos, key=len)
    # ⚠️ O ARTIGO NO MEIO QUEBRA O "CONTER", e a tabela do Last.fm lista a mesma
    # música com as duas grafias. Visto na fila de `sertanejo`:
    #
    #     nao aprendi a dizer adeus     <- ambas na tabela de Leandro & Leonardo
    #     nao aprendi dizer adeus
    #
    # Nenhuma contém a outra (o "a" fica no meio), então a dobra via duas
    # músicas e dava a cada uma o seu teto de versões: "Não Aprendi a Dizer
    # Adeus" saiu QUATRO vezes numa fila de 20.
    return _hit_ignorando_palavras_curtas(titulo, na_tabela)


#: Quantas letras uma palavra pode ter e ainda ser RUÍDO DE GRAFIA.
#:
#: ⚠️ ERA UMA LISTA DE 25 PALAVRAS, e a lista era um overfit: cobria pt/en/es e
#: metade do francês — 4 dos 8 idiomas do produto. Uma variante alemã (`der
#: wanderer` / `wanderer`) ou japonesa não seria detectada, e a regra "funciona
#: para o catálogo que eu testei" é exatamente a forma que este projeto já
#: registrou como decadente ("minha lista de 40 stopwords tornou A&E
#: inbuscável").
#:
#: ⚠️ E O COMPRIMENTO É ESTRITAMENTE MELHOR, medido em tabelas cruas de 9
#: artistas em 4 idiomas: a lista pega **zero** pares que o comprimento não
#: pegue, e o comprimento pega 22 a mais — todos legítimos (números de faixa,
#: `01 alma transparente`). Nos 9 pares que sobrevivem ao filtro final, quatro
#: idiomas aparecem:
#:
#:     nao aprendi A dizer adeus / nao aprendi dizer adeus      pt
#:     hymne A l amour           / hymne l amour                fr
#:     L hymne a l amour         / hymne a l amour              fr
#:     限界突破 X サバイバー          / 限界突破 サバイバー                ja
#:
#: Três letras cobrem artigo, preposição, conjunção e numeral de faixa em
#: qualquer idioma alfabético, sem saber nada sobre nenhum.
_LETRAS_DE_RUIDO = 3

#: O tamanho mínimo do título menor para a regra valer: duas palavras, uma
#: delas longa.
#:
#: ⚠️ SEM ISTO A REGRA APAGA MÚSICA REAL. Todo falso positivo medido é um
#: título de UMA palavra, onde o artigo é metade do nome — `o sol`/`sol`,
#: `a banda`/`banda`, `the wall`/`wall`, `hino do`/`hino` — e podem ser músicas
#: diferentes. Todo caso real tem duas ou mais.
#:
#: ⚠️ E SÃO DUAS CONDIÇÕES, não uma. "Duas palavras" sozinho deixaria passar
#: um par de duas palavrinhas; "uma longa" sozinho deixa passar `hino do`.
#: Medido nos dois lados:
#:
#:     palavras>=2 e longas>=1   6/6 reais   0/6 falsos    <- este
#:     palavras>=2 e longas>=2   5/6         0/6
#:     palavras>=3 e longas>=1   5/6         0/6
#:
#: O 6º caso é `no dia que eu sai de casa`, onde só `casa` passa de três
#: letras — `dia` e `sai` têm exatamente três.
_PALAVRAS_MINIMAS = 2
_LONGAS_MINIMAS = 1


def _hit_ignorando_palavras_curtas(titulo: str, na_tabela: set[str]) -> str | None:
    """O hit cujo nome é o título menos artigos/preposições, ou `None`.

    ⚠️ MEDIDO ANTES DE ESCOLHER, nas tabelas dos pools vivos: **133 pares**
    casam esta regra e TODOS são a mesma música — `o menino da porteira` /
    `menino da porteira`, `boemio colarinho branco` / `boemio do colarinho
    branco`, `no dia em que eu sai de casa` / `no dia que eu sai de casa`.

    ⚠️ E É UMA REGRA DE RUÍDO, NÃO DE SIGNIFICADO. O caso que exige o modelo —
    `asa branca` dentro de `a volta da asa branca`, músicas DIFERENTES — não
    casa aqui, porque `volta` não é palavra curta. A pergunta de significado
    continua sendo do modelo (`shared/mesma_musica.py`); esta função só remove
    a grafia.

    ⚠️ POR QUE NÃO LIGAR `fame.sem_variantes`, que existe para isto: o custo é
    por PAR CANDIDATO, e o docstring dela estima "3,3 por pool". Medido nos
    pools reais: **8.572 pares por requisição** entre sertanejo, samba e forró —
    mil vezes a estimativa, e inviável numa rota com 15s de prazo.
    """
    palavras = titulo.split()
    for hit in sorted(na_tabela, key=len, reverse=True):
        alvo = hit.split()
        if len(alvo) == len(palavras):
            continue
        # ⚠️ NOS DOIS SENTIDOS. O título pode ter o artigo A MAIS ("não aprendi
        # A dizer adeus" contra o hit "não aprendi dizer adeus") ou A MENOS — a
        # tabela lista as duas grafias e qual delas é o "hit" varia por artista.
        # Uma primeira versão só olhava um lado e devolvia `None` justamente no
        # caso que motivou a regra.
        menor, maior = (alvo, palavras) if len(alvo) < len(palavras) else (palavras, alvo)
        if len(menor) < _PALAVRAS_MINIMAS:
            continue
        if len([w for w in menor if len(w) > _LETRAS_DE_RUIDO]) < _LONGAS_MINIMAS:
            continue
        # O menor tem de ser uma SUBSEQUÊNCIA do maior…
        it = iter(maior)
        if not all(w in it for w in menor):
            continue
        # …e tudo o que sobra tem de ser palavra curta.
        extras: dict[str, int] = {}
        for w in maior:
            extras[w] = extras.get(w, 0) + 1
        for w in menor:
            extras[w] = extras.get(w, 0) - 1
        sobra = [w for w, n in extras.items() if n > 0]
        if not all(len(w) <= _LETRAS_DE_RUIDO for w in sobra):
            continue
        # ⚠️ RUÍDO NÃO FICA NO FIM, e é o que separa grafia de OBRA. Medido:
        # `another love` / `another love ii` são músicas diferentes, e `ii` é
        # um numeral romano que distingue a segunda — não um artigo perdido.
        # Um número de faixa (`01 alma transparente`) vem sempre na frente.
        if maior[-1] in sobra and maior[-1] not in menor:
            continue
        return hit
    return None


def dono_da_gravacao(
    credito: str,
    titulo: str,
    fame_tables: dict[str, dict[str, int]],
) -> str | None:
    """De QUEM é esta gravação, quando o crédito não tem tabela própria?

    O CASO, medido no pool de samba: 18 de 147 faixas têm crédito sem tabela no
    Last.fm, e quase todos são colaborações — `Candeia, Clementina e Ivone
    Lara`, `Cyro Monteiro, Lucio Alves`, `Olodum, Narcizinho`. O Last.fm indexa
    cada artista, não cada encontro entre eles, e essa abstenção está CERTA.

    E as músicas são canônicas: `Sou Mais o Samba`, `Falsa Baiana`,
    `Expressão do Teu Olhar` — quatro de cinco verificadas são hits de um
    artista que TEM tabela. O que falta não é fama, é o elo.

    ⚠️ NÃO PARTE O NOME, e isso foi medido antes de ser escolhido:

      * Uma regra de separadores quebra `Earth, Wind & Fire` e
        `Emerson, Lake & Palmer` em artistas inexistentes.
      * O modelo distingue banda de colaboração, mas devolveu `Jacob` para
        `Jacob & Picinguinha` — e `Jacob` sozinho resolve para um artista de
        pop em inglês, cujas músicas seriam atribuídas ao choro brasileiro.
      * O próprio Last.fm já separa os dois casos sem ajuda: bandas com vírgula
        têm 200 hits, colaborações eventuais têm zero.

    O QUE ISTO USA é o que o LOTE já sabe. Outras faixas trouxeram `Candeia` e
    `Vinicius de Moraes` com tabela; se o título é hit de um deles E o crédito
    NOMEIA esse artista, a gravação é dele. Nenhum nome é inventado, partido ou
    adivinhado.

    O crédito é o desempate obrigatório: "Hello" é hit de Adele, Lionel Richie
    e Beyoncé ao mesmo tempo, e sem ele a atribuição seria uma moeda de três
    lados.
    """
    if not credito or not titulo or not fame_tables:
        return None
    ck = artist_key(credito)
    if not ck or fame_tables.get(ck):
        # O CRÉDITO TEM TABELA PRÓPRIA — não há nada a reatribuir. O chamador
        # já só invoca nesse caso, mas a função tem de ser correta sozinha:
        # `earth` está contido em `earth wind fire`, então sem esta linha uma
        # banda poderia ser reatribuída a um pedaço do próprio nome.
        return None
    for chave, tabela in fame_tables.items():
        if not chave or chave not in ck or chave == ck:
            continue
        if musica_do_titulo(titulo, set(tabela)):
            return chave
    return None
