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
| Integration | pytest + Testcontainers (`pgvector/pgvector`, later Paperless-ngx) | Repositories, migrations up/down, job queue behaviour, restart recovery |
| API | pytest + HTTPX test client | Every endpoint incl. authentication, authorisation and error cases |
| Static | Ruff (lint + format), mypy (strict for `core`, `jobs`, `review`, `paperless`) | |

### Frontend
| Level | Tooling |
|---|---|
| Unit / component | Vitest + Testing Library |
| End-to-end | Playwright against the Compose stack |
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
- AI output validation: schema violations, unknown IDs, prompt injection corpus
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

## Independent quality assurance

An independent QA environment exists outside the regular process. It is not part of development, CI/CD, pull requests or releases: no dependencies, no automatic deployment, no mandatory QA approval. Independent reviews are commissioned separately by the Product Owner; findings are documented and fed back as GitHub issues labelled `source:independent-qa`.
