# ADR-0012: Backup and recovery

- Status: accepted (Product Owner, 2026-12-03)
- Date: 2026-12-03
- Deciders: Product Owner

## Context

NFR-09 requires a documented backup and a tested restore. DIGARTA keeps its state in two places that belong together:

- **PostgreSQL:** users, documents, revisions, approvals, chat, audit log and job queue;
- **the `data` directory:** original files and derived files (#16).

Paperless-ngx tokens and AI provider keys in the database are encrypted with a key that lives outside the database (ADR-0005). The production target is a Synology NAS with Docker Compose (FR-53), where Hyper Backup is the usual backup tool.

## Decision

Decided by the Product Owner in #37:

1. **Hyper Backup only.** DIGARTA ships no backup script and does not back itself up.
   - Hyper Backup saves the whole DIGARTA folder: `compose.yaml`, `.env`, `db/` and `data/`.
   - This requires bind mounts instead of named volumes; `compose.yaml` gets `DIGARTA_DB_DIR` and `DIGARTA_DATA_DIR` for that (#38/#39). Without them, named volumes stay the default.
2. **A cold backup.** PostgreSQL files must not be copied while the database runs.
   - A DSM scheduled task stops the stack shortly before the Hyper Backup task and starts it again afterwards.
   - `db/` and `data/` are always backed up and restored together.
3. **The encryption key is backed up separately and by hand.**
   - `secrets/digarta.key` is excluded from the Hyper Backup task.
   - It is stored once after `digarta generate-key`, for example in a password manager or on a USB stick, and again after every key rotation.
   - It is never stored in the same backup target as the data.
4. **The restore is tested by hand every six months**, following the checklist in [docs/operations/backup.md](../operations/backup.md). It runs in an isolated stack and never over production. No CI job.

## Consequences

- Nothing to build or maintain in DIGARTA; the NAS's own tool handles versions, retention, encryption and off-site targets.
- **Downtime:** DIGARTA is unavailable for some minutes during the nightly backup.
  - Queued jobs survive the stop (NFR-04).
  - Uploads by app or e-mail have to wait.
- **Risk:** the stop, the Hyper Backup run and the start are separate scheduled times.
  - If the start comes before Hyper Backup has finished, that backup may be inconsistent.
  - Generous gaps and the regular restore test mitigate this.
  - If it becomes a problem, a `pg_dump` before the backup (which allows a running stack) is the documented fallback; changing to it needs a new decision.
- **Without the key**, a restore still gives all documents, revisions and the audit log. Every user has to enter their Paperless-ngx token again, and the admin has to enter the AI provider keys again.
- Paperless-ngx and AI providers are separate systems with their own backups.

## Alternatives considered

- **A backup script** (`pg_dump` plus an archive of `data`) started by a scheduled task: no downtime, but one more piece to maintain.
- **Backups built into DIGARTA** (worker writes dumps on a schedule): the most comfortable, but more code and `pg_dump` in the image.
- **Key encrypted inside the backup:** more convenient, but the backup plus one password would open everything.
- **An automatic restore test in CI:** more assurance, but the PO prefers a manual test on real hardware.
