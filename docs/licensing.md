# Dependency versions and licence review

Status: verified on 2026-11-30 (issue #3) against PyPI, npm, Docker Hub, endoflife.date and the OSV vulnerability database. This review is repeated whenever dependencies change. Not legal advice.

The versions below are the **baseline** for milestone M1. Exact pins live in the lock files (`uv.lock`, `pnpm-lock.yaml`) and in image digests once the corresponding skeleton issues create them; Dependabot keeps them current afterwards.

## Summary

- DIGARTA is licensed under **AGPL-3.0-only** (decided by the Product Owner on 2026-11-30).
- All planned runtime dependencies are compatible with AGPL-3.0 and GPL-3.0. None is GPL-2.0-only.
- **No known vulnerabilities**: OSV reported no advisories for any of the 44 listed Python and npm package versions on 2026-11-30.
- **Ghostscript (AGPL-3.0) is not required.** Verified: OCRmyPDF 17.14.2 runs and even produces PDF/A-2b without Ghostscript, unpaper or pngquant (see [Verification results](#verification-results)).
- **Procrastinate verified** with psycopg 3, SQLAlchemy 2.1 (async) and Alembic on PostgreSQL 18 (see [Verification results](#verification-results)).
- **LiteLLM is not recommended** (see [LiteLLM](#litellm)).
- Paperless-ngx (GPL-3.0) is used only through its REST API; no code is copied.

## Runtimes and base images

| Component | Baseline | Support until | Reason |
|---|---|---|---|
| Python | **3.14** (`.python-version`; base image `python:3.14-slim-trixie`) | 2030-10 | All runtime dependencies declare 3.14 support and ship wheels for amd64 and arm64. Python 3.15 (released 2026-10) is not yet declared by several dependencies (httpx, openai, argon2-cffi, pdfminer.six); re-evaluate before v1.0. |
| Node.js | **26 LTS** (`.nvmrc`; build stage only, not in the runtime image) | 2029-04 | Active LTS since 2026-10-28; satisfies the engine ranges of all frontend tools. |
| pnpm | **12.23.0** | – | Recorded in `frontend/package.json` (`packageManager`) when the frontend skeleton is created. |
| Paperless-ngx (tests only) | 3.5.1: `ghcr.io/paperless-ngx/paperless-ngx:3.5.1@sha256:8508853b8a0f8394074260957d0be186c8c64f346973b24a7583de4580f306b9` | – | GPL-3.0 | Started by `tests/paperless` (Testcontainers) to test the export (#29); never part of the DIGARTA image or distribution, DIGARTA only talks to it over HTTP |
| Valkey (tests only) | 8.1.12: `valkey/valkey:8.1.12@sha256:5032c4dd7abe08d6fd9382054608183e2bf1f7e3895ef619b8784698454325f7` | – | BSD-3-Clause | Broker for the test Paperless-ngx; chosen instead of Redis 8 (tri-licensed AGPL/RSAL/SSPL) |
| PostgreSQL + pgvector | **18** with pgvector 0.8.7: `pgvector/pgvector:0.8.7-pg18-trixie@sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa` (multi-arch index) | 2030-11 | 18.7 is mature. PostgreSQL 19.0 (released 2026-11-19) is too new for the start. Re-evaluate before v1.0, because switching the major version before the first release costs nothing. |
| Debian | trixie (13) for the Python and PostgreSQL images | – | Same Debian release in all images. |

## Compatibility rules applied

| Licence | Compatible with GPL-3.0? | Note |
|---|---|---|
| MIT, ISC, BSD-2/3-Clause, PSF, MIT-CMU, PostgreSQL | yes | permissive |
| Apache-2.0 | yes | compatible with GPL-3.0, not with GPL-2.0 |
| MPL-2.0 | yes | via the "secondary licence" clause (no "incompatible" notice on the packages used) |
| LGPL-3.0 | yes | |
| AGPL-3.0 | yes (GPL-3.0 §13) | not needed (Ghostscript avoided) |
| GPL-2.0-only | **no** | none planned |

## Backend (Python, distributed in the image)

"Released" is the release date of the baseline version. OSV: no advisories for every listed version (2026-11-30).

| Package | Baseline | Released | Licence | Note |
|---|---|---|---|---|
| fastapi | 0.165.0 | 2026-11-18 | MIT | |
| starlette | 1.10.0 | 2026-10-24 | BSD-3-Clause | |
| uvicorn | 0.55.0 | 2026-11-28 | BSD-3-Clause | |
| pydantic | 2.14.4 | 2026-11-19 | MIT | |
| pydantic-settings | 2.16.3 | 2026-11-13 | MIT | |
| SQLAlchemy | 2.1.9 | 2026-11-16 | MIT | async via psycopg |
| alembic | 1.20.1 | 2026-10-22 | MIT | |
| psycopg (`binary`, `pool`) | 3.3.9 | 2026-11-12 | LGPL-3.0-only | |
| procrastinate | 3.12.0 | 2026-11-19 | MIT | brings attrs (MIT), croniter (MIT), python-dateutil (BSD-3-Clause), asgiref (BSD-3-Clause) |
| pypdf | 7.1.1 | 2026-11-18 | BSD-3-Clause | runtime since #21; 7.2.0 waits for the 7-day minimum release age |
| ocrmypdf | 17.14.2 | 2026-11-16 | MPL-2.0 | runtime since #21 (Python API in the sandbox subprocess) |
| pikepdf | 10.18.2 | 2026-11-16 | MPL-2.0 | OCRmyPDF dependency; 10.18.3 constrained out until it is 7 days old (`[tool.uv] constraint-dependencies`) |
| pypdfium2 | 5.15.2 | 2026-11-09 | BSD-3-Clause / Apache-2.0 (bundled PDFium: BSD-style) | OCRmyPDF rasteriser; since 0.8.0 also a direct dependency (page images for OCR models, rendered in the sandbox) |
| img2pdf | 0.6.3 | 2025-11-05 | LGPL-3.0 | OCRmyPDF dependency; low release cadence |
| fpdf2 | 2.9.0 | 2026-10-29 | LGPL-3.0-only | OCRmyPDF dependency |
| pdfminer.six | 20260107 | 2026-01-07 | MIT | OCRmyPDF dependency |
| pillow | 13.0.0 | 2026-10-16 | MIT-CMU | direct dependency since 0.8.0 (page images and the synthetic OCR test image) |
| uharfbuzz | 0.57.0 | – | Apache-2.0 | OCRmyPDF dependency |
| fonttools, pluggy, rich | – | – | MIT | OCRmyPDF dependencies |
| lxml, jsonschema, referencing, rpds-py | 6.1.3, 4.26.0, 0.37.0, 2026.9.1 | – | BSD-3-Clause, MIT | OCRmyPDF dependencies (#21); lxml 6.2.x and fonttools 4.69.x are constrained out until they are 7 days old, so fonttools stays at 4.68.0 and cryptography at 50.0.2 |
| packaging | 26.4 | 2026-11-23 | Apache-2.0 OR BSD-2-Clause | |
| cryptography | 50.0.2 | 2026-09-30 | Apache-2.0 OR BSD-3-Clause | direct dependency since #26: AES-256-GCM for stored credentials (ADR-0005); OSV clean (2026-12-02) |
| argon2-cffi | 25.1.0 | 2025-06-03 | MIT | stable, low release cadence; brings argon2-cffi-bindings 26.2.0 (MIT), cffi (MIT-0) and pycparser (BSD-3-Clause) |
| httpx2, httpcore2 | 2.16.2 | 2026-11-16 | BSD-3-Clause | HTTP client for Paperless-ngx and AI providers since #26 (successor of httpx, maintained by Pydantic; also used by the Starlette test client). 2.17.0 (2026-11-30) is younger than 7 days. Brings anyio 4.16.0 (MIT), h11 0.16.0 (MIT), certifi 2026.11.20 (MPL-2.0, CA bundle data only) and idna 3.20 (BSD-3-Clause); OSV clean (2026-12-02) |
| python-multipart | 0.0.34 | 2026-11-16 | Apache-2.0 | direct dependency since #14: streaming upload parser (no spooling to `/tmp`) |
| structlog | 26.1.0 | 2026-06-06 | MIT OR Apache-2.0 | |
| openai (optional adapter) | 3.60.0 | 2026-11-26 | Apache-2.0 | only if a thin httpx adapter is not enough (ADR-0008) |
| pgvector (M8) | 0.5.1 | 2026-10-09 | MIT | |
| docling (optional, later) | – | – | MIT | transitive ML dependencies to be reviewed before adoption |

## Frontend (npm, bundled into the image)

OSV: no advisories for every listed version (2026-11-30).

| Package | Baseline | Released | Licence | Note |
|---|---|---|---|---|
| react, react-dom | 19.3.1 | 2026-10-14 | MIT | |
| vite | 8.4.0 | 2026-11-26 | MIT | |
| tailwindcss | 4.3.5 | 2026-11-06 | MIT | |
| @tanstack/react-query | 5.108.4 | 2026-11-23 | MIT | |
| react-hook-form | 7.92.0 | 2026-11-11 | MIT | |
| zod | 4.6.7 | 2026-10-12 | MIT | |
| pdfjs-dist | 6.5.438 | 2026-11-01 | Apache-2.0 | |
| i18next / react-i18next | 27.2.10 / 18.0.3 | 2026-11-27 / 2026-11-19 | MIT | |
| @radix-ui/* (shadcn/ui) | – | – | MIT | |
| lucide-react | 1.84.0 | 2026-11-29 | ISC | |
| class-variance-authority | 0.7.1 | 2024-11-26 | Apache-2.0 | stable, low release cadence |
| tailwind-merge | 3.7.1 | 2026-11-19 | MIT | |
| react-markdown | 10.1.0 | 2025-03-07 | MIT | since 0.6.5 (task notes, ADR-0017); raw HTML skipped, images never loaded |
| remark-gfm | 4.0.1 | 2025-02-10 | MIT | since 0.6.5 (tables, task lists, autolinks in notes) |
| @hey-api/openapi-ts or openapi-typescript | 0.99.0 / 7.13.0 | 2026-06-22 / 2026-02-11 | MIT | choice made in the frontend skeleton issue |

Development only (not bundled): typescript 7.0.2 (Apache-2.0), vitest 5.1.2 (MIT), @playwright/test 1.65.1 (Apache-2.0), eslint 10.16.0 (MIT), prettier 3.10.1 (MIT); OSV: no advisories.

**Frontend skeleton (#8, 2026-12-01): versions actually used** (`frontend/package.json`, exact pins; pnpm refuses releases younger than 7 days, so some are one patch behind the baseline above). All bundled (production) dependencies, including transitive ones, are MIT or Apache-2.0 (`pnpm licenses list --prod`); `pnpm audit --prod` reports no known vulnerabilities.

- Bundled: react/react-dom 19.3.1, react-router 8.5.2 (MIT; version 8 is current, the plan said 7), @tanstack/react-query 5.108.4, react-hook-form 7.92.0, @hookform/resolvers 7.0.9 (MIT), zod 4.6.7, i18next 27.2.7, react-i18next 18.0.3, i18next-browser-languagedetector 8.3.1 (MIT), openapi-fetch 0.17.0 (MIT), @radix-ui/react-slot 1.5.0 and react-label 2.1.17 (MIT), class-variance-authority 0.7.1, clsx 2.1.1 (MIT), tailwind-merge 3.7.1.
- Bundled since #23: **pdfjs-dist 6.5.438** (Apache-2.0, released 2026-11-01, no OSV entries; `pnpm audit --prod` clean). Its WebAssembly decoders (jbig2, openjpeg, qcms) are disabled (`useWasm: false`); the optional Node canvas backend `@napi-rs/canvas` is excluded (`ignoredOptionalDependencies`).
- Since 0.8.0 the build also ships these unchanged files from **pdfjs-dist 6.5.438** under `/assets/pdfjs-6.5.438/` (`frontend/pdfjs-assets.js`), so that scanned pages can be shown:
  - the JavaScript fallback decoders `wasm/jbig2_nowasm_fallback.js` (JBIG2 and CCITT fax; PDFium code, BSD-3-Clause, and PDF.js glue, Apache-2.0) and `wasm/openjpeg_nowasm_fallback.js` (JPEG 2000; OpenJPEG, BSD-2-Clause, and PDF.js glue, BSD-2-Clause);
  - `cmaps/` (Adobe CMaps, BSD-3-Clause, as distributed with PDF.js);
  - `standard_fonts/` (Foxit fonts from PDFium, BSD-3-Clause; Liberation fonts, SIL Open Font License 1.1).

  All are permissive and compatible with AGPL-3.0-only; their licence files are in `pdfjs-dist/wasm/` and `pdfjs-dist/standard_fonts/`. No new package was added.
- Bundled since 0.6.5 (task notes): **react-markdown 10.1.0** and **remark-gfm 4.0.1** (MIT, more than a year old). They bring 93 transitive packages (unified, remark, mdast/hast utilities, micromark); all are MIT except `@ungap/structured-clone` (ISC), all older than the 7-day minimum (`minimumReleaseAge`), and OSV reports no advisories for any of them (checked 2026-12-07); `pnpm audit --prod` is clean.
- Build and development only: vite 8.3.8, @vitejs/plugin-react 6.3.0, tailwindcss and @tailwindcss/vite 4.3.5, **typescript 6.0.3** (typescript-eslint 8.74 supports TypeScript < 6.1, so TypeScript 7 waits for it), openapi-typescript 7.13.0, eslint 10.15.0, @eslint/js 10.0.1, typescript-eslint 8.74.0, eslint-plugin-react-hooks 7.1.1, eslint-plugin-jsx-a11y 6.10.2 (declares ESLint ≤ 9 as peer but works with ESLint 10 flat config; verified by the lint run), globals 17.14.0, prettier 3.10.1, vitest and @vitest/coverage-v8 5.1.1, jsdom 31.0.1, @testing-library/react 16.3.3, dom 10.4.2, user-event 14.6.13, jest-dom 8.0.0, @types/react 19.3.0, @types/react-dom 19.3.0 (all MIT or Apache-2.0).
- pnpm 12.23.0 (MIT) is installed from `ci/tools/pnpm/package-lock.json` in CI and in the image build. Node.js 26.13.1 (`node:26.13.1-trixie-slim`, pinned by digest) is used in the image's build stage only.

## System packages in the image

| Component | Licence | Status |
|---|---|---|
| Tesseract OCR 5.5.0 + tessdata (deu, eng) | Apache-2.0 | required (Debian trixie package) |
| DejaVu fonts 2.37 (`fonts-dejavu-core`) | Bitstream Vera / DejaVu licence (permissive, free) | renders the mail body PDF with Unicode (#22); was already pulled in by Tesseract, now explicit |
| Leptonica | BSD-2-Clause | required (Tesseract) |
| Ghostscript | AGPL-3.0 | **not installed** (verified unnecessary) |
| unpaper | GPL-2.0 | not installed |
| pngquant | GPL-3.0 | not installed |
| jbig2enc | Apache-2.0 | not installed |
| Debian base image packages | various | mere aggregation; licence texts shipped in the image |

## Verification results

Both checks ran on 2026-11-30 on the arm64 development VM in temporary containers, which were removed afterwards. Only synthetic data was used.

### OCR without Ghostscript (ADR-0006)

Setup: `python:3.14-slim-trixie` with `tesseract-ocr`, `tesseract-ocr-deu` and `tesseract-ocr-eng` (`--no-install-recommends`) plus `ocrmypdf==17.14.2`. Ghostscript, unpaper and pngquant were not installed (checked with `which`). The container ran as a non-root user, with a read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, a 1 GB memory limit and no network.

| Check | Result |
|---|---|
| `ocrmypdf -l deu+eng --output-type pdf` on a synthetic 3-page image-only A4 PDF (300 dpi) | exit code 0; German text including umlauts and ß was recognised correctly and could be extracted with pypdf |
| Default output type (PDF/A) | exit code 0, "Output file is a PDF/A-2b", no Ghostscript needed |
| Duration / peak RSS of OCR child processes | 1.3 s / 173 MB (3 workers, simple synthetic pages) |
| Image size (unoptimised spike image without the app) | 598 MB |

Consequence: the image ships without Ghostscript. OCR jobs use `--jobs 1` by default to keep memory usage low; real-world timing and memory use are measured in M3 and M7.

### Procrastinate with psycopg 3, SQLAlchemy and Alembic (ADR-0002)

Setup: procrastinate 3.12.0, psycopg 3.3.9, SQLAlchemy 2.1.9 (asyncio), alembic 1.20.1, PostgreSQL 18.7 from the pinned pgvector image.

| Check | Result |
|---|---|
| Procrastinate schema via Alembic | works: Procrastinate ships Alembic revisions (`procrastinate:contrib/alembic/versions`, branch label `procrastinate`); the app branch declares `depends_on` on the latest Procrastinate revision; `alembic upgrade heads` succeeds |
| Enqueue in the same transaction as the state change | works: the raw psycopg connection of the SQLAlchemy `AsyncSession` is passed via `task.configure(connection=…)`; rollback leaves neither the document row nor the job, commit persists both |
| Duplicate enqueue | prevented by `queueing_lock` (`AlreadyEnqueued`) |
| Retry | first attempt fails on purpose, retry succeeds (`RetryStrategy`) |
| Worker killed with SIGKILL during a job | the job stays `doing`; after the heartbeat timeout `get_stalled_jobs()` finds it, `retry_job()` re-queues it, and a new worker completes it |

Consequences for the implementation:

- Delivery is **at-least-once**: every task must be idempotent and check the document state before acting (ADR-0003).
- Procrastinate has no built-in hard job timeout: OCR enforces it through the subprocess timeout, and other tasks use `asyncio` timeouts.
- The reconciler (ADR-0002) uses `get_stalled_jobs()` and `retry_job()` and configures `update_heartbeat_interval` and `stalled_worker_timeout`.
- Procrastinate's Alembic revisions cannot be downgraded. The "migration up/down" test in M1 therefore covers the app's own revisions only.

### LiteLLM

The repository licence is MIT except for the `litellm/enterprise/` directory, which has its own commercial licence. The PyPI wheel (1.111.1) contains files from that directory, is about 46 MB and declares 121 dependencies. **Recommendation: do not use LiteLLM.** Thin adapters based on httpx (OpenAI-compatible API, Ollama), as ADR-0008 plans, keep the image small and avoid the mixed licence. ADR-0008 still allows LiteLLM as an optional library; if it is ever adopted, only MIT-licensed parts may be used and the enterprise files must be excluded from the image.

## Separate services (not distributed with DIGARTA)

PostgreSQL (PostgreSQL License), pgvector (PostgreSQL License), Paperless-ngx (GPL-3.0, API only), Ollama (MIT, external).

## Build-time tools (not in the runtime image)

uv 0.13.10 (Apache-2.0 OR MIT; builder stage only), hadolint (GPL-3.0; Dockerfile linter, run as a separate container), Trivy (Apache-2.0; image scanner).

CI tools (2026-12-01). They run as separate containers pinned by digest (`ci/tools/*.Dockerfile`) or in the `security` dependency group of `backend/pyproject.toml`, and are never part of the image:

| Tool | Version | Licence | How it runs |
|---|---|---|---|
| Trivy | 0.76.2 | Apache-2.0 | container (0.77.0 was one day old; skipped by the 7-day rule) |
| Gitleaks | 8.30.1 | MIT | container |
| hadolint | 2.15.1 | GPL-3.0 | container |
| Semgrep CE | 1.187.0 | LGPL-2.1 (registry rules: Semgrep Rules License v1.0, which permits use on one's own code) | container |
| Bandit | 1.9.4 | Apache-2.0 | uv group `security` |
| pip-audit | 2.10.1 | Apache-2.0 | uv group `security` |
| zizmor | 1.33.1 | MIT | uv group `security` |

GitHub Actions (pinned by commit SHA): `actions/checkout` 7.0.1 (MIT), `astral-sh/setup-uv` 10.4.0 (MIT), `actions/setup-node` 7.1.0 (MIT), `actions/upload-artifact` 7.0.2 (MIT), `actions/download-artifact` 8.0.2 (MIT), `actions/attest-build-provenance` 4.2.2 (MIT; release workflow). Images are built and merged with the `docker buildx` CLI preinstalled on the runners.

## Development tools (not distributed)

pytest, Ruff, mypy, Vitest, Playwright, ESLint, Prettier, Testcontainers, Bandit, pip-audit, Trivy, Gitleaks, OWASP ZAP (MIT/Apache-2.0/BSD), Semgrep CE (LGPL-2.1; registry rules have their own terms, used in CI only). Their licences do not affect the project licence.

Backend development dependencies (`backend/pyproject.toml`, 2026-12-01): pytest 9.2.0 (MIT), pytest-asyncio 1.5.0 (Apache-2.0), pytest-cov 7.1.0 (MIT), ruff 0.17.6 (MIT), mypy 2.4.1 (MIT), testcontainers 4.15.0 (Apache-2.0), hypothesis 6.170.17 (MPL-2.0, file-level copyleft, development only; property-based tests since #20) with sortedcontainers 2.4.0 (Apache-2.0). The Starlette test client uses the runtime dependency httpx2 (see above).

End-to-end test (`e2e/`, #36, 2026-12-03; never part of the image):
- **npm:** `@playwright/test` 1.65.0 (released 2026-11-05, Apache-2.0, Microsoft) with `playwright` and `playwright-core` 1.65.0 (Apache-2.0); OSV without findings. 1.65.2 waits for the 7-day minimum release age.
- **Images:**
  - `mcr.microsoft.com/playwright:v1.65.0-noble@sha256:9beb546099e11f52d62e505537914870e01a67e0e6b00ae41da4775324e73dbe` (browsers; `ci/tools/playwright.Dockerfile`);
  - `python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604` (runs the simulated AI provider `e2e/fake_ai.py`, standard library only);
  - `ghcr.io/zaproxy/zaproxy:2.17.0@sha256:9624669db72f54d86c4b46a7064518bd9bf79d8c61a4c31befa9923489f328af` (Apache-2.0, released 2025-12-15) for the ZAP baseline scan (#41; `ci/tools/zap.Dockerfile`);
  - Paperless-ngx 3.5.1 as in the integration test above, and Valkey 9.2.1 (BSD-3-Clause, since #85; the integration test still uses 8.1.12).
