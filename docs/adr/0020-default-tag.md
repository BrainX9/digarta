# ADR-0020: Default tag per Paperless-ngx instance

- Status: accepted (0.7.0 sprint 2b)
- Date: 2026-12-07
- Version: 0.7.0

## Context

Admins want every document DIGARTA transfers to carry one tag (for example "DIGARTA"), so it can be found and handled in Paperless-ngx. If the tag does not exist yet, it should be created.

Paperless-ngx tags can belong to an owner and be invisible to other users, and DIGARTA talks to Paperless-ngx only with each user's own token (ADR-0011).

## Decision

Decided by the Product Owner on 2026-12-07.

1. **Per instance:** admins switch the default tag on and set its name per Paperless-ngx instance (`paperless_instances.default_tag_enabled`, `default_tag_name`; *Administration → Paperless-ngx instances*). Every change is audited (`paperless_instance.default_tag`). Saving the name creates nothing.

2. **Right before every export** (manual, automatic, retries), in `ExportRunner` and with the exporting user's token, DIGARTA looks up `GET /api/tags/?name__iexact=<name>`; case does not matter.
   - **Exactly one** tag of that name: it is used.
   - **None:** it is created once with `owner: null` (visible to every user) and `matching_algorithm: 0`. Without `matching_algorithm: 0`, Paperless-ngx would assign it automatically to other documents.
   - Creation is serialised per instance and name with a PostgreSQL advisory lock, and the lookup is repeated after the lock, so parallel exports create one tag.
   - **Several:** error `default_tag_ambiguous`; DIGARTA never guesses.

3. **The tag is added** to the tags of the approved revision (union, no duplicate); no other metadata changes. A deleted or renamed tag is found or created again by name at the next export.

4. **Failures stop the export before anything is uploaded**: no export attempt is recorded and the document is `FAILED`. The codes are `default_tag_forbidden` (missing and may not be created), `default_tag_ambiguous`, `default_tag_invalid`, or the usual Paperless-ngx codes when it is not reachable.
   - All of them can be retried. The retry goes through the reconciliation as for every export failure: it finds nothing uploaded, returns the document to "approved", and the export starts again.
   - Without a configured default tag nothing changes.

## Consequences

- Migration 0030.
- One extra request to Paperless-ngx per export (two when the tag has to be created).
- A document Paperless-ngx already had (duplicate, `already_present`) does not get the tag added afterwards; DIGARTA does not change existing documents on export.
