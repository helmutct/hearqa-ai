"""Stalker client conformance harness — verify the REAL client against a MATRIX
of faithful mock portals, with no real portal needed.

Why this exists: a bought MAC line tests ONE portal build (overfit); public
portals are dead/blocked from our datacenter. This instead runs our actual
``iptv/stalker.py`` client over real HTTP against a local mock that emulates the
*spread* of real-world Stalker/Ministra builds and their quirks:

  - endpoint convention differs (portal.php vs server/load.php vs stalker_portal/)
  - some gate the channel list behind get_profile (must auth first)
  - some don't implement get_all_channels → paginated get_ordered_list
  - field names vary (xmltv_id vs epg_id, tv_genre_id vs genre_id)
  - create_link prefixes vary (ffmpeg / auto / none) + alternate cmds[] sources
  - expired account → empty list; wrong MAC → no token; Cloudflare edge → 403

Each scenario asserts an EXPECTED outcome, so this both proves the client is
robust across real builds AND regresses it. Run:

    uv run python scripts/stalker_conformance.py

Exit 0 = all scenarios pass.
"""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from hearqa_ai.iptv import stalker

# --- Faithful portal "flavors" -------------------------------------------------

_GENRES = [{"id": "1", "title": "Sports"}, {"id": "2", "title": "News"}]


def _channels(flavor: dict, n: int = 24) -> list[dict]:
    out = []
    for i in range(1, n + 1):
        ch = {
            "id": str(i),
            "name": f"Channel {i}",
            "number": str(i),
            "cmd": flavor["prefix"] + f"http://origin.local/ch/{i}_",
            "logo": f"logo{i}.png",
        }
        ch[flavor["epg_field"]] = f"epg{i}"
        ch[flavor["genre_field"]] = "1" if i % 2 else "2"
        if flavor["alt_cmds"]:
            ch["cmds"] = [
                {"url": flavor["prefix"] + f"http://origin.local/ch/{i}_"},
                {"url": flavor["prefix"] + f"http://backup.local/ch/{i}_"},
            ]
        out.append(ch)
    return out


FLAVORS: dict[str, dict] = {
    "classic_portalphp": {
        "paths": {"/portal.php"}, "profile_gated": False, "list_mode": "all",
        "epg_field": "xmltv_id", "genre_field": "tv_genre_id", "prefix": "ffmpeg ",
        "alt_cmds": False, "edge_block": False, "give_token": True,
        "expect": ("ok", 24),
    },
    "loadphp_profile_gated": {
        "paths": {"/server/load.php"}, "profile_gated": True, "list_mode": "all",
        "epg_field": "epg_id", "genre_field": "genre_id", "prefix": "auto ",
        "alt_cmds": True, "edge_block": False, "give_token": True,
        "expect": ("ok", 24),
    },
    "stalker_portal_paginated": {
        "paths": {"/stalker_portal/server/load.php"}, "profile_gated": False,
        "list_mode": "paginated", "epg_field": "xmltv_id", "genre_field": "tv_genre_id",
        "prefix": "", "alt_cmds": False, "edge_block": False, "give_token": True,
        "expect": ("ok", 24),
    },
    "expired_account": {
        "paths": {"/portal.php"}, "profile_gated": False, "list_mode": "empty",
        "epg_field": "xmltv_id", "genre_field": "tv_genre_id", "prefix": "ffmpeg ",
        "alt_cmds": False, "edge_block": False, "give_token": True,
        "expect": ("ok", 0),
    },
    "wrong_mac_no_token": {
        "paths": {"/portal.php"}, "profile_gated": False, "list_mode": "all",
        "epg_field": "xmltv_id", "genre_field": "tv_genre_id", "prefix": "ffmpeg ",
        "alt_cmds": False, "edge_block": False, "give_token": False,
        "expect": ("error", None),
    },
    "cloudflare_edge_block": {
        "paths": {"/portal.php"}, "profile_gated": False, "list_mode": "all",
        "epg_field": "xmltv_id", "genre_field": "tv_genre_id", "prefix": "ffmpeg ",
        "alt_cmds": False, "edge_block": True, "give_token": True,
        "expect": ("error", None),
    },
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def _json(self, obj, status=200, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _raw(self, status, headers=None, body=b""):
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        fl = self.server.flavor  # type: ignore[attr-defined]
        st = self.server.state  # type: ignore[attr-defined]
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        action = (q.get("action") or [""])[0]
        typ = (q.get("type") or [""])[0]

        # Cloudflare-class edge block (datacenter IP) — before anything else.
        if fl["edge_block"]:
            return self._raw(403, {"Server": "cloudflare", "CF-RAY": "test"}, b"blocked")

        # Faithful header checks every real portal enforces.
        ua = self.headers.get("User-Agent", "")
        cookie = self.headers.get("Cookie", "")
        if "MAG" not in ua or "mac=" not in cookie:
            return self._raw(401, body=b"bad stb")

        if u.path not in fl["paths"]:
            return self._raw(404, body=b"not found")

        # Handshake — issue (or withhold) a token.
        if action == "handshake":
            if not fl["give_token"]:
                return self._json({"js": {"random": "x"}})  # no token → auth fail
            tok = "TOK" + str(len(st["tokens"]) + 1).zfill(4) + "abcdef"
            st["tokens"].add(tok)
            return self._json({"js": {"token": tok, "random": "abc123"}})

        # All other calls require a valid Bearer token.
        auth = self.headers.get("Authorization", "")
        tok = auth[7:] if auth.startswith("Bearer ") else ""
        if tok not in st["tokens"]:
            return self._raw(401, body=b"no token")

        if action == "get_profile":
            st["profiled"].add(tok)
            return self._json({"js": {"id": "1", "name": "Box", "phone": ""}})

        if action == "get_genres":
            return self._json({"js": _GENRES})

        # Channel-list calls — honor profile gating.
        if fl["profile_gated"] and tok not in st["profiled"]:
            return self._json({"js": ""})  # portal withholds list until profiled

        if action == "get_all_channels":
            if fl["list_mode"] == "all":
                return self._json({"js": {"data": _channels(fl)}})
            return self._json({"js": {"data": []}})  # paginated/empty builds

        if action == "get_ordered_list":
            if fl["list_mode"] != "paginated":
                return self._json({"js": {"data": [], "total_items": 0}})
            allch = _channels(fl)
            per = 10
            p = int((q.get("p") or ["1"])[0])
            page = allch[(p - 1) * per : p * per]
            return self._json({"js": {"data": page, "total_items": len(allch),
                                      "max_page_items": per}})

        if action == "create_link":
            cmd = unquote((q.get("cmd") or [""])[0])
            tail = cmd.rsplit("/", 1)[-1]
            return self._json({"js": {"cmd": fl["prefix"] + f"http://edge.local/play/{tail}?t=xyz"}})

        return self._json({"js": {}})


def _serve(flavor: dict) -> tuple[ThreadingHTTPServer, int]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.flavor = flavor  # type: ignore[attr-defined]
    srv.state = {"tokens": set(), "profiled": set()}  # type: ignore[attr-defined]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


async def _run_one(name: str, flavor: dict) -> tuple[bool, str]:
    srv, port = _serve(flavor)
    try:
        creds = stalker.StalkerCreds(portal_url=f"http://127.0.0.1:{port}", mac="00:1A:79:AA:BB:CC")
        exp_kind, exp_n = flavor["expect"]
        try:
            session = await stalker.open_session(creds)
            genres = await stalker.fetch_genres(session)
            rows = await stalker.fetch_all_channels(session)
            chans = stalker.build_channels(rows, genres)
        except stalker.StalkerError as exc:
            if exp_kind == "error":
                return True, f"correctly errored: {exc.message}"
            return False, f"unexpected error: {exc.message}"
        if exp_kind == "error":
            return False, f"expected an error, got {len(chans)} channels"
        if len(chans) != exp_n:
            return False, f"expected {exp_n} channels, got {len(chans)}"
        # Deeper assertions on a populated build.
        detail = ""
        if chans:
            c = chans[0]
            if not c.tvg_id:
                return False, "EPG id (xmltv_id/epg_id) not mapped"
            if flavor["alt_cmds"] and not c.alt_urls:
                return False, "cmds[] alternate sources not captured"
            try:
                real = await stalker.resolve_link(session, c.url)
            except stalker.StalkerError as exc:
                return False, f"create_link failed: {exc.message}"
            if "://" not in real or real.startswith(("ffmpeg", "auto")):
                return False, f"create_link not cleanly resolved: {real!r}"
            detail = f"ch={len(chans)} tvg={c.tvg_id} alts={len(c.alt_urls)} link={real[:40]}"
        return True, detail or f"ch={len(chans)} (empty account handled)"
    finally:
        srv.shutdown()


async def main() -> int:
    print("Stalker client conformance — real client vs mock portal matrix\n")
    results = []
    for name, flavor in FLAVORS.items():
        ok, detail = await _run_one(name, flavor)
        results.append(ok)
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {name:28s} {detail}")
    n_ok = sum(results)
    print(f"\n{n_ok}/{len(results)} scenarios passed")
    return 0 if n_ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
