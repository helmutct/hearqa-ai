# AWS Lambda container image for hearqa-ai.
# Two-stage build keeps the final image lean (no uv or build deps in runtime).

# ---------- Builder ----------------------------------------------------------
FROM public.ecr.aws/lambda/python:3.13 AS builder

# Install uv from the official slim image — fastest installer, reads pyproject.toml.
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

WORKDIR /build

# Install production deps only (no dev group) into a deterministic location.
# We copy pyproject.toml + uv.lock first so docker layer caching works when
# only source code changes.
#
# `uv export` materializes the locked dependency graph as a pip-compatible
# requirements file, which `uv pip install --target` then installs into a
# flat directory. This is the canonical pattern for Lambda containers per
# Astral's docs — `uv sync` is for venv-based workflows and doesn't support
# `--target`.
COPY pyproject.toml uv.lock ./
RUN uv export --no-dev --frozen --format requirements-txt --no-emit-project > /tmp/requirements.txt && \
    uv pip install --target /build/deps --requirement /tmp/requirements.txt

# Phase 3 of audio-pipeline migration: smart-turn-v3 + WeSpeaker ONNX
# models are no longer in this image. Both moved to hearqa-asr (the
# WebSocket orchestrator), where the raw audio data plane lives.

# ---------- Runtime ----------------------------------------------------------
FROM public.ecr.aws/lambda/python:3.13

# Copy deps from the builder into the Lambda task root.
COPY --from=builder /build/deps ${LAMBDA_TASK_ROOT}

# Copy application source.
COPY src/hearqa_ai ${LAMBDA_TASK_ROOT}/hearqa_ai

# AWS Lambda Web Adapter — Python managed runtime does NOT support
# Function URL `invoke_mode = RESPONSE_STREAM` natively (Node.js-only). LWA
# is an AWS-authored extension that translates Lambda invocation events
# into HTTP requests against a regular web server on localhost. With
# AWS_LWA_INVOKE_MODE=response_stream, the adapter streams the upstream
# HTTP response body chunk-by-chunk to the Function URL — exactly the SSE
# behavior we need for live-AI token streaming.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:0.9.0 /lambda-adapter /opt/extensions/lambda-adapter

# LWA + uvicorn config. LWA listens on the Function URL side and forwards
# to PORT; uvicorn binds to PORT. Readiness probe hits /v1/health so the
# extension waits for the FastAPI app to be ready before forwarding events.
ENV AWS_LWA_INVOKE_MODE=response_stream \
    AWS_LWA_PORT=8080 \
    AWS_LWA_READINESS_CHECK_PATH=/v1/health \
    PORT=8080 \
    PYTHONPATH=${LAMBDA_TASK_ROOT}

# Override the Lambda Python base image's ENTRYPOINT (which boots the
# awslambdaric handler loop) so the LWA extension + uvicorn run instead.
ENTRYPOINT []

CMD ["python", "-m", "uvicorn", "hearqa_ai.main:app", "--host", "0.0.0.0", "--port", "8080"]
