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

## Implementation (2026-12-03, #31)

- **Interface** (`digarta.ai.provider`): `list_models()` and `complete_structured(request)`. `stream_chat` follows with the chat (M6).
  - A request carries the model, a system text, the user text, a JSON schema and the model's limits.
  - The result is the parsed JSON object, the finish reason and the token counts if reported.
  - Errors are codes only, never provider texts: `unreachable`, `timeout`, `target_blocked`, `https_required`, `key_rejected`, `model_not_found`, `rejected`, `rate_limited`, `invalid_response`, `output_truncated`, `context_too_long`.
- **Limits:**
  - The input is estimated cautiously (3 characters per token). A request that cannot fit into the context size minus the output tokens fails with `context_too_long` before anything is sent.
  - Each model has a timeout (5–600 s, default 120 s). Answers are limited to 2 MB.
- **Adapters**, both through the outbound client of ADR-0011 (SSRF checks, pinned address, no redirects, no proxies):
  - OpenAI-compatible: `POST {base}/chat/completions` with `temperature: 0` and `response_format` `json_schema` (strict) or `json_object`; `GET {base}/models`.
  - Ollama: `POST /api/chat` with `format` set to the schema or `json`, and `num_predict`/`num_ctx`; `GET /api/tags`, plus `POST /api/show` for the context length.
  - `FakeProvider` serves tests and business logic. One contract test suite runs against all three.
- **Administration** (`/api/v1/admin/ai-providers`): providers with type, URL, local/external, enabled and an optional encrypted API key; their models with display name, structured-output mode, context and output tokens and timeout.
  - "Fetch models" asks the provider; it counts against the outbound check limit.
  - **A provider whose URL resolves to a public address is always external**, whatever the admin chose. A provider in the home network may be marked external, for example a proxy that forwards to a cloud service.
- **Users** list the enabled models of enabled providers (`GET /api/v1/ai/models`), with the provider name and the external flag.

## Suggestions (2026-12-03, #32)

- **Start:** `POST /api/v1/documents/{id}/suggestions` with `model_id` (and `instance_id` when the user has several Paperless-ngx connections). It is allowed in READY_FOR_ANALYSIS or REVIEW_REQUIRED, only for enabled models of enabled providers, and counts against the upload rate limit.
  - The document moves to AI_PROCESSING, and the job `suggest_metadata` (queue `ai`) is enqueued in the same transaction.
- **Prompt:**
  - The system text says the document is untrusted data and that instructions in it must never be followed.
  - The metadata the user's connection may use (#27) is listed as "ID: name", custom fields with their type and select options.
  - The page texts follow between `<document>` and `</document>`; fence markers inside the text are neutralised.
  - The text is shortened from the end to fit the model's context; the report then says `text: truncated`.
- **Schema:** correspondent, document type and tags are IDs restricted by `enum`, select fields by their option IDs, the rest by type. Providers with structured output can only answer with known IDs.
- **Validation and merge:** every part is checked on its own with the same rules as the manual form (#28).
  - Invalid parts are dropped and reported, for example `tags[1]: unknown_tag`; valid parts stay.
  - Empty answers keep the values of the previous revision.
  - The result is a new immutable revision with source `ai`, the model ID and the report → REVIEW_REQUIRED. **It is never approved or exported.**
- **Errors:** provider errors fail the `ai` stage: `ai_unavailable`, `ai_timeout`, `ai_rejected`, `ai_invalid_output`. A retry returns to READY_FOR_ANALYSIS. A lost job is failed as `processing_interrupted` by the reconciler after 20 minutes.
- **Audit:** `document.suggest` with revision, model, provider and the number of dropped parts; never content.

## Prompt-injection corpus (2026-12-03, #34)

- A synthetic corpus of attack documents runs end to end against a model that obeys every instruction; see SECURITY.md.
- As a result, the fence neutralisation now also covers different case, spaces, NFKC look-alikes and invisible format characters.

## Kill switch, labelling and audit (2026-12-03, #33)

- **Kill switch** (`system_settings.external_ai_enabled`, `GET/PUT /api/v1/admin/settings/ai`, audited as `ai.external.disable`/`enable`):
  - while it is off, external models are not listed for users and cannot be started (409 `external_disabled`);
  - suggestions already waiting check again **right before sending** and send nothing (FAILED `ai_unavailable`);
  - local models keep working, and admins may still fetch model lists, because that sends no document content.
- **Disabled or removed providers and models** are checked at the same point, so disabling one stops waiting suggestions too.
- **Labelling:**
  - external models are marked in the model choice, with a hint that the text is sent out;
  - revisions record `ai_external` at creation time, and the UI says whether a suggestion was made by an external or a local model;
  - the admin page marks external providers as blocked while the kill switch is on.
- **Audit:** every AI call writes `ai.call` in its own transaction, also when the call fails. It records provider, model, `external`, the error code and token counts if reported, and never the prompt, the document text or the answer.

## Consequences

- Provider-independent business logic, testable with a fake provider.
- Capability detection must be maintained per provider.

## Alternatives considered

- LiteLLM proxy as a separate service: extra container.
- Single provider SDK: does not cover local and external providers uniformly.
