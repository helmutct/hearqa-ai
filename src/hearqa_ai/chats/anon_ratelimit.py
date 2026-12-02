"""In-memory daily IP cap for anonymous Adi.

We cap each IP at 5 messages per UTC day. Counters live in a process-
local dict that resets on cold start — acceptable because the cap is
defensive (anti-abuse) not authoritative (no quota accounting), and
Lambda cold starts during sustained traffic are rare in warm-pool
hours.

For higher fidelity we could move to a DDB row keyed by IP with a TTL
attribute. That's a follow-on optimisation; per-Lambda-instance memory
is sufficient for the launch-day risk profile.
"""

from __future__ import annotations

from datetime import UTC, datetime

DAILY_CAP = 5
TURNSTILE_THRESHOLD = 3  # first message requiring a verified token


class AnonRateLimiter:
    """{IP: (date, count)} keyed bucket. UTC-day rotation."""

    def __init__(self) -> None:
        self._buckets: dict[str, tuple[str, int]] = {}

    def _today_key(self) -> str:
        return datetime.now(UTC).strftime("%Y-%m-%d")

    def remaining(self, ip: str) -> int:
        """How many messages this IP has left today."""
        today = self._today_key()
        entry = self._buckets.get(ip)
        if entry is None or entry[0] != today:
            return DAILY_CAP
        return max(0, DAILY_CAP - entry[1])

    def used(self, ip: str) -> int:
        """How many messages this IP already used today."""
        return DAILY_CAP - self.remaining(ip)

    def consume(self, ip: str) -> int:
        """Returns the post-consume count (1-indexed). Raises ValueError
        when the cap is already exhausted — caller should respond 429."""
        today = self._today_key()
        entry = self._buckets.get(ip)
        if entry is None or entry[0] != today:
            self._buckets[ip] = (today, 1)
            return 1
        if entry[1] >= DAILY_CAP:
            raise ValueError(f"daily cap exceeded for {ip}")
        new_count = entry[1] + 1
        self._buckets[ip] = (today, new_count)
        return new_count


_limiter = AnonRateLimiter()


def get_limiter() -> AnonRateLimiter:
    return _limiter


def extract_client_ip(headers: dict[str, str], fallback: str | None = None) -> str:
    """Pull the client IP from X-Forwarded-For / CF-Connecting-IP.

    Lambda Function URLs put the caller's IP in the LAST hop of XFF
    (closest to our origin); CloudFront in front uses X-Forwarded-For
    similarly. We prefer CF-Connecting-IP when present (cleanest
    Cloudflare guarantee).
    """
    cf_ip = headers.get("cf-connecting-ip") or headers.get("CF-Connecting-IP")
    if cf_ip:
        return cf_ip.strip()
    xff = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
    if xff:
        # XFF is comma-separated `client, proxy1, proxy2, ...`. The
        # left-most entry is the original client.
        first = xff.split(",")[0].strip()
        if first:
            return first
    return fallback or "unknown"
