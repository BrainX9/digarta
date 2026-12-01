# ADR-0005: Encryption of external credentials

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

Paperless tokens and external AI provider keys must be stored encrypted; the key must be managed separately from the data.

## Decision

- Encrypt credentials with an authenticated encryption scheme (e.g. AES-256-GCM or Fernet via the `cryptography` library; final choice in M1) with a key ID stored alongside each ciphertext to allow rotation.
- The master key is provided to `app` and `worker` as a file (Docker secret or bind-mounted file outside the database volume), never via the database and never in the repository.
- Secrets are never returned by the API after saving (write-only fields), never logged, and excluded from exports.
- Database backups alone cannot decrypt credentials; the key needs its own backup.

## Consequences

- Losing the key means re-entering credentials (documented in operations).
- Key rotation procedure required (M7).

## Alternatives considered

- Plain environment variables per credential: does not scale to per-user tokens.
- External secret manager: too heavy for a single NAS.
