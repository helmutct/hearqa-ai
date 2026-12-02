"""Artist pages — top tracks + related artists.

Reuses two things that already exist rather than building a catalog:

  * `library.tracks_by_artist` reads the artist-edge index that is ALREADY
    written on every like (`library._write_artist_edges`). It was built and
    populated but never had an API route in front of it.
  * `providers.lastfm.similar_seeds` supplies related artists, and is already
    DynamoDB-cached for 7 days.

When the graph has nothing for an artist (nobody has liked them yet — the
common cold-start case), we fall back to the ranker, so an artist page is
never empty.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from hearqa_ai.home.discovery import identity, relevance, song_key, song_store
from hearqa_ai.home.discovery.search import envelope_from_stored_song
from hearqa_ai.home.schemas import MediaEnvelope
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared import track_quality

log = get_logger(__name__)

# Ceiling on tracks returned for one artist. The page shows a few rails, not a
# discography; more than this is scroll fatigue and wasted provider budget.
_MAX_TRACKS = 20
_MAX_RELATED = 10

# The same floor the auto-play gate uses, deliberately rather than a new
# number: it was calibrated against live YouTube results, and inventing a
# second threshold here would give two surfaces different ideas of what
# "matches" means.
#
# The margin is wide in practice — measured on real data, genuine Queen
# tracks ("Bohemian Rhapsody", "Killer Queen", "Under Pressure") all score
# 1.00 while the sermon collection that prompted this scores 0.00 — so the
# exact value is not load-bearing.
_ARTIST_FLOOR = 0.35


class ArtistResponse(BaseModel):
    """An artist page: their tracks plus neighbours in the similarity graph."""

    name: str
    tracks: list[MediaEnvelope] = Field(default_factory=list)
    related: list[str] = Field(default_factory=list)
    """Related artist NAMES — the client renders them as chips that start a
    new station. Deliberately not envelopes: resolving each to a playable
    track would cost one provider search per chip for something the user may
    never tap."""


def matching(artist: str, envelopes: list[MediaEnvelope]) -> list[MediaEnvelope]:
    """Keep only what genuinely belongs to this artist.

    PUBLIC, and named so. The search path needs exactly this gate when it
    answers an artist ask from the index, and a private name with a
    cross-module caller is the reach-through this codebase has already had to
    unpick once (`envelope_from_stored_song` says so in its own docstring).

    Applied to BOTH sources, which is the point. The like-graph index was
    trusted unconditionally because "someone liked it while playing this
    artist" reads like proof of authorship — it is not. The edge is written
    from playback context, so a mis-resolved track poisons the artist
    permanently and the page then asserts it as fact.

    Measured live after the search path alone was fixed:
    /v1/home/artist?name=pink+floyd still returned "Grateful Dead Live at
    Barton Hall" and "John Mullins Band", both scoring 0.00 — they came
    from the graph, not the search.
    """
    return [
        env
        for env in envelopes
        if relevance.relevance_of(artist, env).score >= _ARTIST_FLOOR
    ]


async def build_artist_page(
    name: str,
    *,
    country: str | None = None,
    lang: str | None = None,
    user_sub: str | None = None,
) -> ArtistResponse:
    """Assemble an artist page, degrading gracefully at every step."""
    artist = (name or "").strip()
    if not artist:
        return ArtistResponse(name="")

    from hearqa_ai.home.library import tracks_by_artist

    # THE LIKE GRAPH RANKS THE CATALOGUE — IT DOES NOT REPLACE IT.
    #
    # This used to be a ladder of early returns: liked tracks first, and only
    # `if not tracks:` fall through to the catalogue. That made the page get
    # WORSE the more the app was used. Measured on a real account:
    #
    #     song_store.by_artist("raul seixas")  -> 25 banked songs
    #     build_artist_page("Raul Seixas")     ->  1 track
    #
    # because exactly one Raul Seixas song had been liked. `tracks` was
    # non-empty, so 25 songs sitting free in the catalogue were never read.
    # Liking a song silently deleted that artist's page.
    #
    # The comment below this one already recorded the same symptom for
    # "radiohead" (34 banked vs 1 from `find_all`) and fixed it — but only for
    # the EMPTY case, so a partial like graph still won over a full catalogue.
    #
    # Both sources are free (one DynamoDB query each), so there is no reason to
    # choose: merge them, and let the likes sort first.
    liked: list[MediaEnvelope] = []
    try:
        liked = matching(artist, await tracks_by_artist(artist))
    except Exception as exc:  # an artist page must never 500
        log.warning("artist_graph_lookup_failed", artist=artist[:40], error=str(exc))

    banked_tracks: list[MediaEnvelope] = []
    try:
        rows = await song_store.by_artist(song_key.parts(artist, "x").artist_key)
        banked = [
            envelope_from_stored_song(c)
            for row in rows
            for c in (row.get("candidates") or [])[:1]
            if c.get("videoId")
        ]
        banked_tracks = matching(artist, banked)
    except Exception as exc:  # an artist page must never 500
        log.warning("artist_catalogue_lookup_failed", artist=artist[:40], error=str(exc))

    # Liked first, then the rest of the catalogue.
    #
    # NOT deduped here. The same track reached through a like and through the
    # catalogue is two envelopes with different video ids — but the fold below
    # (`identity.song_key`, the "one row per SONG" pass) already collapses
    # exactly that, on exactly that key, over exactly this list. A second dedupe
    # here looked careful and was unfalsifiable: removing it left every test
    # green, because the real one was doing the work.
    tracks = liked + banked_tracks

    # Cold start: the catalogue has nothing for them either. Fall back to a
    # live ranked search so the page still has content.
    if not tracks:
        from hearqa_ai.home.discovery.search import find_all

        try:
            winner, candidates = await find_all(
                artist,
                hinted_kind="music",
                country=country,
                limit=_MAX_TRACKS,
                user_sub=user_sub,
                lang=lang,
            )
            # An ABSTENTION is not a track list. find_all returns candidates
            # when it is NOT confident, and this page was relabelling that
            # doubt as fact — "here are Queen's tracks".
            #
            # Measured live: /v1/home/artist?name=queen returned "Kumpulan
            # Ceramah KH Zainuddin MZ", an Indonesian religious sermon
            # collection, as a top Queen track. find_all had correctly
            # abstained (relevance 0.00); the page took its candidates
            # anyway.
            #
            # A search box may show near-misses — the user is choosing, and
            # a wrong card costs a glance. An ARTIST PAGE asserts authorship,
            # so the same result costs credibility. Keep only what genuinely
            # matches the name.
            pool = ([winner] if winner else []) + list(candidates)
            tracks = matching(artist, pool)
            if pool and not tracks:
                log.info(
                    "artist_search_all_below_floor",
                    artist=artist[:40],
                    found=len(pool),
                )
        except Exception as exc:
            log.warning("artist_search_fallback_failed", artist=artist[:40], error=str(exc))

    related: list[str] = []
    try:
        from hearqa_ai.home.providers.lastfm import similar_seeds

        related = await similar_seeds(artist, limit=_MAX_RELATED)
    except Exception as exc:  # Last.fm is optional (may be unkeyed)
        log.info("artist_related_unavailable", artist=artist[:40], error=str(exc))

    # ONE ROW PER SONG. The page had NO dedup at all, on either source: the
    # like-graph returns a row per liked upload, so three people liking the
    # official video, the `- Topic` audio and a remaster of one song filled
    # three slots with the same recording.
    #
    # Folds on `identity.song_key` (artist + title) — the same identity the
    # ranker and the party menu use. Safe here because every track on this
    # page is already floor-filtered to ONE artist, so there is no risk of
    # collapsing two artists' versions of a shared title.
    deduped: list[MediaEnvelope] = []
    seen: set[str] = set()
    for env in tracks:
        fold = identity.song_key(env.subtitle or "", env.title or "")
        if fold and fold in seen:
            continue
        if fold:
            seen.add(fold)
        deduped.append(env)

    # BEST-KNOWN FIRST. The index is SUPPLY-shaped — `song_store.by_artist`
    # returns it ordered by songKey, i.e. alphabetically — so the page opened on
    # whatever sorted first. Measured on the live endpoint: `?name=Queen` led
    # with "Queen 1981: Under Pressure (Episode 24)" and buried Bohemian
    # Rhapsody at position 5. `radio.py` records the identical defect ("Elvis
    # led with 'A Big Hunk O' Love'") and fixed it for stations only.
    #
    # ORDERS, NEVER FILTERS — the difference between this page and a station. A
    # station takes a BOUNDED share of the catalogue because it also needs
    # neighbouring artists; the page IS the artist's catalogue, so a deep cut
    # belongs on it, just not first.
    #
    # An artist Last.fm does not know keeps the index's own order rather than an
    # empty page: it abstains hardest on exactly the catalogue this product
    # exists to reach.
    ordered = await famous_first(artist, deduped)

    from hearqa_ai.home.display import for_display

    return ArtistResponse(
        name=artist,
        tracks=for_display(ordered[:_MAX_TRACKS]),
        related=related[:_MAX_RELATED],
    )


async def fame_ranks(artist: str, tracks: list[MediaEnvelope]) -> dict[str, int | None]:
    """Each track's rank in the artist's OWN top-tracks table, by envelope id.

    THREE OUTCOMES, and collapsing any two of them is a bug this codebase has
    already shipped twice:

      `None`                  no table for this artist — a genuine ABSTENTION.
                              `fame_score` scores it NEUTRAL, because
                              penalising the unknown deletes every artist
                              Last.fm does not index.
      `MISSING_FROM_TABLE`    the artist HAS a table and this track is absent.
                              That is EVIDENCE, not silence: a deep cut.
      an integer              a genuinely known position.

    `famous_first` used to be the only reader and needed just an ordering, so
    it folded the last two into `len(rank)` and returned a sorted list. That
    was lossless for sorting and lossy for anything else — and the caller that
    then rebuilt a rank from LIST POSITION handed a rehearsal take the score of
    a hit, which is exactly the "no data outranks known data" mistake
    `fame_score`'s own docstring records.

    Folded with `identity.clean_title(artist=...)` on both sides, because
    Last.fm returns a bare song name ("Bohemian Rhapsody") while the upload
    title carries the artist ("Queen – Bohemian Rhapsody (Official Video
    Remastered)") — the same mismatch that made only 2 of Queen's 14 banked
    tracks match in `radio._catalogue_share`.
    """
    if not tracks:
        return {}
    try:
        from hearqa_ai.home.providers.lastfm import (
            TOP_TRACKS_FETCH_LIMIT,
            artist_top_tracks,
        )

        # THE WHOLE CACHED ROW, not an arbitrary 20. The row already holds the
        # widest answer (`artist_top_tracks` fetches this many regardless of
        # the caller, precisely so one row serves everyone), so asking for less
        # costs nothing and LOSES information: ranks 20-29 came back marked
        # `MISSING_FROM_TABLE`, making a genuine rank-22 track score 0.15 —
        # identical to a rehearsal take. That is the same "two unknowns
        # collapsed" bug `fame_score` documents, arriving through the limit.
        famous = await artist_top_tracks(artist, limit=TOP_TRACKS_FETCH_LIMIT)
    except Exception as exc:  # a ranking hint must never cost the page
        log.info("artist_fame_unavailable", artist=artist[:40], error=str(exc))
        famous = []
    if not famous:
        # ABSTENTION, not "none of these are famous".
        return {env.id: None for env in tracks}

    table = {
        identity.clean_title(t, artist=artist): i for i, t in enumerate(famous)
    }
    return {
        env.id: table.get(
            identity.clean_title(env.title or "", artist=artist),
            track_quality.MISSING_FROM_TABLE,
        )
        for env in tracks
    }


async def famous_first(
    artist: str, tracks: list[MediaEnvelope]
) -> list[MediaEnvelope]:
    """Sort by the artist's own top-tracks rank; unranked keep their order.

    PUBLIC for the same reason as `matching`: the search path needs this exact
    ordering, and a third implementation of "rank within one artist by Last.fm"
    would be the drift this codebase has paid for repeatedly
    (`radio._fame_score_of` and this function are already two).

    WITHIN ONE ARTIST, which is what makes this safe: it puts "Infiel" first for
    Marília Mendonça (12 global listeners) exactly as it puts "Creep" first for
    Radiohead. Comparing ACROSS artists by popularity is what `lastfm.py`
    records testing and rejecting three times.

    A caller that needs to SCORE rather than sort wants `fame_ranks` — the
    ordering here deliberately flattens "absent from the table" into "after the
    ranked ones", which is right for a page and wrong for a score.
    """
    if not tracks:
        return tracks
    ranks = await fame_ranks(artist, tracks)
    if all(r is None for r in ranks.values()):
        return tracks

    def _key(env: MediaEnvelope) -> int:
        rank = ranks.get(env.id)
        # Unranked sits behind every ranked track, exactly as before; the two
        # unknowns are equivalent FOR SORTING and only differ for scoring.
        return len(ranks) if rank is None or rank < 0 else rank

    # `sorted` is stable, so everything Last.fm does not rank keeps the index's
    # order behind the ones it does.
    return sorted(tracks, key=_key)
