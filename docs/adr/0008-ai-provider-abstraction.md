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

## Credentials and access (2026-12-03, #30)

Decided by the Product Owner:

- **Admins manage providers and models.** A provider has a type (OpenAI-compatible or Ollama), a base URL, a local/external flag and an enabled flag. Its models carry capabilities and token and time limits.
- **API keys are central, one per provider.**
  - They are stored encrypted like Paperless-ngx tokens: ADR-0005, the same key file, with associated data binding each value to its provider row.
  - They are write-only in the API and never logged.
  - Local providers without a key are allowed.
- **All users may use every enabled model** and choose one per document (FR-30).
  - External models are clearly labelled wherever they can be chosen (FR-32).
  - Every call to an external provider is audited: user, document, provider and model, never content.
  - The admin's kill switch disables all external providers at once (FR-32, #33).
- **Outbound connections** pass the same SSRF protection as Paperless-ngx (ADR-0011). Public providers require HTTPS; a local Ollama in the home network needs an entry in `DIGARTA_OUTBOUND_ALLOWED_PRIVATE`.
- **Alternatives considered:**
  - per-user API keys: more administration, and costs and data protection cannot be controlled in one place;
  - a central key with optional per-user keys: more code without a current need;
  - enabling external models per user: more administration; labelling, audit and the kill switch suffice for now.

## Consequences

- Provider-independent business logic, testable with a fake provider.
- Capability detection must be maintained per provider.

## Alternatives considered

- LiteLLM proxy as a separate service: extra container.
- Single provider SDK: does not cover local and external providers uniformly.
