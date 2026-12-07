# ADR-0019: Automation rules

- Status: accepted (0.7.0 sprints 2a and 2b)
- Date: 2026-12-07
- Version: 0.7.0

## Context

Besides rules learned from corrections (ADR-0018), users want to configure processing on purpose, for example: "a document uploaded with my scanner's API key gets privacy class 2 and a suggestion from my local Ollama model". Approving a revision automatically and transferring it to Paperless-ngx automatically must be two separate decisions.

## Decision

Decided by the Product Owner on 2026-12-07.

1. **Owner and scope.**
   - Every user manages their own automations (`automation_rules.owner_id`). They act only on the user's own **new** uploads; nothing runs retroactively on existing documents.
   - Admins do not manage other users' rules, because they do not see other users' documents (AGENTS.md §7).

2. **Permission for sensitive actions.**
   - A new per-user switch `users.automation_allowed` (default off) is set by an admin on the page *Administration → Users*. Every change is audited as `user.automation`.
   - Without it a rule may still set metadata, raise the privacy class (more protection) and make a suggestion from learned rules.
   - **Lowering the class**, **automatic AI**, **automatic approval** and **automatic export** need it.
   - The permission is checked when a rule is saved (`403 not_allowed` with the actions) and again whenever a rule is executed. Taking it back applies at once.

3. **Conditions** (all must hold), typed like learned rules:

   | Condition | Source | Known |
   |---|---|---|
   | way in: web or API | the authentication | at upload |
   | API key: one of the owner's keys | the authenticated request (`Principal.api_key_id`), stored as `documents.api_key_id` | at upload |
   | file kind: PDF or e-mail | content detection at upload | at upload |
   | keyword in title or file name, keyword in text, e-mail sender | the document | after text recognition |

   The API key is identified only by its internal ID from the authentication. A rule never contains or shows the secret, and a client cannot claim a key: the upload accepts exactly one form field, `file`. Only the owner's own, not revoked keys can be chosen.

4. **Actions** from a fixed list (Pydantic, `extra="forbid"`; no scripts, no network calls):
   - privacy class;
   - Paperless-ngx instance;
   - metadata (the consequences of learned rules);
   - suggestion: none, from learned rules, or AI with a chosen model connection;
   - automatic approval, optionally limited to document types;
   - automatic export.

5. **Several matching rules:**
   - The user orders the rules, and all matching rules apply.
   - **Privacy class: the strictest of all matching rules (fail-safe).**
   - Tags are united. For every other value the rule higher up wins.
   - An automation's value wins over a learned rule's, and both win over the AI. The origin is recorded per field (ADR-0018).

6. **Privacy class at upload.**
   - In the upload transaction, before anything can reach an AI, rules whose conditions are all known at upload set the class.
   - Raising always works. Lowering below the class the document would get works only with the permission; otherwise it is left out and noted in the run.
   - Every change is audited as `automation.privacy_class` with the rule IDs.
   - Rules with content conditions decide after text recognition (sprint 2b).
   - The central policy of ADR-0014 stays the last check before every transfer to a model.

7. **One run per document.**
   - `automation_runs` (unique `document_id`) records the run as a log of steps: step, status, time, matched, pending and blocked rules, class change.
   - The log holds no document content and no secrets. It is deleted with the document.

8. **Dry run.** `POST /api/v1/rules/automations/test` shows for one of the user's documents what would happen:
   - matching and pending rules;
   - the resulting class;
   - model and whether the privacy policy would let it see the document;
   - instance and metadata;
   - approval and export;
   - blocked actions and problems.

   Nothing is changed, no AI is asked, nothing is transferred.

9. **Execution after text recognition (sprint 2b).** The transaction that makes a document `READY_FOR_ANALYSIS` starts a waiting run (job `automate_document`; queueing lock per document). Run states:

   | State | Meaning |
   |---|---|
   | `waiting` | intake done, waiting for text recognition |
   | `suggesting` | the automation started an AI suggestion |
   | `ready` | the automation's suggestion is stored; approval is decided next |
   | `approval_wait` | automatic export is on; the user approves by hand |
   | `done` / `stopped` | finished / a step could not run (reason in the log) |

   The job evaluates all rules again, now including content conditions, against the rules and permission of **now**. It then sets the final class (strictest; lowering only with the permission; audited) and starts the suggestion:
   - **AI:** `ai_denial` decides with the class just set; a refusal stops the run. No other model is tried and the class is not changed to make it pass.
   - **Learned rules or only the automation's metadata:** the suggestion is a local revision with source `rules`; nothing leaves DIGARTA.

   The automation's metadata is applied on top of the suggestion (automation before learned rule before AI, provenance `automation`). If one of its references is stale, nothing of it is applied.

10. **Automatic approval** (job `continue_automation`) only if the owner still has the permission and all of these hold:
    - the current revision is the suggestion;
    - its report has no dropped field, truncated text, rule conflict or correspondent still to be created;
    - correspondent **and** document type are set;
    - the document type is allowed by the rule, if limited;
    - all IDs are valid.

    The AI's own confidence is never used. The approval is the normal `approve()` (file hash, revision binding) with the worker acting for the owner (`auth_method = "automation"`), audited as `automation.approve`. Otherwise the step is logged as skipped with its reason, and the document waits for the user.

11. **Automatic export** only after a valid approval, automatic or manual (variants B and C are independent switches), and only with the permission at that moment. It is the normal `start_export()` with its state machine and reconciliation (ADR-0007), audited as `automation.export`. An approval alone never exports; a failed AI call stops the run; a manual retry of the AI stage does not restart the automation.

12. **Idempotency and concurrency.** Every step locks the document and the run row, acts only if both are in the expected state, and records itself in the log. Repeated or parallel jobs therefore change nothing (tested with parallel calls: one approval, one export job). Export duplicates are prevented by the existing reconciliation; DIGARTA does not promise exactly-once delivery beyond what Paperless-ngx allows.

## Threat model (additions)

| Threat | Control |
|---|---|
| A client claims another API key or edits the key reference | The key comes only from the authentication; rules may only reference the owner's own active keys (`unknown_api_key`); IDOR tests |
| API key secret leaks | Only the internal ID is stored in rules and documents; the UI shows name and prefix |
| Unauthorised lowering of the class, automatic AI, approval or export | `automation_allowed` checked at save and at execution; the class rule is fail-safe (strictest wins); ADR-0014 policy unchanged |
| Mass assignment or unknown actions | Strict models (`extra="forbid"`), fixed action list |
| A document's text influences its own class through a content condition | **Accepted residual risk (PO decision 2026-12-07):** content conditions may also lower the class. Mitigations: only with the admin's permission, a warning in the editor, the strictest matching class wins, every change is audited with the rule IDs |
| Endless or repeated processing | One run per document (unique constraint); state checks under row locks; a manual retry never restarts the automation; automations act only on new uploads |
| Automatic approval of a poor suggestion | Strict criteria (no dropped fields, no conflicts, correspondent and type set, IDs valid), never AI confidence |
| Automatic export without approval, or approval implying export | Separate switches; export only from `APPROVED` with a valid approval, checked by the normal export path |
| Rules of another user | Owner in every query; foreign IDs answer 404 |

## Consequences

- Migration 0029: `users.automation_allowed`, `documents.api_key_id`, `automation_rules`, `automation_runs`.
- Installations without automation rules behave exactly as before; the upload path adds a single query.
