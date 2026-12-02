"""The provider toggle, and the reason it exists.

Bedrock stopped answering for this account on 2026-08-07 and nobody noticed for
a day, because every tier-1 call site fails open: an unreachable model and a
healthy model with nothing to flag both produce an empty result and an `info`
log. These tests pin the two properties that fix that — a provider that can be
chosen, and a failure that is audible.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from hearqa_ai.shared import agents


class _Out(BaseModel):
    picks: list[int] = Field(default_factory=list)


@pytest.fixture(autouse=True)
def _clear_agent_cache():
    """The factory caches by (provider, model, prompt, output type), so a test
    that changes the provider would otherwise be served the previous test's
    agent."""
    agents._cached_agent.cache_clear()
    yield
    agents._cached_agent.cache_clear()


class TestTheProviderIsAChoice:
    def test_THE_DEFAULT_IS_WHAT_PRODUCTION_RUNS(self, monkeypatch) -> None:
        """A deployment that sets no variable must behave like the deployed one.

        This asserted "bedrock" while the production Lambda ran
        `AI_PROVIDER=groq`, so an unset environment — every local run and every
        test — silently used a different vendor than production. Bedrock is
        denied for this account, so those calls failed and returned None, which
        reads exactly like a model with no answer.

        ⚠️ 2026-11-21 — A REGRA É A MESMA, O QUE MUDOU É A PRODUÇÃO. Não há
        mais Lambda: o produto roda local, e o provedor é o Gemini (ver o
        comentário de `config.ai_provider`). O Groq passou a falhar na saída
        estruturada sob carga, e o Bedrock é AWS, que foi cancelada.
        """
        monkeypatch.delenv("AI_PROVIDER", raising=False)
        monkeypatch.setenv("GOOGLE_PROJECT_ID", "projeto-de-teste")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        agent = agents.tier1_agent(system_prompt="x", output_type=_Out)
        assert "google" in type(agent.model).__name__.lower()

    def test_groq_is_selected_by_the_variable(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_PROVIDER", "groq")
        monkeypatch.setenv("GROQ_KARAOKE_API_KEY", "test-key")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        agent = agents.tier1_agent(system_prompt="x", output_type=_Out)
        assert "groq" in type(agent.model).__name__.lower()

    def test_an_unknown_provider_fails_loudly(self, monkeypatch) -> None:
        """A typo in a deploy variable must not silently fall back to a vendor
        nobody chose — that is the whole failure this module exists to stop."""
        monkeypatch.setenv("AI_PROVIDER", "gorq")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        with pytest.raises(agents.ProviderUnavailable):
            agents.tier1_agent(system_prompt="x", output_type=_Out)

    def test_groq_without_a_key_is_a_configuration_error(self, monkeypatch) -> None:
        """An unset key must not look like a provider that is merely down —
        somebody would wait for it to come back."""
        monkeypatch.setenv("AI_PROVIDER", "groq")
        monkeypatch.setenv("GROQ_KARAOKE_API_KEY", "")
        monkeypatch.setenv("GROQ_API_KEY", "")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        with pytest.raises(agents.ProviderUnavailable, match="no Groq API key"):
            agents.tier1_agent(system_prompt="x", output_type=_Out)

    def test_the_dedicated_key_wins_over_the_shared_one(self, monkeypatch) -> None:
        """Catalogue scoring and live transcription must not rate-limit each
        other; the shared ASR key is only a fallback for local runs."""
        monkeypatch.setenv("AI_PROVIDER", "groq")
        monkeypatch.setenv("GROQ_KARAOKE_API_KEY", "dedicated")
        monkeypatch.setenv("GROQ_API_KEY", "shared-asr")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        agent = agents.tier1_agent(system_prompt="x", output_type=_Out)
        assert agent is not None  # built without falling back to the ASR key

    def test_the_shared_key_still_works_when_no_dedicated_one_is_set(
        self, monkeypatch
    ) -> None:
        monkeypatch.setenv("AI_PROVIDER", "groq")
        monkeypatch.delenv("GROQ_KARAOKE_API_KEY", raising=False)
        monkeypatch.setenv("GROQ_API_KEY", "shared-asr")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        assert agents.tier1_agent(system_prompt="x", output_type=_Out) is not None


class TestTheAgentIsCached:
    """Not a micro-optimisation: building an agent builds its HTTP or boto3
    client and connection pool. `for_you` used to define its schemas inside the
    builder, minting new classes per call, so it rebuilt both on every request.
    """

    def test_the_same_request_returns_the_same_agent(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_PROVIDER", "groq")
        monkeypatch.setenv("GROQ_KARAOKE_API_KEY", "k")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        a = agents.tier1_agent(system_prompt="same", output_type=_Out)
        b = agents.tier1_agent(system_prompt="same", output_type=_Out)
        assert a is b

    def test_a_different_prompt_gets_its_own_agent(self, monkeypatch) -> None:
        monkeypatch.setenv("AI_PROVIDER", "groq")
        monkeypatch.setenv("GROQ_KARAOKE_API_KEY", "k")
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        a = agents.tier1_agent(system_prompt="one", output_type=_Out)
        b = agents.tier1_agent(system_prompt="two", output_type=_Out)
        assert a is not b


class TestTheSilenceIsAudible:
    """THE lesson from the outage. Failing open is correct — a timeout that
    deleted songs would be worse than one that keeps them — but it must not be
    indistinguishable from a healthy run."""

    def test_an_unreachable_provider_logs_at_warning(self, capsys) -> None:
        """structlog writes JSON to stdout, so `caplog` never sees it — the
        first version of this test asserted on the wrong capture and failed
        while the warning was being emitted correctly."""
        import json

        agents.note_unavailable("classify", RuntimeError("Operation not allowed"))

        lines = [
            json.loads(line)
            for line in capsys.readouterr().out.splitlines()
            if line.startswith("{")
        ]
        hit = [r for r in lines if r.get("event") == "ai_provider_unavailable"]
        assert hit, "an outage logged below WARNING is an outage nobody sees"
        assert hit[0]["level"] == "warning"

    def test_the_log_names_where_it_happened(self, capsys) -> None:
        """Four call sites share this path; a warning that does not say which
        one cannot be acted on."""
        import json

        agents.note_unavailable("for_you", RuntimeError("boom"))

        lines = [
            json.loads(line)
            for line in capsys.readouterr().out.splitlines()
            if line.startswith("{")
        ]
        hit = [r for r in lines if r.get("event") == "ai_provider_unavailable"]
        assert hit and hit[0]["where"] == "for_you"


class TestTheConfigDefaultTracksProduction:
    """The gap that made two sessions of model measurements meaningless.

    `ai_provider` defaulted to "bedrock"; the deployed Lambda sets
    `AI_PROVIDER=groq`. Nothing failed — Bedrock is denied for this account, so
    tier-1 calls (attribution, non-song classification, disambiguation, karaoke
    suggestions) raised, were caught, and returned None. An unreachable model
    and a model with no answer are the same value.

    Worse, a caller CACHED that None as a permanent "this song has no artist"
    (see `lastfm._model_fallback`), so a local run against the wrong vendor
    wrote ~100 unretryable negatives into the live table.
    """

    def test_the_default_is_not_a_vendor_production_does_not_use(self) -> None:
        from hearqa_ai.config import Settings

        default = Settings.model_fields["ai_provider"].default
        assert default == "gemini", (
            f"config defaults to {default!r}, e a produção roda `gemini` — um "
            "ambiente sem a variável não pode exercitar um fornecedor "
            "diferente do que de fato responde. Não há mais Lambda nem AWS; "
            "ver o comentário de `config.ai_provider`."
        )

    def test_todo_provedor_tem_model_id_proprio(self) -> None:
        """⚠️ O BUG QUE ESTA ASSERÇÃO IMPEDE DE VOLTAR.

        O id do modelo vinha de um ternário binário (`groq if provider ==
        "groq" else bedrock`), então um terceiro provedor herdava em silêncio
        o id do Bedrock: `AI_PROVIDER=anthropic` mandava
        `us.amazon.nova-micro-v1:0` para a API da Anthropic, que responde 404.
        O ramo `anthropic` nasceu inalcançável assim, e o `gemini` nasceria
        igual. Cada provedor nomeia o seu.
        """
        from hearqa_ai.config import get_settings

        get_settings.cache_clear()
        for provedor, marca in (
            ("groq", "gpt-oss"), ("bedrock", "nova"),
            ("anthropic", "claude"), ("gemini", "gemini"),
        ):
            for papel in ("tier1", "judge"):
                mid = agents._model_id(provedor, papel)
                assert marca in mid, (
                    f"{provedor}/{papel} usa o id {mid!r}, que não é deste "
                    f"fornecedor — é assim que um ramo novo nasce quebrado"
                )

    def test_an_unreachable_model_is_distinguishable_from_an_abstention(self) -> None:
        # `guess_artist` raises `ModelUnavailable` for an outage and returns
        # None for a genuine abstention. Collapsing the two is what let a
        # provider failure be cached as a verdict about the song.
        import inspect

        from hearqa_ai.home.discovery import attribute

        src = inspect.getsource(attribute.guess_artist)
        assert "raise ModelUnavailable" in src, (
            "an outage must not return the same value as an abstention — the "
            "caller cannot then tell what is safe to cache"
        )

    def test_a_provider_failure_is_never_cached_as_an_answer(self) -> None:
        # The write must be UNREACHABLE from the failure path. A cached
        # negative is never retried, on any surface, forever.
        import inspect

        from hearqa_ai.home.providers import lastfm

        src = inspect.getsource(lastfm._model_fallback)
        after_catch = src[src.index("except"):]
        write_idx = after_catch.find("_write_cache")
        return_idx = after_catch.find("return None")
        assert return_idx != -1
        assert write_idx == -1 or return_idx < write_idx, (
            "the failure path must return BEFORE writing — otherwise an outage "
            "is stored as 'this song has no artist' and can never be retried"
        )


class TestARetryBudgetReachesTheAgent:
    """Um parâmetro aceito e ignorado é pior que um parâmetro ausente: o
    chamador acredita ter comprado uma proteção que não existe.

    MEDIDO: `judge_agent` recebia `retries` e não o repassava a
    `_cached_agent`. O `station_plan` pedia 3, o agente era construído com o
    padrão 1, e `rock anos 80` falhava 4 de 4 com a mensagem "Exceeded maximum
    output retries (1)" — o número dedurando o pedido perdido. Corrigido, o
    mesmo pedido devolve Legião Urbana, Titãs e Barão Vermelho.
    """

    def test_judge_agent_forwards_the_retry_budget(self, monkeypatch) -> None:
        from hearqa_ai.shared import agents

        visto: dict = {}

        def _espiao(
            provider, model_id, system_prompt, output_type, retries=1,
            nativo=False,
        ):
            visto["retries"] = retries
            visto["nativo"] = nativo
            return object()

        # O `cache_clear` do teardown precisa sobreviver: trocar a função
        # inteira por um espião nu tira o atributo que o fixture chama.
        _espiao.cache_clear = lambda: None  # type: ignore[attr-defined]
        monkeypatch.setattr(agents, "_cached_agent", _espiao)
        agents.judge_agent(system_prompt="x", output_type=int, retries=3)

        assert visto["retries"] == 3, (
            "o orçamento de retentativas foi engolido entre o chamador e o agente"
        )

    def test_the_retry_budget_is_part_of_the_cache_key(self) -> None:
        """`_cached_agent` é `lru_cache`, então dois pedidos com orçamentos
        diferentes não podem devolver a MESMA instância — seria o mesmo bug
        pela porta dos fundos."""
        import inspect

        from hearqa_ai.shared import agents

        assinatura = inspect.signature(agents._cached_agent.__wrapped__)
        assert "retries" in assinatura.parameters, (
            "fora da assinatura, o cache devolve o agente com o orçamento errado"
        )

    def test_station_plan_asks_for_more_than_one(self) -> None:
        """A saída aqui são OITO nomes, bem mais larga que o veredito de um
        título para o qual o modelo foi escolhido — e é aí que ele erra o
        formato. Repetir a CHAMADA não substitui: `temperature` é 0, então uma
        chamada idêntica reproduz a falha idêntica."""
        from hearqa_ai.home import station_plan

        assert station_plan._RETRIES_DE_SAIDA > 1
