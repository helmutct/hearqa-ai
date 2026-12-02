"""PR 17 — Bedrock circuit breaker tests."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest

from hearqa_ai.shared.circuit_breaker import BedrockCircuitBreaker, is_bedrock_5xx

# ---- Construction validation ------------------------------------------------


def test_rejects_zero_window() -> None:
    with pytest.raises(ValueError):
        BedrockCircuitBreaker(window_seconds=0)


def test_rejects_out_of_range_failure_rate() -> None:
    with pytest.raises(ValueError):
        BedrockCircuitBreaker(failure_rate_trip=0)
    with pytest.raises(ValueError):
        BedrockCircuitBreaker(failure_rate_trip=1.5)


def test_rejects_zero_probe_period() -> None:
    with pytest.raises(ValueError):
        BedrockCircuitBreaker(probe_period_seconds=0)


# ---- Closed-state behavior --------------------------------------------------


def test_fresh_breaker_allows() -> None:
    cb = BedrockCircuitBreaker()
    assert cb.allow() is True
    snap = cb.snapshot()
    assert snap.open is False
    assert snap.request_count == 0


def test_success_only_keeps_breaker_closed() -> None:
    cb = BedrockCircuitBreaker(min_requests_to_trip=2)
    for _ in range(20):
        cb.record_success()
    assert cb.allow() is True
    assert cb.snapshot().open is False


def test_below_min_requests_does_not_trip() -> None:
    """Even at 100% failure, fewer than min_requests doesn't trip."""
    cb = BedrockCircuitBreaker(
        min_requests_to_trip=10, failure_rate_trip=0.20,
    )
    for _ in range(9):
        cb.record_failure()
    assert cb.allow() is True


def test_below_failure_rate_does_not_trip() -> None:
    """10 % failures < 20 % threshold."""
    cb = BedrockCircuitBreaker(
        min_requests_to_trip=10, failure_rate_trip=0.20,
    )
    for _ in range(9):
        cb.record_success()
    cb.record_failure()
    assert cb.allow() is True
    assert cb.snapshot().open is False


# ---- Trip behavior ----------------------------------------------------------


def test_failure_rate_at_threshold_trips() -> None:
    cb = BedrockCircuitBreaker(
        min_requests_to_trip=10, failure_rate_trip=0.20,
    )
    # 8 success + 2 failure → 20 % failure rate → trip.
    for _ in range(8):
        cb.record_success()
    for _ in range(2):
        cb.record_failure()
    snap = cb.snapshot()
    assert snap.open is True
    assert cb.allow() is False


def test_high_failure_rate_trips_immediately_at_min_requests() -> None:
    cb = BedrockCircuitBreaker(
        min_requests_to_trip=10, failure_rate_trip=0.20,
    )
    for _ in range(10):
        cb.record_failure()
    assert cb.allow() is False


# ---- Probe behavior ---------------------------------------------------------


def test_probe_allowed_after_probe_period() -> None:
    cb = BedrockCircuitBreaker(
        min_requests_to_trip=10,
        failure_rate_trip=0.20,
        probe_period_seconds=10,
    )
    for _ in range(10):
        cb.record_failure()
    assert cb.allow() is False

    # Advance monotonic clock past the probe window.
    base = time.monotonic()
    with patch(
        "hearqa_ai.shared.circuit_breaker.time.monotonic",
        return_value=base + 11.0,
    ):
        # The first allow() after probe expiry returns True (probe attempt).
        assert cb.allow() is True
        # Concurrent caller can't double-probe — second call inside the
        # same window returns False.
        assert cb.allow() is False


def test_probe_success_closes_breaker() -> None:
    cb = BedrockCircuitBreaker(
        min_requests_to_trip=10,
        failure_rate_trip=0.20,
        probe_period_seconds=10,
    )
    for _ in range(10):
        cb.record_failure()

    base = time.monotonic()
    with patch(
        "hearqa_ai.shared.circuit_breaker.time.monotonic",
        return_value=base + 11.0,
    ):
        cb.allow()  # consume the probe slot
        cb.record_success()
    assert cb.snapshot().open is False


def test_probe_failure_keeps_breaker_open_and_resets_probe_window() -> None:
    cb = BedrockCircuitBreaker(
        min_requests_to_trip=10,
        failure_rate_trip=0.20,
        probe_period_seconds=10,
    )
    for _ in range(10):
        cb.record_failure()

    base = time.monotonic()
    with patch(
        "hearqa_ai.shared.circuit_breaker.time.monotonic",
        return_value=base + 11.0,
    ):
        cb.allow()
        cb.record_failure()
        # Immediately after probe-fail, no new probe is allowed.
        assert cb.allow() is False


# ---- Window eviction --------------------------------------------------------


def test_events_outside_window_are_evicted() -> None:
    cb = BedrockCircuitBreaker(window_seconds=10, min_requests_to_trip=2)
    base = time.monotonic()
    with patch(
        "hearqa_ai.shared.circuit_breaker.time.monotonic", return_value=base,
    ):
        for _ in range(5):
            cb.record_failure()
    # Advance past the window.
    with patch(
        "hearqa_ai.shared.circuit_breaker.time.monotonic",
        return_value=base + 11.0,
    ):
        snap = cb.snapshot()
    assert snap.request_count == 0


# ---- is_bedrock_5xx classification -----------------------------------------


def test_clientError_throttling_classified_as_5xx() -> None:
    class FakeClientError(Exception):
        def __init__(self) -> None:
            super().__init__("throttled")
            self.response = {"Error": {"Code": "ThrottlingException"}}

    # Patch the late-import inside the function to recognise our fake.
    with patch(
        "hearqa_ai.shared.circuit_breaker.is_bedrock_5xx",
        wraps=is_bedrock_5xx,
    ):
        # Direct call — the real function imports botocore's
        # ClientError as the isinstance check; our fake won't match
        # the isinstance path, but the status-code fallback at the
        # end of is_bedrock_5xx looks at `status_code` attribute,
        # not `response`. So we use a different proxy: build a real
        # botocore ClientError.
        from botocore.exceptions import ClientError  # type: ignore[import-untyped]

        err = ClientError(
            error_response={"Error": {"Code": "ThrottlingException"}},
            operation_name="Converse",
        )
        assert is_bedrock_5xx(err) is True


def test_validation_exception_not_classified_as_5xx() -> None:
    from botocore.exceptions import ClientError  # type: ignore[import-untyped]

    err = ClientError(
        error_response={"Error": {"Code": "ValidationException"}},
        operation_name="Converse",
    )
    assert is_bedrock_5xx(err) is False


def test_oserror_classified_as_5xx() -> None:
    assert is_bedrock_5xx(OSError("dns failed")) is True


def test_unrelated_exception_not_classified() -> None:
    assert is_bedrock_5xx(ValueError("bad arg")) is False


def test_status_code_attr_classifies_5xx() -> None:
    class FakeHttpError(Exception):
        status_code = 503

    assert is_bedrock_5xx(FakeHttpError()) is True


def test_status_code_attr_4xx_does_not_classify() -> None:
    class FakeHttpError(Exception):
        status_code = 422

    assert is_bedrock_5xx(FakeHttpError()) is False
