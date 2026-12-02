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

- **Allowlist:** private and internal addresses are allowed only through an environment variable. Its working name is `DIGARTA_OUTBOUND_ALLOWED_PRIVATE`, a comma-separated list of host names, IP addresses or CIDR networks. #26 fixes the final name and format.
  - Without an entry, every private or internal address is blocked. This includes Docker service names that resolve to private addresses.
  - The list cannot be changed through the UI. A change takes effect after a restart.
- **Resolution:** checks run after DNS resolution, on every resolved address. The connection goes to exactly the checked address, so DNS rebinding cannot swap it.
- **Always blocked, even when listed:** loopback, link-local addresses (including cloud metadata at `169.254.169.254`), unspecified addresses and multicast.
- **Redirects:** never followed.
- **Transport:** public targets require HTTPS. Plain HTTP is accepted only for allowlisted private targets.

## Consequences

- Each user has to create a token in Paperless-ngx and enter it in DIGARTA once per instance. The UI must say when a connection is missing or its token is rejected.
- Metadata caches are duplicated per user. This is acceptable for the expected handful of users.
- Paperless-ngx keeps its own permission model; DIGARTA never widens a user's rights there.
- Admins configure network access in the deployment files (`.env`), next to the other bootstrap settings. The installation guide (M7) explains the allowlist.

## Alternatives considered

- **One shared service token:** simpler, but every export would belong to one Paperless user, and per-user permissions in Paperless-ngx would be lost.
- **Per instance choice between a shared and per-user tokens:** more flexible, but more code and tests without a current need.
- **Admin approval of private targets in the UI:** convenient, but a compromised admin session could then open internal network targets. A deployment setting is not reachable through the UI.
