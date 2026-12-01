# Dependency licence review

Status: review of the **planned** dependencies on 2026-11-30, based on PyPI and npm metadata of the then-current releases. Versions are verified and pinned in milestone M1; this review is repeated whenever dependencies change. Not legal advice.

## Summary

- DIGARTA is licensed under **AGPL-3.0-only** (decided by the Product Owner on 2026-11-30).
- All planned runtime dependencies are compatible with AGPL-3.0 and GPL-3.0.
- No planned runtime dependency is GPL-2.0-only.
- **Ghostscript (AGPL-3.0) is not required**: OCRmyPDF 17 rasterises with pypdfium2 by default, and DIGARTA does not need PDF/A output. Target: no Ghostscript in the image (to be verified in M1, see ADR-0006).
- Optional OCRmyPDF helpers `unpaper` (GPL-2.0) and `pngquant` (GPL-3.0) are not needed and will not be installed.
- Paperless-ngx (GPL-3.0) is used only through its REST API; no code is copied.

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

| Package | Version checked | Licence |
|---|---|---|
| fastapi | 0.165.0 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| uvicorn | 0.55.0 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| SQLAlchemy | 2.1.9 | MIT |
| alembic | 1.20.1 | MIT |
| psycopg | 3.3.9 | LGPL-3.0-only |
| procrastinate | 3.12.0 | MIT |
| pypdf | 7.2.0 | BSD-3-Clause |
| ocrmypdf | 17.14.2 | MPL-2.0 |
| pikepdf | 10.18.3 | MPL-2.0 |
| pypdfium2 | 5.15.2 | BSD-3-Clause / Apache-2.0 (bundled PDFium: BSD-style) |
| img2pdf | 0.6.3 | LGPL-3.0 |
| fpdf2 | 2.9.0 | LGPL-3.0-only |
| pdfminer.six | 20260107 | MIT |
| pillow | 13.0.0 | MIT-CMU |
| uharfbuzz | 0.57.0 | Apache-2.0 |
| fonttools, pluggy, rich | – | MIT |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| argon2-cffi | 25.1.0 | MIT |
| httpx | 0.29.0 | BSD-3-Clause |
| python-multipart | 0.0.34 | Apache-2.0 |
| structlog | 26.1.0 | MIT OR Apache-2.0 |
| openai (optional adapter) | 3.60.0 | Apache-2.0 |
| litellm (optional) | 1.111.1 | MIT — verify in M1 that no separately licensed enterprise components are used |
| pgvector (M8) | 0.5.1 | MIT |
| docling (optional, later) | 2.154.0 | MIT — transitive ML dependencies to be reviewed before adoption |

## Frontend (npm, bundled into the image)

| Package | Version checked | Licence |
|---|---|---|
| react, react-dom | 19.3.1 | MIT |
| vite | 8.4.0 | MIT |
| tailwindcss | 4.3.5 | MIT |
| @tanstack/react-query | 5.108.4 | MIT |
| react-hook-form | 7.92.0 | MIT |
| zod | 4.6.7 | MIT |
| pdfjs-dist | 6.5.438 | Apache-2.0 |
| i18next / react-i18next | 27.2.10 / 18.0.3 | MIT |
| @radix-ui/* (shadcn/ui) | – | MIT |
| lucide-react | 1.84.0 | ISC |
| class-variance-authority | 0.7.1 | Apache-2.0 |
| tailwind-merge | 3.7.1 | MIT |
| @hey-api/openapi-ts or openapi-typescript | 0.99.0 / 7.13.0 | MIT |

## System packages in the image

| Component | Licence | Status |
|---|---|---|
| Tesseract OCR + tessdata (deu, eng) | Apache-2.0 | required |
| Leptonica | BSD-2-Clause | required (Tesseract) |
| Ghostscript | AGPL-3.0 | **avoided** (pypdfium2 rasteriser) |
| unpaper | GPL-2.0 | not installed |
| pngquant | GPL-3.0 | not installed |
| jbig2enc | Apache-2.0 | not installed |
| Debian base image packages | various | mere aggregation; licence texts shipped in the image |

## Separate services (not distributed with DIGARTA)

PostgreSQL (PostgreSQL License), pgvector (PostgreSQL License), Paperless-ngx (GPL-3.0, API only), Ollama (MIT, external).

## Development tools (not distributed)

pytest, Ruff, mypy, Vitest, Playwright, ESLint, Prettier, Testcontainers, Bandit, pip-audit, Trivy, Gitleaks, OWASP ZAP (MIT/Apache-2.0/BSD), Semgrep CE (LGPL-2.1; registry rules have their own terms, used in CI only). Their licences do not affect the project licence.

Backend development dependencies (`backend/pyproject.toml`, 2026-12-01): pytest 9.2.0 (MIT), pytest-asyncio 1.5.0 (Apache-2.0), pytest-cov 7.1.0 (MIT), ruff 0.17.6 (MIT), mypy 2.4.1 (MIT), testcontainers 4.15.0 (Apache-2.0), httpx2 2.17.0 (BSD-3-Clause; required by the Starlette test client, which deprecated httpx). The runtime HTTP client for Paperless-ngx and AI providers (httpx or httpx2) is chosen in M4.
