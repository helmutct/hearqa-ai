#!/usr/bin/env python
"""Prove that a voice command survives a language mismatch.

NOT a unit test — it makes real Gemini calls (~$0.004 a run) and needs
`gcloud auth application-default login`. It is the only thing that can verify
the premise the whole feature rests on: that a proper noun comes back in its
own script, whatever language the sentence around it was.

Run it after ANY change to the prompt, the model, or the schema.

    .venv/bin/python tests/corpus/voice/evaluate.py [model-id]
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "src"))

from google.genai import Client  # noqa: E402
from google.genai.types import (  # noqa: E402
    Content,
    GenerateContentConfig,
    Part,
)

from hearqa_ai.voice.agent import _PROMPT  # noqa: E402
from hearqa_ai.voice.schemas import VoiceIntent  # noqa: E402

CORPUS = Path(__file__).parent
# ⚠️ DO AMBIENTE, não do código: um id de projeto GCP não autentica nada,
# mas IDENTIFICA a conta de quem publica — e este repo é público.
PROJECT = os.environ.get("GOOGLE_PROJECT_ID", "")
# ⚠️ CONFIGURÁVEL, e não por capricho: os modelos 3.x respondem APENAS em
# `global` — dão 404 em `us-central1` (medido 2026-12-03). Com a região fixa
# aqui, este harness não conseguia avaliar justamente os modelos que a gente
# quer avaliar antes de subir.
#
#   VOICE_EVAL_LOCATION=global .venv/bin/python tests/corpus/voice/evaluate.py gemini-3.7-flash
LOCATION = os.environ.get("VOICE_EVAL_LOCATION", "us-central1")

# What each clip must produce. `artist` is compared case-insensitively but
# EXACTLY otherwise — "Pinque Floid" is the failure this file exists to catch,
# and a fuzzy comparison would let it pass.
EXPECTED: dict[str, dict[str, object]] = {
    "pt_pt_1": {"addressed": True, "artist": "Raul Seixas"},
    "pt_en_1": {"addressed": True, "artist": "Pink Floyd"},
    "en_pt_1": {"addressed": True, "artist": "Caetano Veloso"},
    "en_en_1": {"addressed": True, "artist": "Pink Floyd"},
    "neg_overheard": {"addressed": False, "artist": ""},
    # THE HARD CASES — where the prompt rules actually earn their place.
    # Mutation-tested: with the proper-noun rule removed, `ja_en` returns
    # malformed JSON (which degrades to addressed=false in production, i.e.
    # the command is silently dropped). The five easy clips above pass either
    # way, so these are the ones that defend the design.
    "ru_en": {"addressed": True, "artist": "Pink Floyd"},
    "ja_en": {"addressed": True, "artist": "Pink Floyd"},
    "en_ru": {"addressed": True, "artist": "Zemfira"},
    "pt_ambiguous": {"addressed": True, "artist": "Queen"},
    "pt_transport": {"addressed": True, "artist": ""},
    "pt_song": {"addressed": True, "artist": "Tom Jobim"},
    # A REQUEST THAT IS NOT MUSIC IS STILL A REQUEST. These two defend the line
    # between "nobody was talking to us" (neg_overheard, addressed=False) and
    # "a real ask these six verbs cannot express" — which used to collapse into
    # the same answer, so the music app searched YouTube for the words in
    # "what does my contract say?".
    "other_docs_en": {"addressed": True, "artist": "", "other_request": True},
    "other_tv_pt": {"addressed": True, "artist": "", "other_request": True},
}


async def evaluate(model: str) -> int:
    client = Client(vertexai=True, project=PROJECT, location=LOCATION)

    async def one(path: Path) -> tuple[str, dict]:
        content = Content(
            role="user",
            parts=[
                Part.from_bytes(data=path.read_bytes(), mime_type="audio/wav"),
                Part.from_text(text=_PROMPT),
            ],
        )
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=model,
            contents=content,
            config=GenerateContentConfig(
                temperature=0.0,
                max_output_tokens=512,
                response_mime_type="application/json",
                response_schema=VoiceIntent,
            ),
        )
        try:
            return path.stem, json.loads(response.text)
        except Exception:
            # Unparseable JSON degrades to addressed=false in production, so
            # the command is silently dropped. That is a FAILURE here, not a
            # crash — record it and keep going.
            return path.stem, {"addressed": False, "verb": "BADJSON", "artist": "", "query": ""}

    clips = sorted(CORPUS.glob("*.wav"))
    if not clips:
        print("no clips found — see README.md")
        return 2

    results = await asyncio.gather(*(one(p) for p in clips))
    failures = 0
    print(f"\nmodel: {model}\n")
    for stem, got in sorted(results):
        want = EXPECTED.get(stem)
        if want is None:
            print(f"  ?  {stem:16} (no expectation recorded)")
            continue
        # `other_request` is only asserted where an expectation states it, so
        # the pre-existing clips keep their original contract untouched.
        ok = (
            got["addressed"] == want["addressed"]
            and got["artist"].casefold() == str(want["artist"]).casefold()
            and (
                "other_request" not in want
                or bool(got.get("other_request")) == bool(want["other_request"])
            )
        )
        if not ok:
            failures += 1
        mark = "OK  " if ok else "FAIL"
        print(
            f"  {mark} {stem:16} addressed={str(got['addressed']):5} "
            f"artist={got['artist']!r:20} query={got['query']!r}"
        )
        if not ok:
            print(f"       expected addressed={want['addressed']} artist={want['artist']!r}")

    print(f"\n{len(results) - failures}/{len(results)} correct\n")
    return 1 if failures else 0


if __name__ == "__main__":
    model = sys.argv[1] if len(sys.argv) > 1 else "gemini-2.5-flash"
    raise SystemExit(asyncio.run(evaluate(model)))
