"""Commanding a TV from the server.

THE FAILURE THIS FILE EXISTS TO PREVENT is silent: if the room id stops
matching `hearqa-music/src/lib/tvRoom.ts`, nothing errors. The command is
delivered perfectly into an empty room and the television simply never moves.
So the cross-repo agreement is pinned with values computed by the REAL
JavaScript, not by re-deriving them here with the same code under test.
"""

from __future__ import annotations

import asyncio
import pathlib
import re

import pytest


def _read_repo(relative: str) -> str:
    """A sibling repo's source, read from the monorepo root."""
    root = pathlib.Path(__file__).resolve().parents[3]
    return (root / relative).read_text(encoding="utf-8")

from hearqa_ai.alexa import tv as mod
from hearqa_ai.alexa.tv import fnv1a, music_room_id, send_to_tv


class TestTheRoomIdMatchesTheReceiver:
    #: Computed by running the receiver's fnv1a under node — NOT by this module:
    #:     h ^= text.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0;
    #: then `h.toString(36)`. Re-verify with node, never with this port, or the
    #: test stops being a cross-language check and just agrees with itself.
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("founder@example.com", "1bd7fq1"),
            ("a", "1r9wi7g"),
            ("", "ztntfp"),
            ("helmut@hearqa.com", "rk9l11"),
            ("josé@exemplo.com.br", "1wbvqzx"),   # non-ASCII: charCodeAt vs ord
            ("ZZZ", "bms3p9"),
            ("test@test.test", "yftfez"),
            ("x" * 50, "13xs8j1"),                 # long enough to wrap 32 bits
        ],
    )
    def test_the_hash_agrees_with_the_javascript(self, text, expected) -> None:
        assert fnv1a(text) == expected

    def test_the_room_carries_the_prefix_the_worker_routes_on(self) -> None:
        """`worker.ts` routes on `tvctl-` alone and treats the rest as opaque.
        Without the prefix the socket lands in an ASR room instead."""
        assert music_room_id("founder@example.com") == "tvctl-music-1bd7fq1"

    def test_case_and_whitespace_fold(self) -> None:
        """The receiver lowercases before hashing; if we did not, the same
        person would get two different rooms depending on how they typed it."""
        assert music_room_id("  Founder@Example.COM ") == music_room_id("founder@example.com")

    def test_no_email_means_NO_ROOM_rather_than_a_shared_one(self) -> None:
        """A fallback room would be shared by every signed-out install, so one
        person's commands would reach another's player."""
        assert music_room_id("") is None
        assert music_room_id("   ") is None


class TestItRefusesToPretendItSent:
    @pytest.mark.asyncio
    async def test_an_UNKNOWN_VERB_is_refused_rather_than_sent(self, monkeypatch) -> None:
        """The receiver ignores verbs it does not implement, so sending one
        would report success for something that never happened."""
        sent: list = []

        async def _capture(**kw):
            sent.append(kw)
            return mod._DELIVERED  # so ONLY the allowlist can return False

        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _capture)
        assert await send_to_tv(sub="s", email="a@b.com", action="self_destruct") is False
        assert sent == [], "an unimplemented verb must never reach the wire"

    def test_the_MUSIC_vocabulary_has_no_receiver_left(self) -> None:
        """⚠️ O APP DE MÚSICA NÃO RECEBE MAIS COMANDO REMOTO.

        Este teste prendia `_MUSIC_VERBS` contra o `switch` de
        `hearqa-music/src/lib/tvReceiver.ts`, para que um verbo enviado sempre
        tivesse quem o despachasse. Esse arquivo foi apagado com o login: o id
        da sala saía do e-mail da conta (`tvRoom.ts`), então sem conta
        `useTvReceiver` nunca abria socket — 738 linhas inalcançáveis.

        O que sobra é o par VIVO, Alexa -> TV, preso pelo teste abaixo. Este
        passa a guardar o fato que o substituiu: enquanto não houver receptor,
        mandar um verbo de música é mandar para lugar nenhum.
        """
        import pathlib as _pl

        raiz = _pl.Path(__file__).resolve().parents[3]
        assert not (raiz / "hearqa-music/src/lib/tvReceiver.ts").exists(), (
            "o receptor voltou ao app de música — então este teste tem de "
            "voltar a prender `_MUSIC_VERBS` contra o `switch` dele"
        )

    def test_the_TV_vocabulary_matches_tvControl_ts(self) -> None:
        """Same pin against `hearqa-tv`'s `TvControlMsg` union.

        The two apps share only pause/resume/stop/seek. Sending a music verb
        into the TV room is an error at NEITHER end — the relay is an opaque
        pipe and the receiver ignores unknown actions — so the command simply
        disappears. This test is what makes that impossible.
        """
        src = _read_repo("hearqa-tv/src/lib/tvControl.ts")
        start = src.index("export type TvControlMsg =")
        body = src[start : start + re.search(r";\s*\n", src[start:]).end()]
        declared = set(re.findall(r"action:\s*'([a-z_]+)'", body))
        assert len(declared) >= 5, "precondition: the union parsed"
        assert mod._TV_VERBS == declared

    def test_the_two_vocabularies_are_NOT_interchangeable(self) -> None:
        """Guards the assumption the routing rests on. If these ever became
        equal, `control_tv`'s music-then-TV fallback would send skip commands
        into the TV room, and the split would be pointless complexity."""
        assert mod._MUSIC_VERBS != mod._TV_VERBS
        assert "next" not in mod._TV_VERBS, "a skip must not leak into the TV room"
        assert "play_channel" not in mod._MUSIC_VERBS

    @pytest.mark.asyncio
    async def test_a_token_without_a_SUB_is_never_minted(self, monkeypatch) -> None:
        """`jwt.ts` refuses a tv bearer with no sub — at CONNECT, which would
        surface as 'the TV never responds' rather than as an auth error.

        ASSERTS THE MINTER IS NOT CALLED, not merely that the result is None:
        locally there is no `tv_signing_key`, so `_mint_access` returns None
        anyway and a `is None` assertion passes even with the guard deleted.
        Mutation testing caught exactly that.
        """
        called: list = []

        def _mint(**kw):
            called.append(kw)
            return ("tok", 900)

        monkeypatch.setattr("hearqa_ai.tv.router._mint_access", _mint)
        assert mod._mint_room_token("", "a@b.com") is None
        assert called == [], "a sub-less token must not even be minted"
        # And the guard is what did it — with a sub, the same minter IS reached.
        assert mod._mint_room_token("real-sub", "a@b.com") == "tok"

    @pytest.mark.asyncio
    async def test_no_room_means_no_socket_is_opened(self, monkeypatch) -> None:
        opened: list = []
        monkeypatch.setattr(mod, "_deliver", lambda **kw: opened.append(kw))
        assert await send_to_tv(sub="s", email="", action="pause") is False
        assert opened == []


class TestADarkTelevisionIsNotAnError:
    """A TV that is switched off is the normal case. The Echo should say it
    could not reach it — which needs a False, not an exception unwinding the
    whole turn."""

    @pytest.mark.asyncio
    async def test_a_CONNECTION_FAILURE_returns_false(self, monkeypatch) -> None:
        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")

        async def _boom(**_kw):
            raise OSError("connection refused")

        monkeypatch.setattr(mod, "_deliver", _boom)
        assert await send_to_tv(sub="s", email="a@b.com", action="pause") is False

    @pytest.mark.asyncio
    async def test_a_HANGING_relay_gives_up_inside_the_budget(self, monkeypatch) -> None:
        """Alexa allows ~8s for the whole turn; a hung socket must not eat it."""
        import asyncio
        import time

        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_CONNECT_TIMEOUT_S", 0.05)

        async def _hang(**_kw):
            await asyncio.sleep(30)

        monkeypatch.setattr(mod, "_deliver", _hang)
        started = time.monotonic()
        assert await send_to_tv(sub="s", email="a@b.com", action="pause") is False
        assert time.monotonic() - started < 5, "the timeout did not apply"


class TestTheEnvelopeTheReceiverExpects:
    @pytest.mark.asyncio
    async def test_a_play_carries_the_query(self, monkeypatch) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return mod._DELIVERED

        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _capture)
        assert await send_to_tv(
            sub="s", email="a@b.com", action="play_media", query="Raul Seixas"
        ) is True
        # `type: control` is what tvReceiver.ts filters on before dispatching.
        assert seen["payload"] == {
            "type": "control", "action": "play_media", "query": "Raul Seixas"
        }
        assert seen["room"] == "tvctl-music-" + fnv1a("a@b.com")

    @pytest.mark.asyncio
    async def test_a_seek_carries_MILLISECONDS(self, monkeypatch) -> None:
        """The receiver divides by 1000 to reach `controls.seek`. Sending
        seconds here would seek a thousand times too far."""
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return mod._DELIVERED

        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _capture)
        await send_to_tv(sub="s", email="a@b.com", action="seek", position_ms=90_000)
        assert seen["payload"]["positionMs"] == 90_000

    @pytest.mark.asyncio
    async def test_a_bare_transport_verb_sends_no_extra_keys(self, monkeypatch) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return mod._DELIVERED

        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _capture)
        await send_to_tv(sub="s", email="a@b.com", action="next")
        assert seen["payload"] == {"type": "control", "action": "next"}


class TestChoosingWhichTelevision:
    """Alexa has no screen, so unlike the phone remote — which lists the user's
    TVs and lets them tap one — the backend must choose."""

    @pytest.mark.asyncio
    async def test_an_OFFLINE_tv_is_not_chosen(self, monkeypatch) -> None:
        """The relay admits any valid token, so dialling a TV that has been off
        for a week SUCCEEDS at the socket layer and the command is swallowed by
        an empty room — reported to the user as done."""
        import time

        now = int(time.time())

        async def _devices(_sub):
            return [{"device_id": "d1", "online_until": now - 3600, "last_seen_at": now}]

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _devices)
        assert await mod.paired_tv("u1") is None

    @pytest.mark.asyncio
    async def test_the_MOST_RECENTLY_SEEN_online_tv_wins(self, monkeypatch) -> None:
        """'Put it on the TV' spoken aloud means the one in the room, and the
        one in the room is the one that just checked in."""
        import time

        now = int(time.time())

        async def _devices(_sub):
            return [
                {"device_id": "bedroom", "online_until": now + 60, "last_seen_at": now - 900},
                {"device_id": "living", "online_until": now + 60, "last_seen_at": now - 10},
                {"device_id": "old", "online_until": now - 99, "last_seen_at": now},
            ]

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _devices)
        chosen = await mod.paired_tv("u1")
        assert chosen and chosen["device_id"] == "living"

    @pytest.mark.asyncio
    async def test_a_LOOKUP_FAILURE_means_no_tv_rather_than_a_crash(
        self, monkeypatch
    ) -> None:
        async def _boom(_sub):
            raise RuntimeError("dynamo is down")

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _boom)
        assert await mod.paired_tv("u1") is None


class TestCommandingTheIptvApp:
    @pytest.mark.asyncio
    async def test_it_uses_the_PAIRING_room_not_the_account_room(
        self, monkeypatch
    ) -> None:
        """The whole point of this work: `hearqa-tv` joins `tvctl-{deviceId}`
        from pairing, NOT the email-derived room the music app uses. Sending to
        the wrong one lands in an empty room and reports success."""
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return mod._DELIVERED

        async def _device(_sub, _pref=None):
            return {"device_id": "dev-abc", "label": "TV"}

        monkeypatch.setattr(mod, "paired_tv", _device)
        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _capture)

        assert await mod.send_to_paired_tv(
            sub="u1", email="a@b.com", action="play_channel", channelId="c9"
        ) is True
        assert seen["room"] == "tvctl-dev-abc"
        assert seen["room"] != mod.music_room_id("a@b.com")
        assert seen["payload"] == {
            "type": "control", "action": "play_channel", "channelId": "c9"
        }

    @pytest.mark.asyncio
    async def test_a_MUSIC_verb_is_refused_for_the_tv_room(self, monkeypatch) -> None:
        """`next` exists only in the music vocabulary. The TV receiver would
        ignore it silently, so it must never be sent."""
        sent: list = []

        async def _capture(**kw):
            sent.append(kw)
            return mod._DELIVERED

        async def _device(_sub, _pref=None):
            return {"device_id": "d"}

        # A REACHABLE TV, deliberately: without this the call returns False
        # because no device was found, which passes even with the verb guard
        # deleted. Mutation testing caught exactly that.
        monkeypatch.setattr(mod, "paired_tv", _device)
        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _capture)
        assert await mod.send_to_paired_tv(
            sub="u1", email="a@b.com", action="next"
        ) is False
        assert sent == [], "a music verb must never reach the TV room"

    @pytest.mark.asyncio
    async def test_NO_ONLINE_TV_means_no_socket_is_opened(self, monkeypatch) -> None:
        sent: list = []

        async def _none(_sub, _pref=None):
            return None

        async def _capture(**kw):
            sent.append(kw)
            return mod._DELIVERED

        monkeypatch.setattr(mod, "paired_tv", _none)
        monkeypatch.setattr(mod, "_deliver", _capture)
        assert await mod.send_to_paired_tv(
            sub="u1", email="a@b.com", action="play_channel", channelId="c1"
        ) is False
        assert sent == []

    @pytest.mark.asyncio
    async def test_empty_fields_are_not_put_on_the_wire(self, monkeypatch) -> None:
        seen: dict = {}

        async def _capture(**kw):
            seen.update(kw)
            return mod._DELIVERED

        async def _device(_sub, _pref=None):
            return {"device_id": "d"}

        monkeypatch.setattr(mod, "paired_tv", _device)
        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _capture)
        await mod.send_to_paired_tv(
            sub="u1", email="a@b.com", action="pause", positionMs=None
        )
        assert seen["payload"] == {"type": "control", "action": "pause"}


class TestItKnowsWhetherAnyoneWasListening:
    """The fix for the worst bug in the integration.

    `_deliver` used to `return True` unconditionally, so "pausa" with nothing
    open answered "ok, pausei". The relay hands us the answer for free — these
    tests pin that we read it, and that reading it can never cost the turn.
    """

    @staticmethod
    def _ws(frame, *, hang: bool = False):
        """A socket that replies with `frame`, or never replies at all."""
        sent: list[str] = []

        class _WS:
            async def recv(self):
                if hang:
                    await asyncio.sleep(30)
                return frame

            async def send(self, text):
                sent.append(text)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

        return _WS(), sent

    async def _deliver_with(self, monkeypatch, frame, *, hang: bool = False):
        ws, sent = self._ws(frame, hang=hang)

        class _Mod:
            @staticmethod
            def connect(*_a, **_k):
                return ws

        monkeypatch.setitem(__import__("sys").modules, "websockets", _Mod)
        outcome = await mod._deliver(room="r", token="t", payload={"action": "pause"})
        return outcome, sent

    @pytest.mark.asyncio
    async def test_a_room_with_a_listener_is_DELIVERED(self, monkeypatch) -> None:
        out, sent = await self._deliver_with(
            monkeypatch, '{"type":"connected","peers":2}'
        )
        assert out == mod._DELIVERED
        assert sent, "the command must still be sent"

    @pytest.mark.asyncio
    async def test_being_ALONE_in_the_room_is_reported(self, monkeypatch) -> None:
        """`peers` counts US. Alone means the app is not open anywhere."""
        out, _ = await self._deliver_with(
            monkeypatch, '{"type":"connected","peers":1}'
        )
        assert out == mod._EMPTY_ROOM

    @pytest.mark.asyncio
    async def test_it_SENDS_ANYWAY_when_the_room_looks_empty(
        self, monkeypatch
    ) -> None:
        """Fan-out-on-receive means an unheard message is simply dropped, and
        sending closes the race where the app joins between our read and our
        send. Skipping the send would lose that just-joined receiver."""
        _, sent = await self._deliver_with(
            monkeypatch, '{"type":"connected","peers":1}'
        )
        assert sent, "a command must be sent even into an apparently empty room"

    @pytest.mark.asyncio
    async def test_an_UNREADABLE_frame_is_unknown_NOT_empty(
        self, monkeypatch
    ) -> None:
        """Collapsing unknown into empty would make a slow network tell a
        working television it could not be reached — a worse lie than the
        optimistic bug this replaced."""
        for frame in ('not json at all', '{"type":"peer","peers":9}', '{"type":"connected"}'):
            out, _ = await self._deliver_with(monkeypatch, frame)
            assert out == mod._UNKNOWN, f"{frame!r} should be unknown"

    @pytest.mark.asyncio
    async def test_a_SILENT_relay_cannot_eat_the_turn(self, monkeypatch) -> None:
        """THE REGRESSION THAT IS INVISIBLE TO A RETURN-VALUE ASSERTION.

        `websockets` 16.0 has no `timeout=` on `recv()`, so an unguarded read
        blocks until the CALLER's 2.5s budget — and `_control_tv` tries two
        rooms, so a switched-off TV would eat 5 of Alexa's ~8 seconds. Only
        elapsed time catches this.
        """
        import time

        started = time.monotonic()
        out, sent = await self._deliver_with(monkeypatch, "", hang=True)
        elapsed = time.monotonic() - started

        assert out == mod._UNKNOWN
        assert sent, "a stalled presence read must not stop the command"
        assert elapsed < 1.5, f"presence read took {elapsed:.2f}s — the guard is gone"

    @pytest.mark.asyncio
    async def test_unknown_counts_as_delivered_at_the_boundary(
        self, monkeypatch
    ) -> None:
        """`_attempt` flattens to bool for callers; unknown must be optimistic."""
        async def _unknown(**_kw):
            return mod._UNKNOWN

        monkeypatch.setattr(mod, "_deliver", _unknown)
        assert await mod._attempt(room="r", token="t", payload={}, action="pause") is True

    @pytest.mark.asyncio
    async def test_empty_room_is_a_FAILURE_at_the_boundary(self, monkeypatch) -> None:
        async def _empty(**_kw):
            return mod._EMPTY_ROOM

        monkeypatch.setattr(mod, "_deliver", _empty)
        assert await mod._attempt(room="r", token="t", payload={}, action="pause") is False


class TestChoosingBetweenTelevisions:
    """Alexa has no screen, so the backend must choose — but choosing WRONG
    means the bedroom wakes up when you asked in the lounge."""

    @staticmethod
    def _devices(gap_s: int):
        now = 2_000_000_000
        return [
            {"device_id": "living", "label": "Sala",
             "online_until": now + 60, "last_seen_at": now - 10},
            {"device_id": "bed", "label": "Quarto",
             "online_until": now + 60, "last_seen_at": now - 10 - gap_s},
        ]

    def test_two_RECENT_televisions_are_ambiguous(self) -> None:
        assert mod.needs_disambiguation(self._devices(5)) is True

    def test_a_CLEARLY_OLDER_second_tv_is_not_ambiguous(self) -> None:
        """An unnecessary question is worse than a good guess."""
        assert mod.needs_disambiguation(self._devices(9999)) is False

    def test_one_television_is_never_ambiguous(self) -> None:
        assert mod.needs_disambiguation(self._devices(0)[:1]) is False
        assert mod.needs_disambiguation([]) is False

    @pytest.mark.asyncio
    async def test_a_REMEMBERED_choice_beats_recency(self, monkeypatch) -> None:
        """The whole point of session memory: asked once, obeyed after."""
        async def _list(_sub):
            return self._devices(5)

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _list)
        chosen = await mod.paired_tv("u1", "bed")
        assert chosen and chosen["device_id"] == "bed"

    @pytest.mark.asyncio
    async def test_a_STALE_remembered_choice_falls_back(self, monkeypatch) -> None:
        """The remembered TV was switched off mid-conversation. Falling back to
        a live one beats commanding a dark screen."""
        async def _list(_sub):
            return self._devices(5)

        monkeypatch.setattr("hearqa_ai.tv.store.list_user_devices", _list)
        chosen = await mod.paired_tv("u1", "a-tv-that-went-offline")
        assert chosen and chosen["device_id"] == "living"

    @pytest.mark.asyncio
    async def test_the_preference_reaches_the_send_path(self, monkeypatch) -> None:
        seen: dict = {}

        async def _paired(sub, pref=None):
            seen["pref"] = pref
            return {"device_id": "bed"}

        async def _ok(**kw):
            return mod._DELIVERED

        monkeypatch.setattr(mod, "paired_tv", _paired)
        monkeypatch.setattr(mod, "_mint_room_token", lambda s, e: "tok")
        monkeypatch.setattr(mod, "_deliver", _ok)
        await mod.send_to_paired_tv(
            sub="u1", email="a@b.com", action="pause", preferred_device_id="bed"
        )
        assert seen["pref"] == "bed", "the remembered TV was ignored"


class TestASlowCloseIsNotAFailure:
    """MEDIDO NO APARELHO REAL. O log mostrou, em sequência:

        alexa_tv_sent    presence=delivered
        alexa_tv_timeout action=play_media

    e a música TOCOU no celular enquanto o backend respondia "não consegui".
    O `async with` fecha o socket na saída e espera o handshake de close, e os
    2.5s cobriam conexão + presença + envio + fechamento.

    Um falso negativo aqui é pior que um falso positivo: o usuário ouve "não
    consegui" com a música tocando e pede de novo — e foi o segundo pedido que
    caiu no paywall da Amazon.
    """

    @pytest.mark.asyncio
    async def test_a_command_that_WENT_OUT_counts_as_delivered(
        self, monkeypatch
    ) -> None:
        async def _slow_close(*, room, token, payload, sent=None, **_kw):
            if sent is not None:
                sent.set()          # o frame saiu
            await asyncio.sleep(30)  # o fechamento trava

        monkeypatch.setattr(mod, "_deliver", _slow_close)
        monkeypatch.setattr(mod, "_CONNECT_TIMEOUT_S", 0.05)
        ok = await mod._attempt(
            room="r", token="t", payload={"action": "play_media"}, action="play_media"
        )
        assert ok is True, "um envio bem-sucedido foi reportado como falha"

    @pytest.mark.asyncio
    async def test_a_command_that_NEVER_WENT_OUT_still_fails(
        self, monkeypatch
    ) -> None:
        """O guard não pode virar um 'sim' universal: se o frame nunca saiu,
        a resposta continua sendo não."""
        async def _never_sends(*, room, token, payload, sent=None, **_kw):
            await asyncio.sleep(30)

        monkeypatch.setattr(mod, "_deliver", _never_sends)
        monkeypatch.setattr(mod, "_CONNECT_TIMEOUT_S", 0.05)
        ok = await mod._attempt(
            room="r", token="t", payload={"action": "play_media"}, action="play_media"
        )
        assert ok is False


class TestAPresenceReadSurvivesASlowClose:
    """A MESMA ARMADILHA, NA FUNÇÃO QUE FICOU PARA TRÁS.

    `_attempt` ganhou o guard de close lento; `music_presence` não. Medido no
    celular real (18/08, app aberto, logado e em primeiro plano, v418):

        alexa_tv_sent  presence=delivered
        music_presence -> 'unknown'          (3x, sempre 2,5s cravados)

    Ou seja: a leitura ESTAVA correta e era descartada pelo prazo que o
    fechamento do socket estourava.

    Isso passou a doer mais do que antes. A presença virou o sinal que ESCOLHE
    a explicação falada — `empty_room` manda abrir o app, `unknown` fala em
    problema de conexão. Um `unknown` espúrio faz Adi dizer "problema de
    conexão" para um telefone aberto, ligado e na mão do dono: exatamente o
    tipo de resposta errada que motivou todo o diagnóstico.
    """

    @pytest.mark.asyncio
    async def test_a_presence_already_READ_is_not_thrown_away(self, monkeypatch):
        async def _slow_close(*, room, token, payload, sent=None, seen=None):
            if seen is not None:
                seen.append("delivered")   # a presença foi lida
            await asyncio.sleep(30)        # o fechamento trava

        monkeypatch.setattr(mod, "_deliver", _slow_close)
        monkeypatch.setattr(mod, "_mint_room_token", lambda *_a: "tok")
        monkeypatch.setattr(mod, "_CONNECT_TIMEOUT_S", 0.05)
        got = await mod.music_presence(sub="s", email="a@b.com")
        assert got == "delivered", "uma leitura correta virou 'unknown'"

    @pytest.mark.asyncio
    async def test_an_EMPTY_room_read_slowly_is_still_empty(self, monkeypatch):
        """O guard não pode virar 'delivered' universal. Uma sala vazia lida
        devagar continua vazia — senão Adi diria que tocou onde não há nada."""
        async def _slow_close(*, room, token, payload, sent=None, seen=None):
            if seen is not None:
                seen.append("empty_room")
            await asyncio.sleep(30)

        monkeypatch.setattr(mod, "_deliver", _slow_close)
        monkeypatch.setattr(mod, "_mint_room_token", lambda *_a: "tok")
        monkeypatch.setattr(mod, "_CONNECT_TIMEOUT_S", 0.05)
        got = await mod.music_presence(sub="s", email="a@b.com")
        assert got == "empty_room"

    @pytest.mark.asyncio
    async def test_a_read_that_NEVER_HAPPENED_is_unknown(self, monkeypatch):
        """Se a presença nunca foi lida, a resposta honesta é 'unknown' — não
        um palpite. É o que separa 'não sei' de 'sei que está vazio'."""
        async def _never_reads(*, room, token, payload, sent=None, seen=None):
            await asyncio.sleep(30)

        monkeypatch.setattr(mod, "_deliver", _never_reads)
        monkeypatch.setattr(mod, "_mint_room_token", lambda *_a: "tok")
        monkeypatch.setattr(mod, "_CONNECT_TIMEOUT_S", 0.05)
        got = await mod.music_presence(sub="s", email="a@b.com")
        assert got == "unknown"


class TestThePresenceIsPublishedAsSoonAsItIsRead:
    """O `seen` é o canal que faz o guard de close lento funcionar — e ele
    precisa ser testado contra o `_deliver` DE VERDADE.

    Encontrado por mutation testing: apagar o `seen.append(outcome)` deixava a
    suíte inteira verde, porque os testes de close lento substituem `_deliver`
    por um dublê que preenche `seen` sozinho. Ou seja, provavam o guard e não
    provavam a única linha que o alimenta. Com o dublê não há bug possível;
    com o real, há.
    """

    # staticmethod explícito: `= OutraClasse._ws` reamarraria `self`
    # como primeiro argumento e `frame` viraria a classe de teste.
    _ws = staticmethod(TestItKnowsWhetherAnyoneWasListening._ws)

    async def _seen_for(self, monkeypatch, frame):
        ws, _sent = self._ws(frame)

        class _Mod:
            @staticmethod
            def connect(*_a, **_k):
                return ws

        monkeypatch.setitem(__import__("sys").modules, "websockets", _Mod)
        seen: list[str] = []
        out = await mod._deliver(
            room="r", token="t", payload={"action": "pause"}, seen=seen
        )
        return out, seen

    @pytest.mark.asyncio
    async def test_a_listener_is_published(self, monkeypatch) -> None:
        out, seen = await self._seen_for(
            monkeypatch, '{"type":"connected","peers":2}'
        )
        assert seen == [mod._DELIVERED], "a presença lida não foi publicada"
        assert out == mod._DELIVERED, "o retorno e o publicado divergiram"

    @pytest.mark.asyncio
    async def test_an_empty_room_is_published_too(self, monkeypatch) -> None:
        """Publicar só o caso bom transformaria uma sala vazia lida devagar em
        `unknown`, que fala de conexão em vez de mandar abrir o app."""
        out, seen = await self._seen_for(
            monkeypatch, '{"type":"connected","peers":1}'
        )
        assert seen == [mod._EMPTY_ROOM]
        assert out == mod._EMPTY_ROOM


class TestASecondDeviceIsCountedInsteadOfDiscarded:
    """A sala de música é chaveada só pelo E-MAIL (`tvRoom.ts`), e o relay faz
    broadcast — então um celular e uma Android TV na mesma conta estão os DOIS
    nela e os dois tocam.

    A contagem estava na linha o tempo todo: o relay manda
    `{type:'connected', peers:N}` e este módulo colapsava para `peers > 1`,
    tornando "um aparelho" e "dois aparelhos" indistinguíveis. Esse descarte é
    a razão inteira de a skill não ter vocabulário para o segundo aparelho.

    Recuperar não custa NADA: nenhum APK, nenhuma mudança no relay, nenhuma ida
    a mais — o número já vem no frame que já é lido, 0,4s antes de enviar.
    """

    # `staticmethod` explícito: `= OutraClasse._ws` reamarra `self` como
    # primeiro argumento posicional, e o frame vira a instância de teste.
    # Já errei isto antes neste mesmo arquivo.
    _ws = staticmethod(TestItKnowsWhetherAnyoneWasListening._ws)

    async def _presence_for(self, monkeypatch, peers: int):
        ws, _ = self._ws(f'{{"type":"connected","peers":{peers}}}')

        class _Mod:
            @staticmethod
            def connect(*_a, **_k):
                return ws

        monkeypatch.setitem(__import__("sys").modules, "websockets", _Mod)
        return await mod._deliver(room="r", token="t", payload={"action": "pause"})

    @pytest.mark.asyncio
    async def test_one_receiver_is_delivered(self, monkeypatch) -> None:
        """`peers` CONTA A GENTE, então 2 é um aparelho ouvindo."""
        assert await self._presence_for(monkeypatch, 2) == mod._DELIVERED

    @pytest.mark.asyncio
    async def test_two_receivers_are_reported_as_multiple(self, monkeypatch) -> None:
        assert await self._presence_for(monkeypatch, 3) == mod._MULTIPLE

    @pytest.mark.asyncio
    async def test_an_empty_room_is_still_empty(self, monkeypatch) -> None:
        """`>= 1` seria sempre verdade e restauraria em silêncio o bug que esta
        função existe para impedir."""
        assert await self._presence_for(monkeypatch, 1) == mod._EMPTY_ROOM

    def test_multiple_COUNTS_AS_DELIVERED(self) -> None:
        """Dois aparelhos ouvindo é o MAIS entregue que um comando pode estar;
        reportar isso como falha seria absurdo — e é o que aconteceria se
        `multiple` ficasse fora deste conjunto."""
        assert mod._MULTIPLE in mod._LOOKS_DELIVERED

    @pytest.mark.asyncio
    async def test_the_raw_presence_reaches_a_caller_that_asks(
        self, monkeypatch
    ) -> None:
        """Um bool não expressa "entregue a dois aparelhos". O out-param existe
        para o único chamador que sabe agir com a diferença, sem alargar o
        retorno para todos os outros."""
        # `**_kw` deliberadamente: um duplo que fixa a assinatura inteira
        # quebra ao se adicionar um out-param opcional novo, e o que ele
        # verifica não tem nada a ver com isso. Aconteceu cinco vezes nesta
        # base de código.
        async def _fake(*, room, token, payload, sent=None, seen=None, **_kw):
            if seen is not None:
                seen.append(mod._MULTIPLE)
            return mod._MULTIPLE

        monkeypatch.setattr(mod, "_deliver", _fake)
        monkeypatch.setattr(mod, "_mint_room_token", lambda *_a: "tok")
        got: list[str] = []
        ok = await mod.send_to_tv(
            sub="s", email="a@b.com", action="pause", seen=got
        )
        assert ok is True
        assert got == [mod._MULTIPLE]
