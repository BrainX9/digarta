# ADR-0009: Database prepared for retrieval-augmented generation (RAG)

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

RAG is planned for a later milestone (M8). Switching database images or re-processing all documents later should be avoided.

## Decision

- Use the `pgvector/pgvector` PostgreSQL image from the start (major version fixed in M1). The `vector` extension is enabled only by the RAG migration.
- Store extracted text per page (`document_texts`: document, page, source `native|ocr`, language, text, extraction version hash) from M3 on, so chunking can be done later without re-running OCR.
- Planned schema (not created before M8): `embedding_models` (provider, model, dimension, local/external), `document_chunks` (owner_id, document_id, page range, text, token count, chunk version), `chunk_embeddings` (chunk_id, model_id, vector). One partial HNSW index per model with fixed dimension, so embedding models can change without breaking the schema.
- Every chunk carries `owner_id`; retrieval goes exclusively through a repository function with a mandatory user filter (covered by IDOR tests). Retention and deletion cascade to chunks and embeddings. Embeddings via external providers follow the same privacy controls as AI analysis.
- Index memory on the production NAS is measured before M8; fallback IVFFlat or exact search for small datasets.

## Verification (2026-11-30, #3)

The PostgreSQL major version is **18**, with the image `pgvector/pgvector:0.8.7-pg18-trixie` pinned by digest in [docs/licensing.md](../licensing.md#runtimes-and-base-images). PostgreSQL 19 is re-evaluated before v1.0.

## Consequences

- No database migration of images later; marginally larger image.
- Per-page text storage is slightly more complex than a single text blob.

## Alternatives considered

- Separate vector database: extra container, conflicts with the minimal-container requirement.
- Plain PostgreSQL image now, switch later: avoidable migration risk.
