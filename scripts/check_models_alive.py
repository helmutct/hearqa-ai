"""Do the models this app is configured to use still EXIST at the provider?

WHY THIS SCRIPT EXISTS
======================
`llama-3.3-70b-versatile` was chosen on a careful measurement and pinned in
`config.py`. Groq later retired it. Every call then returned

    404 — The model `llama-3.3-70b-versatile` does not exist or you do not have
    access to it

and NOTHING BROKE VISIBLY, because every caller in this codebase falls back on
error — by design, so a model outage never wedges the voice path. The cost was
silent: intent extraction reverted to its heuristic, a bare "metallica" stopped
being understood as a request to play music, and the app just got quieter about
what it could do. Found only because a real Alexa turn was traced by hand.

That is the failure this guards. A configured model that no longer exists is
not a runtime error to be caught — it is a CONFIGURATION FACT that can be
checked directly, cheaply, and before a user notices.

NOT A UNIT TEST. `tests/test_no_live_model.py` blocks live model calls inside
the suite on purpose, and a check that needs the provider's real catalogue does
not belong there. Run it after changing a model id, and on a schedule if a
provider proves flaky about retirements.

    AWS_PROFILE=techrocks python scripts/check_models_alive.py

Exits non-zero when any configured model is missing, so CI or a cron can use it.
"""

from __future__ import annotations

import asyncio
import os
import sys

import httpx

from hearqa_ai.config import get_settings


async def _groq_catalogue(key: str) -> set[str]:
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {key}"},
        )
        resp.raise_for_status()
        return {m["id"] for m in resp.json().get("data", [])}


async def main() -> int:
    settings = get_settings()

    key = os.environ.get("GROQ_API_KEY") or getattr(settings, "groq_api_key", "")
    if not key:
        print("GROQ_API_KEY ausente — nada a verificar")
        return 0

    try:
        available = await _groq_catalogue(key)
    except Exception as exc:  # noqa: BLE001
        # A provider outage is not the same as a retired model, and failing the
        # build on someone else's downtime would train people to ignore this.
        print(f"não consegui ler o catálogo do provedor: {exc}")
        return 0

    # Every Groq model this app pins. Named explicitly rather than scraped from
    # the settings object: a new one should be added here deliberately, so the
    # list doubles as the answer to "which models must keep working".
    configured = {
        "groq_tier1_model_id": settings.groq_tier1_model_id,
        "groq_judge_model_id": settings.groq_judge_model_id,
    }

    missing = {
        name: value for name, value in configured.items()
        if value not in available
    }

    for name, value in configured.items():
        mark = "SUMIU " if name in missing else "ok    "
        print(f"  {mark} {name:24} {value}")

    if missing:
        print(f"\n{len(missing)} modelo(s) configurado(s) não existem mais no provedor.")
        print("Toda chamada a eles retorna 404, e este código FALHA ABERTO —")
        print("então o app degrada em silêncio em vez de quebrar.")
        print(f"\nDisponíveis hoje: {', '.join(sorted(available))}")
        return 1

    print("\ntodos os modelos configurados existem")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
