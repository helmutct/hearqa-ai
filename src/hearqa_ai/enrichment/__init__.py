"""Global, refresh-proof title enrichment (TMDB metadata + a relation graph).

Keyed by content identity (tmdb_id), shared across all users/sources. Keeping it
decoupled from the volatile provider rows it used to sit beside is what let it
survive their removal in 2026-12 intact. See store.py."""
