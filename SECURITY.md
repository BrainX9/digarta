# Security

Security and privacy are mandatory requirements of DIGARTA, not later additions.

## Reporting a vulnerability

Please do **not** open a public issue. Use GitHub's private vulnerability reporting for this repository ("Security" tab → "Report a vulnerability"). You will receive an acknowledgement as soon as possible.

## Supported versions

Until version 1.0 only the latest release receives security fixes.

## Threat model (summary)

Assets: original documents and their content, extracted text, metadata, user credentials, API keys, Paperless and AI provider credentials, the encryption key.

| Threat (STRIDE) | Examples | Main controls |
|---|---|---|
| Spoofing | Stolen session or API key | Argon2id password hashing, secure session cookies, hashed and revocable API keys, login rate limiting, audit log |
| Tampering | Manipulated upload, altered metadata after approval | Content validation, write-once originals, approval bound to document hash and metadata revision |
| Repudiation | Disputed export | Audit log for approvals, exports, admin actions |
| Information disclosure | IDOR, admin reading private documents, document text sent to external AI unnoticed, secrets in logs | Object-level authorisation on every access, no implicit admin access, visible local/external labelling, admin kill switch for external providers, data-minimising logs |
| Denial of service | PDF bombs, huge uploads, OCR exhaustion | Size and page limits, OCR timeouts and resource limits, job concurrency limits, rate limiting |
| Elevation of privilege | Prompt injection in document text, malicious files exploiting OCR tools | AI output only as schema-validated suggestions, no tool calls, OCR in a restricted subprocess in a non-root, read-only container |

## Controls by topic

- **Access control / IDOR:** every query is scoped to the acting user; cross-user tests are mandatory for every endpoint.
- **Injection:** SQLAlchemy with bound parameters only; no shell invocation with user-controlled strings (subprocess with argument lists).
- **XSS:** React escaping, strict Content Security Policy, sanitised e-mail HTML, PDF preview without script execution.
- **CSRF:** SameSite cookies plus double-submit CSRF token for all state-changing session requests; API-key requests are not cookie-authenticated.
- **SSRF:** outbound targets (AI providers, Paperless) validated against an admin allowlist after DNS resolution; private address ranges only when explicitly allowed; no redirects followed.
- **Path traversal / uploads:** server-generated UUID paths, magic-byte checks, size and page limits, encrypted or malformed PDFs handled safely.
- **Prompt injection:** document text is passed as clearly delimited data; the model has no tools; output must match a JSON schema and known Paperless IDs; approval and export are never triggered by AI output.
- **Secrets:** API keys hashed; external credentials encrypted at rest; the encryption key is provided as a separate file/secret, never stored in the database or the repository.
- **Sessions:** `HttpOnly`, `Secure`, `SameSite=Lax`, rotation on login, idle and absolute timeouts.
- **Rate limiting:** login, upload and AI endpoints.
- **Dependencies and containers:** lockfiles, automated updates, pip-audit, pnpm audit, Trivy; images run as non-root with minimal capabilities.
- **Privacy with external AI:** explicit per-document model choice, visible labelling, global admin switch, audit entry for every external call.
- **Audit logging:** security-relevant events without document content.
- **Backup and recovery:** documented and tested before version 1.0.

## Repository hygiene

No secrets, `.env` files, production credentials, real or personal documents in the repository. Gitleaks runs in pre-commit and CI. Test fixtures are synthetic.
