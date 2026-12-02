"""One place that builds a small structured-output agent, and picks its provider.

WHY A TOGGLE, AND WHY IT IS EXPLICIT
====================================
On 2026-08-07 Bedrock stopped answering for this account — every model, both
APIs, all three regions, from a developer's user *and* from the production
Lambda role. IAM allowed the call and the account was ACTIVE with no SCPs, so
the block sat above IAM. Two invoices were past due, which is the likeliest
cause, but the product should not have to know why.

What made it costly is that nobody noticed for a day. All four tier-1 call
sites fail open by design — the right choice, because a timeout that DELETED
songs would be far worse than one that keeps them — but they logged at `info`
and returned an empty result, so "the model is unreachable" looked exactly like
"there is nothing to flag". `/for-you` kept returning songs the whole time,
because its Last.fm half works alone; the tell was that seeding Metallica
returned only Metallica, never a suggestion from another artist.

So this module does two things:

  * lets `AI_PROVIDER` choose the backend, so an outage at one vendor is a
    deploy, not an incident;
  * logs an unreachable provider at WARNING with a distinct event, so the
    silence is audible in CloudWatch.

**The switch is deliberate, never automatic.** Trying Bedrock and quietly
dropping to Groq would reintroduce exactly the failure this exists to expose —
the product would keep working, nobody would look, and the bill would arrive
from a vendor nobody chose. Switching providers is a decision a human makes.

CHOOSING THE MODEL
==================
Measured on 20 real rows from the live karaoke catalogue, including Portuguese,
Korean and Japanese titles, asking which uploads are not the artist's own
recording:

    llama-3.3-70b-versatile   10/10 caught, 0 false positives, 290ms
    llama-3.1-8b-instant       9/10 caught, 1 false positive,  247ms

The 8b model's one error is the one that matters: it flagged "Marília Mendonça
- Infiel (Vídeo Oficial)" as junk. A false positive deletes a real song from a
catalogue with no TTL, and non-Anglophone titles are exactly where this
codebase has been bitten before (see `lastfm.py`'s record of three absolute
popularity thresholds tested and rejected).

Cost is not the deciding factor at this scale and should not be read as one:
scoring the ENTIRE 1,315-song catalogue costs about two cents on the 70b model,
once, because scores are computed at write time and stored. Ongoing spend
tracks newly discovered songs, not playback.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Any

from hearqa_ai.config import get_settings
from hearqa_ai.logging_config import get_logger

if TYPE_CHECKING:  # pragma: no cover - typing only
    from pydantic_ai import Agent

log = get_logger(__name__)


class ProviderUnavailable(RuntimeError):
    """The configured provider could not be reached or is not configured.

    Raised by `tier1_agent` rather than returned as a null agent, so a caller
    that forgets to handle it fails loudly at construction instead of silently
    behaving as though the model had nothing to say.
    """


def _build_model(provider: str, model_id: str) -> Any:
    """The one place a provider name becomes a pydantic-ai model object."""
    if provider == "bedrock":
        from pydantic_ai.models.bedrock import BedrockConverseModel

        return BedrockConverseModel(model_name=model_id)

    if provider == "groq":
        from pydantic_ai.models.groq import GroqModel

        settings = get_settings()
        key = settings.groq_karaoke_api_key or settings.groq_api_key
        if not key:
            # A missing key is a CONFIGURATION error, not a runtime outage, and
            # it must not be mistaken for one: an unset key would otherwise
            # look like a provider that is merely down, and someone would wait
            # for it to come back.
            raise ProviderUnavailable(
                "AI_PROVIDER=groq but no Groq API key is configured "
                "(set GROQ_KARAOKE_API_KEY, or GROQ_API_KEY to share the ASR key)"
            )
        from pydantic_ai.providers.groq import GroqProvider

        return GroqModel(model_id, provider=GroqProvider(api_key=key))

    if provider == "anthropic":
        # ⚠️ O CAMINHO SEM AWS. A conta da AWS foi cancelada, e o Bedrock é
        # AWS — mas o `pydantic-ai` é agnóstico de provedor, então isto é
        # configuração, não reescrita. O `anthropic` já é dependência direta
        # (era usado só para contar tokens).
        settings = get_settings()
        key = settings.anthropic_api_key
        if not key:
            raise ProviderUnavailable(
                "AI_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set"
            )
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        return AnthropicModel(model_id, provider=AnthropicProvider(api_key=key))

    if provider == "gemini":
        # ⚠️ O MESMO CLIENTE QUE O VÍDEO E A VOZ JÁ USAM, e por isso isto é
        # configuração e não um segundo SDK: `get_vertex_client` já existe,
        # já é exercitado por `shared/gemini_agent.py` e já resolve a
        # autenticação. Sem AWS ele cai em application-default credentials
        # (`gcloud auth application-default login`), que é o caminho local.
        #
        # MEDIDO em 2026-11-21, projeto `hearqa-489215`: `gemini-2.5-flash`
        # responde em `global` e em `us-central1`; `gemini-3.7-flash` responde
        # em `global`. E na pergunta que o Groq errava — "Xangai - Pequenina",
        # canal `Kuarup Produtora` — o Gemini devolve `Xangai` (o artista) e o
        # Groq devolvia `Pequenina` (o nome da música).
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        from hearqa_ai.video.vertex_client import get_vertex_client

        settings = get_settings()
        cliente = get_vertex_client(settings.gemini_location or None)
        return GoogleModel(model_id, provider=GoogleProvider(client=cliente))

    raise ProviderUnavailable(f"unknown AI_PROVIDER {provider!r}")


#: Qual model id cada provedor usa, por papel. ⚠️ ERA UM TERNÁRIO BINÁRIO
#: (`groq_... if provider == "groq" else bedrock_...`), e um terceiro provedor
#: herdava silenciosamente o id do Bedrock: com `AI_PROVIDER=anthropic` o
#: `AnthropicModel` recebia `us.amazon.nova-micro-v1:0`, um id de Bedrock, e
#: a API respondia 404. O ramo `anthropic` nasceu inalcançável por isso, e um
#: ramo `gemini` nasceria igual. Um mapa torna o esquecimento visível.
def _model_id(provider: str, papel: str) -> str:
    """O model id deste provedor para `papel` ∈ {"tier1", "judge"}."""
    s = get_settings()
    por_provedor = {
        "groq": {"tier1": s.groq_tier1_model_id, "judge": s.groq_judge_model_id},
        "bedrock": {"tier1": s.bedrock_tier1_model_id, "judge": s.bedrock_tier1_model_id},
        "anthropic": {"tier1": s.anthropic_model_id, "judge": s.anthropic_model_id},
        "gemini": {"tier1": s.gemini_model_id, "judge": s.gemini_model_id},
    }
    if provider not in por_provedor:
        raise ProviderUnavailable(f"unknown AI_PROVIDER {provider!r}")
    return por_provedor[provider][papel]


@lru_cache(maxsize=32)
def _cached_agent(
    provider: str, model_id: str, system_prompt: str, output_type: Any,
    retries: int = 1, nativo: bool = False,
) -> Agent:
    from pydantic_ai import Agent, NativeOutput

    # ⚠️ COMO A RESPOSTA É PEDIDA, e para um modelo de raciocínio isso decide
    # se ela CHEGA. O padrão do pydantic-ai é pedir a saída como CHAMADA DE
    # FERRAMENTA; `nativo=True` troca por `response_format: json_schema`.
    #
    # MEDIDO intercalando as duas formas na mesma sequência, mesma entrada,
    # mesmo minuto, contra `openai/gpt-oss-20b` — o modelo do juiz:
    #
    #     ferramenta (o padrão)   0 de 10 responderam
    #     json_schema nativo     10 de 10
    #
    # Na forma de ferramenta o modelo gastava o orçamento inteiro de saída
    # raciocinando (`finish_reason: length`, conteúdo VAZIO) e o erro chegava
    # como "Exceeded maximum output retries (1)" — que parece budget de
    # retentativa e não é. Ampliar o teto não resolve: testado até 8.192.
    #
    # ⚠️ É UM BOOL, E NÃO UM `NativeOutput` PRONTO VINDO DO CHAMADOR. Este
    # cache é `lru_cache`, e `NativeOutput` é um dataclass NÃO HASHÁVEL: passá-lo
    # levanta `TypeError: unhashable type` em TODA chamada, que os chamadores
    # engolem como "o modelo não respondeu". Medido, 10 de 10 viraram `None`
    # silencioso — o mesmo defeito que este parâmetro existe para fechar.
    #
    # ⚠️ E O PADRÃO É `False` DE PROPÓSITO. Medido nos outros chamadores, a
    # forma de ferramenta responde 6/6 hoje; forçar o nativo em todos piorou
    # `musicas_do_pedido` (4/4 → 2 falhas). Quem precisa, pede.
    saida = (
        NativeOutput(output_type, name="saida", strict=True)
        if nativo
        else output_type
    )
    return Agent(
        model=_build_model(provider, model_id),
        system_prompt=system_prompt,
        output_type=saida,
        model_settings={"temperature": 0.0},
        retries=retries,
    )


def tier1_agent(*, system_prompt: str, output_type: Any) -> Agent:
    """A small, cheap, structured-output agent for classification work.

    CACHED per (provider, model, prompt, output type). The caching is not a
    micro-optimisation: building an agent also builds its HTTP or boto3 client
    and connection pool. Three of the four call sites already did this;
    `for_you` did not, and paid for a fresh client on every single request.

    Temperature is pinned at 0. Every caller here is classifying, not writing,
    and a classifier that answers differently on identical input cannot be
    tested — nor can a cached score be trusted later.
    """
    settings = get_settings()
    provider = (settings.ai_provider or "gemini").strip().lower()
    return _cached_agent(
        provider, _model_id(provider, "tier1"), system_prompt, output_type,
    )


def judge_agent(
    *, system_prompt: str, output_type: Any, retries: int = 1,
    nativo: bool = False,
) -> Agent:
    """Like `tier1_agent`, but on the model chosen for JUDGING one title.

    Separate because the two jobs measure differently. `tier1_agent`'s model
    was picked for classifying a whole page in one call; the recording judge
    asks about ONE title, and on that shape a different model is both more
    accurate and cheaper — benchmarked on 168 rows from live station pools,
    `openai/gpt-oss-20b` killed 1 real song of 152 against llama-70b's 23 in
    the batched shape, while catching more junk. See `config.groq_judge_model_id`.

    Bedrock keeps the shared tier-1 model: the comparison above was run on
    Groq, and picking a Bedrock model on its strength would be a guess.

    `retries` is how many times a VALIDATION error may be handed back to the
    model. It defaults to pydantic-ai's 1 because that is what every existing
    caller was measured on. Raise it for a caller whose output is WIDER than
    one verdict: `station_plan` asks for eight artist names and measured 24 of
    24 at 3, against intermittent failure at 1. Repeating the CALL cannot
    substitute — `temperature` is pinned at 0, so an identical call reproduces
    an identical failure.

    `nativo` pede a saída como `json_schema` em vez de chamada de ferramenta.
    Só quem MEDIU precisar deve ligá-lo — ver o corpo de `_cached_agent` para
    os números dos dois lados, e por que o padrão continua sendo a ferramenta.
    """
    settings = get_settings()
    provider = (settings.ai_provider or "gemini").strip().lower()
    return _cached_agent(
        provider, _model_id(provider, "judge"), system_prompt, output_type,
        retries, nativo,
    )


def note_unavailable(where: str, error: BaseException) -> None:
    """Record that the model could not be reached, at a level someone sees.

    Call sites deliberately fail open — returning "nothing to report" when the
    model is unreachable, because a timeout that deleted songs would be worse
    than one that keeps them. That is right, and it is also why an outage hid
    for a day: an `info` log and an empty result are indistinguishable from a
    healthy run with nothing to flag.

    WARNING, with a stable event name, so the two cases can be told apart in
    CloudWatch and alarmed on.
    """
    settings = get_settings()
    log.warning(
        "ai_provider_unavailable",
        where=where,
        provider=(settings.ai_provider or "bedrock"),
        error=str(error)[:200],
        # ⚠️ O TIPO, PORQUE `str()` DE VÁRIAS DESTAS É VAZIO. Medido em
        # produção: 20 falhas de `reconhecimento` em 24h registraram
        # `error="<empty: see error_type>"` — o substituto de
        # `logging_config._never_log_an_empty_error` apontando para um campo
        # que ESTE log nunca emitia. `TimeoutError()` stringifica para "", e
        # `asyncio.CancelledError` também, então a linha dizia que algo falhou
        # e destruía a única pista de qual era a falha.
        error_type=type(error).__name__,
    )
