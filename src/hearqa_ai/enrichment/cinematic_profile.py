"""The "understanding of cinema" layer — an LLM-derived CINEMATIC PROFILE per title.

Broad TMDB genres ("Drama") can't express what a film actually IS — its movement,
mood, themes, and style. A 1978 Brazilian erotic comedy-drama and a 1971 Italian
*commedia sexy* are both "Drama" to TMDB, yet they're the same cinematic tendency; an
obscure title often has ZERO TMDB keywords at all. No free dataset covers this long tail
(Wikidata's structured movement tags are unpopulated for it; MovieLens/IMDb dumps are
non-commercial + mainstream-only). A cheap LLM does: grounded in the title's real
metadata, it names the movement/mood/themes/style for ANY title, any country, any era.

We DON'T trust it as fact (it can hallucinate on the obscure tail) — we use it ONLY as a
similarity feature: the profile text is folded into the title's content EMBEDDING, so the
vector clusters by movement/mood/style. Hallucination on a single tag washes out in the
256-d vector; it is never surfaced to the user as a stated fact. Grounding + an explicit
abstain ("confidence: low", empty movement) keep it honest on metadata-poor titles.

Same shape as the genre classifier this codebase had: Nova Micro (cheapest), pydantic-ai structured output, GLOBAL
per-title cache (shared platform-wide, computed once), versioned, fully best-effort.
"""

from __future__ import annotations

import time
from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.bedrock import BedrockConverseModel

from hearqa_ai.config import get_settings
from hearqa_ai.enrichment import store
from hearqa_ai.enrichment.schemas import TitleEnrichment
from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)

# Bump when the prompt/schema changes → titles re-profile on next embed (textHash also
# shifts, so the embedding rebuilds with the new profile).
CINE_VERSION = 1

_PROMPT = """\
You are a film historian. Given ONE title's factual metadata, describe its CINEMATIC
STYLE so that stylistically-similar films can be matched — going BEYOND broad genres to
the specific MOVEMENT, mood, themes, and craft. Judge across ALL world cinema (any
country, language, or era), e.g. pornochanchada, commedia sexy all'italiana, giallo,
Japanese Roman Porno, New Hollywood, French New Wave, mumblecore, spaghetti western,
Dogme 95, J-horror, blaxploitation, Hong Kong heroic bloodshed, Nordic noir.

Use ONLY the metadata provided plus general film-history knowledge. Do NOT invent plot
facts. If the metadata is too thin to judge confidently, set confidence "low" and leave
movement EMPTY rather than guessing — an honest blank is better than a wrong label.

Return:
- movement: the specific movement/tendency/tradition IF one clearly applies, a short
  lowercase phrase; else "". Never force one.
- moods: 2-5 lowercase tone words (erotic, satirical, melancholic, gritty, whimsical...).
- themes: 2-5 lowercase subject tags (sexual awakening, class conflict, revenge, war...).
- styles: 1-4 lowercase craft/aesthetic tags (sensual, stylized violence, naturalistic...).
- descriptor: ONE plain sentence capturing what this film is LIKE, for similarity.
- confidence: "high" or "low"."""


class CineProfile(BaseModel):
    movement: str = Field(default="", description="specific film movement or '' if none clear")
    moods: list[str] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)
    styles: list[str] = Field(default_factory=list)
    descriptor: str = Field(default="")
    confidence: str = Field(default="low")


_EMPTY = CineProfile()


@lru_cache(maxsize=1)
def _agent() -> Agent:
    settings = get_settings()
    return Agent(
        model=BedrockConverseModel(model_name=settings.bedrock_tier1_model_id),
        system_prompt=_PROMPT,
        output_type=CineProfile,
        model_settings={"temperature": 0.0},
    )


def _input_block(enr: TitleEnrichment) -> str:
    """The grounded metadata the LLM classifies (not free recall). Country + year are
    the strongest movement cues; the synopsis carries tone/theme."""
    lines = [f"Title: {enr.title}"]
    if enr.original_title and enr.original_title != enr.title:
        lines.append(f"Original title: {enr.original_title}")
    if enr.year:
        lines.append(f"Year: {enr.year}")
    if enr.countries:
        lines.append("Country: " + ", ".join(enr.countries))
    if enr.original_language:
        lines.append(f"Original language: {enr.original_language}")
    if enr.genres:
        lines.append("Genres: " + ", ".join(enr.genres))
    if enr.keywords:
        lines.append("Keywords: " + ", ".join(enr.keywords[:12]))
    if enr.director:
        lines.append(f"Director: {enr.director}")
    if enr.overview:
        lines.append("Synopsis: " + enr.overview)
    return "\n".join(lines)


def _norm(tags: list[str], cap: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in tags or []:
        s = str(t).strip().lower()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= cap:
                break
    return out


def _clean(p: CineProfile) -> CineProfile:
    return CineProfile(
        movement=(p.movement or "").strip().lower()[:60],
        moods=_norm(p.moods, 5),
        themes=_norm(p.themes, 5),
        styles=_norm(p.styles, 4),
        descriptor=(p.descriptor or "").strip()[:300],
        confidence="high" if (p.confidence or "").strip().lower() == "high" else "low",
    )


async def get_or_make(enr: TitleEnrichment) -> CineProfile:
    """The title's cinematic profile — global cache first (versioned), else one Nova-Micro
    call, then persist. Best-effort: any failure returns an empty profile (the title just
    contributes no movement signal; the embedding still has synopsis/genre/era)."""
    try:
        row = await store.get_cine_row(enr.tmdb_id, enr.media_type)
        if row and int(row.get("ver") or 0) == CINE_VERSION and not _expirada(row):
            return CineProfile.model_validate_json(row.get("data") or "{}")
    except Exception:
        log.warning("cine_cache_read_failed", tmdb_id=enr.tmdb_id, exc_info=True)

    text = _input_block(enr)
    if not text.strip():
        # ⚠️ INALCANÇÁVEL HOJE, e mantido só como rede de segurança.
        # `_input_block` sempre começa com `f"Title: {enr.title}"`, então
        # devolve no mínimo `"Title: "` — nunca vazio, nem para um título em
        # branco. A mutação provou: apagar uma gravação aqui não faz teste
        # nenhum falhar, porque nenhuma entrada chega neste ramo.
        #
        # Fica porque `_input_block` pode mudar de forma, e um `return` seco
        # aqui é a resposta certa se isso acontecer. NÃO gravamos: uma linha
        # permanente escrita a partir de um caminho que não se sabe alcançar
        # é pior que recomputar um caso que não ocorre.
        return _EMPTY
    try:
        result = await _agent().run(text)
        profile = _clean(result.output)
    except Exception:
        # ⚠️ ERRO NÃO É VEREDICTO, e esta distinção é a razão de o bloco existir.
        #
        # Antes isto devolvia `_EMPTY` SEM gravar nada, então todo título que
        # falhasse uma vez re-disparava o LLM em toda abertura, para sempre —
        # o oposto de um cache. Todos os módulos irmãos (`chan_desc`, `genre`,
        # `live_now`, `service.cache_negative`) gravam o negativo.
        #
        # ⚠️ MAS NÃO PERMANENTE. Este repositório já pagou por confundir as
        # duas coisas: um 429 foi depositado como "esta música não tem letra",
        # e a resposta errada ficou gravada para sempre. Um modelo fora do ar
        # não é um fato sobre o filme.
        #
        # Então: TTL curto e uma marca `err`, para que a linha seja
        # distinguível de uma abstenção genuína (o modelo respondeu e disse
        # que não há movimento). Ela para o re-disparo por algumas horas e
        # depois some sozinha, deixando o título ser perguntado de novo.
        log.warning("cine_llm_failed", tmdb_id=enr.tmdb_id, exc_info=True)
        await _grava(enr, _EMPTY, permanente=False)
        return _EMPTY

    await _grava(enr, profile, permanente=True)
    return profile


#: Quanto tempo uma linha de ERRO vale. Curto porque ela não descreve o filme,
#: descreve o estado do provedor no instante da chamada.
_ERR_TTL_SECONDS = 6 * 3600


def _expirada(row: dict) -> bool:
    """⚠️ O `ttl` DO DYNAMODB NÃO BASTA SOZINHO.

    A evição nativa é best-effort e a AWS documenta que pode levar até 48 h
    depois do prazo. Uma linha de ERRO com 6 h de validade seria servida por
    até dois dias — e como ela carrega `ver == CINE_VERSION`, o leitor a
    aceitaria como um perfil legítimo. O efeito seria exatamente o que este
    trabalho tenta evitar: um throttle de dez segundos virando "este filme não
    tem estilo" por dois dias.

    Então a expiração é verificada aqui também, e o `ttl` fica sendo o que ele
    é de fato: a faxina, não o contrato. `watch_store.get_cached_recs` já faz
    a mesma checagem explícita pelo mesmo motivo.
    """
    exp = row.get("expiresAt")
    if exp is None:
        return False       # linha permanente (uma resposta real do modelo)
    try:
        return int(exp) < int(time.time())
    except (TypeError, ValueError):
        return False


async def _grava(enr: TitleEnrichment, profile: CineProfile, *, permanente: bool) -> None:
    """Persiste o perfil. Best-effort — uma falha de escrita não pode derrubar
    a resposta que já temos em mãos."""
    attrs: dict = {
        "data": profile.model_dump_json(),
        "ver": CINE_VERSION,
        "builtAt": int(time.time()),
    }
    if not permanente:
        exp = int(time.time()) + _ERR_TTL_SECONDS
        # `err` é o que separa "o modelo falhou" de "o modelo respondeu que não
        # há movimento" — sem ela as duas linhas seriam idênticas, e um 429
        # viraria um fato sobre o título.
        attrs.update({"err": 1, "expiresAt": exp, "ttl": exp})
    try:
        await store.put_cine_row(enr.tmdb_id, enr.media_type, attrs)
    except Exception:
        log.warning("cine_cache_write_failed", tmdb_id=enr.tmdb_id, exc_info=True)


def profile_embed_text(p: CineProfile) -> str:
    """The profile rendered for the content embedding. Movement/mood/theme/style words +
    the descriptor sentence — what makes the vector cluster by cinematic tendency."""
    parts: list[str] = []
    if p.movement:
        parts.append("Movement: " + p.movement)
    if p.moods:
        parts.append("Mood: " + ", ".join(p.moods))
    if p.themes:
        parts.append("Themes: " + ", ".join(p.themes))
    if p.styles:
        parts.append("Style: " + ", ".join(p.styles))
    if p.descriptor:
        parts.append(p.descriptor)
    return ". ".join(parts)


__all__ = ["CINE_VERSION", "CineProfile", "get_or_make", "profile_embed_text"]
