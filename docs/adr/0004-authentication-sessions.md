# ADR-0004: Session-based authentication, API keys and OIDC readiness

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

Users sign in via the web UI; automations (Apple Shortcuts) upload with a personal key. OpenID Connect and Synology SSO follow later.

## Decision

- Web: server-side sessions stored in PostgreSQL, opaque session ID in a cookie (`HttpOnly`, `Secure`, `SameSite=Lax`), rotation on login, idle and absolute timeout. CSRF double-submit token for state-changing requests. Passwords hashed with Argon2id.
- API keys: random high-entropy secret with a public prefix; only a hash is stored (prefix lookup + constant-time comparison); scope `upload`; revocable; last-used timestamp; shown once.
- Authentication is behind an interface so an OIDC provider can be added without changing authorisation logic. Roles: `user`, `admin`; admins have no implicit document access.
- Rate limiting on login and upload.

## Amendment (2026-12-01, #6)

Roles are stored as a column `users.role` (`user`, `admin`, enforced by a CHECK constraint) instead of a separate roles table, as approved by the Product Owner. A roles or permissions table can be added by migration if finer-grained permissions are ever needed.

## Amendment (2026-12-02, #13)

API key details, as approved by the Product Owner:

- Format `dgk_<prefix>_<secret>`: a 12-character random base32 prefix (public, unique, used for lookup, display and audit) and a 256-bit secret. The stored value is the SHA-256 of the full key; Argon2 is not needed for 256 bits of entropy.
- Expiry is chosen at creation: 30, 90 or 365 days, or none (default 365 days). Revocation sets `revoked_at` and keeps the row; revoked and expired keys stay visible for 30 days.
- At most 25 active keys per user (configurable).
- Secure default: the session dependency never accepts API keys. An endpoint accepts Bearer keys only through `require_scope(scope)`; sessions hold every scope. A present `Authorization` header is authoritative (no fallback to the cookie).
- Key management requires a web session with CSRF. Admins cannot see or revoke other users' keys until user management exists.

## Consequences

- No JWTs in the browser, simple revocation.
- Same-origin deployment required (frontend served by the app).

## Alternatives considered

- JWT access/refresh tokens: harder revocation, no benefit for a same-origin SPA.
