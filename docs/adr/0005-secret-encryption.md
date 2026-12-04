# ADR-0005: Encryption of external credentials

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

Paperless tokens and external AI provider keys must be stored encrypted; the key must be managed separately from the data.

## Decision

- Encrypt credentials with an authenticated encryption scheme (AES-256-GCM via the `cryptography` library, see Implementation) with a key ID stored alongside each ciphertext to allow rotation.
- The master key is provided to `app` and `worker` as a file (Docker secret or bind-mounted file outside the database volume), never via the database and never in the repository.
- Secrets are never returned by the API after saving (write-only fields), never logged, and excluded from exports.
- Database backups alone cannot decrypt credentials; the key needs its own backup.

### Implementation (#26)

- **Scheme:** AES-256-GCM from `cryptography` with a random 96-bit nonce per value, stored as nonce followed by ciphertext. The associated data binds each value to its row (for Paperless-ngx tokens: user and instance), so a ciphertext copied into another row cannot be decrypted.
- **Key:** 32 random bytes, Base64-encoded, in the file named by `DIGARTA_SECRET_KEY_FILE`; `digarta generate-key` creates one. Compose mounts it as the Docker secret `digarta_key` from `./secrets/digarta.key` (configurable with `DIGARTA_SECRET_KEY_PATH`).
- **Key ID:** the first 8 hex characters of the key's SHA-256, stored with every ciphertext. A value with another key ID is reported as unreadable (`token_unreadable`) and has to be entered again; rotation follows in M7.
- **Without a key:** DIGARTA runs, but tokens cannot be stored or used (`encryption_unavailable`). A configured key file that cannot be read or is malformed stops `digarta serve` and `digarta worker`.

## Consequences

- Losing the key means re-entering credentials (documented in operations).
- Key rotation procedure required (M7).

## Alternatives considered

- Plain environment variables per credential: does not scale to per-user tokens.
- External secret manager: too heavy for a single NAS.

## Key rotation (2026-12-03, #39)

`digarta rotate-key --new-key-file <file>` re-encrypts all Paperless-ngx tokens and AI provider keys with a new key in one transaction (same associated data, new `key_id`). The procedure is in [docs/operations/backup.md](../operations/backup.md#rotating-the-key).
