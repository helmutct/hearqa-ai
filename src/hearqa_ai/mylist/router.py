"""My List endpoints — /v1/mylist. Account-synced watch-later list.

GET    /v1/mylist            → the user's saved titles, newest first
PUT    /v1/mylist            → save a title (upsert), returns the stored item
DELETE /v1/mylist/{item_id}  → unsave a title

Auth via the shared get_user_sub dependency (returns the CANONICAL sub), so the
list is the same across the TV and phone for one account.
"""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends

from hearqa_ai.chats.router import get_user_sub
from hearqa_ai.enrichment.service import enrich
from hearqa_ai.logging_config import get_logger
from hearqa_ai.mylist import store
from hearqa_ai.mylist.schemas import AddMyListRequest, MyListItem, MyListResponse

log = get_logger(__name__)

router = APIRouter(prefix="/v1/mylist", tags=["mylist"])


async def _ensure_enriched(user_sub: str, item_id: str, req: AddMyListRequest) -> None:
    """Backgrounded on add: make sure the GLOBAL enrichment (poster + facets) exists for
    this title so the read-time join has data. NOTHING ELSE WILL DO IT — the hourly
    enrich-due sweep never covered My List, and it is gone entirely since 2026-12, so
    this add is the only chance the row gets. ``skip_embed`` = TMDB-only (fast + free; the
    'More like this' embed backfills lazily). For a row saved WITHOUT a tmdb_id, attach the
    resolved id so it becomes join-able. Best-effort; never affects the add response."""
    # LOGGED, because this runs off the response path and was previously
    # silent in every outcome — success, failure and no-op alike. Deferred work
    # that logs nothing cannot be distinguished from deferred work that never
    # ran, and this service runs behind the AWS Lambda Web Adapter, where that
    # distinction is not theoretical: three separate background tasks were
    # found today doing nothing at all, each invisible for exactly this reason.
    try:
        enr = await enrich(
            req.title, year=req.year, kind=req.kind,
            source_tmdb_id=req.tmdb_id, skip_embed=True,
        )
    except Exception as exc:
        log.warning(
            "mylist_enrich_failed",
            item_id=item_id, title=req.title[:60], error=str(exc),
        )
        return
    if enr and not req.tmdb_id and enr.tmdb_id:
        await store.set_resolved_tmdb(user_sub, item_id, enr.tmdb_id, enr.poster)
    log.info(
        "mylist_enrich_done",
        item_id=item_id, title=req.title[:60],
        tmdb_id=(enr.tmdb_id if enr else None),
        resolved=bool(enr and not req.tmdb_id and enr.tmdb_id),
    )


@router.get("", response_model=MyListResponse)
async def get_list(user_sub: str = Depends(get_user_sub)) -> MyListResponse:
    items = await store.list_for_user(user_sub)
    return MyListResponse(items=[MyListItem(**it) for it in items])


@router.put("", response_model=MyListItem)
async def add_item(
    req: AddMyListRequest,
    background: BackgroundTasks,
    user_sub: str = Depends(get_user_sub),
) -> MyListItem:
    rec = await store.add(user_sub, req.model_dump())
    log.info("mylist_add", item_id=rec["item_id"], kind=rec["kind"], user_sub=user_sub)
    # Populate the global enrichment for this title so it stops showing a bare snapshot
    # (runs after the response under LWA — never delays the save).
    background.add_task(_ensure_enriched, user_sub, rec["item_id"], req)
    return MyListItem(**rec)


@router.delete("/{item_id}")
async def remove_item(item_id: str, user_sub: str = Depends(get_user_sub)) -> dict:
    await store.remove(user_sub, item_id)
    log.info("mylist_remove", item_id=item_id, user_sub=user_sub)
    return {"ok": True}
