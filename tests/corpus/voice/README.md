# Voice corpus — does a command survive a language mismatch?

Eleven clips. They exist so the prompt can be changed on a laptop instead of by
installing an APK and speaking into it.

```bash
cd hearqa-ai
.venv/bin/python tests/corpus/voice/evaluate.py            # gemini-2.5-flash
.venv/bin/python tests/corpus/voice/evaluate.py gemini-2.5-flash-lite
```

Needs `gcloud auth application-default login`. Costs about $0.004 per full run.

## What each clip is for

| clip | spoken | the question it asks |
|---|---|---|
| `pt_pt_1` | "Adi, toca Raul Seixas" | the original failure — pt verb, pt name |
| `pt_en_1` | "Adi, toca Pink Floyd" | **the case that matters**: a Brazilian asking for a British band |
| `en_pt_1` | "Adi, play Caetano Veloso" | the mirror: an English verb with a Brazilian name |
| `en_en_1` | "Adi, play Pink Floyd" | the control |
| `neg_overheard` | "So then I told him the meeting is on Thursday" | speech that is NOT a command |

And the six that actually discriminate — the ones a weaker prompt fails:

| clip | spoken | the question it asks |
|---|---|---|
| `ru_en` | "Ади, включи Pink Floyd" | a Russian speaker must still get `Pink Floyd`, not `Пинк Флойд` |
| `ja_en` | "アディ、ピンク・フロイドをかけて" | **the hardest**: the name is spoken in katakana and must come back Latin |
| `en_ru` | "Adi, play Zemfira" | the mirror — an English verb, a Russian artist |
| `pt_ambiguous` | "Adi, toca Queen" | a name that is also an English noun |
| `pt_transport` | "Adi, próxima" | a verb with no name at all — must not invent one |
| `pt_song` | "Adi, toca Garota de Ipanema do Tom Jobim" | song AND artist, split into the right fields |

## Why these are Gemini-generated, not macOS `say`

The first corpus used macOS TTS and **8 of 10 clips were unintelligible** —
verified by transcribing them:

```
"Adi, toca Raul Seixas"     -> "Audi Soker roll seats."
"Adi, play Caetano Veloso"  -> "ody play Kaitano Uso"
"Adi, toca The Beatles"     -> "Audi, focus on details."
```

A corpus that mangles the exact names under test measures the synthesiser, not
the system. Every clip here was transcribed back before being committed, and
each name comes through correctly. The wake word lands as "A D" / "RD" / "A DJ",
which is close to how it really sounds — useful, not a defect.

## Which clips actually defend the design

Mutation-tested by deleting the `PROPER NOUNS HAVE NO LANGUAGE` rule from the
prompt and re-running. The result is worth recording, because it says exactly
what each half of the corpus is worth:

| | with the rule | without it |
|---|---|---|
| the five easy clips | pass | **also pass** |
| `ru_en`, `en_ru`, `pt_*` | pass | also pass |
| **`ja_en`** | `Pink Floyd` | **malformed JSON** |

So the five original clips do not discriminate at all — Gemini gets them right
unaided, and a 5/5 was never evidence the rule worked. `ja_en` is the one that
proves it: a name spoken in katakana, needing to come back in Latin script.
Without the rule the model cannot resolve the conflict and returns JSON that
does not parse, which in production degrades to `addressed=false` — the command
is silently dropped and the user is ignored after speaking out loud.

Keep `ja_en`. It is the cheapest guard against the exact regression.

## What this corpus still does NOT prove

These are Gemini TTS clips: enunciated clearly, close to the microphone, in a
silent room. A person asking for a song across a room is harder in every
dimension. A pass here is a floor, not a ceiling.

The corpus becomes a complete oracle when it contains **recordings from an
actual device** — accented, at a distance, with the room audible.

## Regenerating

`regenerate.py` rebuilds them with `gemini-2.5-flash-preview-tts`. Prefer
**real recordings from a device** when you can get them: TTS speaks more
clearly than a person across a room, so these clips are the easy case, not the
hard one.
