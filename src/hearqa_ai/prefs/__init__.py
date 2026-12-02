"""Per-user lightweight preferences (content personalization).

Captured in the web app (where typing is easy) and read by the TV + web Home to
bias the discovery rails. Today: favorite content genres + an optional preferred
country. Team follows are a SEPARATE, richer store (``sports`` — server-synced
``SPORTSFOLLOW#`` rows) since they drive fixtures + the watch resolver.
"""
