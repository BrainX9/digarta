# ADR-0016: Correspondents proposed by the AI

- Status: accepted
- Date: 2026-12-07
- Version: 0.6.0

## Context

AI suggestions may only use IDs of metadata the user's Paperless-ngx connection already knows (ADR-0008). When a letter comes from a sender that is not yet a correspondent, the suggestion leaves the field empty and the user has to create it in Paperless-ngx, refresh the metadata and edit the revision. The PO wants the AI to propose the missing correspondent and the user to create it with one confirmation, in the suggestion and in the chat.

## Decision

1. **The AI proposes a name, never an ID.** Suggestion and chat schemas have a required, nullable `new_correspondent` (at most 128 characters). The system texts say to use it only when no listed correspondent fits.
2. **Local comparison** (`paperless/similarity.py`, standard library only): names equal apart from case and spacing are the *same* correspondent, which is then set directly (no report). Otherwise names are compared after Unicode folding, removal of accents, punctuation and legal forms (GmbH, AG, KG, e.V., Inc, Ltd, …) with `difflib` (ratio ≥ 0.8); up to five similar ones become `candidates`. The report entry is `{"field": "correspondent", "code": "new_correspondent", "name": …, "candidates": [ids]}`. Nothing is created while merging.
3. **UI:** a card with the editable name, the target instance, the similar existing correspondents ("Use …"), "Create and apply" and "Reject" (only hides the card). The export still needs its own approval.
4. **Endpoint:** `POST /api/v1/documents/{id}/correspondents` with `name` and `base_revision`. Signed-in session with CSRF only (no API keys), owner only (404 otherwise), the current revision only (`revision_outdated` otherwise, checked before Paperless-ngx is called). A similar candidate is applied through the same endpoint by its name.
5. **Creating:** in a transaction-level advisory lock on instance + normalised name, DIGARTA first looks the name up in Paperless-ngx (`name__iexact`); an existing one is used. Otherwise it is created with the user's own token and `matching_algorithm: 0` (Paperless-ngx must not assign it to other documents automatically); the ID Paperless-ngx returns is used. After a timeout DIGARTA looks the name up again before reporting an error, so a retry never creates a duplicate. Paperless-ngx checks the user's permission; a refusal changes nothing.
6. **Applying:** the correspondent is added to the user's metadata cache, the creation is audited (`correspondent.create`, IDs only, no names) and committed; then a new revision with only the correspondent changed is saved like a manual save. If that fails, the answer is 409 `created_not_applied` with the ID, and the UI says "created, but not applied".

## Security

- The model's name is untrusted text: control characters are removed, spaces collapsed, length limited; it is only shown as text and sent to Paperless-ngx as a JSON value after the user's explicit click.
- No automatic creation: every correspondent in Paperless-ngx results from a user's click in a session, with that user's own token and rights.
- No content in the audit log; the document and correspondent IDs only.

## Consequences

- One Paperless-ngx lookup per click, plus one creation when needed.
- A correspondent that exists in Paperless-ngx but is invisible to the user's token cannot be found; Paperless-ngx then rejects the name (`rejected`).
- Legal-form stripping can show e.g. "Muster AG" as similar to "Muster GmbH"; the user decides.

## Alternatives considered

- Letting the AI choose IDs of new objects or create them itself: violates "the AI never changes Paperless-ngx without explicit approval".
- A fuzzy-matching dependency (e.g. rapidfuzz): not needed for a handful of names; `difflib` is enough.
- A separate DIGARTA permission to create correspondents: rejected by the PO; Paperless-ngx's own rights decide.
