#!/usr/bin/env bash
# Quality gates and security checks. GitHub Actions (.github/workflows/ci.yml) calls the same
# subcommands, so a local run checks exactly what CI checks. See TESTING.md.
#
# Usage: scripts/checks.sh <lint|test|paperless|frontend|api-client|sast|audit|secrets|workflows|image|all>
#
# Needs uv, Node.js with pnpm, and Docker. Tool images are pinned by digest in ci/tools/*.Dockerfile.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$ROOT/backend"
FRONTEND="$ROOT/frontend"
IMAGE_TAG="${DIGARTA_CHECK_IMAGE:-digarta:ci}"
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

# Image reference from the FROM line of ci/tools/<name>.Dockerfile.
tool_image() {
  sed -n 's/^FROM //p' "$ROOT/ci/tools/$1.Dockerfile"
}

check_lint() {
  cd "$BACKEND"
  uv run --frozen ruff check .
  uv run --frozen ruff format --check .
  uv run --frozen mypy src tests
}

check_test() {
  cd "$BACKEND"
  uv run --frozen pytest --cov --cov-report=term-missing
}

# Export against a real Paperless-ngx (#29): slow, so a separate subcommand and CI job.
check_paperless() {
  cd "$BACKEND"
  uv run --frozen pytest -m paperless --no-cov tests/paperless
}

check_frontend() {
  cd "$FRONTEND"
  pnpm install --frozen-lockfile
  pnpm lint
  pnpm format:check
  pnpm typecheck
  pnpm coverage
  pnpm audit --prod
}

check_api_client() {
  # The checked-in schema and TypeScript client must match the backend exactly.
  cd "$FRONTEND"
  pnpm install --frozen-lockfile
  pnpm api:generate
  if ! git -C "$ROOT" diff --exit-code -- frontend/src/api/openapi.json frontend/src/api/schema.d.ts; then
    echo "API client is outdated: run 'pnpm api:generate' in frontend/ and commit the result." >&2
    return 1
  fi
}

check_sast() {
  cd "$BACKEND"
  uv run --frozen --group security bandit --quiet --recursive src
  docker run --rm --volume "$ROOT:/src:ro" --workdir /src "$(tool_image semgrep)" \
    semgrep scan --metrics=off --error --quiet \
    --config p/python --config p/dockerfile --config p/github-actions
}

check_audit() {
  cd "$BACKEND"
  local requirements="$WORKDIR/requirements.txt"
  # Runtime dependencies exactly as locked, with hashes.
  uv export --frozen --no-dev --no-emit-project --format requirements-txt \
    --output-file "$requirements" --quiet
  uv run --frozen --group security pip-audit --strict --require-hashes --disable-pip \
    --requirement "$requirements"
}

check_secrets() {
  # Whole history; the configuration lives in .gitleaks.toml.
  docker run --rm --volume "$ROOT:/repo:ro" "$(tool_image gitleaks)" \
    git /repo --config /repo/.gitleaks.toml --redact --no-banner
}

check_workflows() {
  cd "$BACKEND"
  uv run --frozen --group security zizmor --offline "$ROOT/.github/workflows"
}

check_image() {
  cd "$ROOT"
  docker run --rm --interactive --volume "$ROOT/.hadolint.yaml:/hadolint.yaml:ro" \
    "$(tool_image hadolint)" hadolint --config /hadolint.yaml - < Dockerfile
  docker build --pull --tag "$IMAGE_TAG" .

  # Smoke test: non-root, no Ghostscript/unpaper/pngquant (ADR-0006), CLI starts.
  docker run --rm --entrypoint sh "$IMAGE_TAG" -c '
    set -e
    test "$(id -u)" = 10001
    for tool in gs unpaper pngquant; do
      if command -v "$tool" >/dev/null; then echo "unexpected tool: $tool" >&2; exit 1; fi
    done
    command -v tesseract >/dev/null
    digarta --help >/dev/null'
  # Real text extraction and OCR in the sandbox, hardened like in Compose (#21).
  docker run --rm --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
    --memory 1g "$IMAGE_TAG" ocr-selftest

  local trivy archive="$WORKDIR/image"
  trivy="$(tool_image trivy)"
  mkdir -m 755 "$archive"
  docker save --output "$archive/image.tar" "$IMAGE_TAG"
  chmod 644 "$archive/image.tar"
  # Only findings with an available fix block; unfixed ones are reported nightly (TESTING.md).
  docker run --rm --volume "$archive:/scan:ro" "$trivy" image --quiet \
    --input /scan/image.tar --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed \
    --exit-code 1
  if [[ "${CHECKS_REPORT_UNFIXED:-false}" == "true" ]]; then
    # Nightly: list every HIGH/CRITICAL finding, including those without a fix (not blocking).
    docker run --rm --volume "$archive:/scan:ro" "$trivy" image --quiet \
      --input /scan/image.tar --scanners vuln --severity HIGH,CRITICAL --exit-code 0
  fi
  # ci/tools/*.Dockerfile only pin tool image versions for Dependabot; they are never built.
  docker run --rm --volume "$ROOT:/src:ro" "$trivy" config --quiet \
    --severity HIGH,CRITICAL --exit-code 1 --skip-dirs /src/ci/tools /src
}

main() {
  local command="${1:-}"
  case "$command" in
    lint | test | frontend | sast | audit | secrets | workflows | image) "check_$command" ;;
    paperless) check_paperless ;;
    api-client) check_api_client ;;
    all)
      # One call per line: errexit is suspended inside functions chained with &&.
      check_lint
      check_test
      check_frontend
      check_api_client
      check_sast
      check_audit
      check_secrets
      check_workflows
      check_image
      ;;
    *)
      echo "usage: $0 <lint|test|paperless|frontend|api-client|sast|audit|secrets|workflows|image|all>" >&2
      exit 2
      ;;
  esac
}

main "$@"
