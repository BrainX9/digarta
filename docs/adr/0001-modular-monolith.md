# ADR-0001: Modular monolith with a separate background worker

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

DIGARTA is a self-hosted application for a small number of users on a NAS with limited CPU and RAM. It needs long-running work (OCR, AI calls, exports) that must not block the web API.

## Decision

Build one Python backend codebase organised in domain modules (`auth`, `users`, `ingestion`, `processing`, `jobs`, `ai`, `paperless`, `review`, `audit`, `admin`, `api`, `core`). The same codebase runs as the web API (`app`) and as the background worker (`worker`). Modules interact through explicit service interfaces; routers contain no business logic.

## Consequences

- Simple deployment, debugging and transactions; low resource usage.
- Module boundaries must be kept by convention and review (optionally enforced later with import-linter).
- Scaling is vertical or by running more worker replicas.

## Alternatives considered

- Microservices: unnecessary operational complexity for the expected load.
- Single process without a worker: OCR and AI calls would degrade API responsiveness.
