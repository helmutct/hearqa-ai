"""Karaoke party API — `/v1/party/*`.

THE MODEL
=========
One TV in the room is the player. Everyone else's phone is a remote. Exactly
ONE Cognito account is involved — the host's, already signed in on the TV via
the existing device-pairing flow. Every guest is account-less: they scan a QR,
pick a name, and add songs.

That is a deliberate product decision, not a shortcut. A party of twelve must
not create eleven user-pool entries, and a sign-up form at the moment someone
wants to queue a song is exactly where the feature would die.

AUTHENTICATION SHAPE
====================
`/party/start` is the ONLY authenticated endpoint — the same "one authenticated
chokepoint" the TV pairing flow uses at `/tv/pair/approve`. Everything a guest
touches is unauthenticated and rate-limited, and the guest JWT it mints is:

  * scoped to ONE party_id (the Worker rejects it for any other room),
  * signed with a key SEPARATE from the TV bearer key, so it can never
    masquerade as a paired device,
  * expiring with the party.

The QR being displayed on a TV in someone's living room is the primary access
control; everything here is defence behind that.
"""

from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from jose import jwt
from jose.exceptions import JOSEError
from pydantic import BaseModel, Field

from hearqa_ai.chats.router import get_user_email, get_user_sub
from hearqa_ai.config import get_settings
from hearqa_ai.home.discovery import e_musica
from hearqa_ai.home.discovery import identity, relevance
from hearqa_ai.logging_config import get_logger
from hearqa_ai.party import store, sync_store
from hearqa_ai.shared.auth import validate_jwt

router = APIRouter(prefix="/v1/party", tags=["party"])
log = get_logger(__name__)

_PARTY_ISSUER = "hearqa-party"
_PARTY_AUDIENCE = "party"

# How long a guest's phone stays joined WITHOUT re-scanning the QR.
#
# Deliberately longer than the room's own TTL, and deliberately not the same
# constant. `sessionStorage` already exists so a guest who locks their phone
# mid-party keeps their identity and their songs' attribution; expiring the
# token at 8h contradicted that for any party running past midnight, or any
# phone that died and got charged.
#
# 24h is safe ONLY because a token is now revocable: the room compares the
# token's `epoch` claim against its own on every accept, so rotating the code
# ejects everyone immediately. Before that, this TTL was the sole revocation
# mechanism and could not responsibly be extended. Do not raise this without
# checking that enforcement is still in place (`PartySession.fetch`).
GUEST_TOKEN_TTL_SECONDS = 24 * 60 * 60

# Matches the guest join form's own cap, so an account name and a typed one are
# bounded the same way on the TV.
_MAX_DISPLAY_NAME = 40

# The `party_exp` claim for a DURABLE room.
#
# The claim means "when does the room itself end", and the answer is now "it
# does not" — a room belongs to a television and lives until its owner rotates
# the code or forgets the device. The claim is kept rather than dropped because
# already-shipped phones read it (`features/party/expiry.ts`), and a missing
# field there would read as "ended at epoch 0".
#
# Far enough out to be unreachable in practice, and always greater than any
# token's own `exp` — which is the ordering `expiry.ts` depends on.
_DURABLE_PARTY_EXP = 4_102_444_800  # 2100-01-01T00:00:00Z

# Unambiguous alphabet — this gets read off a TV across a room and typed by
# someone holding a drink, so every visually-confusable character is excluded:
# 0/O, 1/I/L, and additionally 5/S, 8/B, 2/Z.
#
# NOTE: tv/router.py's _USER_CODE_ALPHABET has a comment claiming "no 0/O/1/I/L"
# but actually still contains L. Not changed here — rotating that alphabet would
# invalidate in-flight TV pairings — but do not copy it as-is.
_CODE_ALPHABET = "ACDEFGHJKMNPQRTUVWXY34679"

_WEB_BASE = "https://hearqa.com"

# ABUSE PROTECTION, NOT QUOTA PROTECTION — the distinction matters.
#
# This is a per-IP counter in a MODULE GLOBAL, which means per-CONTAINER in
# Lambda: N warm containers allow N x the cap, and a cold start resets it to
# zero. And 400 searches is 400 x 101 = 40,400 YouTube units, four times the
# ENTIRE daily grant of 10,000. So it never could protect the quota, and its
# previous comment saying it did was the most dangerous thing about it —
# reassuring, and wrong.
#
# The quota is now guarded where it is actually spent, by an account-wide
# counter in DynamoDB: `home/providers/youtube_budget.py`.
#
# This stays for what it CAN do: bound how hard one address hammers an
# unauthenticated endpoint. Generous, because a whole party shares one WiFi NAT.
_SEARCH_DAILY_CAP = 400
_search_buckets: dict[str, tuple[str, int]] = {}


def _gen_code() -> str:
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def _signing_key() -> str:
    key = (get_settings().party_signing_key or "").strip()
    if not key:
        raise HTTPException(
            status_code=503,
            detail="Karaoke parties aren't available yet.",
        )
    return key


def _mint_guest_token(
    *,
    party_id: str,
    guest_id: str,
    name: str,
    role: str,
    code_epoch: int,
    party_expires_at: int,
) -> tuple[str, int]:
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": guest_id,
            "party": party_id,
            "role": role,
            "name": name,
            "epoch": code_epoch,
            # When the ROOM ends, which is NOT when this token expires. The
            # token now outlives the party (24h vs 8h) so a phone survives a
            # dead battery — but that must not silently extend the party
            # itself. The room enforces this; the phone reads it to show
            # "the party has ended" instead of retrying forever.
            "party_exp": party_expires_at,
            "aud": _PARTY_AUDIENCE,
            "iss": _PARTY_ISSUER,
            "iat": now,
            "exp": now + GUEST_TOKEN_TTL_SECONDS,
        },
        _signing_key(),
        algorithm="HS256",
    )
    return token, GUEST_TOKEN_TTL_SECONDS


def _display_name(authorization: str | None, email: str | None) -> str:
    """What to call this person on the television.

    Cognito's `name` claim first (Google fills it; the sign-up form asks for
    it), then `given_name`, and only then the email handle — which is what this
    used to do unconditionally, so a room showed the local part of someone's
    address instead of their actual name.

    First name only when the full one is long: a queue row on a TV across the
    room has a fixed width, and a truncated surname helps nobody.
    """
    raw: dict = {}
    try:
        raw = validate_jwt(authorization).raw or {}
    except Exception:
        raw = {}

    full = str(raw.get("name") or "").strip()
    if not full:
        given = str(raw.get("given_name") or "").strip()
        family = str(raw.get("family_name") or "").strip()
        full = f"{given} {family}".strip()
    if full:
        return full if len(full) <= _MAX_DISPLAY_NAME else full.split()[0][:_MAX_DISPLAY_NAME]
    return (email or "").split("@")[0][:_MAX_DISPLAY_NAME] or "Host"


def _rate_limit(request: Request) -> None:
    """Per-IP daily cap on the unauthenticated endpoints.

    Bounds abuse from one address. It does NOT bound YouTube quota — see
    `_SEARCH_DAILY_CAP` for why it never could, and `youtube_budget` for what
    does.
    """
    ip = (request.client.host if request.client else "") or "unknown"
    today = time.strftime("%Y-%m-%d", time.gmtime())
    date, count = _search_buckets.get(ip, (today, 0))
    if date != today:
        date, count = today, 0
    if count >= _SEARCH_DAILY_CAP:
        raise HTTPException(
            status_code=429,
            detail="This network has hit today's search limit. Try again tomorrow.",
        )
    _search_buckets[ip] = (date, count + 1)


# --- models -----------------------------------------------------------------


class PartyStartRequest(BaseModel):
    """Which television is asking.

    REQUIRED. A room belongs to a device, and a call that cannot say which
    device it is cannot be given one — it would have to fall back to an
    account-wide room, which is exactly the collision this design removes.
    """

    device_id: str = Field(..., min_length=8, max_length=128)


class PartyStartResponse(BaseModel):
    party_id: str
    code: str
    join_url: str
    expires_in: int
    """Host token, so the TV can open the room socket immediately."""
    host_token: str


class PartyJoinRequest(BaseModel):
    code: str = Field(max_length=16)
    display_name: str = Field(default="", max_length=40)
    # A guest token from a PREVIOUS join, so a rejoin keeps the same identity.
    #
    # Without this, every rejoin minted a fresh `guest:<uuid>`. Reconnecting
    # after a phone locked, a tab reloaded or the socket dropped therefore made
    # the room treat one person as several: their `enqueued` count reset to 0,
    # which is the round-robin sort key, so they jumped ahead of everyone still
    # waiting. Rejoining twice at a busy party effectively bought queue
    # priority.
    #
    # The TOKEN is required rather than a bare guest_id: an id is a claim, a
    # signed token is proof. Accepting an id alone would let anyone type
    # someone else's identifier and inherit their queue position — or steal
    # their name on the TV.
    prior_token: str = Field(default="", max_length=4096)


class PartyJoinResponse(BaseModel):
    party_id: str
    guest_id: str
    display_name: str
    token: str
    expires_in: int


class PartyTrack(BaseModel):
    # A YouTube video id, OR — when `srcKind == "direct"` — a full https media
    # URL. Kept under the original name so every already-shipped remote and
    # stage keeps working; `srcKind` is what tells them apart.
    videoId: str
    title: str
    artist: str = ""
    durationSeconds: float | None = None
    artwork: str | None = None
    # "youtube" (embed) or "direct" (plain <video>/<audio> source).
    #
    # Karaoke was YouTube-only, so the moment the daily quota tripped EVERY
    # party search returned zero results — the app simply stopped working,
    # while the music app kept playing from archive.org. A party cannot depend
    # on a single provider that has a hard daily ceiling and no paid tier.
    srcKind: str = "youtube"
    # Does this recording have words the stage can put on screen?
    #
    # A karaoke result with no lyrics is not a worse result — it is unusable,
    # because the whole interaction is reading words while singing. Those
    # entries are normally FILTERED OUT, but never at the cost of an empty
    # list: a room asking for an instrumental (`czardas monti violin`,
    # `raga jog`) still sees it rather than a false "nothing found".
    #
    # Which leaves the surprise this flag removes. Before it, a guest could
    # queue an instrumental, wait their turn, and only discover at the
    # microphone that the stage is blank. Surfacing it lets the phone say so
    # up front — coverage kept, honesty kept, surprise removed.
    #
    # Defaults TRUE so already-shipped remotes are unaffected: the field is
    # additive, and the common case is a song that does have words.
    singable: bool = True


class PartySearchResponse(BaseModel):
    items: list[PartyTrack] = Field(default_factory=list)

    # "I FOUND IT" and "I'M NOT SURE — PICK ONE" are different answers.
    #
    # Borrowed from the music app, where `PlayResponse.abstained` has carried
    # this for a while and three frontends already honour it. The ranker
    # declines for a reason — a near-tie between genuinely different songs, or
    # a relevance score below the autoplay floor — and a room deserves to know
    # the difference between a confident match and a shortlist.
    #
    # Karaoke never auto-plays either way, so this changes no playback; it lets
    # the phone say "did you mean one of these?" instead of presenting a guess
    # as an answer.
    #
    # Additive and defaulted, so every already-shipped remote keeps working —
    # the same compatibility reasoning `PartyTrack.singable` used.
    abstained: bool = False


# A `direct` fallback must still be the song that was ASKED for. The ranker
# already scores this; 0.0 means "shares nothing with the query".
_MIN_FALLBACK_RELEVANCE = 0.35

# Stands in for "we cannot judge this version's sync". Large enough to sort
# behind any real measurement, finite so it never destabilises the sort.
_NO_SYNC_SIGNAL = 3600.0


def _playable_tracks(envelopes: list, query: str = "") -> list[PartyTrack]:
    """Turn ranked envelopes into a queueable list, YouTube first.

    Karaoke used to accept ONLY `adapter == "youtube"`. That is a single
    provider with a hard 10,000-unit daily ceiling, no paid tier, and a
    breaker that trips for everyone at once — so a tripped quota turned every
    party search into an empty list while the music app, which falls back to
    archive.org, kept working. Same failure shape as the empty-stations bug: a
    provider-shaped filter over a pool that legitimately degrades to another
    adapter.

    YouTube stays FIRST — it has the karaoke catalogue and the embed gives the
    stage real position events for synced lyrics. `direct` items are appended
    behind it, so they change nothing on a normal day and are the difference
    between a working party and a dead one on a quota-tripped one.

    Order within each tier is preserved: `find_all` already ranked these, and
    re-sorting here would silently discard that work.
    """
    yt: list[PartyTrack] = []
    direct: list[PartyTrack] = []
    for env in envelopes:
        # Anything else (hls, iptv, a bare id with no source) is not something
        # the stage can render — queueing it would put an unplayable card in
        # front of a room full of people waiting to sing.
        if env.adapter == "youtube":
            bucket, kind = yt, "youtube"
        elif env.adapter == "direct" and str(env.src or "").startswith("https://"):
            # The archive.org fallback exists so a quota-tripped party is not a
            # DEAD party — but it has to be the song they asked for. Measured in
            # production during a quota trip: "black hole sun" AND "shallow" both
            # returned the same Grateful Dead bootleg, which the ranker scores
            # 0.000 against either query. A room looking at that reads it as
            # broken, and it is worse than an honest "nothing found" because it
            # looks like the product simply cannot hear.
            #
            # `want_choices=True` skips the resolution index (a party needs a
            # MENU, not one forced answer), so karaoke is fully exposed to a
            # quota trip in a way the music app is not. This gate is what stops
            # that exposure from becoming nonsense.
            if query and relevance.relevance_of(query, env).score < _MIN_FALLBACK_RELEVANCE:
                continue
            bucket, kind = direct, "direct"
        else:
            continue
        bucket.append(
            PartyTrack(
                videoId=env.src,
                # CLEANED FOR DISPLAY, not for identity. A guest reads these on
                # a phone and on a television, where "Evidências (Remastered
                # 2020)" by "Chitãozinho & Xororó - Topic" is YouTube
                # bookkeeping leaking into a party. The recording-defining
                # parts ("Ao Vivo", "Acústico") survive on purpose.
                title=identity.clean_display_title(env.title),
                artist=identity.clean_display_artist(env.subtitle or ""),
                durationSeconds=env.durationSeconds,
                artwork=env.artwork,
                srcKind=kind,
            )
        )
    return yt + direct


def _seed_response(
    query: str, seed: list[dict] | None, why: str
) -> PartySearchResponse:
    """Serve a pre-warmed seed when the live search could not deliver.

    A seed is one known-good version of a song, built from a resolution row at
    zero quota. It is deliberately NOT served ahead of a real search — a room
    wants to choose which cut to sing — but when the search yields nothing it
    is the difference between a party and a dead end.

    This is the same reasoning `_playable_tracks` applies to the archive.org
    fallback: on a quota-tripped day, one playable version of the right song
    beats an empty list.
    """
    # BOTH OUTCOMES HERE ARE UNCERTAIN, so both say so.
    #
    # `abstained` defaults to False, which reads as "this IS your song" — a
    # claim neither branch can make. Nothing found is obviously not a
    # confident answer; a seed is one rescued version served because the live
    # search failed, not because we matched the ask. Measured on the live API
    # before this: an empty result returned `abstained=False`, i.e. confident
    # about nothing.
    if not seed:
        return PartySearchResponse(items=[], abstained=True)
    log.info("party_menu_seed_fallback", query=query[:60], why=why)
    return PartySearchResponse(
        items=[PartyTrack(**_menu_entry_to_track(e)) for e in seed],
        abstained=True,
    )


async def _seed_from_store(query: str) -> list[dict] | None:
    """Anything the store holds for this ask — the LAST resort, not the first.

    Read ONLY when the live search came back empty or threw. A tripped YouTube
    quota, a provider outage or a ranker that found nothing playable all land
    there, and a room staring at "nothing found" for a song we demonstrably
    know how to play is the worst outcome available. One version beats none.

    Deliberately NOT consulted before the search. An earlier version was, and
    it cost the room its menu: measured after the first prewarm, 99% of the
    index (556/560 rows) was single-entry, so "creep" went from a ~12-version
    menu to ONE forced version. Reading on failure keeps the rescue and drops
    the regression.

    Unranked on purpose — this is the degraded path, and the ranker is exactly
    what may have just failed. Never raises.
    """
    try:
        from hearqa_ai.home.discovery import song_key as sk_mod
        from hearqa_ai.home.discovery import song_store

        candidates: list[dict] = []
        for key in await song_store.resolve_alias(sk_mod.alias(query)):
            candidates.extend(await song_store.get(key) or [])

        if not candidates:
            # No alias yet. Try the query AS a song — "queen bohemian rhapsody"
            # keys the same as the row banked under that artist+title.
            derived = sk_mod.parts("", query)
            if derived:
                candidates = await song_store.get(derived) or []

        if not candidates:
            return None

        # ONE ENTRY PER RECORDING, even here.
        #
        # This path is deliberately UNRANKED — the ranker may be the thing that
        # just failed — but "unranked" must not mean "unfolded". Without this
        # the degraded menu shows the same record several times: measured on
        # the live store, `thunderstruck` returned 5 entries of which 3 were
        # the same AC/DC upload, which is the exact complaint the ranked path
        # was fixed for.
        #
        # Folds on `identity.song_key` (artist + title), the same identity the
        # ranker uses — so different artists' versions of one title all survive
        # and only true duplicates collapse. Order is preserved: the store
        # already returns candidates newest-confirmed first.
        seen: set[str] = set()
        menu: list[dict] = []
        for c in candidates:
            vid = c.get("videoId")
            if not vid:
                continue
            fold = identity.song_key(str(c.get("artist") or ""), str(c.get("title") or ""))
            if fold and fold in seen:
                continue
            if fold:
                seen.add(fold)
            menu.append(
                {
                    "videoId": vid,
                    "title": c.get("title", ""),
                    "artist": c.get("artist", ""),
                    "durationSeconds": c.get("durationSeconds") or 0,
                    "srcKind": c.get("srcKind") or "youtube",
                    # Absent `lyricsProbedAt` means NEVER ASKED, not "no words",
                    # so an unprobed candidate stays in the menu and is labelled
                    # honestly rather than hidden.
                    "singable": song_store.lyrics_verdict(c) is not False,
                }
            )
        return menu
    except Exception as exc:  # a read defect must never break a party
        log.info("party_song_store_read_failed", error=str(exc))
        return None


def _menu_entry_to_track(entry: dict) -> dict:
    """Stored menu row → `PartyTrack` kwargs, dropping bookkeeping fields.

    `singable` IS returned, having originally been withheld. The reason for
    withholding it was sound — it is a ranking input, and a client that
    filtered on it would empty a query like `raga jog`, which is exactly the
    not-found spreading this product is built to avoid.

    What changed is that the SERVER now owns that filtering (see the
    `with_words` block in `search_party`), and it never returns an empty list.
    So a client cannot cause the failure the withholding protected against,
    and hiding the flag only produced a different one: a guest queueing an
    instrumental, waiting their turn, and finding a blank stage at the
    microphone. The flag is for LABELLING, not filtering.

    Defaults True when a stored row predates the field, which matches the
    common case and keeps old menus usable.
    """
    return {
        "videoId": entry.get("videoId", ""),
        # Cleaned on the way OUT, never on the way in: the stored row keeps the
        # provider's exact strings, so a fold that turns out to be wrong can be
        # corrected by redeploying rather than by rebuilding the index.
        "title": identity.clean_display_title(entry.get("title", "")),
        "artist": identity.clean_display_artist(entry.get("artist", "")),
        "durationSeconds": entry.get("durationSeconds") or None,
        "srcKind": entry.get("srcKind", "youtube"),
        "singable": bool(entry.get("singable", True)),
    }


def _title_matches(query: str, track: PartyTrack) -> bool:
    """Does the query match the SONG TITLE, not just the artist?

    The shared relevance scorer pools title and channel tokens into one bag —
    correct for the music player, where "queen bohemian rhapsody" must match
    across both. But it makes an ARTIST match indistinguishable from a TITLE
    match, and for karaoke that is the difference between the right song and a
    different one entirely.

    Measured on production: "trem bala" is BOTH Ana Vilela's song and a band.
    The band's uploads — "Tomar Mé, Tomar Cachaça", "Se Não Valorizar",
    "Juliana" — all carry `artist = "Trem Bala - Topic"`, so every one scored
    1.00 and the actual song ranked FOURTH. A room asking for "trem bala" got
    handed a song with a different name, with full confidence.

    A person naming a song at a party overwhelmingly means the song. So a title
    hit sorts above an artist-only hit — it does not FILTER, because someone
    genuinely asking for the band still finds them one row down.
    """
    if not query:
        return True
    q = {t for t in identity.normalise(query).split() if t}
    if not q:
        return True
    title = set(identity.normalise(track.title or "").split())
    # Every meaningful query token present in the title itself.
    return bool(q) and q.issubset(title)


def _as_envelope(track: PartyTrack):
    """A `PartyTrack` in the shape the relevance scorer expects.

    The scorer reads titles and artists off a `MediaEnvelope`; by the time a
    result reaches the party it has already been flattened into a `PartyTrack`.
    Rebuilding the two fields it actually scores is cheaper than threading the
    envelopes through, and keeps the ONE scorer as the single definition of
    "does this match the ask".
    """
    from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

    return MediaEnvelope(
        id=track.videoId,
        kind="music",
        adapter="youtube",
        src=track.videoId,
        title=track.title or "",
        subtitle=track.artist or "",
        provider=ProviderRef(id="youtube", label="YouTube"),
    )


async def _rank_by_singability(
    items: list[PartyTrack],
    query: str = "",
) -> tuple[list[PartyTrack], list[bool], dict[str, bool]]:
    """Put the versions with synced words first. NEVER drop the rest.

    Returns `(ordered, flags, answered)`. The third value maps videoId -> did
    LRCLIB actually answer about this track. It exists because an unreachable
    provider must not be PERSISTED as "this song has no words" — see the
    exception branch in `_singable`.

    Karaoke wants karaoke, so a version LRCLIB can put words to is genuinely
    better than one it cannot — but filtering on that is how not-founds spread.
    Measured: `raga jog` returns 13 results and 0 singable, and 2CELLOS'
    instrumental Thunderstruck has no lyrics while the Steve'n'Seagulls cover
    of the same song does. Filtering would return an empty list for the first
    and hide a genuinely singable version in the second — both read to a room
    as "this app cannot find music".

    So this only ORDERS. The stable sort means the ranker's own ordering is
    preserved within each group: `find_all` already did that work.

    Costs no YouTube quota — LRCLIB is keyless — and the lookups run
    concurrently. Measured at 0.41s wall for 8 entries with the cache bypassed;
    warm it is a DynamoDB read. A failure degrades to "not known to be
    singable", which reorders nothing away.
    """
    if not items:
        return items, [], {}

    from hearqa_ai.home.providers.lrclib import fetch_lyrics

    async def _singable(track: PartyTrack) -> tuple[bool, float, bool]:
        """Singable, and how far this upload sits from the cue set's own length.

        The second value is the SYNC RISK. Cues are anchored to one master
        recording; uploads of that master pad or trim the lead-in differently,
        and nothing downstream can tell which end the extra seconds sit at. But
        we usually bank several versions of a song, so we can prefer the upload
        whose length actually agrees with the words.

        Measured on 52 banked multi-version songs: 67% already hold a version
        closer to the lyric length than the one being played, median 24s closer
        — including Adele "Hello" (367s playing against 273s of cues) and a
        601s Rolling Stones upload for a 217s song.
        """
        try:
            got = await fetch_lyrics(
                track.artist or "", track.title or "", track.durationSeconds or 0.0
            )
        except Exception:
            # UNREACHABLE IS NOT AN ANSWER. Ranking still needs a boolean, so
            # this sorts as unsingable — but the third value says the provider
            # never spoke, and `_write_song` refuses to persist a verdict it
            # did not receive.
            #
            # Without that distinction a transient LRCLIB outage would store
            # `hasSyncedLyrics=False` for every song searched during it, and
            # `probe_song_lyrics` would then see a FRESH "no" and skip it for
            # 90 days — a blip becoming a season-long exclusion from the
            # jukebox.
            return False, _NO_SYNC_SIGNAL, False
        cues = (got.synced if got else None) or []
        if not cues:
            return False, _NO_SYNC_SIGNAL, True
        dur = track.durationSeconds or 0.0
        if dur <= 0:
            return True, _NO_SYNC_SIGNAL, True
        return True, abs(dur - float(cues[-1]["time"])), True

    try:
        probed = await asyncio.gather(*(_singable(t) for t in items))
        flags = [ok for ok, _gap, _answered in probed]
        gaps = {id(t): g for t, (_ok, g, _answered) in zip(items, probed)}
        # Which tracks LRCLIB actually answered about, keyed by videoId so the
        # write path can look it up after ranking has reordered everything.
        answered = {
            t.videoId: a for t, (_ok, _g, a) in zip(items, probed) if t.videoId
        }
    except Exception as exc:  # ordering is a nicety; never fail the search
        log.warning("party_singability_failed", error=str(exc))
        # Nothing was answered, so nothing may be persisted as a verdict.
        return items, [False] * len(items), {}

    # RELEVANCE OUTRANKS SINGABILITY, and getting this backwards was a real
    # bug. Sorting on singability alone put a wrong-but-singable song above the
    # right one: measured on production, "trem bala" returned
    # "Tomar Mé, Tomar Cachaça" first while Ana Vilela's actual Trem-Bala sat
    # FOURTH — both flagged singable, so the flag decided and the song nobody
    # asked for won.
    #
    # Singability is a tiebreak among songs that ARE the ask. It can never
    # promote something that is not.
    def _rank(pair: tuple[bool, PartyTrack]) -> tuple[int, int, int, int]:
        singable, track = pair
        try:
            relevant = relevance.relevance_of(query, _as_envelope(track)).score >= _MIN_FALLBACK_RELEVANCE
        except Exception:
            relevant = True  # unscoreable → leave the ranker's own order alone
        # LAST, deliberately. Length agreement is a sync-quality signal, not a
        # correctness one, so it may only choose between versions that already
        # passed relevance, title and singability. Bucketed to 10s so a natural
        # outro does not outrank the ranker's own judgement — only a gross
        # mismatch (a medley, a concert, a padded upload) moves anything.
        gap = gaps.get(id(track), _NO_SYNC_SIGNAL)
        return (0 if relevant else 1, 0 if _title_matches(query, track) else 1,
                0 if singable else 1, int(min(gap, _NO_SYNC_SIGNAL) // 10))

    # Sort the (flag, track) pairs rather than the tracks, so nothing has to be
    # keyed on object identity. `sorted` is stable, so `find_all`'s ordering
    # survives inside each group.
    paired = sorted(zip(flags, items), key=_rank)
    return [t for _f, t in paired], [f for f, _t in paired], answered


# --- endpoints ---------------------------------------------------------------


class DeviceRoomResponse(PartyJoinResponse):
    """`/join` plus the room CODE.

    `/join` omits it on purpose — a guest just typed it, so echoing it back is
    noise. The owner never saw it: their television opened the room. Without the
    code the phone cannot key its stored session or build a `/party/?c=` link.
    """

    code: str


@router.get("/for-device/{device_id}", response_model=DeviceRoomResponse | None)
async def party_for_device(
    device_id: str,
    authorization: str | None = Header(default=None, alias="Authorization"),
    user_sub: str = Depends(get_user_sub),
    user_email: str | None = Depends(get_user_email),
) -> DeviceRoomResponse | None:
    """Join the room belonging to one of this account's televisions.

    The owner is not a guest. They do not read a code off the television and
    type it back into the phone they just used to authorise that television —
    they name the TV, and get a session for its room.

    OWNER-CHECKED against the party's `ownerSub`: a device id is not a secret,
    and without this check anyone signed in could join anyone's room by
    guessing one.

    Returns null (200, not 404) when that TV has no room yet — an ordinary
    answer to this question, not a failure.
    """
    owned = await store.get_device_party(device_id.strip())
    if not owned:
        return None

    party = await store.get_party(owned["code"])
    if not party or str(party.get("ownerSub") or "") != user_sub:
        return None

    # THEIR NAME, not their email handle.
    #
    # This took the part before the "@", so a person's full name showed up as
    # an email handle on a television in front of their guests. Cognito already
    # holds the real thing — Google sign-in fills `name`, and the email/password
    # flow asks for it — so the handle is a last resort, not the first choice.
    name = _display_name(authorization, user_email)
    token, expires_in = _mint_guest_token(
        party_id=owned["party_id"],
        guest_id=user_sub,
        name=name,
        # `owner`, not `host` and not `guest`: a moderator who is also a person.
        # `host` is the television and is hidden from the roster; `guest` is
        # visible but cannot skip or remove anyone else's song. The account
        # holder is in the room AND runs it, so they need both halves.
        role="owner",
        code_epoch=int(party.get("codeEpoch") or 1),
        party_expires_at=_DURABLE_PARTY_EXP,
    )
    return DeviceRoomResponse(
        party_id=owned["party_id"],
        guest_id=user_sub,
        display_name=name,
        token=token,
        expires_in=expires_in,
        code=owned["code"],
    )


@router.post("/start", response_model=PartyStartResponse)
async def start_party(
    req: PartyStartRequest,
    user_sub: str = Depends(get_user_sub),
    user_email: str | None = Depends(get_user_email),
) -> PartyStartResponse:
    """Start the account's party — or hand back the one already running.

    ONE ROOM PER TELEVISION, ENFORCED HERE
    =====================================
    This used to mint a new room on every call, and the only thing stopping
    duplicates was a localStorage key on the television. That guard misses every
    interesting case: reinstall the app, clear its data, or open the TV app on a
    second screen — each produced ANOTHER live room, with its own code. Guests
    then scan whichever code they can see and end up split across rooms that
    cannot see each other, which is unrecoverable from inside the product. A
    client-side guard cannot hold an invariant that spans devices.

    Keyed on the DEVICE, not the account: one person can own several
    televisions, and each is its own room. An account-scoped rule made the
    second TV resume the first one's party, so two screens in two rooms
    advertised the same code.

    The room is DURABLE — ask again tomorrow, or next month, and you get the
    same code. Guests still expire every 24h and re-scan; the room does not.
    """
    device_id = req.device_id.strip()
    existing = await store.get_device_party(device_id)
    party = await store.get_party(existing["code"]) if existing else None

    if party:
        code = str(party.get("code") or "")
        party_id = str(party.get("partyId") or "")
        epoch = int(party.get("codeEpoch") or 1)
        log.info("party_resumed", party_id=party_id[:8], device=device_id[:8])
    else:
        code = _gen_code()
        party_id = uuid.uuid4().hex
        epoch = 1
        await store.create_party(
            code=code,
            party_id=party_id,
            owner_sub=user_sub,
            owner_email=user_email,
            device_id=device_id,
        )

    host_token, expires_in = _mint_guest_token(
        party_id=party_id,
        guest_id=user_sub,
        name="Host",
        role="host",
        code_epoch=epoch,
        party_expires_at=_DURABLE_PARTY_EXP,
    )
    return PartyStartResponse(
        party_id=party_id,
        code=code,
        # `?c=` rather than a `/party/{code}` path segment: hearqa-website is a
        # STATIC export, so a dynamic route needs generateStaticParams — which
        # cannot enumerate codes minted at runtime. A path form would miss in
        # S3, and CloudFront's 403→/index.html rule would land the guest on the
        # marketing homepage. `/party/` is a real exported key, and the code is
        # read client-side.
        join_url=f"{_WEB_BASE}/party/?c={code}",
        expires_in=expires_in,
        host_token=host_token,
    )


@router.post("/join", response_model=PartyJoinResponse)
async def join_party(req: PartyJoinRequest) -> PartyJoinResponse:
    """Join by code. UNAUTHENTICATED — this is the whole point.

    Knowledge of a short-lived code displayed on a TV in the room is the
    credential. The minted token grants exactly one capability: talk to that one
    party room.
    """
    party = await store.get_party(req.code.strip().upper())
    if not party:
        raise HTTPException(
            status_code=404,
            detail="That party code isn't active. Check the code on the TV.",
        )

    # Reuse the caller's PREVIOUS identity when they can prove it, so a
    # reconnect is the same person rather than a new one. See
    # `PartyJoinRequest.prior_token` for why this matters to fairness.
    #
    # Every failure mode falls through to a fresh id: an expired token, a token
    # for a different party, one signed with a rotated key, or garbage. Joining
    # must never fail because an old credential went stale — the worst outcome
    # of falling through is the pre-existing behaviour.
    guest_id = ""
    if req.prior_token:
        try:
            prior = jwt.decode(
                req.prior_token,
                _signing_key(),
                algorithms=["HS256"],
                audience=_PARTY_AUDIENCE,
                issuer=_PARTY_ISSUER,
            )
            # Scoped to THIS party: a token for another room proves identity
            # there, not here, and carrying it across would let one guest
            # collide with an unrelated party's ids.
            if prior.get("party") == party["partyId"] and prior.get("role") == "guest":
                sub = str(prior.get("sub") or "")
                if sub.startswith("guest:"):
                    guest_id = sub
        except (JOSEError, ValueError, TypeError):
            # Stale, forged, wrong key, or not a JWT at all — every one of these
            # falls through to a fresh identity rather than failing the join.
            pass

    if not guest_id:
        guest_id = f"guest:{uuid.uuid4().hex}"
    display_name = (req.display_name or "").strip()[:40] or "Guest"
    token, expires_in = _mint_guest_token(
        party_id=party["partyId"],
        guest_id=guest_id,
        name=display_name,
        role="guest",
        code_epoch=int(party.get("codeEpoch", 1)),
        # The room is durable, so every guest agrees on the same answer no
        # matter when they joined. Their own token still expires in 24h.
        party_expires_at=_DURABLE_PARTY_EXP,
    )
    log.info("party_guest_joined", party_id=str(party["partyId"])[:8])
    return PartyJoinResponse(
        party_id=party["partyId"],
        guest_id=guest_id,
        display_name=display_name,
        token=token,
        expires_in=expires_in,
    )


@router.get("/search", response_model=PartySearchResponse)
async def search_party(
    request: Request,
    q: str,
    country: str | None = None,
    lang: str | None = None,
) -> PartySearchResponse:
    """Search for something to sing. UNAUTHENTICATED, rate-limited.

    Wraps the SAME ranker the music app uses (`find_all`) rather than
    reimplementing search. People at a party overwhelmingly search for a song
    they already know, so results are returned as a flat list to pick from
    rather than auto-playing a best guess.

    A party resolves the SAME original recording the music app does — see the
    note on the query below.
    """
    _rate_limit(request)

    from hearqa_ai.home.discovery.search import find_all

    query = (q or "").strip()
    if not query:
        return PartySearchResponse(items=[])

    # THE ZERO-QUOTA PATH. A menu banked by any earlier party — for any guest,
    # in any room, on any night — is served without touching YouTube at all.
    #
    # Two aliases are tried because a menu is WRITTEN under the song's own
    # (artist, title) key — that is the only key that makes "AC/DC
    # Thunderstruck" and "thunderstruck" the same song — while a guest arrives
    # with free text and no artist. So the raw query is also registered as an
    # alias pointing at the same menu (see `_alias_key`), which is what lets a
    # room's own phrasing hit on the second ask.
    # A ONE-ENTRY menu is a pre-warmed seed, not a menu. It is built from a
    # single resolution row, so serving it would hand a room ONE forced version
    # of the song — exactly what `want_choices=True` exists to prevent, and
    # what the endpoint's own note calls "the search looks broken".
    #
    # Measured after the first prewarm: 99% of the index (556/560 rows) was
    # single-entry, and "creep" went from a ~12-version menu to 1. The quota
    # win was real and the experience regressed with it. So a seed is treated
    # as a FALLBACK — it rescues a failed or quota-starved search rather than
    # pre-empting a good one.
    # THE MERGED STORE IS READ BY `find_all` BELOW, NOT HERE.
    #
    # There used to be a second reader at this point — `_merged_menu` — which
    # read the same rows and returned early. It did not call the ranker, so it
    # skipped the `identity.song_key` fold, and a room asking for
    # "thunderstruck" got FIVE entries that were all one AC/DC recording
    # (acdcVEVO, AC/DC ×3, AC/DC - Topic). Measured across the live store:
    # 57 of 113 multi-candidate menus (50%) repeated a recording that way.
    #
    # `find_all(want_choices=True)` reaches exactly the same rows through
    # `search._merged_lookup`, which DOES rank them — so the fix was to delete
    # the second reader rather than teach it to dedupe. One question, one
    # answer; the party still gets a menu because `want_choices` changes what
    # is returned, never what is read.
    #
    # The seed rescue below is READ LAZILY, only when the search comes back
    # empty or throws. That ordering is the whole point: read-first is what
    # let a one-entry seed pre-empt a real menu, and read-on-failure keeps the
    # rescue without the regression.

    # The query is passed THROUGH, unbiased. This used to append " karaoke",
    # which steered the ranker onto karaoke-channel uploads — and those are
    # re-recorded imitations, not the records. Measured: 43 of Sing King's
    # first 50 uploads are labelled "(Karaoke Version)", and the descriptions
    # say so outright ("made popular by Soundgarden, produced by Party Tyme
    # Karaoke"). Singing over a fake backing track is a worse product than
    # singing over the real one, so karaoke plays the ORIGINAL master and puts
    # the words on screen in time (LRCLIB synced lyrics, already wired into
    # the stage). One catalogue for both surfaces, not two.
    try:
        winner, candidates = await find_all(
            query,
            hinted_kind="music",
            country=country,
            limit=12,
            lang=lang,
            # A party picks from a list. Without this a query that happens to
            # be in the permanent resolution index returns ONE result and the
            # search looks broken — and a party needs the choice more than the
            # music app does, since a room disagrees about which cut to sing.
            want_choices=True,
        )
    except Exception as exc:  # a party must never see a stack trace
        log.warning("party_search_failed", error=str(exc))
        return _seed_response(query, await _seed_from_store(query), "search_failed")

    found = ([winner] if winner else []) + list(candidates)
    items = _playable_tracks(found, query)
    if not items:
        # THIS is what the seed is for. A tripped YouTube quota, a provider
        # outage or a ranker that found nothing playable all land here — and a
        # room staring at "nothing found" for a song we demonstrably know how
        # to play is the worst outcome available. One version beats none.
        return _seed_response(query, await _seed_from_store(query), "search_empty")

    # Rank by singability — never filter by it. See `_rank_by_singability`.
    items, singable, answered = await _rank_by_singability(items, query)

    # PUT THE RECORD FIRST. The ranker orders by relevance and quality, neither
    # of which knows who recorded a song FIRST — measured, "ai se eu te pego"
    # led with Jairos rather than Michel Teló.
    #
    # This ran on the old store-read path and was its only caller; the ranked
    # menu is the correct place for it, since it now applies to LIVE results
    # too rather than only to pre-banked ones. Reorders only — every version
    # stays in the menu, so a guest browsing loses nothing.
    # THE RECORD BEFORE THE RE-PERFORMANCE.
    #
    # `promote_original` needs Last.fm attribution and abstains without it, so
    # a menu could still open on a flashmob: measured on the live
    # "bohemian rhapsody" menu, Julien Cohen's "The most INSANE Bohemian
    # Rhapsody Flashmob" sat above Queen's own recording. Relevance cannot
    # separate them — all four score 1.000, exactly as
    # `_menu_performers_only`'s docstring warns.
    #
    # `recording_judge` CAN: it flags the flashmobs, the choir arrangement and
    # the Muppets. But it is used to REORDER here, never to filter, because it
    # also flags Pentatonix and The Muppets — and a room may genuinely want to
    # sing those. The music app filters on this verdict; karaoke only sinks it.
    #
    # Stable: `sorted` keeps the ranker's order within each group.
    if len(items) > 1:
        try:
            from hearqa_ai.shared import recording_judge as _judge

            flagged, answered = await _judge.judge_titles(
                [_judge.label(t.title or "", t.artist or "") for t in items]
            )
            if answered:
                paired = list(zip(items, singable))
                order = sorted(
                    range(len(paired)), key=lambda i: (1 if i in flagged else 0, i)
                )
                items = [paired[i][0] for i in order]
                singable = [paired[i][1] for i in order]
        except Exception as exc:  # a reorder must never break a search
            log.info("party_judge_reorder_failed", error=type(exc).__name__)

    if len(items) > 1:
        # Local import: `jukebox` imports from this module's package, and the
        # other party sub-imports here are local for the same reason.
        from hearqa_ai.party.jukebox import promote_original

        try:
            ordered = await promote_original(query, [t.model_dump() for t in items])
            by_id = {t.videoId: (t, ok) for t, ok in zip(items, singable)}
            promoted = [by_id[v] for e in ordered if (v := e.get("videoId")) in by_id]
            if len(promoted) == len(items):
                items = [t for t, _ok in promoted]
                singable = [ok for _t, ok in promoted]
        except Exception as exc:  # a reorder must never break a search
            log.info("party_promote_original_failed", error=str(exc))

    # KARAOKE WANTS KARAOKE. A result with no words is not a worse result — it
    # is not a result at all, because the entire interaction is reading lyrics
    # off a screen while singing. Queueing one puts an unusable card in front
    # of a room that is waiting to sing.
    #
    # This is a FILTER, and it is the one place in the product where filtering
    # is right — everywhere else the rule is "rank, never filter", because a
    # thin answer beats none. Here a wordless answer IS none.
    #
    # Affordable only because the lookup was fixed first. Measured before:
    # requiring lyrics would have returned NOTHING for 20% of banked menus —
    # but those were our own artist-gate misses, not missing data. After
    # `_title_credits_someone_else`, the cost is 7%, and that remainder is
    # correct: 2CELLOS is an instrumental duo, so there is nothing to sing.
    #
    # NEVER returns empty when unsingable entries are all we have. A room that
    # asked for an instrumental should see it and be told, not handed silence
    # — the not-found guard the whole search path is built around.
    with_words = [track for track, ok in zip(items, singable) if ok]
    if with_words:
        items = with_words
        singable = [True] * len(items)
    else:
        # Nothing here has words — an instrumental, most likely. Return them
        # anyway (never an empty list) but LABEL them, so the guest chooses
        # with open eyes instead of discovering a blank stage mid-turn.
        log.info("party_no_singable_results", query=query[:60], count=len(items))
        items = [t.model_copy(update={"singable": False}) for t in items]

    # Bank the menu this search just paid 100 units for, so the next party to
    # ask for this song spends nothing.
    #
    # Written under BOTH keys, and they do different jobs:
    #   * the SONG key (artist|title of the top result) is what collapses every
    #     phrasing of a song onto one menu — it is the durable identity;
    #   * the QUERY alias is what a guest's raw free text can actually hit,
    #     since a guest types "thunderstruck" and has no artist to offer.
    # One without the other misses: song-only never gets hit from free text,
    # query-only fragments (9 phrasings → 4 keys) and re-pays quota for each.
    # The flag rides along so a cached menu keeps its order without re-running
    # the lyrics lookups on every later hit.
    await _write_song(query, items, singable, answered)

    # DID WE FIND THE SONG THEY ASKED FOR?
    #
    # Derived from whether the top result's TITLE answers the query, not from
    # `winner is None`. That was the first version and it was measurably wrong:
    # `_merged_lookup` returns `(None, menu)` for every `want_choices` caller,
    # so a store hit — our most confident answer, verified and performer-gated —
    # reported `abstained=True`, while a live fan-out reported False. Exactly
    # backwards, and it would have taught guests to distrust the good answers.
    #
    # `_title_matches` is the same check the ranker already uses to sort, so
    # this adds no new rule: it asks whether the ask names the song we are
    # showing, which is what "did you mean one of these?" is really about. An
    # artist-only query ("radiohead") has no title to match and is a genuine
    # browse, so it correctly reads as a shortlist.
    abstained = not (items and _title_matches(query, items[0]))

    return PartySearchResponse(items=items, abstained=abstained)


async def _write_song(
    query: str,
    items: list[PartyTrack],
    singable: list[bool],
    answered: dict[str, bool],
) -> None:
    """Persist a party's resolved menu. THE write path. Never raises.

    Karaoke is the app that already stores CANDIDATES, so this is the closer
    fit of the two: the whole ranked menu goes in, and each app re-ranks it at
    read time for its own question.

    The lyrics facts ride along — `hasSyncedLyrics` plus the probe timestamp —
    because `_rank_by_singability` just paid LRCLIB for them and music has no
    reason to ever ask. Storing `lyricsProbedAt` is what makes "never asked"
    distinguishable from "asked, no words", which the old `singable` boolean
    could not express.
    """
    if not items:
        return
    try:
        import time as _time

        from hearqa_ai.home.discovery import song_key as sk_mod
        from hearqa_ai.home.discovery import song_store

        top = items[0]
        key = sk_mod.parts(top.artist or "", top.title or "")
        if not key:
            return

        now = int(_time.time())
        rows = [
            {
                "videoId": it.videoId,
                "title": it.title or "",
                "artist": it.artist or "",
                "durationSeconds": it.durationSeconds,
                "srcKind": it.srcKind or "youtube",
                "lastConfirmedAt": now,
                # A VERDICT ONLY WHERE LRCLIB ACTUALLY ANSWERED.
                #
                # This used to write `hasSyncedLyrics=bool(ok)` unconditionally
                # under a comment claiming "the answer is known". It is not: a
                # provider timeout also produces ok=False, and storing that
                # makes a blip indistinguishable from a real "no" — which
                # `probe_song_lyrics` then protects for 90 days, hiding the
                # song from the jukebox for a season.
                #
                # Omitting both fields leaves the candidate UNPROBED, which the
                # backfill picks up on its next run.
                **(
                    {"lyricsProbedAt": now, "hasSyncedLyrics": bool(ok)}
                    if answered.get(it.videoId)
                    else {}
                ),
            }
            for it, ok in zip(items[: song_store.MAX_CANDIDATES], singable)
            if it.videoId
        ]
        # ⚠️ O KARAOKÊ ESCREVE NO MESMO ÍNDICE QUE A ESTAÇÃO LÊ, e não passava
        # por regra nenhuma de "isto é música?" — a busca filtra antes de
        # ranquear, mas esta gravação é uma porta lateral para o mesmo banco.
        # A regra é a de `e_musica`: só o comprovadamente NÃO-música é barrado,
        # e o desconhecido entra para o `refresh_sweep` completar.
        rows = [
            r for r in rows
            if e_musica.pode_gravar(r.get("categoryId"))
        ]
        if not rows:
            return

        # ONE SONG ROW PER ARTIST, not one row for the whole menu.
        #
        # A karaoke menu holds versions BY DIFFERENT ARTISTS on purpose —
        # "creep" is Radiohead, Stone Temple Pilots, Kelly Clarkson and
        # Postmodern Jukebox, and a room may want any of them. Measured: ALL
        # 608 multi-candidate menus span more than one song key. Filing the
        # whole menu under the top result's artist collapsed that menu to two
        # entries by a band called "A".
        by_song: dict[str, tuple[Any, list[dict]]] = {}
        for row in rows:
            k = sk_mod.parts(row["artist"], row["title"])
            if not k:
                continue
            slot = by_song.setdefault(k.sk, (k, []))
            slot[1].append(row)

        for k, group in by_song.values():
            await song_store.upsert(
                k, group, artist_raw=group[0]["artist"], title_raw=group[0]["title"]
            )

        # THE ALIAS POINTS ONLY AT SONGS THAT ARE WHAT WAS ASKED FOR.
        #
        # It used to point at every song the menu displayed, and that made the
        # index poison itself a little more on every search:
        #
        #   1. karaoke searches with `want_choices=True`
        #   2. the ranker returns the winner PLUS up to 11 more — a menu by
        #      construction, not an answer
        #   3. all of them were registered as aliases for that query
        #   4. `remember_alias` merges and never removes (deliberately — a
        #      blind SET once destroyed a good 8-song menu)
        #   5. the next search reads a wider set, ranks it, writes it wider
        #
        # Measured on the live index before this: `bohemian rhapsody` resolved
        # to EIGHT keys including a flashmob, a choir arrangement, a lyrics
        # channel and Queen's "Don't Stop Me Now"; 169 of 938 alias rows had
        # saturated at `MAX_CANDIDATES`, so they could never improve again.
        #
        # `relevance_of` is the same measure the music app's autoplay gate uses
        # and the menu gate now applies, so read and write agree on what the
        # query asked for. An artist-only query still registers every song —
        # the artist IS the ask, which is why "queen" works today and must
        # keep working.
        from hearqa_ai.home.discovery import relevance as _rel
        from hearqa_ai.home.schemas import MediaEnvelope, ProviderRef

        def _scored(group: list[dict]) -> float:
            return _rel.relevance_of(
                query,
                MediaEnvelope(
                    id=group[0]["videoId"], kind="music", adapter="youtube",
                    title=group[0]["title"] or "", subtitle=group[0]["artist"] or "",
                    src=group[0]["videoId"],
                    provider=ProviderRef(id="youtube", label="YouTube"),
                ),
            ).score

        answering = [
            k for k, group in by_song.values()
            if _scored(group) > _rel._WRONG_SONG_CEILING
        ]
        # Never register NOTHING: an abstention here would leave the query
        # unindexed and re-pay a full search forever, which is the cost this
        # store exists to remove.
        if not answering:
            answering = [k for k, _ in by_song.values()]
        await song_store.remember_alias(sk_mod.alias(query), answering)
    except Exception as exc:  # a dual-write defect must never break a party
        log.info("song_store_write_failed", error=str(exc))


@router.get("/for-you", response_model=PartySearchResponse)
async def for_you_party(
    request: Request,
    seeds: str = "",
    limit: int = 12,
) -> PartySearchResponse:
    """Songs THIS GUEST would like, from what we can already play.

    `seeds` is a newline-separated list of `artist|title` — the songs this
    phone has queued or sung, which the client already holds in the room
    snapshot. Sent by the client rather than read from the room because taste
    is PERSONAL: two guests at the same party should get different answers, and
    the room's aggregate would give them the same one.

    ZERO YOUTUBE QUOTA. A model proposes titles and the catalogue decides which
    exist; nothing here can reach a search. That is what separates it from
    `/similar`, which fans out a full `search.list` per seed against an
    allowance that cannot be bought at any price.

    Returns fewer results than asked for, or none, rather than searching to
    fill the gap — see `for_you.suggest`.
    """
    _rate_limit(request)

    parsed: list[tuple[str, str]] = []
    for line in (seeds or "").splitlines():
        artist, _, title = line.partition("|")
        title = title.strip() or artist.strip()
        if title:
            parsed.append((artist.strip() if title != artist.strip() else "", title))
    if not parsed:
        return PartySearchResponse(items=[])

    from hearqa_ai.party import for_you

    try:
        entries = await for_you.suggest(parsed, limit=max(1, min(limit, 24)))
    except Exception as exc:  # a suggestion rail must never break the remote
        log.warning("for_you_failed", error=str(exc)[:120])
        return PartySearchResponse(items=[])

    return PartySearchResponse(items=[PartyTrack(**_menu_entry_to_track(e)) for e in entries])


@router.get("/jukebox", response_model=PartySearchResponse)
async def jukebox_pool(
    request: Request,
    seeds: str = "",
    # Newline-separated RAW titles the room has already heard. Folded here —
    # see `blocked` below for why the room no longer folds them itself.
    exclude: str = "",
    limit: int = 30,
    shuffle: int = 0,
    recent: str = "",
) -> PartySearchResponse:
    """Songs for a room that has gone quiet.

    Called when the television has had nothing to play for a while. `seeds` is
    what this room already sang (newline-separated `artist|title`), `exclude`
    the folded titles it must not repeat, and `shuffle` a per-idle-period seed
    so two quiet gaps in one night do not open with the same song.

    ZERO YOUTUBE QUOTA. Every candidate must already be banked, which is what
    makes an effectively endless playlist affordable — see `jukebox.py` for why
    "famous" is never judged against an absolute listener count.

    Returns an empty list rather than reaching for a search: a silent room is a
    missed opportunity, a room playing the wrong thing is worse.
    """
    _rate_limit(request)

    parsed: list[tuple[str, str]] = []
    for line in (seeds or "").splitlines():
        artist, _, title = line.partition("|")
        title = title.strip() or artist.strip()
        if title:
            parsed.append((artist.strip() if title != artist.strip() else "", title))

    # RAW titles, newline-separated, folded HERE.
    #
    # The room used to fold them itself and send the keys, which forced a
    # second implementation of the fold in the Worker — a different language,
    # a different repo, a separate deploy. The two drifted three times, each
    # one silent: accents dropped on one side only (1,137 of 4,561 entries
    # could repeat), non-latin characters deleted (20 Korean/Japanese titles
    # folded to "" and collided as one song), and hangul left decomposed so a
    # Korean title did not match itself.
    #
    # Folding on ONE side makes that class of bug impossible rather than
    # currently-fixed. Newline, not comma: 231 of 4,561 banked titles contain a
    # comma and none contain a newline, so a comma-joined list of raw titles
    # would corrupt 5% of the exclusions.
    blocked = {
        identity.title_key(line) for line in (exclude or "").splitlines() if line.strip()
    }

    from hearqa_ai.party import jukebox

    try:
        entries = await jukebox.build_pool(
            seeds=parsed,
            exclude=blocked,
            limit=max(1, min(limit, 60)),
            shuffle_seed=shuffle or None,
            # The artists just heard, so a refill does not open with the artist
            # the previous batch closed on — a seam a room hears as a repeat.
            recent_artists=[a.strip() for a in (recent or "").splitlines() if a.strip()],
        )
    except Exception as exc:  # a quiet room must never become a broken one
        log.warning("jukebox_failed", error=str(exc)[:120])
        return PartySearchResponse(items=[])

    return PartySearchResponse(items=[PartyTrack(**_menu_entry_to_track(e)) for e in entries])


@router.get("/similar", response_model=PartySearchResponse)
async def similar_party(
    request: Request,
    seed: str,
    country: str | None = None,
    lang: str | None = None,
) -> PartySearchResponse:
    """Suggestions for when the queue runs dry mid-party.

    Reuses the existing radio builder, so "what should we sing next" is the
    same machinery as a music station rather than a second recommender.

    UNBIASED, like `/search`. The radio builder returns the ORIGINAL
    recordings, and that is now exactly what a party wants: people sing over
    the real record with synced lyrics on screen, never a re-recorded backing
    track. This used to append " karaoke" to the seed, which steered the whole
    dry-queue rail onto imitation uploads.
    """
    _rate_limit(request)

    from hearqa_ai.home.radio import build_radio_batch

    try:
        from hearqa_ai.home.stations import is_station_seed

        batch = await build_radio_batch(
            f"party:{uuid.uuid4().hex[:8]}",
            seed,
            country=country,
            limit=8,
            lang=lang,
            # ⚠️ A SEMENTE DE UMA FESTA PODE SER GÊNERO OU ARTISTA, e esta rota
            # não sabe qual — a fila secou e o `seed` veio do que estava
            # tocando. Omitir caía no default `False`, que não é "não sei": com
            # `country`/`lang` na mão, `pool_key` passava a ler e escrever num
            # pool paralelo ao que o app de música usa para a mesma semente.
            #
            # Mesma resolução do `/radio` (`RadioRequest.is_genre`), pela mesma
            # fonte de verdade: o catálogo de estações vive neste servidor.
            genre=is_station_seed(seed),
        )
    except Exception as exc:
        log.warning("party_similar_failed", error=str(exc))
        return PartySearchResponse(items=[])

    # Same playability rule as `search_party` — a dry queue is exactly when a
    # party can least afford "no suggestions" (see `_playable_tracks`).
    return PartySearchResponse(items=_playable_tracks(list(batch)))


class PartyPlaybackFailedRequest(BaseModel):
    """Input for /v1/party/playback-failed."""

    query: str = Field(..., min_length=1, max_length=500)
    """The query whose stored menu produced the dead video."""
    videoId: str = Field(..., min_length=1, max_length=512)
    """What the stage actually tried to play."""
    artist: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=300)
    """The song key's inputs, when the stage knows them. A menu is stored under
    BOTH a query alias and a song key, so an eviction that only reached one
    would leave the dead entry live on the other."""
    reason: Literal["unavailable", "embed_blocked"]
    """Why it failed. ONLY these two evict — same rule as the music app's
    `/v1/home/playback-failed`.

    They mean the upload is gone or can never be embedded, which is a permanent
    property of the video. Network drops and autoplay blocks are properties of
    the CLIENT's moment: treating those as evidence would let one guest on bad
    hotel wifi clear menu entries for everyone."""


class PartyPlaybackFailedResponse(BaseModel):
    ok: bool = True
    forgotten: bool = False


@router.post("/playback-failed", response_model=PartyPlaybackFailedResponse)
async def party_playback_failed(
    req: PartyPlaybackFailedRequest,
) -> PartyPlaybackFailedResponse:
    """Drop ONE dead entry from a stored menu.

    THE eviction trigger for the karaoke menu index. Without it the index has
    no TTL and no invalidation, which is a permanent wrong answer: a deleted
    upload would sit in the menu forever and every future party would be handed
    the same broken card.

    The karaoke stage previously treated a dead video as indistinguishable from
    a finished song — `onError` called `fireEnded()`, so the room saw the song
    silently skip and nothing was ever learned from it (`tv-karaoke.html`).

    Surgical by design: one dead upload says nothing about the other seven
    entries, so only the reported one is removed. Dropping the whole menu would
    re-pay 100 units to rediscover videos that were never broken.

    Unauthenticated and fire-and-forget, like the music app's equivalent: the
    report is about global catalogue data, not about the guest. Worst case if
    abused, a song re-pays quota on its next search and re-indexes — the
    pre-index behaviour, not a broken product.
    """
    # ONE eviction path, surgical for both apps. Music's old `forget()` dropped
    # the WHOLE row, which was right when a row held one answer and wrong now:
    # one dead upload says nothing about the other seven, and dropping them
    # would re-pay ~100 units to rediscover videos that were never broken.
    from hearqa_ai.home.discovery import song_key as sk_mod
    from hearqa_ai.home.discovery import song_store

    forgotten = False
    keys = []
    if req.artist and req.title:
        keys.append(sk_mod.parts(req.artist, req.title))
    for k in await song_store.resolve_alias(sk_mod.alias(req.query)):
        keys.append(k)
    for key in keys:
        if await song_store.forget_candidate(key, req.videoId):
            forgotten = True

    if forgotten:
        log.info(
            "party_menu_entry_evicted",
            query=req.query[:60],
            video_id=req.videoId[:64],
            reason=req.reason,
        )
    return PartyPlaybackFailedResponse(ok=True, forgotten=forgotten)


class PartyRotateRequest(BaseModel):
    code: str = Field(max_length=16)


class PartyRotateResponse(BaseModel):
    code: str
    join_url: str
    host_token: str
    expires_in: int


@router.post("/rotate", response_model=PartyRotateResponse)
async def rotate_party_code(
    req: PartyRotateRequest,
    user_sub: str = Depends(get_user_sub),
) -> PartyRotateResponse:
    """Give the party a new join code, ejecting every current guest.

    THE way a host removes someone. Authenticated and owner-checked, unlike
    every other party endpoint: this is destructive to everyone in the room, so
    knowing the code is not sufficient — a guest holding it must not be able to
    eject the party they were invited to.

    Rotation moves BOTH halves together. Bumping the epoch alone does not
    remove anyone: the room's copy lives in Durable Object storage while `join`
    reads `codeEpoch` from DynamoDB, so an ejected guest could rejoin with the
    same code and be minted a fresh, valid token. `store.rotate_code` retires
    the old code and raises the epoch in one step.

    Returns a NEW host token, because the host's own token carries the old
    epoch and the room will refuse it on the next connect.
    """
    party = await store.get_party(req.code.strip().upper())
    if not party:
        raise HTTPException(
            status_code=404,
            detail="That party code isn't active. Check the code on the TV.",
        )
    if str(party.get("ownerSub", "")) != user_sub:
        # Deliberately the same 404 as an unknown code: confirming that a code
        # exists but belongs to someone else is information a guest holding it
        # has no need for.
        raise HTTPException(
            status_code=404,
            detail="That party code isn't active. Check the code on the TV.",
        )

    new_code = _gen_code()
    updated = await store.rotate_code(old_code=req.code.strip().upper(), new_code=new_code)
    if not updated:
        raise HTTPException(
            status_code=404,
            detail="That party code isn't active. Check the code on the TV.",
        )

    host_token, expires_in = _mint_guest_token(
        party_id=str(updated["partyId"]),
        guest_id=user_sub,
        name="Host",
        role="host",
        code_epoch=int(updated["codeEpoch"]),
        party_expires_at=_DURABLE_PARTY_EXP,
    )
    return PartyRotateResponse(
        code=new_code,
        join_url=f"{_WEB_BASE}/party/?c={new_code}",
        host_token=host_token,
        expires_in=expires_in,
    )


class SyncOffsetResponse(BaseModel):
    videoId: str
    offsetSeconds: float


class SyncOffsetRequest(BaseModel):
    videoId: str = Field(..., min_length=1, max_length=512)
    offsetSeconds: float = Field(..., ge=-30.0, le=30.0)
    """Seconds to shift the lyrics by. Bounded at the schema so a malformed
    client cannot propose a correction the store would only clamp anyway."""


@router.get("/sync-offset", response_model=SyncOffsetResponse)
async def get_sync_offset(videoId: str) -> SyncOffsetResponse:
    """The learned lyric offset for a recording, or 0.

    Unauthenticated: this is global catalogue data, not user data, and the TV
    needs it before anyone has joined the room.
    """
    return SyncOffsetResponse(
        videoId=videoId, offsetSeconds=await sync_store.get_offset(videoId)
    )


@router.post("/sync-offset", response_model=SyncOffsetResponse)
async def set_sync_offset(req: SyncOffsetRequest) -> SyncOffsetResponse:
    """Record one room's correction, and return the new blended value.

    An offset is a property of the RECORDING — if an upload's audio starts 4.5s
    later than its lyric set claims, that is true for everyone who plays it. So
    a correction made at one party helps every later one, instead of dying in
    that TV's localStorage.

    Unauthenticated for the same reason as `/playback-failed`: the report is
    about a piece of global catalogue data, not about the guest. Abuse is
    bounded by the ±30s clamp and by averaging across rooms — one bad nudge
    moves an established value by a fraction of a second.
    """
    blended = await sync_store.record_offset(req.videoId, req.offsetSeconds)
    return SyncOffsetResponse(videoId=req.videoId, offsetSeconds=blended)
