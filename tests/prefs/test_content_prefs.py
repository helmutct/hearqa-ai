"""Per-user music countries: the field that must never be silently lost.

`CONTENT_PREFS` is a single-writer row written with `put_item` — a FULL
overwrite. The router pre-merges every field so an omitted one keeps its current
value. That merge is the only thing standing between a user's country list and
a genres-only save from a different screen wiping it, and nothing tested it.

There was no prefs suite at all before this file.
"""

import pytest

from hearqa_ai.prefs import store


@pytest.fixture
def row(monkeypatch):
    """An in-memory CONTENT_PREFS row, so these tests touch no network."""
    cell: dict = {}

    async def _get(pk: str, sk: str):
        return cell.get((pk, sk))

    async def _put(pk: str, sk: str, attrs: dict):
        cell[(pk, sk)] = dict(attrs)

    monkeypatch.setattr(store, "get_item", _get)
    monkeypatch.setattr(store, "put_item", _put)
    return cell


# ── normalisation ──────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "raw,expected",
    [
        (["br", "BR", "ES"], ["BR", "ES"]),      # dedupe after uppercasing
        ([" es ", "MX"], ["ES", "MX"]),          # surrounding space
        (["BR", "ES", "BR"], ["BR", "ES"]),      # order preserved, later dupe dropped
        (["BRA", "B", "", None], []),            # not two-letter codes
        ("not-a-list", []),                      # wrong type entirely
    ],
)
def test_country_codes_are_normalised(raw, expected):
    assert store._clean_countries(raw, store._MAX_MUSIC_COUNTRIES) == expected


def test_order_is_meaningful_and_survives():
    # The list drives the ORDER of sections on the Home screen, so it can never
    # be a set. BR-then-ES and ES-then-BR are different screens.
    assert store._clean_countries(["ES", "BR"], 8) == ["ES", "BR"]
    assert store._clean_countries(["BR", "ES"], 8) == ["BR", "ES"]


def test_the_cap_holds():
    many = [f"{a}{b}" for a in "ABCDE" for b in "ABCDE"]  # 25 distinct codes
    assert len(store._clean_countries(many, store._MAX_MUSIC_COUNTRIES)) == store._MAX_MUSIC_COUNTRIES


# ── reading ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_cold_row_has_no_countries(row):
    prefs = await store.get_content_prefs("nobody")
    assert prefs["musicCountries"] == []


@pytest.mark.asyncio
async def test_an_existing_user_is_seeded_from_their_home_country(row):
    # THE UPGRADE PATH. A user who has only ever had `homeCountry` set must open
    # on their own market, not on an empty screen. A default, not a migration —
    # the first explicit save replaces it.
    await store.put_content_prefs(
        "u1", genres=[], teams=[], country=None, home_country="BR",
    )
    prefs = await store.get_content_prefs("u1")
    assert prefs["musicCountries"] == ["BR"]
    # And `homeCountry` is untouched: it is a different question with a
    # different answer, and it stays singular.
    assert prefs["homeCountry"] == "BR"


@pytest.mark.asyncio
async def test_an_explicit_list_wins_over_the_home_country_seed(row):
    # Wanting Spanish music says nothing about being Spanish, so once the user
    # has chosen, `homeCountry` must stop influencing the list.
    await store.put_content_prefs(
        "u2", genres=[], teams=[], country=None,
        home_country="BR", music_countries=["ES", "MX"],
    )
    prefs = await store.get_content_prefs("u2")
    assert prefs["musicCountries"] == ["ES", "MX"]
    assert prefs["homeCountry"] == "BR"


# ── the merge ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_genres_only_save_does_not_wipe_the_countries(row):
    """THE REGRESSION THIS FILE EXISTS FOR.

    `put_content_prefs` overwrites the whole row. A caller that forgets to
    pre-merge deletes a setting the user chose on a different screen, with no
    error anywhere — they simply find their countries gone one day.
    """
    await store.put_content_prefs(
        "u3", genres=["rock"], teams=[], country=None,
        music_countries=["BR", "ES"],
    )
    current = await store.get_content_prefs("u3")

    # Simulate the router's merge for a PUT carrying ONLY `genres`.
    await store.put_content_prefs(
        "u3",
        genres=["jazz"],
        teams=current["teams"],
        country=current["country"],
        music_genres=current["musicGenres"],
        music_artists=current["musicArtists"],
        music_language=current["musicLanguage"],
        home_country=current["homeCountry"],
        music_countries=current["musicCountries"],
        show_adult=current["showAdult"],
    )

    after = await store.get_content_prefs("u3")
    assert after["genres"] == ["jazz"]
    assert after["musicCountries"] == ["BR", "ES"], "a genres save wiped the countries"


@pytest.mark.asyncio
async def test_countries_can_be_cleared_deliberately(row):
    # Distinct from the case above: an EXPLICIT empty list must actually clear,
    # or a user can never undo their choice.
    await store.put_content_prefs(
        "u4", genres=[], teams=[], country=None, music_countries=["BR"],
    )
    await store.put_content_prefs(
        "u4", genres=[], teams=[], country=None, music_countries=[],
    )
    assert (await store.get_content_prefs("u4"))["musicCountries"] == []
