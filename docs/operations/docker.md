# Running DIGARTA with Docker Compose

DIGARTA runs as exactly three containers (ADR-0006):

| Service | Image | Purpose |
|---|---|---|
| `db` | `pgvector/pgvector` (PostgreSQL 18, pinned by digest) | data and job queue |
| `app` | `ghcr.io/brainx9/digarta` | API (later also the web UI); applies database migrations at start-up |
| `worker` | `ghcr.io/brainx9/digarta` (same image, command `worker`) | background jobs incl. OCR |

TLS is terminated by your reverse proxy (for example the Synology reverse proxy); DIGARTA itself speaks plain HTTP on the published port. PostgreSQL is never published.

## Production

1. Put `compose.yaml` and a `.env` file (from `.env.example`) into one directory.
2. Set `DIGARTA_DB_PASSWORD` to a URL-safe random value: `openssl rand -hex 24`.
   Set `DIGARTA_VERSION` to the release you want to run, for example `0.3.0` (recommended), or leave it unset for `latest`, the newest stable release (since 0.3.0). Releases: <https://github.com/BrainX9/digarta/releases>. To verify the image, see [docs/releasing.md](../releasing.md#verifying-an-image).
3. Create the master key for stored Paperless-ngx tokens (ADR-0005). It is a Docker secret, separate from the database:

   ```sh
   mkdir -m 700 secrets
   docker run --rm ghcr.io/brainx9/digarta:<version> generate-key > secrets/digarta.key
   chmod 444 secrets/digarta.key   # the containers run as UID 10001 and must read it
   ```

   The `secrets/` directory keeps other users on the host out; inside the containers the file is mounted read-only at `/run/secrets/digarta_key`. To keep it elsewhere, set `DIGARTA_SECRET_KEY_PATH` in `.env`. **Back the key up separately from the database:** a database backup alone cannot decrypt the tokens, and without the key every user has to enter their token again. Compose does not start without the file.
4. Start the stack:

   ```sh
   docker compose up -d
   docker compose ps          # all three services become "healthy"
   ```

5. Create the first administrator. There is no default account and no default password:

   ```sh
   docker compose exec app digarta create-user --username <name> --admin
   ```

6. Point your reverse proxy at `http://<host>:${DIGARTA_PORT}` (default 8030). Add the proxy's network to `DIGARTA_TRUSTED_PROXIES`, so client IPs for login throttling come from `X-Forwarded-For`.

Backup and restore: see [backup.md](backup.md) (ADR-0012). On a Synology NAS: see [synology.md](synology.md). To store the database and documents in folders instead of volumes, set `DIGARTA_DB_DIR` and `DIGARTA_DATA_DIR` in `.env`.

### Connecting AI providers

Admins add AI providers on the *AI providers* page. A local Ollama in the home network needs the same allowlist entry as Paperless-ngx, for example `DIGARTA_OUTBOUND_ALLOWED_PRIVATE=paperless,ollama`. Its address is `http://ollama:11434`. OpenAI-compatible providers on the internet need HTTPS and are always treated as external, because document text leaves your network. Models with image input can also recognise scanned pages; see [OCR models](../guides/ocr-models.md).

### Connecting Paperless-ngx

Admins add Paperless-ngx instances on the *Paperless* page; every user then stores their own API token there (ADR-0011). DIGARTA needs Paperless-ngx 3.0 or newer.

DIGARTA connects to public addresses over HTTPS only, and it never connects to private network addresses unless you allow them. This protects your network if an account is misused (SSRF). Paperless-ngx usually runs in the home network, so allow it in `.env` and restart the stack:

```sh
# Docker service name, if Paperless-ngx runs in a network the DIGARTA containers can reach:
DIGARTA_OUTBOUND_ALLOWED_PRIVATE=paperless
# or a single address, or a whole network (comma-separated, no spaces needed):
DIGARTA_OUTBOUND_ALLOWED_PRIVATE=192.168.1.20,192.168.1.0/24
```

- A host name allows the private addresses that exactly this name resolves to. An IP address or network allows matching addresses, whatever name is used.
- Loopback (`localhost`, `127.0.0.1`), link-local and cloud metadata addresses are always blocked, even when listed. Use the NAS address or the service name instead of `localhost`.
- Plain HTTP is accepted only for allowed private addresses. Certificates are always verified; self-signed certificates are not supported yet, so use HTTP inside the home network or a certificate your system trusts.
- Redirects are not followed: enter the final address of Paperless-ngx (including a path prefix if it runs below one).

### Volumes and file storage

| Volume | Mounted in | Content |
|---|---|---|
| `db` | `db` | PostgreSQL data |
| `data` | `app`, `worker` at `/data` | `originals/` (uploaded files, write-once, mode 0440), `derived/` (processing results), `tmp/` (in-flight writes) |

The database and `data` belong together: back them up at the same time, and restore them together. A named volume gets the right owner automatically. If you use a bind mount instead (for example a folder on a Synology share), the folder must be writable by UID/GID 10001 before the first start, for example `sudo chown 10001:10001 <folder> && sudo chmod 750 <folder>`. Otherwise `app` and `worker` stop with the message "data directory /data is not writable". The folder must be on a local filesystem that supports hard links (ext4 and btrfs do; network shares such as SMB or NFS are not supported).

Uploads are refused when less than `DIGARTA_STORAGE_MIN_FREE_MB` (default 1024) is free on the volume, so a full disk never stops PostgreSQL.

### Updating

Back up first (see M7), set the new `DIGARTA_VERSION` in `.env`, then:

```sh
docker compose pull
docker compose up -d       # app applies new migrations before it reports healthy
```

To run migrations manually instead (not recommended), set `DIGARTA_AUTO_MIGRATE=false` in `.env` and run `docker compose run --rm --entrypoint alembic app upgrade head` before starting the stack.

## Development

```sh
export DIGARTA_DB_PASSWORD=$(openssl rand -hex 24)   # or use a .env file
export DIGARTA_VERSION=dev   # required by compose.yaml; the dev override builds digarta:dev anyway
mkdir -m 700 -p secrets && (cd backend && uv run digarta generate-key) > secrets/digarta.key
chmod 444 secrets/digarta.key   # once; `secrets/` is ignored by Git and Docker builds
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
```

The dev override builds the image locally (`digarta:dev`), publishes the app on `127.0.0.1:8030` only, enables the API docs at `/docs`, allows cookies over plain HTTP and logs at `DEBUG` level. `docker compose -f compose.yaml -f compose.dev.yaml down -v` removes the stack including the database and data volumes.

The Compose project name `digarta` isolates networks (`digarta_default`) and volumes (`digarta_db`, `digarta_data`) from other projects on the same host.

## Hardening

All three containers run with:

- a non-root user (`app` and `worker`: UID 10001; `db`: `postgres`, UID 999);
- a read-only root filesystem; only `/tmp` (and `/var/run/postgresql` for `db`) are writable tmpfs mounts, plus the `db` and `data` volumes;
- `cap_drop: [ALL]` and `no-new-privileges`;
- memory, CPU and PID limits, health checks, `restart: unless-stopped`, log rotation (3 × 10 MB).

The image contains Tesseract (German and English) but no Ghostscript, unpaper or pngquant, and no pip. It is built from digest-pinned base images, and `apt-get upgrade` is applied at build time for Debian security fixes.

| Limit | `db` | `app` | `worker` |
|---|---|---|---|
| Memory | 512 MB | 384 MB | 1 GB (reserve for OCR) |
| CPUs | 1.0 | 1.0 | 1.5 |
| PIDs | 200 | 100 | 200 |

## Health checks and failure behaviour

- `app`: `digarta healthcheck app` calls `/healthz` (liveness). `/readyz` additionally checks the database and that the data directory is writable.
- `worker`: `digarta healthcheck worker` requires a database connection and a worker heartbeat younger than 60 s.
- `db`: `pg_isready`.

If the database becomes unavailable, `app` stays up and `/readyz` returns 503. The `worker` exits after about 30 s and is restarted by Docker. In a test on 2026-12-01, all services were healthy again 13 s after the database came back.
