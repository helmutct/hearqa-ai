"""User-level memory (Layer 1).

Two Python-owned rows per user (no other service writes them, so
``put_item`` is fine):

  PK=USER#{sub}, SK=MEMORY   — the facts/pending text (read EVERY chat
                               turn, so kept lean).
  PK=USER#{sub}, SK=MEMVEC   — a best-effort score sidecar: a single
                               JSON blob {factId: [256-d vector]} loaded
                               ONLY when there are enough facts to rank
                               (so small users pay no extra per-turn
                               read). A missing vector scores 0.0; a
                               stale vector for a deleted fact is never
                               read. ``MEMORY`` is the source of truth
                               for which facts exist — no atomicity
                               needed between the two rows.

Each row is small (≪ DDB 400 KB cap) so we read + rewrite the whole
thing per mutation — keeps the consistency model simple. Facts are
embedded at write time (Titan v2, 256-d) so retrieval can inject only
the facts relevant to the current turn instead of dumping all of them.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from hearqa_ai.config import get_settings
from hearqa_ai.embed.agent import embed_batch, embed_one
from hearqa_ai.logging_config import get_logger
from hearqa_ai.shared.dynamodb import get_item, put_item

log = get_logger(__name__)

MemoryCategory = Literal["career", "study", "preferences", "hardware", "other"]


class MemoryFact(BaseModel):
    id: str
    text: str
    category: MemoryCategory
    source: Literal["auto", "manual"]
    sourceChatId: str | None = None
    createdAt: datetime
    confirmedAt: datetime


class PendingFact(BaseModel):
    id: str
    text: str
    category: MemoryCategory
    sourceChatId: str


class MemoryState(BaseModel):
    enabled: bool = True
    facts: list[MemoryFact] = Field(default_factory=list)
    pending: list[PendingFact] = Field(default_factory=list)


def _now() -> datetime:
    return datetime.now(UTC)


def _serialise_dt(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _parse_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    raise ValueError(f"unexpected datetime value: {value!r}")


def _user_pk(user_sub: str) -> str:
    return f"USER#{user_sub}"


_MEMORY_SK = "MEMORY"
_MEMVEC_SK = "MEMVEC"

# Dimensionality of the fact vectors. 256 is the smallest Titan v2
# size — ample recall for ≤200 short facts and ¼ the storage/parse cost
# of 1024. Pinned: the query embed at retrieval time uses the same
# value, and a MEMVEC blob written at a different dim is discarded
# (forces a clean re-backfill) rather than silently truncate-compared.
MEMORY_EMBED_DIM = 256

# Facts beyond this count are ranked by relevance to the current turn
# (see chats/router._load_user_memory_block); at/under it we inject all
# facts with NO embed call, preserving the cheap common case.
TOP_K_FACTS = 12

# Soft ceiling (was a hard raise at 50). At the cap a new fact evicts
# the oldest auto-extracted fact; manual facts are never auto-evicted.
SOFT_CAP = 200

# A new fact whose vector is this close to an existing fact's vector is
# treated as a restatement → update-in-place instead of appending.
# (Contradiction-based supersession — "junior dev" → "senior dev", which
# are NOT near-duplicates by cosine — is left to memory/extractor.py.)
DEDUP_COSINE_THRESHOLD = 0.92

# Guards against firing redundant backfills for the same user while one
# is already in flight. Best-effort (check-then-add isn't atomic across
# awaits, but a duplicate backfill is idempotent and harmless).
_BACKFILL_INFLIGHT: set[str] = set()


def cosine_unit(a: list[float], b: list[float]) -> float:
    """Dot product == cosine for L2-normalised vectors (Titan is invoked
    with ``normalize=True``). Defensive on dimension mismatch — returns
    0.0 rather than raising if a legacy blob stored a different-dim
    vector, so ranking degrades to "irrelevant" instead of crashing."""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    return sum(a[i] * b[i] for i in range(n))


def _state_from_row(row: dict) -> MemoryState:
    facts = []
    for f in row.get("facts") or []:
        facts.append(
            MemoryFact(
                id=f["id"],
                text=f["text"],
                category=f.get("category", "other"),
                source=f.get("source", "manual"),
                sourceChatId=f.get("sourceChatId"),
                createdAt=_parse_dt(f["createdAt"]),
                confirmedAt=_parse_dt(f["confirmedAt"]),
            ),
        )
    pending = [
        PendingFact(
            id=p["id"],
            text=p["text"],
            category=p.get("category", "other"),
            sourceChatId=p["sourceChatId"],
        )
        for p in (row.get("pending") or [])
    ]
    return MemoryState(
        enabled=bool(row.get("enabled", True)),
        facts=facts,
        pending=pending,
    )


def _state_to_attributes(state: MemoryState) -> dict:
    return {
        "enabled": state.enabled,
        "facts": [
            {
                "id": f.id,
                "text": f.text,
                "category": f.category,
                "source": f.source,
                "sourceChatId": f.sourceChatId,
                "createdAt": _serialise_dt(f.createdAt),
                "confirmedAt": _serialise_dt(f.confirmedAt),
            }
            for f in state.facts
        ],
        "pending": [
            {
                "id": p.id,
                "text": p.text,
                "category": p.category,
                "sourceChatId": p.sourceChatId,
            }
            for p in state.pending
        ],
        "lastExtractionAt": _serialise_dt(_now()),
    }


class UserMemoryStore:
    async def _load(self, user_sub: str) -> MemoryState:
        row = await get_item(_user_pk(user_sub), _MEMORY_SK)
        return _state_from_row(row) if row else MemoryState()

    async def _save(self, user_sub: str, state: MemoryState) -> None:
        await put_item(_user_pk(user_sub), _MEMORY_SK, _state_to_attributes(state))

    async def _load_vectors(self, user_sub: str) -> dict[str, list[float]]:
        """The {factId: vector} blob, or {} when absent / written at a
        different dim (a dim mismatch forces a clean re-backfill rather
        than an incoherent cross-dim cosine)."""
        row = await get_item(_user_pk(user_sub), _MEMVEC_SK)
        if not row or int(row.get("dim") or 0) != MEMORY_EMBED_DIM:
            return {}
        try:
            parsed = json.loads(row.get("vectors") or "{}")
        except (json.JSONDecodeError, TypeError):
            return {}
        return {k: [float(x) for x in v] for k, v in parsed.items() if v}

    async def _save_vectors(
        self, user_sub: str, vectors: dict[str, list[float]],
    ) -> None:
        # JSON string, not list[Decimal] — we always read the blob whole
        # and rank in Python, so a string is one dumps/loads with no
        # per-element Decimal marshalling and sidesteps the boto3
        # float-rejection trap.
        await put_item(
            _user_pk(user_sub),
            _MEMVEC_SK,
            {
                "dim": MEMORY_EMBED_DIM,
                "model": get_settings().bedrock_embed_model_id,
                "vectors": json.dumps(vectors),
                "updatedAt": _serialise_dt(_now()),
            },
        )

    async def get_vectors(self, user_sub: str) -> dict[str, list[float]]:
        """Public read of the fact-vector sidecar (for retrieval ranking)."""
        return await self._load_vectors(user_sub)

    async def _embed_fact(self, text: str) -> list[float] | None:
        """Best-effort fact embedding. Never raises — a write must not
        fail because Bedrock hiccuped; the fact is just un-rankable until
        the next backfill."""
        try:
            vec, _ = await embed_one(text, dimensions=MEMORY_EMBED_DIM)
            return vec
        except Exception:
            log.warning("memory_embed_failed", exc_info=True)
            return None

    async def backfill_vectors(self, user_sub: str) -> None:
        """Embed every fact missing a vector and (re)write MEMVEC. Used as
        a fire-and-forget recovery for users whose facts predate the
        sidecar. Idempotent; guarded against concurrent runs."""
        if user_sub in _BACKFILL_INFLIGHT:
            return
        _BACKFILL_INFLIGHT.add(user_sub)
        try:
            state = await self._load(user_sub)
            if not state.facts:
                return
            vectors = await self._load_vectors(user_sub)
            missing = [f for f in state.facts if f.id not in vectors]
            if not missing:
                return
            embedded, _ = await embed_batch(
                [f.text for f in missing], dimensions=MEMORY_EMBED_DIM,
            )
            for fact, vec in zip(missing, embedded):
                vectors[fact.id] = vec
            await self._save_vectors(user_sub, vectors)
            log.info(
                "memory_vectors_backfilled",
                user_sub=user_sub, count=len(missing),
            )
        except Exception:
            log.warning("memory_backfill_failed", user_sub=user_sub, exc_info=True)
        finally:
            _BACKFILL_INFLIGHT.discard(user_sub)

    async def get(self, user_sub: str) -> MemoryState:
        return await self._load(user_sub)

    async def add_fact(
        self,
        user_sub: str,
        text: str,
        category: MemoryCategory,
        source: Literal["auto", "manual"] = "manual",
        source_chat_id: str | None = None,
    ) -> MemoryFact:
        state = await self._load(user_sub)
        vec = await self._embed_fact(text)
        vectors = await self._load_vectors(user_sub) if vec is not None else {}

        # Restatement → update-in-place instead of appending a near-duplicate.
        if vec is not None:
            for i, existing in enumerate(state.facts):
                ev = vectors.get(existing.id)
                if ev and cosine_unit(vec, ev) > DEDUP_COSINE_THRESHOLD:
                    data = existing.model_dump()
                    data["text"] = text
                    data["confirmedAt"] = _now()
                    updated = MemoryFact(**data)
                    state.facts[i] = updated
                    vectors[updated.id] = vec
                    await self._save(user_sub, state)
                    await self._save_vectors(user_sub, vectors)
                    log.info("memory_fact_deduped", user_sub=user_sub, fact_id=updated.id)
                    return updated

        # Soft cap: evict the oldest AUTO fact rather than raising. Manual
        # facts are never auto-evicted (if all 200 are manual, that's a
        # pathological case worth surfacing).
        if len(state.facts) >= SOFT_CAP:
            auto = [(i, f) for i, f in enumerate(state.facts) if f.source == "auto"]
            if not auto:
                raise ValueError("memory at cap; prune existing facts before adding more")
            victim_i, victim = min(auto, key=lambda t: t[1].createdAt)
            state.facts.pop(victim_i)
            vectors.pop(victim.id, None)
            log.info("memory_soft_cap_evicted", user_sub=user_sub, fact_id=victim.id)

        now = _now()
        fact = MemoryFact(
            id=f"fact_{uuid.uuid4().hex[:12]}",
            text=text,
            category=category,
            source=source,
            sourceChatId=source_chat_id,
            createdAt=now,
            confirmedAt=now,
        )
        state.facts.append(fact)
        await self._save(user_sub, state)
        if vec is not None:
            vectors[fact.id] = vec
            await self._save_vectors(user_sub, vectors)
        return fact

    async def update_fact(
        self,
        user_sub: str,
        fact_id: str,
        *,
        text: str | None = None,
        category: MemoryCategory | None = None,
    ) -> MemoryFact | None:
        state = await self._load(user_sub)
        for i, fact in enumerate(state.facts):
            if fact.id == fact_id:
                data = fact.model_dump()
                if text is not None:
                    data["text"] = text
                if category is not None:
                    data["category"] = category
                updated = MemoryFact(**data)
                state.facts[i] = updated
                await self._save(user_sub, state)
                # Re-embed when the text changed so ranking stays accurate;
                # drop the stale vector on embed failure rather than keep it.
                if text is not None:
                    vectors = await self._load_vectors(user_sub)
                    vec = await self._embed_fact(updated.text)
                    if vec is not None:
                        vectors[updated.id] = vec
                    else:
                        vectors.pop(updated.id, None)
                    await self._save_vectors(user_sub, vectors)
                return updated
        return None

    async def delete_fact(self, user_sub: str, fact_id: str) -> bool:
        state = await self._load(user_sub)
        before = len(state.facts)
        state.facts = [f for f in state.facts if f.id != fact_id]
        if len(state.facts) < before:
            await self._save(user_sub, state)
            vectors = await self._load_vectors(user_sub)
            if vectors.pop(fact_id, None) is not None:
                await self._save_vectors(user_sub, vectors)
            return True
        return False

    async def set_enabled(self, user_sub: str, enabled: bool) -> MemoryState:
        state = await self._load(user_sub)
        state.enabled = enabled
        await self._save(user_sub, state)
        return state

    async def add_pending(self, user_sub: str, pending: PendingFact) -> None:
        state = await self._load(user_sub)
        state.pending.append(pending)
        await self._save(user_sub, state)

    async def confirm_pending(self, user_sub: str, pending_id: str) -> MemoryFact | None:
        state = await self._load(user_sub)
        for i, pending in enumerate(state.pending):
            if pending.id == pending_id:
                fact = await self.add_fact(
                    user_sub,
                    pending.text,
                    pending.category,
                    source="auto",
                    source_chat_id=pending.sourceChatId,
                )
                # Re-load so we don't clobber the add_fact write above.
                state = await self._load(user_sub)
                state.pending = [p for p in state.pending if p.id != pending_id]
                await self._save(user_sub, state)
                return fact
        return None

    async def reject_pending(self, user_sub: str, pending_id: str) -> bool:
        state = await self._load(user_sub)
        before = len(state.pending)
        state.pending = [p for p in state.pending if p.id != pending_id]
        if len(state.pending) < before:
            await self._save(user_sub, state)
            return True
        return False


_store = UserMemoryStore()


def get_store() -> UserMemoryStore:
    return _store
