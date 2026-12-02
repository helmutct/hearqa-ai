"""PR 17 — sliding-window circuit breaker for Bedrock failure rate.

Per-Lambda-warm-instance state machine. The Tier 1 gate wraps every
Nova Micro invocation in `track()`; the breaker counts requests + 5xx
failures in a rolling 60-second window. When the failure rate crosses
``failure_rate_trip`` (default 20 %) the breaker opens — subsequent
``allow()`` calls return False immediately so the router can fail open
(skip Tier 1, let Tier 2 fire on every segment) without paying the
Bedrock round-trip. A probe attempt is allowed every ``probe_period``
seconds (default 30 s); a probe success closes the breaker.

Distributed circuit breakers (DDB-backed) would be overkill for this
workload — each Lambda warm instance sees an effectively-independent
slice of Bedrock load, so a per-instance breaker converges to the
right behavior within seconds without cross-instance coordination
cost. A truly region-wide Bedrock outage trips every instance
independently in roughly the same window.

Failure semantics:
  - 5xx-like exceptions (botocore ``ClientError`` with HTTP 5xx,
    ``ReadTimeoutError``, ``ConnectTimeoutError``, generic
    ``OSError``) count as failures.
  - 4xx-like errors (``ValidationException``, etc.) DO NOT count —
    they're our bug, not Bedrock's. Counting them would trip the
    breaker on a stale config rollout and mask the real fix.

Verified by the PR 17 test suite. The router uses
``BedrockCircuitBreaker.allow()`` to gate gate_decide() and calls
``record_success()`` / ``record_failure()`` to feed the window.
"""

from __future__ import annotations

import time
from collections import deque
from threading import Lock
from typing import NamedTuple

from hearqa_ai.logging_config import get_logger

log = get_logger(__name__)


class CircuitState(NamedTuple):
    """Snapshot of the breaker for telemetry / log emission."""

    open: bool
    request_count: int
    failure_count: int
    failure_rate: float


class BedrockCircuitBreaker:
    """Sliding-window failure-rate breaker.

    Construct ONE per warm Lambda instance (module-level). Thread-safe
    via a single mutex — the FastAPI handler may serve concurrent
    requests on the same instance.
    """

    def __init__(
        self,
        *,
        window_seconds: float = 60.0,
        failure_rate_trip: float = 0.20,
        min_requests_to_trip: int = 10,
        probe_period_seconds: float = 30.0,
    ) -> None:
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        if not 0.0 < failure_rate_trip <= 1.0:
            raise ValueError("failure_rate_trip must be in (0, 1]")
        if min_requests_to_trip < 1:
            raise ValueError("min_requests_to_trip must be >= 1")
        if probe_period_seconds <= 0:
            raise ValueError("probe_period_seconds must be positive")

        self._window_seconds = window_seconds
        self._failure_rate_trip = failure_rate_trip
        self._min_requests = min_requests_to_trip
        self._probe_period = probe_period_seconds
        # Each entry: (timestamp, is_failure). Trimmed by `_evict` on
        # every state mutation.
        self._events: deque[tuple[float, bool]] = deque()
        self._lock = Lock()
        # When the breaker is open, no requests pass until
        # `_next_probe_ts` is reached, at which point ONE request is
        # let through; on success the breaker closes, on failure the
        # probe window resets.
        self._open = False
        self._next_probe_ts = 0.0

    # ---- public surface ----------------------------------------------

    def allow(self) -> bool:
        """Decide whether the caller may invoke the protected call.

        Returns True on closed-breaker (normal operation) AND on the
        probe window for an open breaker. Returns False when the
        breaker is open and we're still inside the probe wait —
        caller MUST fail open / skip the protected call.
        """
        now = time.monotonic()
        with self._lock:
            if not self._open:
                return True
            if now >= self._next_probe_ts:
                # Allow exactly one probe through. We DON'T close the
                # breaker yet — the caller's record_success() does
                # that. While the probe is in flight, push the next
                # probe to `now + probe_period` so other concurrent
                # callers don't all probe at once.
                self._next_probe_ts = now + self._probe_period
                return True
            return False

    def record_success(self) -> None:
        """Feed a successful invocation into the window."""
        now = time.monotonic()
        with self._lock:
            self._events.append((now, False))
            self._evict(now)
            if self._open:
                # Probe success — close the breaker.
                log.info(
                    "circuit_breaker_closed",
                    request_count=len(self._events),
                    failure_count=sum(1 for _, f in self._events if f),
                )
                self._open = False
                self._next_probe_ts = 0.0

    def record_failure(self) -> None:
        """Feed a failed invocation into the window. Trips the breaker
        when the failure rate crosses the threshold AND the window has
        enough requests to be statistically meaningful."""
        now = time.monotonic()
        with self._lock:
            self._events.append((now, True))
            self._evict(now)
            if self._open:
                # We were probing; this probe failed. Reset the probe
                # countdown so the next attempt waits a full period.
                self._next_probe_ts = now + self._probe_period
                return
            total = len(self._events)
            failures = sum(1 for _, f in self._events if f)
            if total < self._min_requests:
                return
            rate = failures / total
            if rate >= self._failure_rate_trip:
                self._open = True
                self._next_probe_ts = now + self._probe_period
                log.warning(
                    "circuit_breaker_tripped",
                    failure_rate=round(rate, 4),
                    request_count=total,
                    failure_count=failures,
                    next_probe_in_s=self._probe_period,
                )

    def snapshot(self) -> CircuitState:
        """Read-only state — for telemetry / unit tests."""
        with self._lock:
            self._evict(time.monotonic())
            total = len(self._events)
            failures = sum(1 for _, f in self._events if f)
            rate = (failures / total) if total > 0 else 0.0
            return CircuitState(self._open, total, failures, rate)

    # ---- helpers -----------------------------------------------------

    def _evict(self, now: float) -> None:
        """Drop events older than the window."""
        cutoff = now - self._window_seconds
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()


# Module-level singleton used by router.py / pre_filter.py. Defaults
# match the PR 17 plan: 60-second window, 20 % failure rate, 30-second
# probe period. min_requests_to_trip=10 keeps the breaker from
# tripping on a 1-failure-out-of-2 burst at the start of a cold
# Lambda's warmup.
bedrock_circuit_breaker = BedrockCircuitBreaker(
    window_seconds=60.0,
    failure_rate_trip=0.20,
    min_requests_to_trip=10,
    probe_period_seconds=30.0,
)


def is_bedrock_5xx(exc: BaseException) -> bool:
    """Classify whether an exception came from the Bedrock service or
    its transport. 4xx / validation errors are caller bugs and should
    NOT count toward the breaker's failure window.

    Recognised as 5xx-like:
      - botocore ClientError with response['Error']['Code'] in the
        5xx-style set (``ThrottlingException``,
        ``ServiceUnavailableException``,
        ``ModelStreamErrorException``, ``ModelTimeoutException``,
        ``InternalServerException``)
      - botocore ReadTimeoutError / ConnectTimeoutError / EndpointConnectionError
      - generic OSError (DNS, socket reset) when not a ClientError
      - pydantic_ai ModelHTTPError with status_code >= 500

    Anything else (ValidationException, ResourceNotFoundException,
    AccessDeniedException, AuthenticationException, our own bugs) is
    classified as NOT a service failure.
    """
    # Late-import to avoid pulling botocore into modules that don't
    # need it (the unit tests construct fake exceptions instead).
    try:
        from botocore.exceptions import (  # type: ignore[import-untyped]
            ClientError,
            ConnectTimeoutError,
            EndpointConnectionError,
            ReadTimeoutError,
        )
    except Exception:
        ClientError = ConnectTimeoutError = EndpointConnectionError = ReadTimeoutError = ()  # type: ignore[assignment]

    if isinstance(exc, ClientError):  # type: ignore[arg-type]
        code = (
            exc.response.get("Error", {}).get("Code", "")  # type: ignore[union-attr]
            if hasattr(exc, "response")
            else ""
        )
        return code in {
            "ThrottlingException",
            "ServiceUnavailableException",
            "ModelStreamErrorException",
            "ModelTimeoutException",
            "InternalServerException",
            "ProvisionedThroughputExceededException",
        }
    if isinstance(exc, (ReadTimeoutError, ConnectTimeoutError, EndpointConnectionError)):  # type: ignore[arg-type]
        return True
    # pydantic_ai's HTTP error type carries the status code on a
    # public attribute when it wraps a transport-level failure.
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status >= 500:
        return True
    if isinstance(exc, OSError):
        return True
    return False


__all__ = [
    "BedrockCircuitBreaker",
    "CircuitState",
    "bedrock_circuit_breaker",
    "is_bedrock_5xx",
]
