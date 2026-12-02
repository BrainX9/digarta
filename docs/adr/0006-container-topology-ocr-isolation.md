# ADR-0006: Three-container topology and OCR isolation

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

The Product Owner requires as few containers as possible. The production NAS has a 2-core x86_64 CPU; although it has enough RAM, resource efficiency is an explicit goal. OCR processes untrusted files and must run with resource limits and minimal privileges.

## Decision

Exactly three containers:

| Container | Purpose |
|---|---|
| `db` | PostgreSQL (`pgvector/pgvector` image) |
| `app` | FastAPI API, serves the built frontend, security headers |
| `worker` | Procrastinate worker incl. OCR |

- `app` and `worker` use one multi-stage image (frontend build stage → Python runtime with Tesseract deu/eng and OCRmyPDF) with different commands. OCRmyPDF uses the pypdfium2 rasteriser and plain PDF output, so Ghostscript (AGPL-3.0) is not installed (verified in #3, see below).
- No reverse-proxy container: TLS is terminated by the NAS reverse proxy; the app sets security headers, request size limits and trusted-proxy handling.
- OCR runs as a subprocess with a hard timeout, `RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_NPROC`, a per-job temporary directory and read-only access to originals.
- Containers run as non-root with read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, memory/CPU/PID limits and health checks.

## Amendment (2026-12-02, #16)

Instead of three volumes (`originals`, `derived`, `tmp`), one volume `data` holds all three directories, as approved by the Product Owner. Backups only need the database plus one directory. `tmp` must be on the same filesystem as the originals so they can be published atomically with `link`. Large files also stay out of tmpfs, and therefore out of RAM. "Read-only access to originals" is enforced through file modes (0440) and read-only file handles opened without following symlinks, not through a read-only mount, because the worker must be able to delete documents for retention.

## Consequences

- Minimal footprint and simple operations.
- OCR isolation is weaker than a dedicated network-less container; compensated by the limits above. A separate `ocr-worker`, additional workers or a reverse proxy can be added later without code changes.
- Without Ghostscript the image is smaller and contains no AGPL components. If verification in M1 shows Ghostscript is required after all, this ADR is revisited.

## Verification (2026-11-30, #3)

OCRmyPDF 17.14.2 with Tesseract 5.5.0 (deu, eng) on `python:3.14-slim-trixie` runs without Ghostscript, unpaper and pngquant, in a non-root container with a read-only root filesystem, `cap_drop: ALL` and no network. It even produces PDF/A-2b. Ghostscript is therefore not installed. Details are in [docs/licensing.md](../licensing.md#verification-results).

## Alternatives considered

- Five or six containers (nginx, Valkey, separate OCR worker): more isolation, more RAM and operational overhead.
- Two containers (worker embedded in app): OCR load would affect the API and resource limits could not be separated.
