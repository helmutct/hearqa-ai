# Alexa interaction model

The model lives in the Amazon developer console, which is not version
controlled. This copy exists so a console change and an endpoint change cannot
drift apart unnoticed — `hearqa-ai/tests/alexa/test_interaction_model.py`
checks it against the router.

**Import into the console**: Build → Interaction Model → JSON Editor → paste →
Save → Build Model. Export the same way after any console edit and commit it,
or this file becomes the stale rival list that
`hearqa-tv/src/lib/tvControlContract.test.ts` was written to prevent.

## Why several single-slot intents rather than one

`AMAZON.SearchQuery` cannot share an utterance with another custom slot, so
free-form text needs its own intent per phrasing family. The router reads the
value from ANY slot rather than one name, so adding an intent here needs no
endpoint change — but adding a slot TYPE other than SearchQuery does.

## Why `AMAZON.FallbackIntent` is declared

Without it, an utterance that matches nothing is routed to the closest intent
anyway, so "que horas são" could arrive as a play request. With it, the router
sees an unrecognised ask and can say so instead of playing something random.

## What is deliberately NOT here

`CanFulfillIntentRequest`. It is widely misread as the route to dropping the
invocation name; Amazon documents it as "recommended, yet OPTIONAL", it only
improves routing for skills ALREADY eligible for name-free invocation, and it
is en-US beta only — this skill is pt-BR. Adding it would be cargo cult.
