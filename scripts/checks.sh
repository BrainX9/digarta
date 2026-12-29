#!/usr/bin/env bash
# Quality gates and security checks. GitHub Actions (.github/workflows/ci.yml) calls the same
# subcommands, so a local run checks exactly what CI checks. See TESTING.md.
#
# Usage: scripts/checks.sh <lint|test|paperless|e2e|measure|zap|frontend|api-client|sast|audit|secrets|workflows|image|all>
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

# End-to-end test (#36): the built image with db, app and worker as in production, plus a real
# Paperless-ngx and a simulated AI provider (e2e/compose.e2e.yaml); Playwright drives German UI.
E2E="$ROOT/e2e"
e2e_compose() {
  docker compose --project-name digarta-e2e --project-directory "$ROOT" \
    --env-file "$E2E/e2e.env" -f "$ROOT/compose.yaml" -f "$E2E/compose.e2e.yaml" "$@"
}

e2e_down() {
  local status=$?
  if [[ $status -ne 0 ]]; then
    mkdir -p "$E2E/test-results"
    e2e_compose logs --no-color > "$E2E/test-results/compose.log" 2>&1 || true
  fi
  e2e_compose down --volumes --remove-orphans > /dev/null 2>&1 || true
  docker image rm digarta:e2e > /dev/null 2>&1 || true
  rm -rf "$E2E/.run"
  return $status
}

wait_for() {
  local what="$1" url="$2" tries="${3:-90}"
  for _ in $(seq "$tries"); do
    if curl --silent --fail --output /dev/null "$url"; then return 0; fi
    sleep 2
  done
  echo "$what did not become ready: $url" >&2
  return 1
}

# The browser image and @playwright/test must have exactly the same version, or the browsers are
# missing (Dependabot updates only the npm package; the image follows in the same pull request).
check_playwright_pair() {
  local image package
  image="$(sed -n 's/^FROM .*playwright:v\([0-9.]*\)-.*/\1/p' "$ROOT/ci/tools/playwright.Dockerfile")"
  package="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["devDependencies"]["@playwright/test"])' "$E2E/package.json")"
  if [[ "$image" != "$package" ]]; then
    echo "Playwright versions differ: image $image (ci/tools/playwright.Dockerfile), package $package (e2e/package.json). Update the image tag and digest to $package." >&2
    return 1
  fi
}

check_e2e() {
  check_playwright_pair
  # shellcheck disable=SC1091
  source "$E2E/e2e.env"
  local base="http://127.0.0.1:$DIGARTA_PORT" paperless="http://127.0.0.1:$PAPERLESS_PORT"
  cd "$E2E"
  pnpm install --frozen-lockfile
  docker build --tag digarta:e2e --build-arg VERSION=e2e "$ROOT"
  rm -rf "$E2E/.run" "$E2E/test-results" "$E2E/playwright-report"
  mkdir -m 755 "$E2E/.run"
  docker run --rm digarta:e2e generate-key > "$E2E/.run/digarta.key"
  chmod 444 "$E2E/.run/digarta.key"
  trap 'e2e_down; rm -rf "$WORKDIR"' EXIT
  e2e_compose up --detach --wait app worker db
  e2e_compose up --detach paperless broker fake-ai
  wait_for DIGARTA "$base/healthz"
  wait_for Paperless-ngx "$paperless/accounts/login/" 150
  printf '%s\n' 'E2e-Admin-Password-2026!' |
    e2e_compose exec -T app digarta create-user --username e2e-admin --admin --password-stdin
  printf '%s\n' 'E2e-User-Password-2026!' |
    e2e_compose exec -T app digarta create-user --username e2e-alice --password-stdin

  # Paperless-ngx: an API token and the metadata the flow uses (via its REST API).
  local token
  token="$(curl --silent --fail --data-urlencode username=e2e-admin \
    --data-urlencode password=e2e-only-paperless-password "$paperless/api/token/" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')"
  paperless_post() {
    curl --silent --fail --output /dev/null -H "Authorization: Token $token" \
      -H "Content-Type: application/json" --data "$2" "$paperless/api/$1/"
  }
  for name in "Musterbank AG" "Stadtwerke Musterstadt"; do
    paperless_post correspondents "{\"name\": \"$name\"}"
  done
  for name in Rechnung Vertrag; do paperless_post document_types "{\"name\": \"$name\"}"; done
  for name in Bank "Steuer 2026" Versicherung; do paperless_post tags "{\"name\": \"$name\"}"; done
  paperless_post custom_fields '{"name": "Betrag", "data_type": "monetary"}'
  paperless_post custom_fields '{"name": "Status", "data_type": "select",
    "extra_data": {"select_options": [{"label": "Offen"}, {"label": "Bezahlt"}]}}'

  docker run --rm --network host --user "$(id -u):$(id -g)" --env HOME=/tmp \
    --env E2E_BASE_URL="$base" --env E2E_PAPERLESS_URL="$paperless" \
    --env E2E_PAPERLESS_TOKEN="$token" --volume "$E2E:/e2e" --workdir /e2e \
    "$(tool_image playwright)" node_modules/.bin/playwright test
}

# Resource measurement (NFR-03, #38): db, app and worker from compose.yaml with the e2e settings,
# idle and during OCR; prints a Markdown report. Not part of `all`; see measure.yml.
# db, app and worker from compose.yaml with the built image and the e2e settings; removed on exit.
app_stack_up() {
  cd "$ROOT"
  docker build --tag digarta:e2e --build-arg VERSION=e2e "$ROOT"
  rm -rf "$E2E/.run"
  mkdir -m 755 "$E2E/.run"
  docker run --rm digarta:e2e generate-key > "$E2E/.run/digarta.key"
  chmod 444 "$E2E/.run/digarta.key"
  trap 'e2e_down; rm -rf "$WORKDIR"' EXIT
  e2e_compose up --detach --wait db app worker
}

check_measure() {
  app_stack_up
  sleep 30 # let start-up work (migrations, first periodic jobs) settle
  "$ROOT/scripts/measure-resources.sh" --project-name digarta-e2e --project-directory "$ROOT" \
    --env-file "$E2E/e2e.env" -f "$ROOT/compose.yaml" -f "$E2E/compose.e2e.yaml"
}

# OWASP ZAP baseline (#41): passive scan of the running app without signing in; fails on any
# High finding and lists the others. The report is kept in e2e/test-results/zap.
check_zap() {
  app_stack_up
  # shellcheck disable=SC1091
  source "$E2E/e2e.env"
  local out="$E2E/test-results/zap"
  rm -rf "$out"
  mkdir -p "$out"
  chmod 777 "$out" # the ZAP container writes as its own user
  # Exit codes 1/2 only mean warnings or failures by ZAP's default rules; judged below.
  docker run --rm --network host --volume "$out:/zap/wrk" "$(tool_image zap)" \
    zap-baseline.py -t "http://127.0.0.1:$DIGARTA_PORT/" -J report.json -r report.html -I || true
  python3 - "$out/report.json" <<'PY'
import json, sys
alerts = [a for site in json.load(open(sys.argv[1]))["site"] for a in site["alerts"]]
names = {"3": "High", "2": "Medium", "1": "Low", "0": "Info"}
for alert in sorted(alerts, key=lambda a: -int(a["riskcode"])):
    print(f"{names[alert['riskcode']]:6} {alert['pluginid']:>6} {alert['name']} ({alert['count']})")
high = [a for a in alerts if a["riskcode"] == "3"]
print(f"ZAP baseline: {len(high)} High, {len(alerts)} alerts in total")
sys.exit(1 if high else 0)
PY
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
  # Accepted findings (PO approval required; remove as soon as a fixed version exists):
  # - CVE-2026-137940 (Pillow 13.0.0, no fix yet): crash in ImageMath integer divide/modulo
  #   with INT32_MIN / -1. DIGARTA never uses ImageMath (Pillow only draws the admin test image
  #   and the OCR self-test). Approved 2026-12-29.
  uv run --frozen --group security pip-audit --strict --require-hashes --disable-pip \
    --ignore-vuln CVE-2026-137940 \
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
    e2e) check_e2e ;;
    measure) check_measure ;;
    zap) check_zap ;;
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
      echo "usage: $0 <lint|test|paperless|e2e|measure|zap|frontend|api-client|sast|audit|secrets|workflows|image|all>" >&2
      exit 2
      ;;
  esac
}

main "$@"
