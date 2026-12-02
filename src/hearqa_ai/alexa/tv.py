"""Command a television from the SERVER.

WHY THIS EXISTS AT ALL. Every other control-room peer is a client: the phone
sends, the TV receives, and the backend never joins. Alexa breaks that shape —
there is no client in the loop. The Echo posts to us and hangs up, so if
anything is going to reach the television, WE have to be the one that opens the
socket.

THE CREDENTIAL PROBLEM, and why the obvious approach does not work
==================================================================
The natural move is to forward the Alexa account-linking token to the relay.
It fails twice, and both failures are in `hearqa-asr-cf/src/jwt.ts`:

  * `audience: COGNITO_PORTAL_CLIENT_ID` — a token minted for a separate Alexa
    app client fails audience validation outright.
  * `token_use !== 'id'` is rejected, and account linking yields an ACCESS
    token. Worse, a Cognito access token carries NO `email` claim — and email
    is precisely what `TvControlSession` pins the room to.

So the linking token is unusable here, by design rather than by oversight.

What IS usable already exists: `tv/router.py:_mint_access` issues the HS256
bearer a paired television uses, carrying `sub` AND `email`, validating as
`token_use="tv"`, which `mayOpenRoom` admits for exactly one room kind:

    case 'tv':
      return room === 'tvctl';

That is a tighter credential than the one we were tempted to forward — it can
open a control room and nothing else. We mint it for the linked user and use it
to join their own room. The Alexa token's only job is to tell us WHO, via
`validate_jwt`; it never leaves the Lambda.

TWO APPS, TWO ROOMS, TWO VOCABULARIES — and they are NOT interchangeable.

    hearqa-music  room `tvctl-music-<fnv1a(email)>`, derived from the account.
                  Verbs: play_media / pause / resume / stop / next / previous /
                  seek.
    hearqa-tv     room `tvctl-<deviceId>`, from the PAIRING flow. Verbs:
                  play_channel / play_envelope / pause / resume / stop / seek /
                  channel.

Only `pause`, `resume`, `stop` and `seek` are common to both. Sending a music
verb into the TV room is not an error at either end — the relay is an opaque
pipe and the receiver ignores an action it does not dispatch — so the command
simply vanishes. That silence is why the vocabularies below are declared
explicitly per app and pinned by test against both TypeScript receivers.

ROOM ID MUST MATCH THE RECEIVER'S, BYTE FOR BYTE. `hearqa-music/src/lib/
tvRoom.ts` derives `music-<fnv1a(lowercased email)>` and the worker routes on
the `tvctl-` prefix alone, treating the suffix as opaque. The FNV-1a below is a
port of that function and is verified against it in the tests — a mismatch here
does not error, it silently sends into an empty room, which is the failure mode
this docstring exists to prevent.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

_RELAY_URL = "wss://asr.hearqa.com/"

#: Matches `hearqa-music/src/lib/tvRoom.ts`'s ROOM_PREFIX. The worker prepends
#: `tvctl-`; this distinguishes the music app's room from any other keyed on the
#: same account.
_ROOM_PREFIX = "music"

#: A command is fire-and-forget: the TV acts, and the user hears the result from
#: their own television. Alexa's budget is ~8s for the WHOLE turn, most of which
#: the assistant needs, so this leg gets a small slice.
_CONNECT_TIMEOUT_S = 2.5

#: Verbs `hearqa-music/src/lib/tvReceiver.ts` dispatches.
_MUSIC_VERBS = frozenset(
    {"play_media", "pause", "resume", "stop", "next", "previous", "seek"}
)

#: Verbs `hearqa-tv/src/lib/tvControl.ts`'s `TvControlMsg` union declares.
_TV_VERBS = frozenset(
    {"play_channel", "play_envelope", "pause", "resume", "stop", "seek", "channel"}
)

#: Kept for callers that only need "is this dispatchable anywhere".
_VERBS = _MUSIC_VERBS | _TV_VERBS

#: How long to wait for the relay's `connected` frame. It is sent on accept, so
#: it is effectively already in the buffer — this is a guard against a stalled
#: socket, not a real wait. Deliberately far below `_CONNECT_TIMEOUT_S`: see
#: `_read_presence` for why inheriting that budget would cost the whole turn.
_PRESENCE_TIMEOUT_S = 0.4

#: The answers `_deliver` can give. Strings rather than an enum because they are
#: logged as-is and read by humans in CloudWatch.
_DELIVERED = "delivered"
_EMPTY_ROOM = "empty_room"
_UNKNOWN = "unknown"

#: MORE THAN ONE RECEIVER IS LISTENING — a phone and an Android TV signed into
#: the same account, since the music room is keyed on EMAIL alone
#: (`tvRoom.ts`) and the relay broadcasts to every peer.
#:
#: This state existed on the wire all along and was thrown away: the relay
#: sends `{type:'connected', peers:N}` and this module collapsed it to
#: `peers > 1`, so "one device" and "two devices" were indistinguishable. That
#: discard is the whole reason the skill had no vocabulary for a second device.
#:
#: Recovering it costs NOTHING — no new APK, no relay change, no extra round
#: trip. The count is already in the frame that is already read, 0.4s before
#: the command is even sent.
_MULTIPLE = "multiple"

#: `unknown` counts as success: an unreadable presence frame must not turn a
#: working television into a spoken failure. `multiple` counts too, and missing
#: it would be worse — two devices listening is the MOST delivered a command
#: can be, and reporting it as failure would be absurd.
_LOOKS_DELIVERED = frozenset({_DELIVERED, _UNKNOWN, _MULTIPLE})

#: A device whose `online_until` has passed is not worth dialling: the socket
#: would open (the relay admits any valid token) and nothing would be listening,
#: so the command is lost with a success report. Better to say we could not
#: reach it.
_ONLINE_GRACE_S = 0


def fnv1a(text: str) -> str:
    """32-bit FNV-1a, base-36 — a PORT, not a design choice.

    It must agree exactly with `tvRoom.ts`:

        h ^= text.charCodeAt(i);
        h = Math.imul(h, 0x01000193) >>> 0;

    `Math.imul` is 32-bit signed multiplication and `>>> 0` coerces back to
    unsigned, so the mask below is what reproduces JavaScript's arithmetic.
    Deliberately NOT cryptographic: this is a namespace label, and the room's
    email pin is what actually authorises a peer.
    """
    h = 0x811C9DC5
    for ch in text:
        h ^= ord(ch)
        h = (h * 0x01000193) & 0xFFFFFFFF

    # base36, lowercase — JavaScript's Number.prototype.toString(36).
    if h == 0:
        return "0"
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while h:
        out = digits[h % 36] + out
        h //= 36
    return out


def music_room_id(email: str) -> str | None:
    """The room the music app listens in, or None when there is no account.

    None rather than a fallback: an anonymous room would be shared by every
    signed-out install, so one person's commands would reach another's player.
    """
    cleaned = (email or "").strip().lower()
    if not cleaned:
        return None
    return f"tvctl-{_ROOM_PREFIX}-{fnv1a(cleaned)}"


async def send_to_tv(
    *,
    sub: str,
    email: str,
    action: str,
    query: str | None = None,
    position_ms: int | None = None,
    seen: list[str] | None = None,
    state: list[dict] | None = None,
) -> bool:
    """Send one command into a MÚSICA room. True if it was delivered.

    ⚠️ O NOME MENTE, e vale saber antes de ler o corpo: apesar de `send_to_tv`,
    esta função fala com a sala do app de MÚSICA (`music_room_id`, chaveada no
    e-mail). Quem fala com uma televisão pareada é `send_to_paired_tv`, 400
    linhas abaixo. O nome é histórico — quando ele foi escrito só havia uma
    sala — e renomear hoje toca os call sites e os testes, então fica com este
    aviso em vez de uma renomeação às pressas.

    ⚠️ E HOJE NINGUÉM OUVE. O receptor do app de música
    (`hearqa-music/src/lib/tvReceiver.ts`) foi apagado junto com o login antigo:
    o id da sala saía do e-mail da conta, então sem conta o socket nunca abria.
    `tests/alexa/test_tv.py::test_the_MUSIC_vocabulary_has_no_receiver_left`
    prende esse fato. O caminho não mente por isso — `delivered` volta False e
    `assistant.py` diagnostica com `music_presence` antes de responder —, mas
    enquanto não houver receptor, "toque X" pela Alexa não vai tocar no app de
    música.

    NEVER RAISES. A television that is switched off is the normal case, not an
    error — the Echo should say "I could not reach your TV", which needs a
    False, not an exception unwinding the whole turn.

    `seen` is an OPTIONAL out-param carrying the raw presence string, for the
    one caller that can act on the difference between one receiver and two. A
    bool cannot express "delivered to two devices", and widening the return
    type would touch every call site to serve one of them — this is the same
    out-param shape `music_presence` already uses for its slow-close read.
    """
    if action not in _MUSIC_VERBS:
        # Refused rather than sent: the receiver ignores unknown verbs silently,
        # so sending one would report success for something that never happened.
        log.warning("alexa_music_unknown_verb", action=str(action)[:40])
        return False

    room = music_room_id(email)
    if not room:
        return False

    token = _mint_room_token(sub, email)
    if not token:
        return False

    payload: dict[str, Any] = {"type": "control", "action": action}
    if query:
        payload["query"] = query
    if position_ms is not None:
        payload["positionMs"] = position_ms

    return await _attempt(
        room=room, token=token, payload=payload, action=action,
        seen=seen, state=state,
    )


async def music_presence(*, sub: str, email: str) -> str:
    """Whether the music app is open anywhere on this account.

    Same round trip as sending, minus the command: `_deliver` always reports
    presence, so a no-op probe answers "is anyone there" honestly. Used by the
    play path to explain a silent failure instead of narrating success.
    """
    room = music_room_id(email)
    token = _mint_room_token(sub, email)
    if not room or not token:
        return _EMPTY_ROOM

    # O FECHAMENTO LENTO DO SOCKET NÃO PODE APAGAR UMA LEITURA JÁ FEITA.
    #
    # `_deliver` lê a presença e devolve o resultado ANTES do handshake de
    # close, mas o `wait_for` aqui envolve a chamada inteira — então um close
    # demorado estourava o prazo e o resultado correto virava `unknown`.
    # `_attempt` já tinha essa correção; esta função ficou para trás.
    #
    # Medido no celular real (18/08, app aberto e logado, v418): o log interno
    # dizia `alexa_tv_sent presence=delivered` e `music_presence` devolvia
    # `unknown`, três vezes seguidas, sempre em 2,5s cravados.
    #
    # Isso importa mais agora do que antes: a presença passou a ser o que
    # ESCOLHE a explicação falada. Um `unknown` espúrio faz Adi responder
    # "problema de conexão" para um telefone aberto, ligado e na mão do dono.
    presence: list[str] = []
    try:
        return await asyncio.wait_for(
            _deliver(
                room=room, token=token, payload={"type": "ping"}, seen=presence
            ),
            timeout=_CONNECT_TIMEOUT_S,
        )
    except (TimeoutError, asyncio.TimeoutError):
        if presence:
            log.info("alexa_tv_presence_slow_close", presence=presence[0])
            return presence[0]
        return _UNKNOWN
    except Exception:  # noqa: BLE001
        return _UNKNOWN


async def _attempt(
    *,
    room: str,
    token: str,
    payload: dict,
    action: str,
    seen: list[str] | None = None,
    state: list[dict] | None = None,
) -> bool:
    """Run one delivery and flatten it to "did this plausibly land".

    `unknown` counts as TRUE here — see `_deliver`. Callers wanting the
    difference use `_deliver`'s result directly.
    """
    # O ENVIO É O QUE CONTA, NÃO O FECHAMENTO DO SOCKET.
    #
    # `_deliver` registra `alexa_tv_sent` no instante em que o frame sai. Se o
    # prazo estourar DEPOIS disso, o comando já chegou — medido no aparelho
    # real: o log mostrou `alexa_tv_sent presence=delivered`, dois segundos
    # depois `alexa_tv_timeout`, e a música tocou no celular enquanto o backend
    # respondia "não consegui".
    #
    # Um falso negativo aqui é pior que um falso positivo: o usuário ouve
    # "não consegui" com a música tocando, e pede de novo — e o segundo pedido
    # foi o que caiu no paywall da Amazon.
    sent = asyncio.Event()
    try:
        outcome = await asyncio.wait_for(
            _deliver(
                room=room, token=token, payload=payload,
                sent=sent, seen=seen, state=state,
            ),
            timeout=_CONNECT_TIMEOUT_S,
        )
    except (TimeoutError, asyncio.TimeoutError):
        if sent.is_set():
            log.info("alexa_tv_slow_close", action=action)
            return True
        log.info("alexa_tv_timeout", action=action)
        return False
    except Exception as exc:  # noqa: BLE001 - a dark TV must not break the turn
        log.warning("alexa_tv_failed", action=action, error=type(exc).__name__)
        return False
    return outcome in _LOOKS_DELIVERED


def _mint_room_token(sub: str, email: str) -> str | None:
    """A `token_use="tv"` bearer for this account.

    Reuses the pairing flow's minter rather than re-deriving the claims: the
    relay validates issuer, audience and signing key, and a second
    implementation of the same token is a second thing to drift.

    BOTH CLAIMS ARE REQUIRED, and each for a different reason. `email` pins the
    room. `sub` looks redundant here — the room is keyed on email — but the
    relay refuses a bearer without one outright:

        if (!sub) throw new AuthError('missing_sub', 'tv token has no sub claim')

    Minting with an empty sub therefore fails at CONNECT, not at send, which
    would have surfaced as "the TV never responds". Found by reading jwt.ts,
    not by testing against the live relay.
    """
    if not sub or not email:
        return None
    try:
        from hearqa_ai.tv.router import _mint_access

        token, _ = _mint_access(sub=sub, email=email)
        return token
    except Exception as exc:  # noqa: BLE001
        # Chiefly a missing `tv_signing_key`, which is a deployment gap rather
        # than a user error — worth a log, not an exception at the Echo.
        log.warning("alexa_tv_no_token", error=type(exc).__name__)
        return None


async def _deliver(
    *,
    room: str,
    token: str,
    payload: dict,
    sent: asyncio.Event | None = None,
    seen: list[str] | None = None,
    state: list[dict] | None = None,
) -> str:
    """Open the room, send, and report WHETHER ANYONE WAS LISTENING.

    NO PERSISTENT CONNECTION. A Lambda is frozen between invocations, so a
    socket held open would be dead by the next utterance while still looking
    alive. Dialling per command costs a round trip and is always correct.

    THIS USED TO RETURN `True` UNCONDITIONALLY, which is how "pausa" with
    nothing open answered "ok, pausei". The relay hands us the answer for free:
    `TvControlSession.ts` sends `{type:'connected', peers:N}` the moment it
    accepts, N INCLUDING us. So `peers > 1` means a real receiver is there.

    Returns one of three states, and the third is not a rounding error:

        delivered   someone else is in the room
        empty_room  we are alone — the app is not open anywhere
        unknown     the frame did not arrive in time, or did not parse

    `unknown` MUST NOT collapse into `empty_room`. A slow network would then
    make a perfectly good television answer "não consegui", which is a worse
    lie than the optimistic one this function was written to fix. Unknown is
    treated as probably-delivered by every caller.
    """
    import websockets

    url = f"{_RELAY_URL}?session_id={room}&token={token}"
    async with websockets.connect(url, open_timeout=_CONNECT_TIMEOUT_S) as ws:
        outcome = await _read_presence(ws)
        if seen is not None:
            # PUBLICADO NO INSTANTE DA LEITURA. O `return` no fim desta função
            # só chega ao chamador se o prazo dele não estourar antes — e o
            # fechamento do socket cabe dentro desse prazo. Quem precisa da
            # presença mesmo num close lento lê daqui. Ver `music_presence`.
            seen.append(outcome)

        # READ THE STATE BEFORE SENDING, which is what makes it the state
        # BEFORE the command — no heuristic needed. Both apps tick telemetry
        # every second and send one immediately on connect, so the frame
        # already in flight describes what was playing when the user spoke.
        # Reading it after the send would race our own command.
        if state is not None:
            frame = await _read_state(ws)
            if frame is not None:
                state.append(frame)

        # SEND EVEN WHEN THE ROOM LOOKS EMPTY. The relay fans out on receive, so
        # a message with nobody listening is simply dropped — sending costs
        # nothing. It also closes the race where the app connects in the
        # microseconds between our presence read and our send: the frame is
        # already on the wire, so a just-joined receiver still gets it.
        await ws.send(json.dumps(payload))
        if sent is not None:
            # O chamador usa isto para distinguir "nunca saiu" de "saiu e o
            # fechamento demorou". Ver `_attempt`.
            sent.set()
        log.info("alexa_tv_sent", action=payload.get("action"), presence=outcome)

    # RESULTADO DECIDIDO NO ENVIO, NÃO NO FECHAMENTO.
    #
    # `async with` fecha o socket na saída e ESPERA o handshake de close do
    # relay. Medido: o comando chegava ao aparelho (`presence=delivered`) e
    # logo depois vinha `alexa_tv_timeout`, porque os 2.5s cobriam conexão +
    # presença + envio + fechamento. Ou seja, um envio bem-sucedido era
    # reportado como falha, e o usuário ouvia "não consegui" com a música a
    # caminho.
    #
    # O `return` sai do `with` com o resultado já em mãos: o fechamento ainda
    # acontece, mas não pode mais transformar sucesso em erro.
    return outcome


async def _read_presence(ws: Any) -> str:
    """Read the relay's `connected` frame. Never raises, never blocks long.

    THE TIMEOUT IS NOT OPTIONAL AND NOT INHERITED. `websockets` 16.0 —
    the version installed here — has NO `timeout=` parameter on `recv()`
    (verified: the signature is `(self, decode=None)`). A bare `await recv()`
    in an empty room therefore blocks until the CALLER's 2.5s budget expires,
    and `_control_tv` tries two rooms in sequence, so a switched-off television
    would eat 5 of Alexa's ~8 seconds and the user would hear the skill fail.
    Hence a short, independent `wait_for` here.
    """
    try:
        raw = await asyncio.wait_for(ws.recv(), timeout=_PRESENCE_TIMEOUT_S)
        frame = json.loads(raw)
    except Exception:  # noqa: BLE001 - timeout, bad JSON, closed socket
        return _UNKNOWN

    if frame.get("type") != "connected":
        return _UNKNOWN
    peers = frame.get("peers")
    if not isinstance(peers, int):
        return _UNKNOWN

    # `peers` COUNTS US, so 1 is an empty room and 2 is one receiver.
    #
    # STRICTLY GREATER for the empty check — `>= 1` is always true and would
    # silently restore the very bug this function exists to fix.
    #
    # THREE OR MORE is a second receiver, and it is reported rather than
    # flattened. Every caller that only cares "did it land" keeps working
    # through `_LOOKS_DELIVERED`; the one caller that can act on the
    # difference now can.
    if peers <= 1:
        return _EMPTY_ROOM
    return _DELIVERED if peers == 2 else _MULTIPLE


#: Budget for the `state` frame, on top of `_PRESENCE_TIMEOUT_S`. Both apps
#: tick once a second AND send immediately on connect, so a live receiver
#: answers well inside this. Spent only on transport verbs, never on play,
#: where `peers` already answers the question more cheaply.
_STATE_TIMEOUT_S = 0.6


async def _read_state(ws: Any) -> dict | None:
    """The receiver's `{type:'state', ...}` telemetry. Never raises.

    WHAT IT IS FOR. "pausa" with nothing playing used to answer "Ok." — the
    command was genuinely delivered, so every layer reported success, and the
    skill was honest about the DELIVERY while blind to the EFFECT. The frame
    that closes that gap was already on the wire and simply thrown away.

    ⚠️ `playing: false` DOES NOT MEAN "nothing to resume", and reading it that
    way is the trap this docstring exists for. The two apps mean different
    things by it:

        hearqa-music  `{playing:false, title:'Enter Sandman'}` — PAUSED. A
                      "continua" here is valid and must work.
        hearqa-tv     `{playing:false}` with no title — not in the player at
                      all. Nothing to resume.

    So `title` is what separates "paused" from "idle", and any caller deciding
    whether a transport verb is a no-op must branch on `title`, not `playing`.

    Frames other than `state` are skipped rather than treated as absent: the
    relay may deliver another peer's message first, and giving up on the first
    non-match would make a busy room look idle.
    """
    deadline = asyncio.get_running_loop().time() + _STATE_TIMEOUT_S
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return None
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            frame = json.loads(raw)
        except Exception:  # noqa: BLE001 - timeout, bad JSON, closed socket
            return None
        if isinstance(frame, dict) and frame.get("type") == "state":
            return frame


#: Two televisions seen this recently are BOTH plausibly "the one in the room",
#: so recency does not disambiguate and the user has to be asked. Outside this
#: window the most recent is a good enough guess, and an unnecessary question is
#: worse than a good guess.
_AMBIGUOUS_WINDOW_S = 120


async def paired_tvs(sub: str) -> list[dict]:
    """Every television on this account that is online right now, newest first.

    ONLINE IS REQUIRED — see `paired_tv`. Returns a list because "which one?"
    is only answerable if the caller can see there is more than one.
    """
    if not sub:
        return []
    try:
        import time

        from hearqa_ai.tv import store

        devices = await store.list_user_devices(sub)
    except Exception as exc:  # noqa: BLE001 - a lookup failure is "no TV"
        log.warning("alexa_tv_lookup_failed", error=type(exc).__name__)
        return []

    now = int(time.time())
    live = [d for d in devices if int(d.get("online_until") or 0) >= now - _ONLINE_GRACE_S]
    live.sort(key=lambda d: int(d.get("last_seen_at") or 0), reverse=True)
    return live


def needs_disambiguation(devices: list[dict]) -> bool:
    """Whether asking "which TV?" is worth a turn.

    Only when two are online AND both checked in recently enough that recency
    is not evidence. One television, or one clearly-more-recent television, is
    answered silently.
    """
    if len(devices) < 2:
        return False
    newest = int(devices[0].get("last_seen_at") or 0)
    second = int(devices[1].get("last_seen_at") or 0)
    return abs(newest - second) <= _AMBIGUOUS_WINDOW_S


async def paired_tv(sub: str, preferred_device_id: str | None = None) -> dict | None:
    """The television to command, or None.

    ALEXA HAS NO SCREEN, so unlike the phone remote — which lists the user's TVs
    and lets them tap one — the backend must choose. It picks the most recently
    seen device that is still marked online, because "put it on the TV" spoken
    aloud means the one in the room, and the one in the room is the one that
    just checked in.

    ONLINE IS REQUIRED, not merely preferred. The relay admits any valid token,
    so dialling a TV that has been off for a week SUCCEEDS at the socket layer
    and the command is swallowed by an empty room — reported to the user as
    done. Refusing here is what turns that silent loss into "I could not reach
    your TV".
    """
    live = await paired_tvs(sub)
    if not live:
        log.info("alexa_tv_none_online")
        return None

    # A CHOICE THE USER ALREADY MADE WINS over recency. It lives in the Alexa
    # session, so it expires with the conversation — exactly the right lifetime
    # for "the one in this room", and it cannot go stale across days.
    if preferred_device_id:
        for device in live:
            if str(device.get("device_id")) == preferred_device_id:
                return device

    return live[0]


async def send_to_paired_tv(
    *,
    sub: str,
    email: str,
    action: str,
    preferred_device_id: str | None = None,
    **fields: Any,
) -> bool:
    """Command the IPTV app on the user's paired television.

    A SEPARATE FUNCTION FROM `send_to_tv`, not a flag on it, because the two
    apps share almost nothing: different room derivation (pairing id vs account
    email), different verbs, different payload fields. Collapsing them behind a
    boolean would make it easy to send a music verb to the TV room, which fails
    silently at both ends.
    """
    if action not in _TV_VERBS:
        log.warning("alexa_tv_unknown_verb", action=str(action)[:40])
        return False

    device = await paired_tv(sub, preferred_device_id)
    if not device:
        return False

    token = _mint_room_token(sub, email)
    if not token:
        return False

    payload: dict[str, Any] = {"type": "control", "action": action}
    payload.update({k: v for k, v in fields.items() if v is not None})

    # `online_until` STAYS THE PRIMARY SIGNAL HERE, unlike the music room.
    # `hearqa-website`'s phone remote (`useTvControl.ts:99`) joins these same
    # `tvctl-{deviceId}` rooms, so a peer may be a remote with the television
    # switched off — `peers > 1` proves somebody is connected, not that a screen
    # is on. The device's own heartbeat is what proves the latter.
    room = f"tvctl-{device['device_id']}"
    return await _attempt(room=room, token=token, payload=payload, action=action)
