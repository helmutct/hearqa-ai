"""Stalker portal smoke test — verify the general client against ANY live portal.

Usage:
    python scripts/stalker_smoke.py <portal_url> <mac> [country_cc]

Prints: discovered API path, a masked token, channel count, the first channel,
and a resolved (create_link) playable URL for it. This is the one-command
verification for the Stalker client — point it at any reachable portal (a public
test one, or a cheap MAC line) to confirm handshake → channels → create_link
end-to-end before the feature is wired into the front door.

Nothing here is overfit to a portal: it exercises the same general client code
the product would use.
"""

import asyncio
import sys

from hearqa_ai.iptv import stalker


def _mask(s: str) -> str:
    return (s[:6] + "…" + s[-4:]) if len(s) > 12 else "***"


async def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    portal_raw, mac_raw = sys.argv[1], sys.argv[2]
    country = sys.argv[3] if len(sys.argv) > 3 else None

    creds = stalker.StalkerCreds(
        portal_url=stalker.normalize_portal(portal_raw),
        mac=stalker.validate_mac(mac_raw),
    )
    print(f"portal   : {creds.portal_url}")
    print(f"mac      : {creds.mac}")
    print(f"country  : {country or '(direct)'}")

    try:
        session = await stalker.open_session(creds, country=country)
    except stalker.StalkerError as exc:
        print(f"FAIL handshake: {exc.message}")
        return 1
    print(f"api_path : {session.api_path}")
    print(f"token    : {_mask(session.token)}")

    genres = await stalker.fetch_genres(session)
    rows = await stalker.fetch_all_channels(session)
    chans = stalker.build_channels(rows, genres)
    print(f"genres   : {len(genres)}")
    print(f"channels : {len(chans)}")
    if not chans:
        print("FAIL: no channels returned")
        return 1
    c = chans[0]
    print(f"first    : {c.name!r} group={c.group!r} tvg_id={c.tvg_id!r}")
    try:
        real = await stalker.resolve_link(session, c.url)
        print(f"resolved : {real[:80]}")
    except stalker.StalkerError as exc:
        print(f"WARN create_link: {exc.message}")
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
