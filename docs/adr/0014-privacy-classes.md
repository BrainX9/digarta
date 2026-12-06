# ADR-0014: Privacy classes for documents and AI models

- Status: accepted
- Date: 2026-12-06
- Version: 0.5.0

## Context

Users want to decide which AI model may see which document. A fully local model may be fine for a payslip, while a commercial cloud API should only see harmless letters. Until 0.4.0 the only controls were "external" providers and the kill switch (FR-32). The classes are internal rules of this installation. They are not a statement about GDPR compliance or any other certification.

## AI data flows (state of 0.4.0)

DIGARTA sends document data to a model on exactly two paths, and only on the user's explicit action:

| Path | What is sent | Where checked |
|---|---|---|
| Metadata suggestion (`POST …/suggestions`, worker job `suggest_metadata`) | extracted text (OCR or native, truncated to the model's context), the user's Paperless-ngx metadata names of the chosen instance, system prompt | at the start (API) and in the worker right before the request |
| Document chat (`POST …/chat`, streamed in the same request) | extracted text, the current revision (title, IDs), the chat history of this document, the new message, system prompt | at the start and right before the request |

There are **no** embeddings, vector or search indexes, summaries over several documents, tool calls, automatic model switches or fallbacks. Failed AI calls are not retried automatically; a retry is a new explicit start and is checked again. Images are never sent. E-mail attachments become separate documents (ADR-0010).

## Decision

Decided by the Product Owner on 2026-12-06.

1. **Classes:**

   | Class | Colour | Meaning for a document | Meaning for a model connection |
   |---|---|---|---|
   | 1 | green | high protection needed | confirmed for high protection (for example a model run entirely on own hardware, no telemetry) |
   | 2 | orange | medium | medium |
   | 3 | red | low | low (for example a commercial API) |

   Colour is never the only signal: the UI always shows text ("Class 1 · high protection") and a shape (● ▲ ■).

2. **Matrix:** a model may receive data only if `model_class <= data_class`:

   | Model \ Document | Class 1 | Class 2 | Class 3 |
   |---|---|---|---|
   | Class 1 | allowed | allowed | allowed |
   | Class 2 | refused | allowed | allowed |
   | Class 3 | refused | refused | allowed |

   All existing checks (owner only, enabled model and provider, kill switch, SSRF) stay. The class check is added on top.

3. **Models:**
   - The class belongs to the **model connection** (a model row of one provider with its URL), not to a model name, because the same model can run locally or at a cloud provider.
   - New and migrated models start **unclassified**. An unclassified model never receives document data (`model_unclassified`).
   - Only admins classify models, can change the class later, or remove it ("not classified").
   - Every change is audited (`ai_model.privacy_class` with the old and new class).
   - DIGARTA never infers a class from the provider, model name, URL or the "external" flag.

4. **Documents:**
   - New uploads get the **default class** set by the admin (class 1 unless changed; `ai.default_class.update` is audited).
   - E-mail attachments get at least the class of their e-mail.
   - Existing documents were migrated to class 1.
   - Only the **owner** changes a document's class (admins cannot see other users' documents, AGENTS.md §7). Raising applies at once.
   - Lowering needs an explicit confirmation and a signed-in browser session (API keys are not accepted for this endpoint anyway). It is audited (`document.privacy_class`).
   - The class is stored only in DIGARTA, not in Paperless-ngx.

5. **Derived data follows the document:**
   - Text, revisions, suggestions and the chat history of a document are derived from that document only. They have no own class and always follow the document's **current** class, after lowering too (decided by the PO).
   - Messages a user types into the chat count as part of that document's chat. DIGARTA does not claim to detect sensitive content in free text.
   - Data combined from several sources would need the strictest class (`privacy.effective`); no such path exists today.

6. **Central policy:**
   - `digarta.ai.privacy` (deterministic and fail-safe: an unknown data class counts as 1, an unknown model class as unclassified) and `documents.suggestions.ai_denial`.
   - `ai_denial` reads model, provider, kill switch and the document's class fresh from the database, with no cached decision.
   - It is called at the start and again **right before** every transfer. A denial is audited (`ai.blocked` with the reason), and the document or chat shows `ai_privacy_blocked`, `privacy_class` or `model_unclassified`. The model receives nothing.
   - The UI list (`GET /api/v1/ai/models?document_id=`) is only a hint.

7. **No allowed model:** no request, no automatic other model, no automatic change of the document's class. The UI explains that an admin can classify a suitable model; everything else keeps working.

## Threat model (additions)

| Threat | Control |
|---|---|
| A direct API call with a model the document does not allow | Checked on the server at the start and again before sending; tests send to a recording fake model and assert it received nothing |
| The class is raised (or the model declassified) after the start | Re-read right before the transfer; a test raises the class between start and send |
| Lowering by someone else, or with a stolen API key | Owner only (404 otherwise); a session is required; audited |
| Chat history that came from a stricter time | Follows the current class by PO decision; lowering is a confirmed, audited owner decision |
| Document text that asks to change classes or permissions (prompt injection) | The policy never looks at content or AI answers; classes change only through authenticated endpoints |
| Logs leaking content | Audit details hold only classes, reasons and model names; no text, prompts or keys |
| Missing or invalid values | DB check constraints (1–3); unclassified model → refused; unknown data class → strictest |

**Remaining window:** between the final check and the HTTP request lie a few milliseconds. A class change in exactly that moment applies from the next transfer on.

## Limits

- The classes control **future** transfers. Data already sent to a provider cannot be called back by a later change.
- The class of a model connection is the admin's assessment of that connection; DIGARTA cannot verify what a provider does with data.
- No automatic classification (rules, correspondent, AI) in 0.5.0. A later rule engine can set `documents.privacy_class` at creation without changing the policy.

## Consequences

- After the upgrade, **no AI call works until an admin classifies the models**. This is intended (safe default) and noted in the CHANGELOG.
- Migration 0025 adds `documents.privacy_class` (default 1), `ai_models.privacy_class` (NULL) and `system_settings.default_document_class` (1), with check constraints.

## Alternatives considered

- Class per model name: rejected, because the same model can be local or in the cloud.
- Admins may lower classes: rejected, because admins do not see other users' documents.
- Derived data keeps the stricter class after lowering: offered; the PO chose that everything follows the new class.
- Store the class in Paperless-ngx: rejected for now, because the AI runs only in DIGARTA.
