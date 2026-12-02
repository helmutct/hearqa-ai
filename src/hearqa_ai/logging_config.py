"""Structured logging via structlog + AWS Lambda Powertools.

JSON output by default — CloudWatch parses each line into a discoverable
log record. The Lambda Powertools logger adds the request ID + correlation
ID automatically when wrapped with ``@logger.inject_lambda_context`` on the
handler.
"""

from __future__ import annotations

import logging
import sys

import structlog

from hearqa_ai.config import get_settings


def _never_log_an_empty_error(_logger, _name, event_dict):
    """Ensure an `error=` field always says something.

    `str()` on several common exceptions is the EMPTY STRING — every httpx
    timeout, and plenty of others. The idiomatic `log.warning("x_failed",
    error=str(exc))` then emits `error=`, which records THAT something
    failed while destroying the only clue as to WHY.

    That is worse than it sounds: it is indistinguishable from a healthy
    log line at a glance, so a provider that times out on every single
    request looks like an occasional blip. archive.org was doing exactly
    that, unnoticed, on every music search.

    Fixed centrally rather than at the ~80 call sites that log this way,
    because the next one written would have the same bug. Falls back to the
    exception's repr, which always carries at least the class name.
    """
    err = event_dict.get("error")
    if err == "" or (err is None and "error" in event_dict):
        exc = event_dict.get("exc_info") or event_dict.get("exception")
        event_dict["error"] = repr(exc) if exc else "<empty: see error_type>"
    return event_dict


def configure_logging() -> None:
    """Wire structlog to emit JSON via stdlib logging.

    Called once at module import (via ``main.py``); idempotent.
    """
    settings = get_settings()

    # stdlib logging baseline — Lambda runtime captures stdout/stderr.
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=settings.log_level,
        force=True,
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            _never_log_an_empty_error,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, settings.log_level)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Get a structlog logger. Pass ``__name__`` from the calling module."""
    return structlog.get_logger(name)


# ⚠️ AQUI VIVIA UM `PowertoolsLogger`, e ele era CÓDIGO MORTO: acrescentava
# "AWS request ID, X-Ray trace ID" a uma Lambda que não existe desde
# 2026-11-01, e NINGUÉM o importava. O custo não era o arquivo — era a
# dependência `aws-lambda-powertools` no `pyproject.toml`, que arrasta boto3 e
# botocore para dentro do lock. Ver a nota lá.
