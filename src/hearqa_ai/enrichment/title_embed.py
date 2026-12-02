"""Content embedding for a TitleEnrichment (Wave 3, phase 1).

The per-title vector that powers CONTENT-BASED recommendations: a user's taste
vector is the mean of the titles they actually watched, and candidates rank by
cosine to it. Reuses Titan Embed v2 at 256-d — no new model, no new infra, $0
idle. Best-effort everywhere: a title with no embed simply contributes no
similarity signal (the deterministic genre/rating scorer still applies).

The vector lives on a global ``TITLE#{tmdbId} / SK=EMBED`` row, stored as a JSON
string (not list[Decimal]) so it round-trips with one ``json.loads`` and dodges
the boto3 float→Decimal trap — same discipline as the rest of the enrichment
store. ``textHash`` makes the write idempotent and triggers a re-embed only when
the underlying enrichment text actually changes.
"""

from __future__ import annotations

import hashlib
import json
import time

from hearqa_ai.config import get_settings
from hearqa_ai.embed.agent import embed_one
from hearqa_ai.enrichment.schemas import TitleEnrichment
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# 256-d (Titan v2 supports 256/512/1024). Ample recall for ranking a single
# user's ≤40-candidate owned shortlist, at ¼ the storage/parse cost of 1024.
# MUST match the dim the taste vector + query are built at (iptv/recommend.py).
EMBED_DIMS = 256
_MAX_TEXT_CHARS = 2000  # headroom for the cinematic-profile block on top of the synopsis


def build_embed_text(enr: TitleEnrichment, profile_text: str = "") -> str:
    """The semantic fingerprint of a title: what it IS (title/overview) + its CINEMATIC
    PROFILE (movement/mood/style — the layer broad genres miss; passed in as `profile_text`
    rendered by cinematic_profile) + how it's categorised (genres/keywords) + WHEN/BY WHOM
    it was made (era + director) + its hook (tagline). The overview drives thematic nuance;
    genres/keywords the category; era + director + the profile cluster a title with its
    cinematic MOVEMENT/period — so a 1970s erotic drama lands near other 70s erotic dramas
    (Brazilian pornochanchada, Italian commedia sexy, Japanese Roman Porno…) even when the
    only genre tag is the coarse "Drama". General cinema signals, not a special-case for any
    title, movement, country, or language. `profile_text` is a string (kept dependency-light
    so this stays a low-level module — the orchestrator renders + passes it)."""
    parts: list[str] = [enr.title]
    if enr.original_title and enr.original_title != enr.title:
        parts.append(enr.original_title)
    if enr.overview:
        parts.append(enr.overview)
    # Cinematic profile FIRST after the synopsis — the movement/mood/style layer is the
    # highest-signal descriptor for "same kind of film", so keep it clear of truncation.
    if profile_text and profile_text.strip():
        parts.append(profile_text.strip())
    if enr.genres:
        parts.append("Genres: " + ", ".join(enr.genres))
    if enr.keywords:
        parts.append("Keywords: " + ", ".join(enr.keywords[:12]))
    # Era as a DECADE word ("1970s") — a semantic token the embedder clusters on far better
    # than a bare year, and it bridges the 70s/80s-tendency span better than an exact year.
    if enr.year and str(enr.year)[:4].isdigit():
        parts.append(f"Era: {(int(str(enr.year)[:4]) // 10) * 10}s")
    if enr.director:
        parts.append("Directed by " + enr.director)
    if enr.tagline:
        parts.append(enr.tagline)
    return ". ".join(p.strip() for p in parts if p and p.strip())[:_MAX_TEXT_CHARS]


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def embed_vector(text: str, th: str) -> dict | None:
    """Embed a prepared text into the EMBED attribute dict (or None on failure). Pure: no
    store, no profile fetch — the orchestrator (service.ensure_title_embed) resolves the
    profile, builds the text, does the idempotency check, and writes. Never raises."""
    if not text:
        return None
    try:
        vec, _ = await embed_one(text, dimensions=EMBED_DIMS, normalize=True)
    except Exception:
        log.warning("title_embed_failed", exc_info=True)
        return None
    return {
        "vec": json.dumps(vec),
        "dims": EMBED_DIMS,
        "modelId": get_settings().bedrock_embed_model_id,
        "builtAt": int(time.time()),
        "textHash": th,
    }


__all__ = ["EMBED_DIMS", "build_embed_text", "embed_vector", "text_hash"]
