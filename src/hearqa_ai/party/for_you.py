"""Songs this guest would like, drawn only from what we can already play.

TWO SOURCES, BECAUSE ONE IS NOT ENOUGH
======================================
Suggestions come from a listening database (Last.fm) AND a language model, then
both are filtered to what the catalogue can actually play. Measured across ten
tastes, they fail in OPPOSITE places:

  taste        model   last.fm
  samba            0         5
  sertanejo        0         3
  rock nacional    2        12
  rock intl       11         6
  k-pop            6         3

A model knows Anglo-American repertoire well and INVENTS outside it — asked for
samba it proposed "Samba do Amor" and "Amor de Samba" by Sorriso Maroto, 0 of 9
of which exist, and it labelled the genre name "Axé" as an artist. This is not a
Nova limitation: Claude Haiku 4.5, at 30x the price, scored 2/18 on the same
seeds (and 7/18 on rock, WORSE than Nova's 11/18). Paying more does not buy
knowledge of the world's regional music.

Last.fm has the opposite shape: `artist.getsimilar` on Zeca Pagodinho returns
Jorge Aragão, Fundo de Quintal, Beth Carvalho, Arlindo Cruz — real samba artists
from real listening data, no hallucination possible. But it is thin where the
graph is sparse, and it only knows neighbours of what it is given.

So neither is the recommender. Both propose; the CATALOGUE decides.

WHY THE CATALOGUE MUST DECIDE
=============================
The model's output is never shown to anyone. Every proposal is dropped unless a
playable menu already exists for it, so a hallucinated song cannot reach a
guest — it simply fails to match. The failure mode is "fewer suggestions", never
"a suggestion that does not work", and nothing is written to any index, so a bad
answer is never frozen.

WHY NOT SHOW THE MODEL OUR CATALOGUE
====================================
Tested, because it is the obvious idea: the whole playable catalogue is only
~1,900 tokens, so it FITS in a prompt. Nova returned catalogue positions 0,1,2,3
for every taste — alphabetical. It counted instead of reading. Embedding
retrieval failed differently: a bare title carries no genre, so "Metallica heavy
metal rock" ranked *Ainda É Cedo* above AC/DC.

Both would also stop working as the catalogue grows, which is the deciding
argument. Proposing against exact-key lookup is O(1) in catalogue size and needs
no re-tuning when the inventory doubles.

COST
====
Last.fm is free, uncapped and cached 7 days in DynamoDB, so a repeat taste costs
nothing. Nova Micro is ~$0.000042 a call — 42 cents per thousand parties. Both
together are far cheaper than the alternative they replace: `/v1/party/similar`
fans out a YouTube `search.list` per seed against a hard 10,000/day allowance
that cannot be bought at any price.
"""

from __future__ import annotations

import asyncio
from itertools import zip_longest

from pydantic import BaseModel, Field

from hearqa_ai.home.discovery import identity
from hearqa_ai.home.providers import lastfm
from hearqa_ai.logging_config import get_logger
from hearqa_ai.home.discovery import song_key, song_store

log = get_logger(__name__)

# How many titles to ask for. Generous relative to what we display, because the
# catalogue filter below discards most of them — asking for 12 to show 12 would
# return two.
_ASK_FOR = 18

# How many seeds to expand through Last.fm. Each costs a small, cached fan-out.
_MAX_LASTFM_SEEDS = 4
# Similar artists per seed, and how many of them we fetch top-tracks for. Bounded
# because this is the one part of the fan-out that is a SECOND network hop.
_SIMILAR_ARTISTS = 8
_NEIGHBOUR_FANOUT = 10

# Bound the prompt. A guest's taste is legible from a handful of songs, and a
# room that has sung forty does not produce a better answer from all forty.
_MAX_SEEDS = 8

_PROMPT = """You recommend karaoke songs.

The user gives you a list of songs someone already sang. You reply with a
DIFFERENT list: other songs that same person would enjoy singing. Judge by what
their choices reveal — genre, era, language, mood, energy.

Rules:
- NEVER include a song from the user's list. Your list and theirs share nothing.
- Real, well-known songs only. A song nobody recognises is useless at a party.
- Match the LANGUAGE and REGION of their choices. Someone singing Brazilian
  music wants more Brazilian music, not an English-language equivalent.
- Prefer songs people actually sing together over deep cuts.
- Song titles and artists only. No commentary.
"""


class _Suggestion(BaseModel):
    title: str = Field(description="The song's name, without the artist")
    artist: str = Field(description="Who recorded it")


class _Suggestions(BaseModel):
    songs: list[_Suggestion]


def _agent():
    """The shared tier-1 factory decides the provider and caches the agent.

    THE SCHEMAS ABOVE USED TO LIVE IN HERE, and that was the bug. Defining them
    inside the function minted new classes on every call, so the agent could
    never be cached by (prompt, output type) — this one call site rebuilt its
    agent AND a fresh boto3 client on every request, while the three sibling
    sites in `home/discovery/` cached theirs.

    Temperature stays 0, set centrally: the same guest asking twice in one
    party should not get a different answer for no reason.
    """
    from hearqa_ai.shared.agents import tier1_agent

    return tier1_agent(system_prompt=_PROMPT, output_type=_Suggestions)




async def _propose(seeds: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Candidate (artist, title) pairs. Empty on any failure.

    Never raises. A throttle, a timeout, malformed output or missing Bedrock
    credentials all yield an empty list, which leaves the caller showing no
    suggestions — exactly the pre-existing behaviour, never an error.
    """
    if not seeds:
        return []
    listing = "\n".join(f"- {t} — {a}" if a else f"- {t}" for a, t in seeds[:_MAX_SEEDS])
    try:
        result = await _agent().run(
            f"They sang:\n{listing}\n\nName {_ASK_FOR} other songs they would enjoy."
        )
    except Exception as exc:
        from hearqa_ai.shared.agents import note_unavailable

        note_unavailable("for_you", exc)
        log.info("for_you_model_failed", error=str(exc)[:120])
        return []
    # Drop anything it handed back from the seed list.
    #
    # NOT belt-and-braces — measured. Given ONE or TWO seeds the model reliably
    # echoed them and proposed nothing else, because a short list reads as
    # something to complete rather than an instruction to answer. The prompt was
    # rewritten to separate the two lists, but a guest arriving with a single
    # song is the COMMON case here, so the guarantee belongs in code where a
    # model cannot decline it.
    given = {identity.title_key(t) for _, t in seeds}
    return [
        (s.artist.strip(), s.title.strip())
        for s in result.output.songs
        if s.title.strip() and identity.title_key(s.title) not in given
    ]


def _by_artist(menu: list[dict], artist: str) -> dict | None:
    """Pick the entry that is actually THIS artist's recording.

    WHY NOT `menu[0]`
    =================
    The alias row is ranked for a guest who typed a bare title with nobody in
    mind, so its winner is whichever version ranked best overall. Taking it blind
    served the WRONG ARTIST in 6 of 18 measured cases: "Perfect" by One Direction
    instead of Ed Sheeran, "Like a Prayer" by Dogma instead of Madonna, "Enter
    Sandman" by Motörhead instead of Metallica.

    In all 6 the right recording WAS in the menu, just never first — which is the
    whole fix. `/search` cannot do this because a guest typing "perfect" has not
    told it who they mean; a suggestion has an artist attached, so it can.

    Returns None rather than guessing when no entry matches. A rail that is one
    song shorter costs nothing; a rail that plays the wrong band on the
    television in front of everyone is the failure this module exists to avoid.

    AND IT MUST HAVE WORDS
    ======================
    Matching the artist and stopping there put someone at a microphone with no
    lyrics on screen in 8% of suggestions overall — and 2 of 5 for sertanejo,
    where the artist-matched entry was a fan edit or a "subtitulado" re-upload.
    Every one of those menus ALSO held a singable recording by the same artist,
    so this cost nothing to fix and is not a trade-off.

    Both signals are required and neither is sufficient: the singable entries in
    that menu were mostly other people's covers, and the artist-matched one had
    no words. So prefer artist AND singable; fall back to a singable recording
    only when the artist has none, because a karaoke app that shows no lyrics
    has failed at its one job.
    """
    want = identity.title_key(artist)
    if not want:
        return None

    def is_singable(entry: dict) -> bool:
        # ABSENT MEANS SHOW IT, and that is the opposite of what the jukebox
        # does with the same underlying fact — deliberately.
        #
        # A guest is CHOOSING here, so an unprobed song is shown and labelled
        # honestly; hiding it would empty the rails against the whole
        # not-yet-probed catalogue (1,165 of 3,245 songs). The jukebox
        # AUTO-PLAYS to a room that chose nothing, where a wordless song is a
        # silent stage, so it requires a proven yes
        # (`song_store.lyrics_verdict(...) is True`).
        #
        # Two questions, two answers. Pinned in
        # `docs/decisoes-medidas.md` §9.
        #
        # Reads `singable` rather than calling `lyrics_verdict`: these rows are
        # PROPOSALS carrying the translated flag, not raw store candidates.
        return bool(entry.get("singable", True))

    def is_artist(entry: dict) -> bool:
        # Either field: `- Topic` rows carry the performer as the artist, while
        # official uploads bury it in the title ("a-ha - Take On Me (Official)").
        return want in identity.title_key(str(entry.get("artist") or "")) or want in identity.title_key(
            str(entry.get("title") or "")
        )

    matches = [e for e in menu if is_artist(e)]
    if not matches:
        # NO artist match at all means we are not confident this menu is even
        # about the right song — the proposal may simply be wrong, as when the
        # model attributed "Ai Se Eu Te Pego" to Sérgio Mallandro. Falling back
        # to "any singable entry" here would resurrect exactly the wrong-artist
        # bug this function exists to fix. Silence is the correct answer.
        return None
    for entry in matches:
        if is_singable(entry):
            return entry
    # The artist IS in this menu but none of their cuts have words. A singable
    # recording of the same song still beats silence at the microphone — and
    # the artist match above is what makes it safe to say it is the same song.
    for entry in menu:
        if is_singable(entry):
            return entry
    return None



async def _from_lastfm(seeds: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Candidates from real listening data. Empty on any failure.

    Three signals, in order of how specific they are to what the guest chose:

      1. `track.getsimilar` — songs similar to THIS song, across artists. The
         strongest signal: "Deixa a Vida Me Levar" returns Alcione, Arlindo Cruz
         and Beth Carvalho, which is the genre, not just the artist.
      2. `artist.getsimilar` → `artist.getTopTracks` — who else they would like,
         then that artist's best-known songs. Reaches wider when a track's own
         graph is thin.
      3. The seed artist's OWN top tracks. Someone who sang one Legião Urbana
         song will happily sing another, and this is the densest catalogue hit.

    Every call is cached 7 days in DynamoDB by the provider, so a repeated taste
    costs nothing and the whole fan-out runs concurrently.
    """
    if not seeds:
        return []

    pairs = seeds[:_MAX_LASTFM_SEEDS]
    try:
        # Everything a seed needs, in one round of concurrency.
        results = await asyncio.gather(
            *(lastfm.similar_seeds(a, t, limit=10) for a, t in pairs),
            *(lastfm.similar_seeds(a, limit=_SIMILAR_ARTISTS) for a, t in pairs),
            *(lastfm.artist_top_tracks(a, limit=6) for a, t in pairs),
            return_exceptions=True,
        )
    except Exception as exc:
        log.info("for_you_lastfm_failed", error=str(exc)[:120])
        return []

    n = len(pairs)
    similar_tracks = [r for r in results[:n] if isinstance(r, list)]
    similar_artists = [r for r in results[n : 2 * n] if isinstance(r, list)]
    own_tops = list(zip(pairs, results[2 * n :]))

    out: list[tuple[str, str]] = []

    # 1. "Artist - Title" strings from track.getsimilar.
    for group in similar_tracks:
        for line in group:
            artist, sep, title = str(line).partition(" - ")
            if sep and title.strip():
                out.append((artist.strip(), title.strip()))

    # 3. The seed artist's own hits (cheap, and the densest hits we have).
    for (artist, _), tops in own_tops:
        if isinstance(tops, list):
            out.extend((artist, str(t)) for t in tops)

    # 2. Neighbours' top tracks — one extra hop, so fetched only now.
    neighbours: list[str] = []
    for group in similar_artists:
        neighbours.extend(str(a) for a in group)
    if neighbours:
        seen_n: set[str] = set()
        ordered = [a for a in neighbours if not (identity.title_key(a) in seen_n or seen_n.add(identity.title_key(a)))]
        try:
            tops = await asyncio.gather(
                *(lastfm.artist_top_tracks(a, limit=5) for a in ordered[:_NEIGHBOUR_FANOUT]),
                return_exceptions=True,
            )
        except Exception:
            tops = []
        for artist, group in zip(ordered[:_NEIGHBOUR_FANOUT], tops):
            if isinstance(group, list):
                out.extend((artist, str(t)) for t in group)

    return out


async def suggest(seeds: list[tuple[str, str]], limit: int = 12) -> list[dict]:
    """Playable suggestions for one guest, as menu entries.

    The composition that makes this honest: the model proposes, the CATALOGUE
    disposes. Only titles with a real banked menu survive, so every suggestion
    a guest sees plays instantly and costs no YouTube quota.

    Returns fewer than `limit`, or none at all, rather than reaching for a
    search to fill the gap. A thin catalogue for someone's taste must read as
    silence — an empty rail is honest, a wrong recommendation is not.
    """
    # Both sources at once. They fail in opposite places (see the header), and
    # neither blocks the other: Last.fm is usually a cache hit, the model is one
    # short call, so running them concurrently costs the slower of the two
    # rather than their sum.
    lastfm_c, model_c = await asyncio.gather(
        _from_lastfm(seeds), _propose(seeds), return_exceptions=True
    )
    lastfm_list = lastfm_c if isinstance(lastfm_c, list) else []
    model_list = model_c if isinstance(model_c, list) else []

    # INTERLEAVE, do not concatenate.
    #
    # Whichever source is listed first would otherwise fill the whole rail and
    # the other would only appear when it ran short — turning a two-source design
    # back into a one-source one for the common case. Alternating keeps the
    # genre-accurate suggestions (Last.fm) and the well-known ones (the model)
    # both represented, in a taste-appropriate ratio, without ranking one above
    # the other on a signal we do not have.
    proposed: list[tuple[str, str]] = []
    for pair in zip_longest(lastfm_list, model_list):
        proposed.extend(p for p in pair if p)
    if not proposed:
        return []

    # Never suggest something they have already sung or queued. Matched on the
    # folded TITLE as well as the key, because the model may pair a title with a
    # different artist than the room did and slip the same song back through.
    seen = {song_key.parts(a, t).sk for a, t in seeds}
    seen_titles = {identity.title_key(t) for _, t in seeds}

    async def playable(artist: str, title: str) -> dict | None:
        if song_key.parts(artist, title).sk in seen or identity.title_key(title) in seen_titles:
            return None

        # THE SAME TWO KEYS `/search` TRIES, IN THE SAME ORDER.
        #
        # Keying on the model's (artist, title) alone finds almost nothing, and
        # measurably so: of eight famous songs known to be banked, ONE hit. The
        # reason is that a row's artist segment is the YOUTUBE UPLOADER, not the
        # performer — the live index holds `abba topic|dancing queen`,
        # `ashley johnson topic|take on me`, `1thek|t ara supernova`. The model
        # says "a-ha"; nothing joins those two strings.
        #
        # This is the uploader-noise problem in this module's own header, which
        # I had fixed on the proposal side and left standing on the lookup side.
        # The fix is to stop guessing the uploader: `_alias_key` is the lane for
        # words someone TYPED rather than a resolved (artist, title) pair, and a
        # model's title is exactly that kind of string.
        # THREE key shapes, because the catalogue was written in more than one.
        #
        # Measured on the live index: 15% of alias rows carry the ARTIST inside
        # the key ("vou festejar beth carvalho", "adele hello") because that is
        # the string the prewarm script searched for, while 85% are title-only.
        # The model always proposes a bare title, so before this the entire
        # artist-bearing slice was unreachable — and the newly-warmed Brazilian
        # catalogue landed almost wholly in that slice, which is why samba/pagode
        # still returned ZERO immediately after being fully banked.
        #
        # Cheap to fix and cheap to run: these are point reads, issued
        # concurrently across proposals, and a miss costs nothing.
        # ONE key, not three. The probe below used to try three shapes because
        # the two stores keyed the same song differently — 15% of alias rows
        # carried the artist inside the key while 85% were title-only, so the
        # artist-bearing slice was unreachable from a bare title. With a single
        # key rule that whole class of miss is gone, and so are two of the
        # three reads.
        for key in (song_key.parts(artist, title),):
            menu = await song_store.get(key)
            # A ONE-entry row is a pre-warmed seed, not a menu. `/search` makes
            # the same distinction (it would hand a room one forced version of
            # the song), and a suggestion rail has even less excuse to serve one.
            if menu and len(menu) > 1:
                return _by_artist(menu, artist)
        return None

    # Point reads against DynamoDB, so concurrency here is cheap and the whole
    # endpoint stays inside one round-trip's worth of latency.
    found = await asyncio.gather(*(playable(a, t) for a, t in proposed))

    # De-duplicate on BOTH the video and the song.
    #
    # Two model proposals can land on one banked row (several sertanejo titles
    # all resolved to the same "Ai Se Eu Te Pego" alias, which rendered as four
    # identical rows), and two different rows can hold the same video. A rail
    # that repeats itself looks broken from across a room.
    out: list[dict] = []
    seen_videos: set[str] = set()
    for entry in found:
        if not entry:
            continue
        video = str(entry.get("videoId") or "")
        song = identity.title_key(str(entry.get("title") or ""))
        if not video or video in seen_videos or song in seen_titles:
            continue
        seen_videos.add(video)
        seen_titles.add(song)
        out.append(entry)
        if len(out) >= limit:
            break

    log.info(
        "for_you",
        seeds=len(seeds),
        lastfm=len(lastfm_list),
        model=len(model_list),
        playable=len(out),
    )
    return out
