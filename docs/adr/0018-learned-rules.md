# ADR-0018: Learned rules, provenance and preparation for RAG

- Status: accepted (0.7.0 sprint 1)
- Date: 2026-12-07
- Version: 0.7.0

## Context

Users correct the same metadata again and again (a correspondent's documents are always invoices, always get the same tag). 0.7.0 lets DIGARTA remember such corrections as **confirmed rules** (stage 1 of the learning roadmap). Automation rules (ADR-0019) build on the same core later.

Security requirements: document text and AI answers are untrusted (AGENTS.md §7) and must never create, change or enable a rule; the privacy classes of ADR-0014 stay in force; rules are personal.

## Decision

Decided by the Product Owner on 2026-12-07.

1. **Structured rules, no code.** `digarta/rules/model.py` defines typed conditions and consequences (Pydantic, discriminated unions, `extra="forbid"`):

   | Conditions (all must hold) | Consequences |
   |---|---|
   | correspondent is X; document type is X; title or file name contains a keyword; text contains a keyword; e-mail sender is an address or `@domain` | set correspondent; set document type; add tags; set a custom field (value checked against the field's data type); mark or unmark as task (the instance's task field) |

   Keywords are plain substrings, compared after NFKC normalisation and case folding; no regular expressions, nothing is executed. The e-mail sender is read from the `From:` line DIGARTA renders at the top of an e-mail's text (for attachments: from their e-mail). Limits: 10 conditions, 20 consequences, keywords 2–100 characters, 200 rules per user and instance.

2. **Scope:** a rule belongs to one user and one Paperless-ngx instance (`learned_rules.owner_id`, `instance_id`). Every query filters by both; the same Paperless-ngx ID on another instance never matches. Sharing rules is not part of 0.7.0.

3. **Creation only by confirmation.**
   - After the user saves a correction (editor or chat, revision source `manual` or `chat`), `GET /documents/{id}/rule-candidate` derives a proposal from the difference to the previous revision. By default the condition is "correspondent is …", or the e-mail sender if the correspondent itself was corrected. The consequences are the changed fields; free text, dates and amounts are left out, because they are document content.
   - The UI shows "Remember as rule?"; the user can edit everything and must confirm. Only `POST /api/v1/rules/learned` (signed-in session, CSRF) stores a rule.
   - The same conditions exist only once per user and instance (`fingerprint`, unique constraint): confirming twice answers `rule_exists`.

4. **Deterministic application** (`rules/evaluate.py`, pure functions):
   - Rules are applied by DIGARTA itself when a suggestion is made: after the AI answered (in `SuggestionRunner`), and with "Suggestion from rules" (`POST /documents/{id}/suggestions/rules`, new revision source `rules`, no AI, nothing leaves DIGARTA).
   - Condition order: text, title and sender against the document; correspondent and document type against the suggestion. There is one pass and no chaining.
   - **Rule before AI:** a rule value replaces the AI value of the same field. Rules never touch a value the user saved by hand: they act only when a suggestion is generated, and the result is a new revision for the user to review.
   - **Conflicts:** tags of all matching rules are united; for other fields rules that agree combine; if they disagree, the rule with more conditions wins ("specific before general"); if the most specific ones still disagree, the field is not set and reported as `rule_conflict` with the rules involved. Nothing is decided by random order.
   - Rules never approve or export anything.

5. **Stale rules:** before every use a rule is checked against the user's current metadata cache (`rules/validate.py`). If any reference is unknown, a value no longer fits the field's type, or the task field is gone, the **whole rule** is skipped and shown as stale with its reasons (for example `unknown_tag:7`). Nothing is created again because of a rule.

6. **Privacy (ADR-0014):** a rule gets the privacy class of the document it was learned from. The owner can change it on the rules page; lowering the protection needs an explicit confirmation and is audited (`rule.privacy_class`).

7. **Prompt section "Known assignments and examples":**
   - The suggestion prompt contains matching rules as structured lines with IDs and names, **outside** the `<document>` fence.
   - A rule appears only if the model may see both the document and the rule: `model_class <= min(document class, rule class)`.
   - At most 20 entries and at most 10 % of the model's context window.
   - The keywords of a rule are never sent ("the text contains a keyword chosen by the owner"), and no earlier document text is ever included.

8. **Provenance per field:**
   - Each revision stores `provenance` (JSONB, written once with the append-only revision): `title`, `created`, `correspondent`, `document_type`, `archive_serial_number`, `tags.<id>` and `custom_fields.<id>`, each as `{"source": ai|rule|automation|manual|chat|paperless|filename, "rules": [...]}`.
   - Unchanged values keep their earlier origin. Values of revisions from before 0.7.0 count as coming from that revision's source.
   - The editor shows the origin next to each field (nothing for values typed by hand); rule conflicts and "added by rules" are listed.

9. **Learning basis:**
   - At approval `revision_corrections` records which fields changed between the last suggestion (AI or rules) and the approved revision.
   - IDs are stored for correspondent, document type, tags (added or removed), select options and the task flag; for title, dates and other free values only "changed".
   - The record is deleted with the document and by the retention purge. Nothing proposes rules from it in 0.7.0 (stage 2).

10. **Example interface for RAG** (`rules/examples.py`):
    - `ExampleSource.examples(db, ExampleQuery) -> list[Example]`. Each example carries its source, reference and privacy class.
    - `collect()` filters by privacy class, removes duplicates and caps count and size.
    - The prompt code knows only this interface; 0.7.0 has one source (`RuleExamples`).

## RAG roadmap (not part of 0.7.0)

| Stage | Content | Notes |
|---|---|---|
| 2 | Recurring corrections in `revision_corrections` lead to rule proposals | stored only after confirmation |
| 3a | Similar documents through Paperless-ngx search (full text, `more_like_id`) with the user's token, their metadata as examples | a new `ExampleSource`; examples carry the strictest class of their sources |
| 3b | Local embedding model (LM Studio, Ollama) via the provider management, pgvector (ADR-0009) | embeddings are derived data: deleted with retention and when a document's class is lowered; embedding a document needs a model allowed for its class |

## Threat model (additions)

| Threat | Control |
|---|---|
| Document text or an AI answer asks to create, change or enable a rule | Rules come only from `POST /api/v1/rules/learned` with session and CSRF; the candidate is computed from the user's own revisions, never from text or AI output; tests with injection texts |
| A rule leaks content to a weaker model | Rule class; filter in `collect()`; keywords never in the prompt |
| A rule of another user or instance applies | Owner and instance in every query; tests with two users and the same IDs on two instances |
| A deleted tag or changed field type is applied silently | Validation before every use; whole rule skipped and marked |
| Duplicate rules from repeated confirmation | Unique fingerprint per user and instance; race answered with `rule_exists` |
| XSS through keywords or names | Rendered as text only |
| Resource use | Bounded text (200,000 characters searched), limits per rule and per instance; evaluation in memory (200 rules on a long text well below the 50 ms target) |

## Consequences

- Migration 0028: `learned_rules`, `revision_corrections`, `document_revisions.provenance` and the revision source `rules`. The downgrade turns `rules` revisions into `manual` ones.
- Suggestions can change between two runs when rules were added or edited; the provenance shows why.
