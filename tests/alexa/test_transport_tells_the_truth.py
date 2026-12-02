""""Pausa" com nada tocando dizia "Ok."

O comando era mesmo ENTREGUE — a sala abriu, o frame saiu, e toda camada
reportou sucesso honestamente. O que faltava era o EFEITO: o ouvinte ouvia uma
confirmação e nada mudava. O dado que fecha essa lacuna já estava no ar e era
jogado fora: o app manda `{type:'state', ...}` a cada segundo.

`playing` NÃO É O SINAL. Foi a correção que o desenho fez ao plano original:

    `{playing:false, title:'Enter Sandman'}`   PAUSADO, e "continua" aqui é
                                               exatamente o que a pessoa quer.
    `{playing:false}` sem título               nem está no player.

Então `title` separa "pausado" de "parado", e ler `playing` como "não há nada"
transformaria um "continua" válido num no-op falado.

Houve um segundo app, `hearqa-tv`, que mandava `{playing:false}` sem título
sempre que não estava no player — era ele que dava nome à segunda linha. Saiu
com o IPTV em 2026-12. A distinção FICA: `_control_reply` lê `title` e não
`playing` (`had_track`), e é essa leitura que esta suíte prende — qualquer
frame sem título, de qualquer receptor, continua significando "nada carregado".
"""

from __future__ import annotations

from hearqa_ai.alexa.router import _control_reply


class TestNothingLoaded:
    def test_pause_with_nothing_playing_says_so(self) -> None:
        """O bug relatado."""
        got = _control_reply("pause", {"ok": True, "had_track": False, "was_playing": False})
        assert "Ok." not in got and "nada" in got.lower()

    def test_every_verb_is_a_no_op_when_nothing_is_loaded(self) -> None:
        for verb in ("pause", "resume", "next", "previous", "stop"):
            got = _control_reply(verb, {"ok": True, "had_track": False, "was_playing": False})
            assert "nada" in got.lower(), f"{verb} ainda confirmou o vazio: {got}"


class TestPausedIsNotIdle:
    """A distinção que `playing` sozinho apaga."""

    def test_resume_on_a_paused_track_just_works(self) -> None:
        """`playing:false` COM título. Se isto responder "não tem nada
        tocando", o "continua" mais comum do produto passa a mentir."""
        got = _control_reply(
            "resume", {"ok": True, "had_track": True, "was_playing": False}
        )
        assert got == "Ok."

    def test_pause_on_an_already_paused_track_says_so(self) -> None:
        got = _control_reply(
            "pause", {"ok": True, "had_track": True, "was_playing": False}
        )
        assert "pausado" in got.lower()

    def test_resume_while_already_playing_says_so(self) -> None:
        got = _control_reply(
            "resume", {"ok": True, "had_track": True, "was_playing": True}
        )
        assert "tocando" in got.lower()

    def test_pause_on_a_playing_track_is_the_normal_case(self) -> None:
        got = _control_reply(
            "pause", {"ok": True, "had_track": True, "was_playing": True}
        )
        assert got == "Ok."

    def test_a_skip_is_never_second_guessed(self) -> None:
        """"próxima" com uma faixa carregada é sempre válido, tocando ou
        pausada — só o par pausa/continua pode contradizer o estado."""
        for playing in (True, False):
            got = _control_reply(
                "next", {"ok": True, "had_track": True, "was_playing": playing}
            )
            assert got == "Ok."


class TestAMissingFrameNeverInventsAFailure:
    """O frame de estado é um EXTRA, não um portão. Um app que não reportou, ou
    uma rede lenta, tem de produzir exatamente a resposta antiga — inventar
    "não tem nada tocando" a partir de silêncio é mentira pior que a terse."""

    def test_no_state_keys_answers_exactly_as_before(self) -> None:
        assert _control_reply("pause", {"ok": True}) == "Ok."

    def test_the_action_key_ALONE_is_not_mistaken_for_state(self) -> None:
        """`_control_tv` devolve `{"ok": True, "action": ...}` e só acrescenta
        `had_track`/`was_playing` quando o frame chegou. Então a resposta tem de
        depender de `had_track` ESTAR na mão, não de "o dict tem mais de uma
        chave" — senão um `action` presente faria a ausência do frame parecer
        estado lido, e um receptor calado viraria "não tem nada tocando"."""
        assert _control_reply("resume", {"ok": True, "action": "resume"}) == "Ok."


class TestReadingTheFrameOffTheWire:
    """O que a resposta acima depende, e onde mora o risco de verdade."""

    @staticmethod
    def _ws(frames: list[str], *, hang: bool = False):
        import asyncio

        class _WS:
            def __init__(self) -> None:
                self.queue = list(frames)

            async def recv(self) -> str:
                if hang and not self.queue:
                    await asyncio.sleep(10)  # nunca responde
                if not self.queue:
                    raise ConnectionError("closed")
                return self.queue.pop(0)

        return _WS()

    async def test_it_reads_the_music_apps_frame(self) -> None:
        import json

        from hearqa_ai.alexa import tv

        got = await tv._read_state(
            self._ws([json.dumps({"type": "state", "playing": True, "title": "One"})])
        )
        assert got is not None and got["title"] == "One"

    async def test_another_peers_message_does_not_look_like_silence(self) -> None:
        """O relay retransmite para todos, então outro frame pode chegar
        primeiro. Desistir no primeiro que não casa faria uma sala ocupada
        parecer vazia."""
        import json

        from hearqa_ai.alexa import tv

        got = await tv._read_state(
            self._ws([
                json.dumps({"type": "control", "action": "pause"}),
                json.dumps({"type": "state", "playing": False, "title": "One"}),
            ])
        )
        assert got is not None and got["playing"] is False

    async def test_a_silent_receiver_returns_none_rather_than_hanging(self) -> None:
        """O orçamento da Alexa é ~8s para o turno inteiro. Um `recv` sem
        prazo gastaria o turno todo e a pessoa ouviria a skill falhar."""
        import time

        from hearqa_ai.alexa import tv

        started = time.monotonic()
        got = await tv._read_state(self._ws([], hang=True))
        assert got is None
        assert time.monotonic() - started < tv._STATE_TIMEOUT_S + 0.4

    async def test_garbage_never_raises(self) -> None:
        from hearqa_ai.alexa import tv

        assert await tv._read_state(self._ws(["nao e json"])) is None


class TestTheStateIsReadBEFORETheCommand:
    """A ordem É o desenho: ler depois do envio disputaria com o nosso próprio
    comando, e o frame descreveria o estado que acabamos de causar."""

    async def test_the_frame_read_precedes_the_send(self, monkeypatch) -> None:
        import json

        from hearqa_ai.alexa import tv

        ordem: list[str] = []

        class _WS:
            async def recv(self) -> str:
                ordem.append("read")
                return json.dumps({"type": "connected", "peers": 2})

            async def send(self, _payload: str) -> None:
                ordem.append("send")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return False

        def _connect(*_a, **_kw):
            return _WS()

        import sys
        import types

        fake = types.ModuleType("websockets")
        fake.connect = _connect  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "websockets", fake)

        state: list[dict] = []
        await tv._deliver(room="r", token="t", payload={"action": "pause"}, state=state)
        assert ordem.index("send") == len(ordem) - 1, (
            f"o envio não foi a última coisa: {ordem}"
        )
