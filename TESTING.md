# Testing and Quality Assurance

## Principles

- A test or check counts as passed only if it was actually executed.
- Tests are never disabled and security checks never bypassed to make a build pass.
- Test data is synthetic or anonymised. Real documents never enter the repository.
- All gates run on the development VM and in GitHub Actions.

## Test levels

### Backend
| Level | Tooling | Scope |
|---|---|---|
| Unit | pytest | State machine, validation, AI output validation, crypto helpers, permission rules |
| Integration | pytest + Testcontainers (`pgvector/pgvector`) | Repositories, migrations up/down, job queue behaviour, restart recovery |
| Paperless-ngx | pytest `-m paperless` + Testcontainers (Paperless-ngx 3.5.1, Valkey 8.1.12, pinned by digest) | Export with metadata, duplicate handling, interruption after the upload without a second upload (#29) |
| API | pytest + HTTPX test client | Every endpoint incl. authentication, authorisation and error cases |
| Static | Ruff (lint + format), mypy (strict for `core`, `jobs`, `review`, `paperless`) | |

### Frontend
| Level | Tooling |
|---|---|
| Unit / component | Vitest + Testing Library |
| End-to-end | Playwright against the Compose stack (`e2e/`, `scripts/checks.sh e2e`) |
| Static | ESLint, Prettier, `tsc --noEmit` |

### Security
| Check | Tool | When |
|---|---|---|
| SAST | Semgrep, Bandit | every PR |
| Dependency audit | pip-audit, `pnpm audit` | every PR, nightly |
| Secret scanning | Gitleaks | pre-commit, every PR |
| Container and IaC scan | Trivy | every PR (image build), release |
| DAST | OWASP ZAP baseline | nightly / before release |

Tools that are not installed on the development VM run as container images or project-local dev dependencies (no system-wide installs).

## Mandatory test topics

- User separation and IDOR (user A vs. user B, admin vs. user documents)
- API keys: creation, hashing, revocation, scope
- Uploads: size, type, magic bytes, malformed and malicious files, path traversal
- Document state transitions: all allowed and forbidden transitions
- AI output validation: schema violations, unknown IDs, prompt injection corpus (`backend/tests/fixtures/synthetic/prompt_injection/`; a new `.txt` or `.eml` file there is picked up by `tests/integration/test_prompt_injection.py` automatically)
- Approval bound to revision; invalidation after changes
- Restart recovery: worker killed mid-job
- No duplicate exports: interruption after upload, reconciliation path

## Coverage strategy

- Backend overall ≥ 85 % line coverage.
- ≥ 95 % branch coverage for state machine, authentication, API keys, approval and export.
- Frontend ≥ 70 % line coverage.
- Coverage must not decrease on a pull request.

Coverage is a guide, not a goal: critical paths need meaningful assertions, not just executed lines.

## Quality gates (blocking on pull requests)

1. Lint and format (Ruff, ESLint, Prettier)
2. Type checks (mypy, tsc)
3. Unit, integration and API tests with coverage thresholds
4. Generated API client up to date
5. Semgrep, Bandit, pip-audit, pnpm audit, Gitleaks
6. Image build for amd64 and arm64 + Trivy (no unresolved critical/high findings without a documented exception approved by the PO)

## Continuous integration

`.github/workflows/ci.yml` runs on every pull request (whatever its base branch), on pushes to `main` and nightly. Each job calls `scripts/checks.sh`, so a local run checks exactly the same:

```bash
scripts/checks.sh all        # or: lint | test | paperless | sast | audit | secrets | workflows | image
```

| Job (status check) | `checks.sh` | Content |
|---|---|---|
| Lint and types (backend) | `lint` | Ruff lint and format check, mypy (strict) |
| Tests (backend) | `test` | pytest unit, API and integration tests (Testcontainers), coverage ≥ 85 % (the project keeps 100 %); without `-m paperless` |
| Paperless-ngx integration | `paperless` | Export against a real Paperless-ngx in Testcontainers (not part of `all`: about 1 GB of images) |
| ZAP baseline | `zap` | Passive OWASP ZAP baseline scan of the built app without signing in; fails on any High finding (#41) |
| End-to-end | `e2e` | The whole document flow in the browser against the built image (not part of `all`; about 2 minutes); see below |
| SAST (Bandit, Semgrep) | `sast` | Bandit on `backend/src`; Semgrep rulesets `p/python`, `p/dockerfile`, `p/github-actions` |
| Dependency audit (pip-audit) | `audit` | Locked runtime dependencies with hashes |
| Secret scan (Gitleaks) | `secrets` | Whole Git history, `.gitleaks.toml` |
| Frontend (lint, types, tests, audit) | `frontend` | ESLint (typescript-eslint strict, react-hooks, jsx-a11y), Prettier check, `tsc --noEmit`, Vitest with coverage ≥ 70 %, `pnpm audit --prod` |
| API client up to date | `api-client` | Regenerates `frontend/src/api/openapi.json` and `schema.d.ts` from the backend and fails on any difference |
| Workflow audit (zizmor) | `workflows` | GitHub Actions security issues |
| Image (amd64), Image (arm64) | `image` | Hadolint, build on native runners, smoke test (UID 10001, no Ghostscript/unpaper/pngquant), `digarta ocr-selftest` (real OCR of a synthetic mixed PDF in the hardened container), Trivy image and config scan |

All of these are required status checks in the `protect-main` ruleset ("Paperless-ngx integration" from #29 on, "End-to-end" from #36 on, both added by the PO).

### End-to-end test (#36)

`scripts/checks.sh e2e` runs `e2e/tests/document-flow.spec.ts` with Playwright in the pinned browser image (no local browser installation).

**The stack** (`e2e/compose.e2e.yaml`, Compose project `digarta-e2e`, ports 8032 and 8033 on localhost):
- the freshly built image with `db`, `app` and `worker` from `compose.yaml`, so the production stack is tested;
- test-only services: a real Paperless-ngx 3.5.1 with Valkey, and `e2e/fake_ai.py`, a simulated OpenAI-compatible AI provider (standard library; deterministic answers, streaming like a real model).

**The script** creates a DIGARTA admin and user, a Paperless-ngx token and metadata (via its REST API). It always removes the stack, its volumes and the image afterwards. On failure, logs, screenshots and the trace are kept in `e2e/test-results/`.

**The flow, in German:**
1. The admin sets up the Paperless-ngx instance and the AI provider.
2. The user connects their token and uploads a synthetic invoice, which goes through real extraction.
3. The user creates an AI suggestion.
4. The user refines it in the chat. The answer must arrive in several steps, and the proposal is applied.
5. The user changes a field by hand and checks the difference in the history.
6. The user approves, and the dialog shows what differs from the AI result.
7. The document is transferred. The test then checks title, date, correspondent, type, tags and fields through the Paperless-ngx API.

The test PDF is generated by `e2e/fixtures/make_pdf.py` (reproducible bytes).

A second test (`e2e/tests/scan-preview.spec.ts`, 0.8.0) uploads a synthetic scan with a CCITT fax group 4 page and a JPEG 2000 page, each with an invisible text layer so that no OCR copy replaces the original. It checks in the browser that both page canvases contain the scanned content and that PDF.js reports no decoder or CSP problem. The scan is generated by `e2e/fixtures/make_scans.py`.

The browser image (`ci/tools/playwright.Dockerfile`) and `@playwright/test` (`e2e/package.json`) must have exactly the same version. `checks.sh e2e` checks this first. Dependabot only proposes the npm package; update the image tag and digest in the same pull request.

Supply chain rules for CI:
- Third-party actions are pinned by commit SHA, tool images by digest (`ci/tools/*.Dockerfile`, a single `FROM` line that Dependabot keeps current). Prefer a pinned container over a marketplace action.
- Workflows start with `permissions: {}` and grant each job only what it needs; checkout does not persist credentials.
- Dependabot proposes updates weekly after a 7-day cooldown; security updates are not delayed.
- pnpm itself is installed from a lockfile with integrity hashes (`ci/tools/pnpm`), never ad hoc. The frontend refuses packages younger than 7 days (`minimumReleaseAge` in `frontend/pnpm-workspace.yaml`) and runs no dependency install scripts.

**Trivy exception rule.** A HIGH or CRITICAL finding blocks only when a fixed version exists (`--ignore-unfixed`). Findings without a fix (typically in Debian packages of the base image) cannot be resolved by the project; the nightly run lists them so they are picked up as soon as a fix is released. Any other exception needs a documented PO decision.

Inline suppressions (`# nosec`, `# noqa`) need a comment with the reason on the same or the previous line.

## Independent quality assurance

An independent QA environment exists outside the regular process. It is not part of development, CI/CD, pull requests or releases: no dependencies, no automatic deployment, no mandatory QA approval. Independent reviews are commissioned separately by the Product Owner; findings are documented and fed back as GitHub issues labelled `source:independent-qa`.
