"""Runtime configuration via Pydantic Settings.

Reads from environment variables (Lambda env, local .env, or shell). All
settings are immutable after the first read so tests can override via
`Settings(...)` without polluting process-level state.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# The repo-root .env, resolved from THIS file rather than the caller's cwd.
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Application settings.

    Environment variable names are upper-snake-case of the field name unless
    explicitly aliased. Example: ``aws_region`` reads ``AWS_REGION``.
    """

    model_config = SettingsConfigDict(
        # ABSOLUTE, not ".env".
        #
        # A relative path resolves against the PROCESS working directory, so a
        # script run from anywhere but the package root silently loaded no file
        # at all — and an unset provider key does not raise, it just makes that
        # provider return nothing. On 2026-08-05 that cost two wrong
        # conclusions: Last.fm was judged to have "deprecated" an endpoint, and
        # a genre was judged unsuggestable, when both were simply unkeyed.
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Content-provider keys. Present here ONLY so a local `.env` reaches the
    # providers; in Lambda these arrive as real environment variables and the
    # providers read those first. An unset key disables its provider silently,
    # which is why they are declared rather than left to `extra="ignore"`.
    lastfm_api_key: str = ""
    youtube_api_key: str = ""
    #: A RESERVA, para quando o balde da chave principal acabar.
    #:
    #: Cada chave do YouTube vive num projeto Google diferente e tem o SEU
    #: balde de 100 buscas/dia — então uma segunda chave é um segundo dia de
    #: busca, não uma cota maior. Esta estava no `.env` e **nenhuma linha de
    #: código a lia**: 100 de 100 intactas enquanto a principal esgotava e o
    #: app dizia que não achava música.
    #:
    #: ⚠️ QUEM ESCOLHE É `youtube._api_key()`, e o contador segue a escolha —
    #: ver o aviso em `youtube_budget._grant_id()`. Contar numa chave e buscar
    #: com outra já custou uma noite inteira de cota (`decisoes-medidas §4.79`).
    youtube_api_key_prod: str = ""
    omdb_api_key: str = ""

    # Service identity — surfaces in logs + traces.
    service_name: str = "hearqa-ai"
    service_environment: Literal["local", "dev", "prod"] = Field(
        default="local",
        description="Deployment env. Lambda sets this via env var SERVICE_ENVIRONMENT.",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # AWS region for Bedrock + other AWS calls.
    aws_region: str = "us-east-1"

    # Bedrock model IDs — primary first, fallback second.
    # Use the US-region inference profile (note the `us.` prefix). Claude
    # Haiku models are no longer supported via direct on-demand model ID for
    # InvokeModelWithResponseStream — the call must target an inference
    # profile that Bedrock routes across regions. Direct on-demand IDs
    # still work for InvokeModel (non-streaming) but the streaming variant
    # mandates the profile. Haiku 4.5 is what `hearqa-api` already uses
    # (`application.yml: app.ai.primary-model-id`).
    bedrock_primary_model_id: str = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    bedrock_fallback_model_id: str = "us.amazon.nova-lite-v1:0"

    # D3 — Sonnet 4.5 for high-complexity routes (coding challenges +
    # complex certification questions). ~10× better at multi-step
    # reasoning + code generation than Haiku, ~12× the per-token cost.
    # Used on the small fraction of calls where the quality lift is
    # worth the spend — the router in live_ai/model_selector.py picks
    # this only when concrete rule-based heuristics match. Cross-region
    # inference profile so IAM wildcard-region grant works.
    bedrock_complex_model_id: str = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"

    # D6 — Titan Embed Text v2. Multilingual embedding model used by
    # /v1/embed; foundation for B5 / B7 / D5. NOT an inference profile
    # — Titan models are invoked by foundation-model ARN directly.
    bedrock_embed_model_id: str = "amazon.titan-embed-text-v2:0"

    # PR 10 — Tier 1 pre-filter model. Nova Micro is the cheapest
    # constrained-decoding-capable Bedrock model ($0.0000123 per gate
    # call vs ~$0.003 for Haiku); it's also the fastest at p50 ~150-
    # 200 ms which keeps the added pre-filter latency invisible inside
    # the user's RTT window. Used by `live_ai/pre_filter.py` to score
    # every Tier 2 candidate against the gate prompt and decide
    # answer / skip / wait — sits between the precheck cache hit and
    # the Tier 2 Claude call. Cross-region inference profile so the
    # same IAM wildcard-region grant covers it.
    bedrock_tier1_model_id: str = "us.amazon.nova-micro-v1:0"

    # WHICH VENDOR ANSWERS THE TIER-1 CLASSIFICATION CALLS.
    #
    # "groq" (default) or "bedrock". Read only by `shared/agents.py`, and only
    # for the four small structured-output call sites — attribution, non-song
    # classification, result disambiguation and karaoke suggestions. Vision
    # (OCR, multi-image, video) and live streaming stay on Bedrock, which is
    # where their capabilities live.
    #
    # This exists because Bedrock stopped answering for this account on
    # 2026-08-07 — every model, both APIs, all three regions, from a developer
    # AND from the production Lambda role, with IAM allowing the call. The
    # product had no way to keep working, and worse, no way to notice: the call
    # sites fail open, so an outage read as "nothing to flag" for a day.
    #
    # The switch is DELIBERATE. There is no automatic failover, because quietly
    # falling back to a second vendor is how the first outage stayed invisible.
    # DEFAULTS TO WHAT PRODUCTION ACTUALLY RUNS. This defaulted to "bedrock"
    # while the deployed Lambda set AI_PROVIDER=groq, so any environment that
    # did not set the variable — every local run, every test — silently
    # exercised a DIFFERENT vendor than production. Bedrock is denied for this
    # account, so those calls failed and returned None, which is indis-
    # tinguishable from "the model had no answer": two sessions were spent
    # reading model quality off a provider that never ran.
    #
    # A default that disagrees with production is not a fallback, it is a
    # second, untested configuration.
    #
    # ⚠️ 2026-11-21 — "gemini". A AWS foi cancelada (o Bedrock não existe), e o
    # Groq passou a falhar na SAÍDA ESTRUTURADA sob carga: medido numa estação
    # de reggae, `Exceeded maximum output retries` em `artist_of_upload`,
    # `attribute` e `nome_real` numa só corrida — e sem a resolução de nomes o
    # pool gravou nove "artistas" diferentes para a mesma música do Shaggy.
    # O Gemini já é o provedor de vídeo e voz deste produto; passou a ser
    # também o da classificação. Na pergunta que o Groq errava ("Xangai -
    # Pequenina", canal Kuarup Produtora) ele responde `Xangai`, o artista.
    ai_provider: str = "gemini"

    # O modelo do Gemini para a classificação (tier-1 e juiz). SEPARADO dos
    # ids de vídeo e voz de propósito: os três workloads são bumpáveis sem se
    # tocarem. MEDIDO em `hearqa-489215`: 2.5-flash responde em `global` e em
    # `us-central1`; 3.7-flash só em `global`.
    gemini_model_id: str = "gemini-2.5-flash"

    # A região do cliente de classificação. Vazio = usa `google_region`.
    # `global` é onde os modelos mais novos são servidos.
    gemini_location: str = "global"

    # O modelo da Anthropic, quando `AI_PROVIDER=anthropic`. ⚠️ EXISTE PORQUE A
    # SUA FALTA ERA UM BUG: o id vinha de um ternário que só conhecia groq e
    # bedrock, então este ramo recebia `us.amazon.nova-micro-v1:0` — um id de
    # Bedrock — e a API da Anthropic respondia 404. Ver `agents._model_id`.
    anthropic_model_id: str = "claude-haiku-4-5-20251001"

    # Groq's tier-1 model.
    #
    # ⚠️ THE PREVIOUS VALUE WAS RETIRED BY THE PROVIDER AND EVERY CALL 404'd.
    # `llama-3.3-70b-versatile` was chosen on a real measurement (20 catalogue
    # rows in Portuguese, Korean and Japanese: 10/10 with no false positives,
    # against 9/10 for llama-3.1-8b-instant). None of that stopped Groq from
    # dropping it from the catalogue — verified against the live `/v1/models`
    # list on 2026-08-18, where no llama chat model remains.
    #
    # The failure was SILENT in exactly the way that hurts most: every caller
    # here falls back on error, so intent extraction quietly reverted to the
    # heuristic and a bare "metallica" stopped being understood as a request to
    # play anything. Nothing errored to a user; the app simply got dumber.
    #
    # ⚠️ THIS DELIBERATELY DIVERGES FROM GROQ'S OWN RECOMMENDATION. Their
    # decommission notice named "GPT OSS 120B / Qwen3.6 27B" as the
    # replacements. Both were measured on 23 utterances covering bare artist
    # names, natural pt-BR phrasings, non-Anglophone titles, and questions that
    # must NOT become playback:
    #
    #     openai/gpt-oss-20b     23/23     569 ms/utterance
    #     openai/gpt-oss-120b    23/23   1,079 ms/utterance
    #     qwen/qwen3.6-27b        6/23   3,876 ms/utterance
    #
    # The 120b matches on accuracy and costs roughly DOUBLE the latency, which
    # is not free here: Alexa allows about 8 seconds for a whole turn, and this
    # skill has already answered "isso está demorando" after missing that
    # ceiling by six milliseconds. Latency with no accuracy gain buys nothing.
    #
    # Qwen's 6/23 is NOT a reasoning failure and should not be read as one — it
    # understood every utterance correctly and emitted its tool call as XML
    # (`<tool_call><function=...>`), which `pydantic_ai` cannot parse. Making it
    # work is integration effort, not a model problem; it is simply not worth
    # paying when an alternative already works.
    #
    # 20b also happens to be the recording judge's model in production, so this
    # is one fewer distinct model to keep alive through the next retirement.
    groq_tier1_model_id: str = "openai/gpt-oss-20b"

    # THE RECORDING JUDGE USES A DIFFERENT MODEL, and the reason is measured.
    # Benchmarked on 168 rows captured from 12 live station pools (16 junk /
    # 152 real — the real ratio, not a hand-built 50/50 set), labelled
    # independently by gpt-oss-120b:
    #
    #     design                        real songs KILLED   junk caught
    #     chunked-10 on llama-70b            23 / 152           7 / 16
    #     one-at-a-time on llama-8b          13 / 152           9 / 16
    #     one-at-a-time on llama-70b          0 / 152           6 / 16
    #     one-at-a-time on gpt-oss-20b        1 / 152           8 / 16
    #
    # gpt-oss-20b judging ONE title at a time catches the most junk of the
    # safe options while destroying almost nothing, and it is stable: three
    # independent runs killed the same single row each time (a title that
    # literally contains "DVD…コンサート", so arguably correct).
    #
    # It is also cheaper than it looks. Judging every banked track in the
    # product — 2,168 rows — costs about **$0.08**, against $0.03 for the
    # batched design that removes a seventh of the catalogue.
    groq_judge_model_id: str = "openai/gpt-oss-20b"

    # A DEDICATED key, separate from `groq_api_key`, which the ASR path uses.
    # Sharing one key lets catalogue scoring and live transcription rate-limit
    # each other, and transcription is the one a user is waiting on. Falls back
    # to the shared key when unset, so a local run works without extra setup.
    groq_karaoke_api_key: str = ""

    # The existing Groq key (ASR). Named to match the Secrets Manager entry.
    groq_api_key: str = ""

    # D4 — Cohere multilingual reranker for /v1/rag/search hybrid path.
    # API key lives in Secrets Manager (production) or env var (local).
    # Empty string = reranker not configured; the endpoint surfaces a
    # clean 503 rather than silently degrading to vector-only, per
    # the B5 lesson on cross-model fallback drift.
    cohere_api_key: str = Field(default="")

    # Phase 3 of the audio pipeline migration: the Groq Whisper API key
    # moved from this Lambda's env to the new hearqa-asr WebSocket
    # orchestrator. hearqa-ai no longer makes transcription calls.

    cohere_rerank_model_id: str = Field(
        default="rerank-v3.5",
        description=(
            "Cohere rerank model. v3.5 is the current multilingual "
            "default; the plan also references v4 ('rerank-multilingual-"
            "v4') — bump this when Cohere publishes it. Multilingual "
            "support is load-bearing: HearQA serves 8 locales."
        ),
    )
    cohere_api_base_url: str = Field(
        default="https://api.cohere.com",
    )

    # B5 — cosine-similarity threshold for /v1/topic-classify. New
    # question vs anchor-answer cosine >= this value = "same topic",
    # < value = "shifted".
    #
    # The plan called for 0.55 but EMPIRICAL CALIBRATION against
    # production Titan Embed v2 (2026-05-30, 3 domains × 2 same /
    # 2 shifted pairs each) showed Titan v2's normalised cosine
    # distribution sits much lower than the plan assumed:
    #
    #   scenario          A vs same   A vs shifted
    #   ----------------  ---------   ------------
    #   interview-tech     0.146       0.081
    #   exam-prep          0.234      -0.002
    #   sales              0.201       0.085
    #
    # All same-topic pairs land >= 0.146; all shifted pairs land
    # <= 0.085. A threshold of 0.12 sits in the middle with ~0.025
    # margin from the closest same-side case (interview-tech 0.146)
    # and ~0.04 margin from the closest shifted-side case (sales
    # 0.085). Bias is toward "same" — false-negative (treating a
    # same-topic Q as shifted) loses the conversational thread,
    # worse than treating a shifted Q as same (slightly stale
    # context).
    #
    # Tune via env var TOPIC_CLASSIFY_THRESHOLD if a future locale
    # corpus warrants. The threshold is model-specific — switching
    # the embed model (D4 Cohere reranker, or any other) requires
    # re-calibration; do not assume 0.12 transfers.
    topic_classify_threshold: float = 0.12

    # hearqa-api base URL — used for callbacks (e.g., session-quota charge after
    # a successful stream). Lambda sets this to the API Gateway production URL.
    hearqa_api_base_url: str = "http://localhost:9100"

    # Phase 3 of audio pipeline migration: smart-turn-v3 + WeSpeaker ONNX
    # models moved out of this Lambda. The hearqa-asr Lambda owns them
    # now (it has the raw audio on the WebSocket data path; this Lambda
    # only sees the final transcript text).

    # Cognito JWT validation — required when running behind a Lambda Function
    # URL (no API Gateway authorizer). The Lambda fetches the pool's JWKS at
    # cold start and validates the `Authorization: Bearer <jwt>` header.
    cognito_user_pool_id: str = Field(
        default="",
        description="Cognito User Pool ID. Empty disables JWT validation (local-dev only).",
    )
    cognito_portal_client_id: str = Field(
        default="",
        description="Cognito App Client ID for the user portal. Used as the `aud` claim during JWT validation.",
    )
    cognito_admin_client_id: str = Field(
        default="",
        description="Cognito App Client ID for the admin panel. Accepted ONLY by admin-gated endpoints (require_admin), never by user endpoints. Empty disables admin-panel access to the AI service.",
    )
    cognito_alexa_client_id: str = Field(
        default="",
        description=(
            "Cognito App Client ID for the Alexa skill's account linking. "
            "Accepted ONLY by the Alexa endpoint, which passes it explicitly as "
            "an extra audience — never by portal or admin endpoints. Amazon "
            "exchanges the OAuth code on its own servers, so this client holds "
            "a SECRET and issues ACCESS tokens (not id tokens). Empty means the "
            "skill cannot resolve a linked user, which degrades to the "
            "anonymous path rather than failing."
        ),
    )
    cognito_domain: str = Field(
        default="auth.hearqa.com",
        description="Cognito Hosted UI custom domain. Used by the BFF auth router (/v1/auth/oauth/callback) for the server-side authorization-code→token exchange.",
    )

    # SNS topic ARN where the Python Lambda publishes structured 5xx events
    # for the autoheal pipeline. Empty disables publishing.
    autoheal_sns_topic_arn: str = Field(default="")

    # Anthropic API key — used SOLELY by `shared/tokenizer.count_tokens()`
    # for exact Claude tokenization. Bedrock-runtime does not currently
    # expose a count-tokens endpoint (May 2026); the official Anthropic
    # SDK does. Setting this env var switches the budget guard from a
    # local heuristic to the authoritative remote count. Empty string =
    # fall back to the local heuristic without errors. The free tier
    # covers the count-tokens endpoint — no billing impact even though
    # we never use this key for generation.
    anthropic_api_key: str = Field(default="")

    # Maintenance gate — same DB-backed allowlist the Java
    # ApiGatewayAuthenticationFilter/UserAccessService reads (User.AccessAllowed
    # in DynamoDB). Pre-launch the gate is on; allowlisted emails proceed,
    # everyone else gets 403 MAINTENANCE. We enforce this on the Python side
    # too (defense-in-depth — Function URL bypasses Java's gate entirely).
    # The allowlist itself no longer lives in code (see shared/auth.py's
    # `_access_allowed`) — operators grant access via
    # `PUT /admin/users/{email}/access` on the Java API instead of editing
    # this file and redeploying both services.
    maintenance_gate_enabled: bool = Field(default=True)

    # CloudFront → Lambda shared secret (C3). When non-empty, the
    # request middleware rejects any request whose `X-Origin-Verify`
    # header does not match this value. CloudFront adds the header on
    # every origin request via the `custom_header` block on the
    # `aws_cloudfront_distribution.ai` origin, so direct hits to the
    # raw Function URL UUID bypass CloudFront entirely and lack the
    # header → 403. Empty string disables the check (local dev /
    # tests).
    cloudfront_origin_secret: str = Field(default="")

    # Shared secret proving a request came from one of OUR OWN backends
    # (the Java API today), carried in `X-Service-Token`.
    #
    # This exists because `cloudfront_origin_secret` below CANNOT identify a
    # caller: it is a CloudFront origin custom header, so the CDN attaches it
    # to every request from anyone. That left nine Bedrock/Titan endpoints
    # (`/v1/extract-text`, `/v1/multi-image/*`, `/v1/embed`, `/v1/rag/*`, ...)
    # spendable by any caller with no account and no per-user budget.
    #
    # Empty disables the check for local dev and tests, exactly like
    # `cloudfront_origin_secret`; in prod `assert_service_auth_configured()`
    # fails startup rather than serving these routes open.
    service_token: str = Field(default="")

    # Shared secret guarding the internal scheduled-refresh endpoint
    # (POST /v1/iptv/internal/refresh-due). Only the scheduler (a warm-Lambda
    # poller / EventBridge) knows it; normal CloudFront-edge users do not, so this
    # restricts the sweep to the cron. Empty = disabled (local/dev). Set in prod.
    iptv_internal_token: str = Field(default="")

    # Home stream proxy (live-TV reliability). Relays IPTV channels through
    # `/v1/home/stream` — upgraded to https, CORS-enabled, header-injected,
    # with HLS manifests rewritten so every segment/key flows back through the
    # proxy too — so streams that are http, CORS-broken, or carry mixed-content
    # internals still play in the secure PWA. `ai_public_base_url` is the stable
    # public origin used to build absolute proxied segment URLs.
    #
    # MUST STAY ACTIVE — never disable. The whole live-TV / IPTV experience
    # depends on it: most free streams fail direct playback on mixed-content or
    # CORS, so without the proxy they look "offline" even when the stream is up.
    # (Confirming the licensing posture with a lawyer is a follow-up TASK for the
    # founder — it is NOT a blocker and NOT a legal issue; do not gate this on it.)
    # Cost note: segment bytes flow through the Lambda — monitor egress (a task).
    stream_proxy_enabled: bool = Field(default=True)
    ai_public_base_url: str = Field(default="https://ai.hearqa.com")

    # Cost optimization (2026-07): CloudFront's Data-Transfer-Out ($0.085/GB) is
    # the dominant line item for the browser PWA — EVERY live-TV segment relays
    # through it (CORS/mixed-content forces a full byte relay for most free-IPTV
    # sources, see stream_proxy.py's module docstring). A bunny.net Pull Zone
    # (stream.hearqa.com) in front of this SAME ai.hearqa.com origin serves the
    # viewer-facing bytes at ~$0.01/GB instead — ~8x cheaper, zero backend code
    # changes needed since Bunny is just another HTTPS client of the existing,
    # already-secured CloudFront endpoint. Empty (default) = unchanged behaviour,
    # proxied URLs still point at ai_public_base_url. Set once the Terraform
    # bunny_api_key var is populated and the Pull Zone/DNS are live.
    stream_public_base_url: str = Field(default="")

    # IPTV egress proxy (live-TV reliability, part 2). Many provider panels sit
    # behind Cloudflare / geo-fences that 403 our Lambda's us-east-1 (datacenter)
    # IP while serving the user's own residential IP fine — so the *catalog*
    # (M3U / EPG / VOD JSON) and the stream-redirect hop, which live on the panel
    # origin, get blocked even though the credentials are valid and the actual
    # media (on an open CDN) streams fine. `iptv/egress.py` makes panel-origin
    # fetches direct-first and retries through this residential/geo egress only
    # when it detects an edge block — so open panels stay free/fast and shielded
    # panels still work. The value is the universal proxy URL
    # `scheme://user:pass@host:port` every residential-proxy vendor exposes; it
    # MAY contain a `{cc}` placeholder that is substituted with the user's country
    # code for a geo-matched exit. Empty = direct only (today's behaviour, zero
    # cost). Carries proxy credentials → seed via Secrets Manager, not plain env.
    iptv_egress_proxy_url: str = Field(default="")
    # Country code used for the `{cc}` exit-selection placeholder when a request
    # carries no per-user country hint (e.g. the stream proxy, which has no user
    # context). Lower-case ISO-3166-1 alpha-2 (e.g. "br"). Empty → placeholder
    # drops to "".
    iptv_egress_default_cc: str = Field(default="")

    # Signing key (HS256) for HearQA-minted TV device-flow bearer tokens. A Smart
    # TV has no keyboard for the Cognito hosted-UI OAuth flow, so the user's phone
    # approves a short device code and the backend mints a bearer signed with this
    # key (verified in shared/auth.py via the `hearqa-tv` issuer branch). The TV
    # then calls /v1/iptv/* + /v1/home/play AS the approving user (account-synced
    # sources just work). Empty disables TV tokens (pair/poll refuses to mint). Set
    # via TV_SIGNING_KEY (terraform random_password → Lambda env), rotated like the
    # CloudFront origin secret.
    tv_signing_key: str = Field(default="")

    # HS256 key for karaoke-party GUEST tokens (`hearqa-party` issuer). A guest
    # at a party has NO Cognito account — they scan a QR on the TV and get a
    # token scoped to that one party_id. Kept SEPARATE from tv_signing_key on
    # purpose: a party token is a strictly weaker credential (no account behind
    # it) and must never be able to masquerade as a paired-TV bearer. The same
    # value is mirrored into the asr Worker as PARTY_SIGNING_KEY, which verifies
    # these tokens at the edge. Empty disables parties entirely (start/join
    # return "not available yet").
    party_signing_key: str = Field(default="")

    # KMS CMK id/arn used to encrypt Xtream provider passwords at the app layer
    # (defense in depth over DynamoDB at-rest encryption). The Lambda role holds
    # a kms:Encrypt/Decrypt grant on this key (terraform). Empty disables Xtream
    # login: `creds_store` refuses to persist a plaintext password and the
    # connect endpoint returns a clean "not available yet" error. Set via the
    # `XTREAM_KMS_KEY_ID` env var.
    xtream_kms_key_id: str = Field(default="")

    # Cloudflare Turnstile secret key — verifies anti-bot challenge
    # tokens from anonymous typed-Adi callers per the conversion
    # plan. Verified against
    # https://challenges.cloudflare.com/turnstile/v0/siteverify on
    # every /v1/chats/anon request from message 3 onward. Empty
    # string disables verification (local dev / tests).
    turnstile_secret_key: str = Field(default="")

    # S3 buckets used by the video SQS worker (A4 redo). The defaults
    # here are intentionally empty — every prod deploy must inject the
    # account-id-suffixed real names via env vars
    # (`SESSION_UPLOADS_BUCKET=hearqa-session-uploads-<account>`). An
    # earlier default of `hearqa-session-uploads` (unsuffixed) silently
    # pointed the worker at a non-existent bucket whenever an env-var
    # drop slipped through — every video job failed at the S3 HEAD step
    # with NoSuchBucket, no DDB row update, bar stuck at QUEUED.
    # Empty default + Pydantic Field requirement surfaces the misconfig
    # at startup instead.
    session_uploads_bucket: str = Field(default="")
    library_bucket: str = Field(default="")

    # Vertex AI — Gemini 2.5 Flash for video extraction (A4 migration).
    # Auth via Workload Identity Federation: the AI Lambda's AWS IAM role
    # is exchanged for a GCP STS token that impersonates the
    # `hearqa-vertex-ai@<project>.iam.gserviceaccount.com` service
    # account. Terraform widens the WIF attribute_condition to accept
    # the AI Lambda role too; same federation pool the Java backend uses.
    google_project_id: str = Field(default="", description="GCP project hosting Vertex AI.")
    google_region: str = Field(default="us-central1", description="Vertex AI region.")
    google_workload_identity_provider: str = Field(
        default="",
        description=(
            "Full WIF provider resource name "
            "(projects/<num>/locations/global/workloadIdentityPools/<pool>/providers/<provider>). "
            "Empty disables Vertex calls — local dev falls back to application-default "
            "credentials if available, else /v1/video-analyze surfaces 503."
        ),
    )
    google_service_account_email: str = Field(
        default="",
        description="GCP SA the WIF flow impersonates (hearqa-vertex-ai@<project>.iam.gserviceaccount.com).",
    )
    vertex_video_model_id: str = Field(
        default="gemini-2.5-flash",
        description="Vertex Gemini model used for video extraction.",
    )
    vertex_fallback_model_id: str = Field(
        default="gemini-3.7-flash",
        description=(
            "Vertex Gemini model used when Bedrock refuses a turn — BOTH the "
            "image path and the text path. Replaced Groq, which needed a "
            "second vendor's SDK, key and message shape for a job the "
            "provider already in the product does; that converter is also "
            "what dropped images and produced ~12% empty answers. "
            "SEPARATE from the video and voice model ids on purpose: those "
            "are chosen for minutes of footage and for three seconds of "
            "speech, and a fallback must be bumpable without touching either. "
            "MUST be paired with `vertex_fallback_location` — see there."
        ),
    )
    vertex_fallback_location: str = Field(
        default="global",
        description=(
            "Vertex region for the FALLBACK client, overriding google_region. "
            "Not cosmetic: model availability is per-region, and the newer "
            "Gemini releases are served only from `global`. Measured on "
            "hearqa-489215 — 3.8/3.7/3.6/3.5-flash and 3.5-flash-lite all "
            "answer on locations/global and ALL 404 on us-central1, while "
            "2.5-flash answers on both. The id also takes DOTS, not hyphens "
            "(gemini-3.7-flash, never gemini-3-7-flash, which 404s). "
            "Video and voice stay on google_region; only this client moves."
        ),
    )
    vertex_voice_model_id: str = Field(
        default="gemini-2.5-flash",
        description=(
            "Vertex Gemini model for voice-command understanding "
            "(POST /v1/voice/understand). SEPARATE from the video model on "
            "purpose: the two workloads pull in opposite directions — video "
            "wants quality on minutes of footage, voice wants price and "
            "latency on three seconds — and each must be bumpable without "
            "touching the other. FLASH, NOT FLASH-LITE, and measured rather "
            "than assumed: Lite INVENTED an artist from audio containing none "
            "('Pink Floyd' for 'I think the weather is nice today'), which is "
            "the worst failure this feature has — a wrong song playing loudly "
            "across the room that the listener must walk over to stop. Flash "
            "returned empty on the same clips. It costs ~3.7x more, which is "
            "$0.71 per 1000 commands instead of $0.19: irrelevant next to "
            "playing the wrong song."
        ),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton. Lambda containers reuse the cached
    instance across invocations on a warm instance.
    """
    return Settings()
