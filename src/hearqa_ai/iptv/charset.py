"""Robust charset decoding for IPTV feeds (M3U + XMLTV).

Real-world feeds — especially BR/PT/ES/FR — are routinely **latin-1 / cp1252 but
mislabeled as UTF-8** (or carry a wrong/absent ``<?xml encoding>``). Decoding such
a feed as strict UTF-8 with ``errors="replace"`` turns every accented character
into ``?``/``�``. This module recovers the real encoding so "Crítico" stays
"Crítico", not "Cr�tico".

Order of trust: a clean strict-UTF-8 decode (almost always correct when it
succeeds) → a charset hint from the HTTP ``Content-Type`` → ``charset_normalizer``
detection → latin-1 as a lossless last resort. Never raises.

Caveat: a feed whose bytes ALREADY contain ``U+FFFD`` was corrupted upstream
before we fetched it — that data is gone and no decoder can bring it back.
"""

from __future__ import annotations

import re

# Matches the encoding= in an XML declaration so we can normalize it to utf-8.
_XML_DECL_ENC = re.compile(rb"""(<\?xml[^>]*?encoding=)(["'])(.*?)\2""", re.IGNORECASE)


def decode_feed(raw: bytes, declared: str | None = None) -> str:
    """Best-effort decode of feed bytes to clean unicode. Never raises.

    Order matters: a strict UTF-8 decode is authoritative when it succeeds (covers
    the vast majority of feeds, incl. all Asian-script feeds which are always
    UTF-8). When it fails the feed is non-UTF-8 — for this app's audience that is
    almost always Western **cp1252/latin-1**, so we honor an explicitly declared
    charset, then try **cp1252** (correct for BR/PT/ES/FR/DE accents + smart
    quotes). `charset_normalizer` is only a fallback for genuinely non-Western
    bytes — it is UNRELIABLE on Western latin-1 (observed mis-guessing cp1257/Baltic
    on a real Portuguese feed), so it must NOT come before cp1252."""
    if not raw:
        return ""
    if raw[:3] == b"\xef\xbb\xbf":            # UTF-8 BOM
        return raw[3:].decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")            # strict — authoritative when it succeeds
    except UnicodeDecodeError:
        pass
    if declared and declared.lower().replace("_", "-") not in ("utf-8", "utf8", "us-ascii", "ascii"):
        try:
            return raw.decode(declared)       # an explicit NON-utf-8 declaration is trusted
        except (UnicodeDecodeError, LookupError):
            pass
    try:
        return raw.decode("cp1252")           # the dominant mislabeled-Western case
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(raw).best()
        if best is not None:
            return str(best)                  # non-Western fallback only
    except Exception:
        pass
    return raw.decode("latin-1", errors="replace")  # latin-1 maps every byte, lossless


_XML_DECL_ENC_TEXT = re.compile(r"""<\?xml[^>]*?encoding=["']([\w-]+)["']""", re.IGNORECASE)


def fold_text(s: str) -> str:
    """Accent-insensitive, lowercase comparison key (mirrors the TV client's
    ``lib/text.ts``). NFKD + drop combining marks so a no-accent query like
    "caze"/"sao" matches "Cazé"/"São". Unicode-safe (keeps non-Latin letters)."""
    import unicodedata
    decomposed = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn").lower()


def xml_to_utf8(raw: bytes) -> bytes:
    """Decode an XMLTV feed to clean unicode, then re-emit as UTF-8 bytes with the
    XML declaration's encoding normalized to ``utf-8``. The streaming parser
    (ElementTree.iterparse) trusts the declaration, so without this normalization
    it would re-misinterpret our now-UTF-8 bytes using the feed's old (wrong)
    declared encoding. Returns bytes so streaming/constant-memory parsing is kept.
    """
    # Honor the feed's OWN declared encoding (authoritative for that file) — read it
    # from the first chunk via latin-1 (lossless) so we don't fail before we know it.
    head = raw[:200].decode("latin-1", errors="replace")
    m = _XML_DECL_ENC_TEXT.search(head)
    out = decode_feed(raw, m.group(1) if m else None).encode("utf-8")
    return _XML_DECL_ENC.sub(rb"\g<1>\g<2>utf-8\g<2>", out, count=1)
