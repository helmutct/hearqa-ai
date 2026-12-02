

# ── The row must be about the song that was asked for ────────────────────────
#
# Every other guard here checks the ARTIST. Nothing checked the TITLE, so
# LRCLIB's fuzzy search could answer with an unrelated song and the stage
# rendered its words full-screen with nothing to say it was a guess. A room
# singing along to a different song's lyrics is worse than a room with none:
# the second is an honest empty stage, the first looks broken.


def test_a_row_about_a_different_song_is_refused():
    from hearqa_ai.home.providers.lrclib import _title_plausible

    # Measured against the live index — these are the real top rows.
    assert not _title_plausible("Ana-1", "Ana Baashaak 1 Live")
    assert not _title_plausible("zzz 9", "Nocturne No. 1 in B-Flat Minor")
    assert not _title_plausible("Bea-1", "Move Slowly (feat. Bea Anubis)")


def test_real_titles_are_never_refused():
    from hearqa_ai.home.providers.lrclib import _title_plausible

    # Containment carries every real case, which is why the numeric threshold
    # only ever judges rows sharing NO substring with the request.
    assert _title_plausible("Creep", "radiohead  creep")
    assert _title_plausible("Africa", "Map of Africa")
    assert _title_plausible("Bohemian Rhapsody", "Bohemian Rhapsody - Queen")
    # Messy YouTube titles, which are the common karaoke case.
    assert _title_plausible("CREEP - Radiohead (HD Karaoke)", "Creep")
    assert _title_plausible("Queen - Bohemian Rhapsody (Karaoke Version)", "Bohemian Rhapsody")
    # Accents and punctuation must not decide it.
    assert _title_plausible("Evidencias", "Evidências")
    assert _title_plausible("Ouro de Tolo", "Ouro De Tolo")


def test_an_unknown_title_never_invents_a_refusal():
    from hearqa_ai.home.providers.lrclib import _title_plausible

    # Nothing to compare is not evidence of a mismatch. The artist gate and the
    # ladder above are still in force; this must not add a second veto.
    assert _title_plausible("", "Creep")
    assert _title_plausible("Creep", "")
