# ADR-0008: AI provider abstraction and output validation

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

Users choose a model per document; local (Ollama) and external (OpenAI-compatible and possibly native APIs) providers must be supported, clearly distinguished and externally disableable. AI output and document text are untrusted.

## Decision

- Own provider interface (`complete_structured`, `stream_chat`, `capabilities`) with adapters for OpenAI-compatible APIs and Ollama; native adapters only when needed. LiteLLM may be used as a library inside an adapter, not as a proxy service.
- Admin-managed providers and models with flags: local/external, enabled, capabilities (structured output, context size, streaming), token and timeout limits.
- Structured output via JSON schema where supported, otherwise JSON mode plus strict parsing; server-side validation with Pydantic and against cached Paperless IDs. Unknown or invalid values are dropped and reported.
- Prompt injection defence: document text is delimited data, no tools are exposed, AI results only ever create suggestion revisions; approval and export require explicit user action.
- Every external call is audited (user, document, provider, model; no content).

## Consequences

- Provider-independent business logic, testable with a fake provider.
- Capability detection must be maintained per provider.

## Alternatives considered

- LiteLLM proxy as a separate service: extra container.
- Single provider SDK: does not cover local and external providers uniformly.
