"""The ONE key for a song. Nothing else builds one.

WHY THIS MODULE EXISTS
======================
"Which row is this song?" was answered by five write paths and four read paths,
each concatenating its own string, through **three different artist-strippers**:

    search.py:1848    track_key(canonical_artist(q), _strip_artist(q, artist))
    radio.py:671      track_key(t["artist"], t["title"])        # no stripping
    menu_store.py:170 track_key(strip_channel_branding(a), clean_title(t, a))

They disagreed. Measured on the live index: **354 of 1,700 music rows (21%) got
a different key than karaoke would give the same song**, because music leaves
the artist duplicated inside the title:

    music  : v1|p4|2ne1|2ne1 come back home 0309 sbs inkigayo
    karaoke: v1|p4|2ne1|come back home 0309 sbs inkigayo

Karaoke's rule is the correct one, so it is the rule here — and now there is
only one, in one place, with no way for a caller to spell it differently. A
caller never spells it at all: it asks for a `SongKey` and uses `.pk` / `.sk`.

WHAT A CALLER MAY NOT DO
========================
Build, split, index or slice a key string. `tests/home/test_a_chave.py`
enforces that by grepping the source — a convention nobody can see is how the
three strippers happened.

WHY `s1` IS A SCHEMA VERSION, NOT A POLICY VERSION
==================================================
The stores this replaces carried `_KEY_VERSION` (v1), `_POLICY_VERSION` (p4)
and `_MENU_VERSION` (m1). Two of those encoded *policy* — "we no longer trust
rows written under the old rules" — and the only way to act on them was to bump
and let the old rows rot. `menu_store` measured what that costs: 84,400 YouTube
units to re-price 844 menus, 8.5 days of the entire product's daily grant.

`s1` means only "this is the shape of the row". Policy lives in a per-candidate
attribute, where it can be filtered at read time and re-derived in the
background. And because every row stores `artistRaw`/`titleRaw`, a future change
to the key RULE is a rewrite — read, re-key, write — not an orphaning. That is
the property that made this migration cost zero YouTube units, and it is worth
more than the version segment it replaces.

**Bumping `s1` is a rewrite, never a bump-and-abandon.** If you find yourself
reaching for it to invalidate rows, you want a policy attribute instead.
"""

from __future__ import annotations

from dataclasses import dataclass

from hearqa_ai.home.discovery import identity

# Row-shape version. See the module docstring: bumping this means MIGRATING.
_SCHEMA = "s1"

# Public alias for the enumeration prefix, so `song_store.iter_all` does not
# reach for a private name the way `jukebox` reached into `menu_store._PK`.
SCHEMA_PREFIX = _SCHEMA

# Alias-row version. Separate from `_SCHEMA` because an alias is a different
# shape (a pointer, not a song) and the two can evolve independently.
_ALIAS_SCHEMA = "a1"

SONG_PK = "HOME#SONG"
ALIAS_PK = "HOME#SONGALIAS"
HARVEST_PK = "HOME#HARVEST"


@dataclass(frozen=True, slots=True)
class SongKey:
    """A song's identity. `pk`/`sk` are the only strings that reach DynamoDB."""

    artist_key: str
    title_key: str

    @property
    def pk(self) -> str:
        return SONG_PK

    @property
    def sk(self) -> str:
        return f"{_SCHEMA}|{self.artist_key}|{self.title_key}"

    def __bool__(self) -> bool:
        """False when there is no song here.

        A title that folds to nothing (punctuation, an artist name alone) must
        not produce a key — it would collide with every other empty one. Callers
        check `if key:` before storing.
        """
        return bool(self.title_key)


@dataclass(frozen=True, slots=True)
class AliasKey:
    """One PHRASING of an ask, pointing at the SONGS that answer it.

    Deliberately NOT a copy of the payload. Both old stores kept the full menu
    under the alias as well as the song key, and the two drifted: 97 of 514
    shared keys resolved to a different videoId. A pointer can be dangling,
    which is recoverable; it cannot be stale-wrong, which is not.

    **It points at a LIST, and that is not a detail.** The first version of
    this pointed at one song, on the assumption that a phrasing names a song.
    It does not — a phrasing names an ASK, and the answer legitimately spans
    artists. Measured on the live menus: **all 608 multi-candidate menus span
    more than one song key.** "creep" holds Radiohead, Stone Temple Pilots,
    Kelly Clarkson and Postmodern Jukebox, and a room may want any of them.

    Collapsing that to one song is what turned "creep" into a two-entry menu
    keyed to a band called "A". The list is the fix.
    """

    query_key: str

    @property
    def pk(self) -> str:
        return ALIAS_PK

    @property
    def sk(self) -> str:
        return f"{_ALIAS_SCHEMA}|{self.query_key}"

    def __bool__(self) -> bool:
        return bool(self.query_key)


def parts(artist: str, title: str) -> SongKey:
    """The song identity for an (artist, title) pair.

    `identity.artist_key` strips channel branding ("Queen", "Queen Official",
    "Queen - Topic" → one artist); `identity.clean_title` removes the artist
    from the title in any position. Both accent-fold via `normalise`, which is
    what makes the Brazilian catalogue — where accented and unaccented uploads
    of one song are the normal case — resolve to a single row.
    """
    return SongKey(
        artist_key=identity.artist_key(artist or ""),
        title_key=identity.clean_title(title or "", artist=artist or ""),
    )


def artist_prefix(artist_key: str) -> str:
    """SK prefix matching every song by one artist, for a `begins_with` query.

    Exists so `song_store.by_artist` does not hand-write `f"s1|{artist}|"`. That
    is not pedantry: `harvest_karaoke_artists.py` hardcoded `"m1|"` instead of
    importing the constant, and it breaks silently — a query with a stale prefix
    returns zero rows and looks exactly like an empty catalogue.
    """
    return f"{_SCHEMA}|{artist_key}|"


def alias(query: str) -> AliasKey:
    """The key for a raw user phrasing.

    Its own partition rather than a reserved artist name. The old stores wrote
    `menu_key("q", query)` — passing the literal string `"q"` as an ARTIST — so
    a band actually named "q" would have collided with every alias ever
    written. A separate partition cannot collide with anything.
    """
    return AliasKey(query_key=identity.normalise(query or ""))


def harvest_claim(channel_id: str, *, policy: str) -> tuple[str, str]:
    """The dedupe latch for "this channel has been harvested".

    Not a song, so not in the song partition — it shares one today, which is
    why `lookup` and `tracks_by_artist` both carry `if row.get("videoId")`
    guards to skip a row shape they never wanted.

    `policy` is IN this key, unlike the song key. Here orphaning is the
    intended semantic: a policy change SHOULD release every claim so channels
    are re-harvested under the new rules. Today's claim key omits it, so a
    policy bump silently retires channels forever.
    """
    return HARVEST_PK, f"{policy}|{channel_id}"

# The supported surface. `pk`/`sk` are dataclass PROPERTIES, deliberately not
# listed — a caller reads them off a key object, never imports them.
__all__ = [
    "ALIAS_PK",
    "AliasKey",
    "HARVEST_PK",
    "SCHEMA_PREFIX",
    "SONG_PK",
    "SongKey",
    "alias",
    "artist_prefix",
    "harvest_claim",
    "parts",
]
