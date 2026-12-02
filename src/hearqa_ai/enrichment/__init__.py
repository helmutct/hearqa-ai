"""Global, refresh-proof title enrichment (TMDB metadata + a relation graph).

Keyed by content identity (tmdb_id), shared across all users/sources, decoupled
from the volatile IPTV channel rows so it survives refreshes. See store.py."""
