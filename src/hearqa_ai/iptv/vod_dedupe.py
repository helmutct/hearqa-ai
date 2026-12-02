"""Collapse duplicate VOD entries into one card + selectable VERSIONS.

IPTV providers list the same movie several times — "2067", "2067 LEG", "2067 4K"
— which are NOT junk: they're subtitled/dubbed/quality variants (a real choice),
or plain fallback copies. Best practice (Netflix/Plex/Jellyfin): show ONE card,
keep the variants as selectable versions behind it, and fall back across them on
playback failure.

So this groups by core name (``dedupe_key``) into one representative item that
carries a ``versions`` list ``[{play_id, ext, label}]``. ``label`` ("Subtitled",
"4K", …) is empty for an indistinguishable duplicate, so the UI only offers a
chooser when there's a genuine choice. Identity (a resolved tmdb_id) is the
universal collapse key; this name-based pass is the listing-time best-effort that
the tmdb_id layer backstops — so it works for any source, not one provider.
"""

from __future__ import annotations

from hearqa_ai.enrichment.normalize import dedupe_key, version_label


def _version(item: dict) -> dict:
    return {
        "play_id": str(item.get("id") or ""),
        "ext": item.get("ext"),
        "label": version_label(str(item.get("name") or "")),
    }


def dedupe_vod_items(items: list[dict]) -> list[dict]:
    """One item per distinct work, in first-seen order, each carrying its
    ``versions``. Entries with an empty key (no usable name) pass through
    untouched so nothing is lost."""
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    passthrough: list[dict] = []
    for it in items:
        key = dedupe_key(str(it.get("name") or ""))
        if not key:
            passthrough.append(it)
            continue
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(it)

    out: list[dict] = []
    for key in order:
        group = groups[key]
        # Primary = the cleanest entry (no distinguishing tag) if one exists, else
        # the shortest name — the most "canonical" copy to represent the card.
        primary = min(
            group,
            key=lambda it: (1 if version_label(str(it.get("name") or "")) else 0,
                            len(str(it.get("name") or ""))),
        )
        versions = [_version(primary)] + [_version(it) for it in group if it is not primary]
        card = dict(primary)
        # Only attach versions when there's an actual duplicate to choose/fall back
        # to — a singleton stays a plain card.
        card["versions"] = versions if len(versions) > 1 else []
        out.append(card)
    out.extend(passthrough)
    return out


__all__ = ["dedupe_vod_items"]
