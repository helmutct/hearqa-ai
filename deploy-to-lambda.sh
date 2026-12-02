#!/usr/bin/env bash
#
# hearqa-ai Lambda deploy — Python container image via ECR.
#
# Mirrors hearqa-api/deploy-to-lambda.sh:
#   - Every step prints a [HH:MM:SS] STEP n/N marker so hangs are visible.
#   - ECR login is SKIPPED when Docker Desktop has already cached
#     credentials in ~/.docker/config.json (avoids the silent 40-minute
#     credstore hang documented in the hearqa-api script).
#   - Before each Lambda update we poll LastUpdateStatus and wait if a
#     previous deploy is still rolling — eliminates ResourceConflictException.
#   - Updates Lambda with the explicit @sha256 digest (not a tag) so the
#     update actually takes effect; Lambda caches by tag forever otherwise.
#   - --bootstrap mode handles the chicken-and-egg case on first deploy:
#     Terraform needs a real image to exist in ECR before it can create the
#     Lambda function. Run --bootstrap once, then `terraform apply`, then
#     this script in normal mode for every subsequent deploy.
#   - --monitor-only prints current state without touching anything.
#   - --help documents every mode.

set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
# A4 redo (2026-05-30): the Python image is consumed by TWO Lambda
# functions — the API surface (hearqa-ai, LWA + uvicorn) and the
# SQS-driven video worker (hearqa-video-worker, awslambdaric loop +
# hearqa_ai.video.sqs_handler.handler). Same image, same digest,
# different image_config.command per function. The deploy pushes
# once + rolls both functions in a single run.
LAMBDA_FUNCTIONS=("hearqa-ai" "hearqa-video-worker")
ECR_REPO_NAME="hearqa-ai"
IMAGE_LOCAL_TAG="hearqa-ai"

usage() {
  cat <<'EOF'
Usage: bash deploy-to-lambda.sh [MODE]

Modes:
  (no args)         Full deploy: uv sync, build container, push to ECR,
                    update the hearqa-ai Lambda function, publish a new
                    version, promote the `live` alias.
  --bootstrap       First-time setup. Builds + pushes the container image
                    with tag `:bootstrap` so Terraform can subsequently
                    create the Lambda function (which references that tag).
                    Does NOT touch the Lambda (it doesn't exist yet).
                    Run order:
                      1. terraform apply -target=module.ai_service.aws_ecr_repository.hearqa_ai
                      2. bash deploy-to-lambda.sh --bootstrap
                      3. terraform apply
                      4. bash deploy-to-lambda.sh   (normal mode, every subsequent deploy)
  --monitor-only    Print current Lambda state (image digest, version,
                    LastUpdateStatus, alias target) and exit. No changes.
  --help, -h        Show this text.

Environment:
  AWS_REGION        AWS region (default: us-east-1)
  AWS_PROFILE       AWS credential profile (optional)

Notes:
  - The container is built with uv (Astral) installing pinned deps from
    pyproject.toml + uv.lock. `uv lock` is auto-run if the lockfile is
    missing.
  - lifecycle.ignore_changes = [image_uri] on the Lambda means `terraform
    apply` never reverts the deployed image. Image-uri rolls happen here.
  - Local smoke test (no AWS):
      docker build -t hearqa-ai:dev .
      docker run -p 9000:8080 hearqa-ai:dev
      curl -X POST http://localhost:9000/2015-03-31/functions/function/invocations \
        -d '{"version":"2.0","routeKey":"GET /v1/health","rawPath":"/v1/health","requestContext":{"http":{"method":"GET","path":"/v1/health"}}}'
EOF
}

# ---- arg parsing -----------------------------------------------------------
MODE="full"
case "${1:-}" in
  --help|-h)         usage; exit 0 ;;
  --monitor-only)    MODE="monitor" ;;
  --bootstrap)       MODE="bootstrap" ;;
  "")                ;;
  *)
    echo "Unknown option: $1" >&2
    usage >&2
    exit 1
    ;;
esac

# ---- logging helpers --------------------------------------------------------
log() {
  printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*"
}
step() {
  printf '\n[%s] STEP %s\n' "$(date '+%H:%M:%S')" "$*"
}

# ---- AWS + repo identity ----------------------------------------------------
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
ECR_HOST="${ACCOUNT_ID}.dkr.ecr.${REGION}.amazonaws.com"
ECR_REPO="${ECR_HOST}/${ECR_REPO_NAME}"
GIT_SHA="$(git rev-parse --short HEAD)"

log "=== hearqa-ai Lambda deploy ==="
log "  region:    ${REGION}"
log "  account:   ${ACCOUNT_ID}"
log "  ecr repo:  ${ECR_REPO}"
log "  functions: ${LAMBDA_FUNCTIONS[*]}"
log "  git sha:   ${GIT_SHA}"
log "  mode:      ${MODE}"

# ---- warn on uncommitted changes -------------------------------------------
# The SHA above comes from the working tree, so the script will happily report
# a SHA whose changes are NOT in the image. Deployed the wrong build this way
# once already.
if [ "${MODE}" != "monitor" ] && ! git diff --quiet HEAD -- . 2>/dev/null; then
  log "  WARNING: uncommitted changes in hearqa-ai/ — sha=${GIT_SHA} does NOT"
  log "           describe what is about to ship. Commit first."
fi

# ---- monitor-only mode (read-only) -----------------------------------------
if [ "${MODE}" = "monitor" ]; then
  for fn in "${LAMBDA_FUNCTIONS[@]}"; do
    step "Current state — ${fn}"
    if ! aws lambda get-function-configuration \
        --function-name "${fn}" \
        --region "${REGION}" \
        --query '{State:State,LastUpdateStatus:LastUpdateStatus,LastModified:LastModified,Version:Version,MemorySize:MemorySize,Timeout:Timeout}' \
        --output table 2>/dev/null; then
      log "${fn}: NOT YET PROVISIONED — terraform apply has not run for this function"
      continue
    fi
    image_uri="$(aws lambda get-function \
      --function-name "${fn}" \
      --region "${REGION}" \
      --query 'Code.ImageUri' --output text 2>/dev/null || echo '(no image)')"
    log "${fn} image:     ${image_uri}"
    if alias_v="$(aws lambda get-alias \
        --function-name "${fn}" \
        --name live \
        --region "${REGION}" \
        --query 'FunctionVersion' --output text 2>/dev/null)"; then
      log "${fn} alias live: v${alias_v}"
    else
      log "${fn} alias live: (not yet created — first deploy?)"
    fi
    pc_state="$(aws lambda get-provisioned-concurrency-config \
      --function-name "${fn}" \
      --qualifier live \
      --region "${REGION}" \
      --query 'Status' --output text 2>/dev/null || echo '(none)')"
    log "${fn} provisioned: ${pc_state}"
  done
  step "done"
  log "no changes made."
  exit 0
fi

# ---- step 1/N  ensure uv lockfile + dependencies ---------------------------
step "1/${MODE:+5}/${MODE/bootstrap/3}  uv sync (resolve + lock dependencies)"
if ! command -v uv >/dev/null 2>&1; then
  log "uv not installed. Install: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi
if [ ! -f "uv.lock" ]; then
  log "uv.lock missing — running 'uv lock' to generate it"
  uv lock
fi
uv sync --no-dev --frozen
log "deps synced ($(uv pip list --format json | python -c 'import json,sys; print(len(json.load(sys.stdin)))') packages)"

# Put the dev dependencies back.
#
# `--no-dev` PRUNES them from the local .venv, and the image does not benefit:
# the Dockerfile builds its own dependency layer from `uv export --no-dev`
# (see Dockerfile step "COPY pyproject.toml uv.lock" / `uv export`), so it
# never reads this venv at all. The prune is pure collateral damage — it
# deletes pytest, so the first `pytest` after any deploy fails with
# "No module named pytest" and the venv has no pip left to fix it with.
# Hit twice while deploying today.
#
# Restored HERE rather than at the end of the script on purpose: a deploy that
# fails at the ECR or Lambda step would otherwise leave the working tree
# untestable, which is the worst possible moment for it.
uv sync --frozen
log "dev deps restored (local venv is testable again)"

# ---- step 2/N  ECR login (cache-aware) -------------------------------------
step "2  ECR login"
# Cache check works even when jq isn't installed (Git Bash on Windows
# typically has no jq). Inline grep on the host string is enough: a
# DOCKER_CONFIG override or the user's ~/.docker/config.json with a
# baked-in `auth` token for the ECR host both bypass `docker login`
# (which hangs forever on Windows when Docker Desktop's credstore is
# the active credentials helper — the 40-min hang on hearqa-api).
DOCKER_CONFIG_FILE="${DOCKER_CONFIG:-${HOME}/.docker}/config.json"
if [ -f "${DOCKER_CONFIG_FILE}" ] \
   && grep -q "${ECR_HOST}" "${DOCKER_CONFIG_FILE}" 2>/dev/null \
   && grep -A1 "${ECR_HOST}" "${DOCKER_CONFIG_FILE}" 2>/dev/null | grep -q '"auth"'; then
  log "credentials already cached for ${ECR_HOST} (config: ${DOCKER_CONFIG_FILE})"
  log "skipping docker login (avoids credstore hang on Windows)"
else
  log "logging in to ${ECR_HOST} (config: ${DOCKER_CONFIG_FILE})"
  aws ecr get-login-password --region "${REGION}" \
    | docker login --username AWS --password-stdin "${ECR_HOST}"
fi

# ---- step 3/N  docker build + tag ------------------------------------------
step "3  Docker build + tag"
if [ "${MODE}" = "bootstrap" ]; then
  BUILD_TAGS=("bootstrap" "${GIT_SHA}" "latest")
  log "bootstrap mode: tagging with bootstrap + ${GIT_SHA} + latest"
else
  BUILD_TAGS=("${GIT_SHA}" "latest")
  log "full mode: tagging with ${GIT_SHA} + latest"
fi

# `--provenance=false --sbom=false` are NOT optional.
#
# Modern Docker Desktop uses BuildKit by default, which attaches provenance and
# SBOM attestations. That turns the push into an OCI *image index*
# (application/vnd.oci.image.index.v1+json) rather than a Docker v2 manifest —
# and Lambda rejects it outright:
#
#   InvalidParameterValueException: The image manifest, config or layer media
#   type for the source image ... is not supported.
#
# The failure surfaces at update-function-code, long after a successful build
# and push, so it reads like a Lambda problem rather than a build-format one.
# Disabling the attestations restores the v2 manifest Lambda requires — compare
# `aws ecr batch-get-image ... --query 'images[0].imageManifest'` between this
# repo and hearqa-api, which was built before BuildKit changed the default.
docker build --provenance=false --sbom=false --platform linux/arm64 -t "${IMAGE_LOCAL_TAG}:${GIT_SHA}" .
for t in "${BUILD_TAGS[@]}"; do
  docker tag "${IMAGE_LOCAL_TAG}:${GIT_SHA}" "${ECR_REPO}:${t}"
done

# ---- step 4/N  push to ECR --------------------------------------------------
step "4  Push to ECR"
for t in "${BUILD_TAGS[@]}"; do
  log "pushing ${ECR_REPO}:${t}"
  docker push "${ECR_REPO}:${t}"
done

DIGEST="$(aws ecr describe-images \
  --repository-name "${ECR_REPO_NAME}" \
  --image-ids "imageTag=${GIT_SHA}" \
  --region "${REGION}" \
  --query 'imageDetails[0].imageDigest' --output text)"

if [ -z "${DIGEST}" ] || [ "${DIGEST}" = "None" ]; then
  log "Failed to resolve digest for tag ${GIT_SHA}" >&2
  exit 1
fi
IMAGE_URI="${ECR_REPO}@${DIGEST}"
log "digest: ${DIGEST}"

# ---- bootstrap mode stops here --------------------------------------------
if [ "${MODE}" = "bootstrap" ]; then
  step "done (bootstrap)"
  log "ECR repo now contains :bootstrap, :${GIT_SHA}, :latest"
  log "Next steps:"
  log "  1. cd ../hearqa-terraform && terraform apply"
  log "  2. bash deploy-to-lambda.sh    (normal-mode deploys from now on)"
  exit 0
fi

# ---- step 5  update each function's image-uri + publish + promote ----------
# Iterates over every Python Lambda that consumes this image. The video
# worker function may not exist yet (first apply after A4 redo); we skip
# missing functions with a clear log line so a first-deploy run still
# updates the API surface successfully.
step "5  Update each Lambda function (image-uri + publish + promote alias)"
for fn in "${LAMBDA_FUNCTIONS[@]}"; do
  log "--- ${fn} ---"

  # Skip gracefully if the function hasn't been provisioned yet.
  if ! aws lambda get-function-configuration \
      --function-name "${fn}" \
      --region "${REGION}" \
      --query 'State' --output text >/dev/null 2>&1; then
    log "${fn}: function does NOT exist (terraform apply pending?) — skipping"
    continue
  fi

  # In-progress guard — wait if a previous deploy is still rolling.
  fn_status="$(aws lambda get-function-configuration \
    --function-name "${fn}" \
    --region "${REGION}" \
    --query 'LastUpdateStatus' --output text 2>/dev/null || echo 'Unknown')"
  if [ "${fn_status}" = "InProgress" ]; then
    log "${fn}: previous update still rolling — waiting"
    aws lambda wait function-updated --function-name "${fn}" --region "${REGION}"
    log "${fn}: previous update settled, ready"
  fi

  log "${fn}: update-function-code → ${IMAGE_URI}"
  aws lambda update-function-code \
    --function-name "${fn}" \
    --image-uri "${IMAGE_URI}" \
    --region "${REGION}" \
    --query '{State:State,LastUpdateStatus:LastUpdateStatus}' \
    --output table

  log "${fn}: waiting for update to settle"
  aws lambda wait function-updated --function-name "${fn}" --region "${REGION}"
  NEW_VERSION="$(aws lambda publish-version \
    --function-name "${fn}" \
    --region "${REGION}" \
    --query 'Version' --output text)"
  log "${fn}: published v${NEW_VERSION}"

  # Promote `live` alias. Both functions use the same alias name; the
  # API Gateway integration and the SQS event source mapping both point
  # at `:live` so without this move the new image is unreferenced.
  #
  aws lambda update-alias \
    --function-name "${fn}" \
    --name live \
    --function-version "${NEW_VERSION}" \
    --region "${REGION}" \
    --query '{Name:Name,Version:FunctionVersion}' \
    --output table

  # Clear any canary weight, and VERIFY it. update-alias PRESERVES existing
  # AdditionalVersionWeights, and AWS re-points a surviving weight at the
  # newly-previous version — so one stray canary makes EVERY later deploy
  # serve the version before it, silently and forever. Found live on hearqa-ai
  # (alias pinned 100% to N-1), which is why shipped fixes kept "not landing"
  # while the code was demonstrably in the image.
  #
  # Two traps, both hit while fixing this:
  #   1. `--routing-config '{}'` does NOT clear anything. The CLI treats an
  #      empty object as "field omitted", so the old weights survive. The
  #      shorthand `AdditionalVersionWeights={}` is what actually clears them.
  #   2. The update is REJECTED while provisioned concurrency is IN_PROGRESS,
  #      which is always true immediately after publishing a version. So the
  #      clear has to wait for PC to go READY, or it silently no-ops.
  log "${fn}: waiting for provisioned concurrency before clearing canary weights"
  for _ in $(seq 1 40); do
    pc_status="$(aws lambda get-provisioned-concurrency-config \
      --function-name "${fn}" --qualifier live --region "${REGION}" \
      --query 'Status' --output text 2>/dev/null || echo NONE)"
    [ "${pc_status}" = "IN_PROGRESS" ] || break
    sleep 15
  done

  aws lambda update-alias \
    --function-name "${fn}" \
    --name live \
    --function-version "${NEW_VERSION}" \
    --routing-config 'AdditionalVersionWeights={}' \
    --region "${REGION}" >/dev/null

  # Assert, don't hope: this is the step whose silent failure caused the bug.
  routing="$(aws lambda get-alias --function-name "${fn}" --name live \
    --region "${REGION}" --query 'RoutingConfig' --output text 2>/dev/null || echo None)"
  if [ "${routing}" != "None" ] && [ -n "${routing}" ]; then
    log "${fn}: WARNING — alias still carries a canary weight (${routing})."
    log "${fn}: production is NOT serving v${NEW_VERSION}. Clear it with:"
    log "  aws lambda update-alias --function-name ${fn} --name live \\"
    log "    --function-version ${NEW_VERSION} --routing-config 'AdditionalVersionWeights={}'"
  else
    log "${fn}: alias clean — v${NEW_VERSION} serving 100%"
  fi
done

step "done"
log "Deploy complete (sha=${GIT_SHA}, digest=${DIGEST})"
log "Verify with: curl -sIL https://api.hearqa.com/ai/v1/health"
log "Status check: bash deploy-to-lambda.sh --monitor-only"
