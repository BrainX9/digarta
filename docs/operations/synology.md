# DIGARTA on a Synology NAS

Installation and updates on an x86_64 Synology with DSM 7.2 or newer and Container Manager (#38). The general description of the stack is in [docker.md](docker.md), backup and restore in [backup.md](backup.md).

All paths are examples: the DIGARTA folder is `/volume1/docker/digarta`. Commands run in an SSH session as an administrator; Docker on DSM needs `sudo`.

## Prerequisites

- An **x86_64** Synology (the images are built for amd64 and arm64).
- **Container Manager** installed (Package Center); it brings Docker and `docker compose`.
- **SSH** enabled (Control Panel → Terminal & SNMP), for the setup only.
- DSM's kernel supports neither CPU nor process-count limits for containers; `compose.yaml` therefore sets only memory limits.
- A volume with ext4 or btrfs for the DIGARTA folder. Network shares (SMB/NFS) are not supported for `db/` and `data/`.
- Memory: DIGARTA needs about 250 MB idle and well under 1 GB during OCR (see [resources.md](resources.md)). Paperless-ngx and AI models are separate.

## Installation

1. **Create the folder** with the files of the release you want to run (here `0.1.0`; releases: <https://github.com/BrainX9/digarta/releases>):

   ```sh
   sudo mkdir -p /volume1/docker/digarta && cd /volume1/docker/digarta
   VERSION=0.1.0
   sudo curl -fsSLO "https://raw.githubusercontent.com/BrainX9/digarta/v$VERSION/compose.yaml"
   sudo curl -fsSL -o .env "https://raw.githubusercontent.com/BrainX9/digarta/v$VERSION/.env.example"
   sudo chmod 600 .env
   ```

2. **Folders for the database and the documents** as bind mounts, so Hyper Backup sees them (ADR-0012):

   ```sh
   sudo mkdir db data
   sudo chown 999:999 db        # PostgreSQL in the db container
   sudo chown 10001:10001 data  # app and worker
   sudo chmod 700 db && sudo chmod 750 data
   ```

3. **Create the encryption key** and back it up **right away and separately** (password manager or USB stick, not in Hyper Backup; see [backup.md](backup.md#the-encryption-key)):

   ```sh
   sudo mkdir -m 700 secrets
   sudo docker run --rm ghcr.io/brainx9/digarta:$VERSION generate-key | sudo tee secrets/digarta.key > /dev/null
   sudo chmod 444 secrets/digarta.key
   ```

4. **Fill in `.env`** (`sudo vi .env`), at least:

   | Setting | Example | Note |
   |---|---|---|
   | `DIGARTA_VERSION` | `0.3.0` | the release (recommended); unset or `latest` = newest stable release |
   | `DIGARTA_DB_PASSWORD` | output of `openssl rand -hex 24` | |
   | `DIGARTA_PORT` | `8030` | choose a free port on the NAS |
   | `DIGARTA_DB_DIR` | `./db` | bind mount from step 2 |
   | `DIGARTA_DATA_DIR` | `./data` | bind mount from step 2 |
   | `DIGARTA_TRUSTED_PROXIES` | `["172.17.0.0/16"]` | network the reverse proxy connects from; see below |
   | `DIGARTA_OUTBOUND_ALLOWED_PRIVATE` | `192.168.1.20` | address of Paperless-ngx (and Ollama) in your home network |

   DIGARTA only connects to private addresses listed in `DIGARTA_OUTBOUND_ALLOWED_PRIVATE` (ADR-0011). If Paperless-ngx runs on the same NAS, use the NAS's LAN address and the port Paperless-ngx publishes. Loopback addresses are always blocked.

5. **Start** and wait until all three services are healthy:

   ```sh
   sudo docker compose up -d
   sudo docker compose ps
   ```

6. **Create the first administrator** (there is no default account):

   ```sh
   sudo docker compose exec app digarta create-user --username <name> --admin
   ```

## Reverse proxy and HTTPS

DIGARTA speaks plain HTTP on `DIGARTA_PORT`; HTTPS comes from the DSM reverse proxy.

1. **Create a rule:** Control Panel → Login Portal → Advanced → Reverse Proxy → Create.
   - Source: HTTPS, your host name (for example `digarta.example.org`), port 443.
   - Destination: HTTP, `localhost`, `DIGARTA_PORT`.
2. **Certificate:** Control Panel → Security → Certificate; assign it to the rule.
3. **Trusted proxies:** set `DIGARTA_TRUSTED_PROXIES` to the network the proxy connects from, so login throttling sees the real client address. If unsure, check `docker compose logs app` for the client address of a request.
4. **Streaming chat answers:** DIGARTA sends `X-Accel-Buffering: no`, so the DSM proxy (nginx) passes them through without buffering. No setting is needed.

Cookies are `Secure` in production, so DIGARTA must be used through HTTPS.

## Nightly backup

Set up the three scheduled steps (stop, Hyper Backup, start) as described in [backup.md](backup.md#nightly-backup-on-a-synology-nas). Exclude `secrets/` from the Hyper Backup task.

## Updating

1. Read the release notes (CHANGELOG) of the new version.
2. **Make a backup**, or check that last night's backup succeeded. Database migrations cannot be undone; the way back is the backup.
3. Replace `compose.yaml` with the one of the new release and compare `.env` with the new `.env.example`:

   ```sh
   cd /volume1/docker/digarta
   VERSION=0.2.0
   sudo curl -fsSLO "https://raw.githubusercontent.com/BrainX9/digarta/v$VERSION/compose.yaml"
   sudo curl -fsSL "https://raw.githubusercontent.com/BrainX9/digarta/v$VERSION/.env.example" | diff .env - || true
   ```

4. Set `DIGARTA_VERSION` in `.env`, then:

   ```sh
   sudo docker compose pull
   sudo docker compose up -d
   sudo docker compose ps
   ```

   The app applies the migrations at start-up. Queued jobs continue.

## Troubleshooting

| Symptom | Check |
|---|---|
| `app` or `worker` restarts with "data directory /data is not writable" | `data/` must belong to 10001:10001 and be on a local volume |
| `db` does not start | `db/` must belong to 999:999; `sudo docker compose logs db` |
| Compose refuses to start because of the secret | `secrets/digarta.key` missing or not readable (`chmod 444`) |
| Paperless-ngx or Ollama "target blocked" | Add its host name or LAN address to `DIGARTA_OUTBOUND_ALLOWED_PRIVATE` (exactly one such line in `.env`), run `sudo docker compose up -d`, and check with `sudo docker compose exec app printenv DIGARTA_OUTBOUND_ALLOWED_PRIVATE` |
| "data directory /data is not writable" with the named volume | `sudo docker run --rm --user 0 --entrypoint chown -v digarta_data:/data ghcr.io/brainx9/digarta:<version> -R 10001:10001 /data` |
| Signed out right after signing in; every page "could not be loaded" | DIGARTA is opened over plain HTTP. Session cookies are `Secure`; use the HTTPS address of the reverse proxy |
| `bind source path does not exist: …/secrets/digarta.key` | Create the key (installation step 3) |
| Only 25 (or fewer) correspondents, types or tags | Paperless-ngx shows each user only the objects they own or may view. Connect with the token of the user who sees everything, or grant the token's user view permissions in Paperless-ngx, then press "Refresh". Check with `curl -H "Authorization: Token …" "https://<paperless>/api/correspondents/?page_size=100"`: `count` is what this token can see |
| Error "page parameters do not arrive" | A proxy in front of Paperless-ngx drops the query string: fix the proxy rule, or connect DIGARTA to Paperless-ngx directly (LAN address and port, allowed in `DIGARTA_OUTBOUND_ALLOWED_PRIVATE`) |
| Login works over HTTP but not through the proxy | Use HTTPS; check `DIGARTA_TRUSTED_PROXIES` |

Logs: `sudo docker compose logs --tail 100 app worker`. Health: `sudo docker compose ps`.
