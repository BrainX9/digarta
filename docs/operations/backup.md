# Backup and recovery

Decided in [ADR-0012](../adr/0012-backup-and-recovery.md) (#37). Synology examples use the folder `/volume1/docker/digarta`; adapt the path to your setup.

## What belongs to a backup

| Item | Where | How |
|---|---|---|
| Configuration | `compose.yaml`, `.env` | Hyper Backup |
| Database | `db/` (PostgreSQL files) | Hyper Backup, **only while the stack is stopped** |
| Documents | `data/` (originals and derived files) | Hyper Backup, together with `db/` |
| Encryption key | `secrets/digarta.key` | **Separately, by hand** (not in Hyper Backup) |

- `db/` and `data/` belong together. Always back them up at the same time and restore them together.
- Paperless-ngx and AI providers are separate systems with their own backups.

### Bind mounts

Hyper Backup only sees folders, not Docker's named volumes. Store `db/` and `data/` as bind mounts in the DIGARTA folder: `DIGARTA_DB_DIR` and `DIGARTA_DATA_DIR` in `.env`, added in #38/#39.

- Both folders must be on a local filesystem (ext4 or btrfs).
- Owners: `db/` belongs to UID 999 (PostgreSQL), `data/` to UID 10001 (app and worker). See [docker.md](docker.md).

## Nightly backup on a Synology NAS

PostgreSQL files must not be copied while the database runs. Use three scheduled times, with generous gaps:

1. **DSM Task Scheduler**, user-defined script as `root`, for example 02:50:
   ```sh
   cd /volume1/docker/digarta && docker compose stop
   ```
2. **Hyper Backup task** for the folder `/volume1/docker/digarta`, for example at 03:00:
   - exclude `secrets/`;
   - target outside the NAS (USB disk, another NAS or cloud), client-side encryption on;
   - keep versions for at least 30 days.
3. **DSM Task Scheduler**, for example 04:00, late enough for Hyper Backup to have finished:
   ```sh
   cd /volume1/docker/digarta && docker compose start
   ```

DIGARTA is unavailable between steps 1 and 3. Queued jobs continue after the start; uploads by app or e-mail have to wait.

If Hyper Backup is still running at step 3, that backup may be inconsistent. Check how long the task takes and keep the gap well above it. The restore test below also checks this.

## The encryption key

`secrets/digarta.key` decrypts the stored Paperless-ngx tokens and AI provider keys (ADR-0005).

- Store a copy **once** after `digarta generate-key`, and again after every key rotation, for example in a password manager or on a USB stick in a safe place.
- **Never** put it into the same backup target as the data: whoever holds both can read every token.
- Without the key a restore still gives all documents, revisions and the audit log. Every user then enters their Paperless-ngx token again, and the admin enters the AI provider keys again.

### Rotating the key

Rotate the key if it may have been exposed, or as a routine. `digarta rotate-key` re-encrypts every stored token and AI key with the new key in a single transaction. If any secret can be read with neither key, nothing is changed. A repeated run is harmless.

1. Make a backup (stop, Hyper Backup, start; or wait for the nightly one).
2. Create the new key next to the old one:
   ```sh
   cd /volume1/docker/digarta
   sudo docker compose exec -T app digarta generate-key | sudo tee secrets/digarta.key.new > /dev/null
   sudo chmod 444 secrets/digarta.key.new
   ```
3. Re-encrypt (the running stack keeps using the old key until step 4):
   ```sh
   sudo docker compose run --rm --no-deps -v ./secrets/digarta.key.new:/run/new.key:ro app \
     rotate-key --new-key-file /run/new.key
   ```
4. Switch to the new key:
   ```sh
   sudo docker compose stop
   sudo mv secrets/digarta.key secrets/digarta.key.old && sudo mv secrets/digarta.key.new secrets/digarta.key
   sudo docker compose start
   ```
5. Back up the **new** key separately. Then delete `secrets/digarta.key.old` (`sudo shred -u`).

Rotation is audited as `secret_key.rotate`.

## Restore

1. Stop DIGARTA if it runs: `docker compose stop` (or start with an empty folder on a new NAS).
2. Restore the DIGARTA folder with Hyper Backup, `db/` and `data/` from the **same** version.
3. Put the key back to `secrets/digarta.key` (mode `0444`, readable for UID 10001).
4. Check the owners: `db/` 999, `data/` 10001.
5. `docker compose up -d`. The app applies pending migrations itself.
6. Check the result with the checklist below.

Exports that were unfinished at backup time show up as "Checking transfer status"; DIGARTA checks them against Paperless-ngx before any new upload (#29).

## Restore test (every six months)

Test in an **isolated stack**, never over production:
- a copy of the folder elsewhere;
- its own Compose project name (`docker compose -p digarta-restoretest`) and its own port in `.env`;
- no e-mail intake while testing.

Checklist:

- [ ] The stack starts; `app` and `worker` are healthy.
- [ ] Sign in with an existing account.
- [ ] The document list shows the documents of the backup date.
- [ ] The preview of an original file opens (files and database match).
- [ ] The Paperless page shows the connection as working (the key decrypts the token).
- [ ] The AI provider page shows the providers; "Fetch models" works if the provider is reachable.
- [ ] The audit log contains entries up to the backup date.
- [ ] Afterwards: `docker compose -p digarta-restoretest down -v` and delete the copy.

Record the date and the result privately, not in this repository.
