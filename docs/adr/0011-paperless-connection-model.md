# ADR-0011: Paperless-ngx connection model

- Status: accepted (Product Owner, 2026-12-02)
- Date: 2026-12-02
- Deciders: Product Owner

## Context

DIGARTA transfers documents to one or more Paperless-ngx instances (FR-41, ADR-0007). A Paperless-ngx API token carries the permissions of the Paperless user it belongs to. Whose token DIGARTA uses therefore decides:

- who owns an exported document in Paperless-ngx;
- which correspondents, document types, tags and custom fields DIGARTA can see and suggest.

Paperless-ngx usually runs on the home network, often without TLS, for example at a private IP address or a Docker service name. The SSRF protection (SECURITY.md) blocks private addresses by default, so they need an explicit, safe way to be allowed (#25).

## Decision

### Instances and connections

- **Instances:** only admins create, change and remove Paperless-ngx instances (name and base URL). There can be several. Users cannot enter their own URLs.
- **Connections:** every user stores their own API token for each instance they use.
  - The token is encrypted at rest (ADR-0005), write-only in the API and never logged.
  - Admins see neither the tokens nor other users' documents.
  - When a token is saved, DIGARTA checks it with a read-only request to the instance.
- **Ownership and permissions:** an export belongs, in Paperless-ngx, to the user whose token was used, and that user's Paperless permissions apply.
- **Metadata cache (#27):** kept per connection, that is per user and instance, because different users can see different metadata. AI suggestions (M5) may only use IDs from the requesting user's connection.

### Outbound targets (SSRF)

These rules apply to every outbound HTTP request: Paperless-ngx now, AI providers in M5.

- **Allowlist:** private and internal addresses are allowed only through an environment variable. `DIGARTA_OUTBOUND_ALLOWED_PRIVATE` is a comma-separated list of host names, IP addresses or CIDR networks. A host name allows the private addresses exactly that name resolves to; an IP address or network allows matching addresses.
  - Without an entry, every private or internal address is blocked. This includes Docker service names that resolve to private addresses.
  - The list cannot be changed through the UI. A change takes effect after a restart.
- **Resolution:** checks run after DNS resolution, on every resolved address. The connection goes to exactly the checked address, so DNS rebinding cannot swap it.
- **Always blocked, even when listed:** loopback, link-local addresses (including cloud metadata at `169.254.169.254`), unspecified, multicast and reserved addresses, also when embedded in IPv4-mapped or NAT64 IPv6 addresses.
- **Redirects:** never followed.
- **Transport:** public targets require HTTPS. Plain HTTP is accepted only for allowlisted private targets.

### Implementation (#26)

- **Minimum version:** Paperless-ngx 3.0 with API version 10 (`Accept: application/json; version=10`). Paperless-ngx 2.x answers 406 and is reported as `unsupported_version`; the version comes from the `X-Version` response header.
- **Token check:** `GET /api/profile/` with `Authorization: Token …` decides whether the token works (401: rejected) and supplies the version; it answers for every signed-in Paperless user, and nothing from its body is used (it repeats the token). The user name comes from `GET /api/ui_settings/` (`user.username`), which needs the "view UI settings" permission in Paperless-ngx; without it the connection works and the name stays unknown (verified with Paperless-ngx 3.5.1, #27).
- **Permissions per list:** a 403 on a metadata list means the user may not see that kind; it stays empty instead of failing the refresh.
- **Client:** `digarta.outbound` resolves and checks the target, then connects to exactly the checked address while the Host header and TLS SNI keep the original name, so certificates are verified against that name. Redirects are not followed, proxy environment variables are ignored, there is a connect timeout and an overall deadline (`DIGARTA_OUTBOUND_TIMEOUT_SECONDS`), and response bodies are limited (1 MB for the token check). Remote error texts are reduced to an error code.
- **Rate limit:** token checks count against a per-user limit (`DIGARTA_PAPERLESS_CHECK_RATE_LIMIT` per `DIGARTA_PAPERLESS_CHECK_RATE_WINDOW_MINUTES`), so tokens cannot be guessed through DIGARTA.
- **Limitation:** certificates must be trusted by the system's CA store; a custom CA bundle for self-signed certificates may follow later.

### Metadata cache (#27)

- **Content:** correspondents, document types, tags (color, inbox flag, parent) and custom fields (data type, select options) in `paperless_metadata`, one row per entry and connection. Paperless-ngx filters these lists by the token user's object permissions, so the cache holds exactly what that user may see.
- **Fetching:** the worker job `refresh_paperless_metadata` (queue `export`, one at a time per connection) reads `/api/correspondents/`, `/api/document_types/`, `/api/tags/` and `/api/custom_fields/` with `page` and `page_size=100`. DIGARTA builds the page URLs itself and never follows `next` links. At most 10 000 entries per kind; invalid entries are skipped. The new state replaces the old one in one transaction; on failure the old state stays and `metadata_error` gets a code. A result fetched with a token or URL that changed in the meantime is discarded.
- **Refresh:** after a token is saved, on request (`POST …/metadata/refresh`, counted against the token check limit) and by the periodic job `refresh_stale_paperless_metadata` (every 15 minutes) for caches older than `DIGARTA_PAPERLESS_METADATA_MAX_AGE_MINUTES` (default 360). Connections whose token was rejected or cannot be decrypted are skipped until the user saves a new token.
- **Invalidation:** a new token or a new instance URL empties the cache at once, because the new token may belong to another Paperless user or the URL to another server.
- Storage paths are not cached yet (not part of FR-40).

## Consequences

- Each user has to create a token in Paperless-ngx and enter it in DIGARTA once per instance. The UI must say when a connection is missing or its token is rejected.
- Metadata caches are duplicated per user. This is acceptable for the expected handful of users.
- Paperless-ngx keeps its own permission model; DIGARTA never widens a user's rights there.
- Admins configure network access in the deployment files (`.env`), next to the other bootstrap settings. The installation guide (M7) explains the allowlist.

## Alternatives considered

- **One shared service token:** simpler, but every export would belong to one Paperless user, and per-user permissions in Paperless-ngx would be lost.
- **Per instance choice between a shared and per-user tokens:** more flexible, but more code and tests without a current need.
- **Admin approval of private targets in the UI:** convenient, but a compromised admin session could then open internal network targets. A deployment setting is not reachable through the UI.
