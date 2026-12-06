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

Since M4 (Paperless-ngx export, AI providers, chat):

| Threat | Examples | Main controls |
|---|---|---|
| Information disclosure to AI providers | Document text sent to an external provider unnoticed | External providers labelled everywhere, kill switch checked again right before sending, every AI call audited without content (ADR-0008) |
| SSRF via configured URLs | Paperless-ngx or AI base URL pointing at internal services | Checked after DNS resolution, pinned connection, no redirects, private addresses only via allowlist, loopback and metadata addresses always blocked (ADR-0011) |
| Prompt injection in chat | Owner's chat combined with hostile document text | Same fence and schema as suggestions; chat answers are proposals only, applied by the owner; never approval or export (#35) |
| Tampering with history | Changing revisions or approvals afterwards | Append-only triggers; only the retention job may delete, in its own transaction (#40) |
| Loss or theft of the key | Backup stolen together with the key; key exposed | Key never in the data backup, separate manual backup, `digarta rotate-key` (ADR-0005, ADR-0012) |
| Over-retention | Personal documents kept forever | Content deleted after the retention period, minimal record only (FR-54) |

## Privacy classes (0.5.0, ADR-0014)

Documents and AI model connections have privacy classes 1 (green, strict) to 3 (red). A model receives document data only if its class is at most the document's class. Unclassified models receive nothing.

- The check runs on the server at the start and again right before every transfer, for both AI paths (suggestion and chat). It is never delegated to a model and never reads document content.
- Only the owner changes a document's class; lowering needs a confirmation and a browser session.
- Refusals and class changes are audited without content.
- The classes control future transfers only; data already sent cannot be called back.

The data flows, threat model and limits are in [ADR-0014](docs/adr/0014-privacy-classes.md).

## Security review 2026-12 (#41)

- **OWASP ZAP baseline:** passive scan of the built app, without signing in. The CI job "ZAP baseline" runs `scripts/checks.sh zap` and fails on any High finding.
  - Result: **no High, no Medium.**
  - Low: `Cross-Origin-Embedder-Policy` header missing (90004). Accepted: the app loads only same-origin resources and has a strict CSP; COEP would only matter for cross-origin isolation, which DIGARTA does not use.
  - Informational: cacheable static assets, "modern web application", a comment in the bundled JavaScript.
- **Open security issues:** none. The intermittently failing sandbox timeout test is a test timing problem (the process had already exited); it has no security impact and is put aside by the PO.
- **Scope:** the authenticated API is covered by the automated tests: object-level authorisation, CSRF, API keys, SSRF and the prompt-injection corpus. An authenticated active ZAP scan is not part of 1.0.

## Controls by topic

- **Access control / IDOR:** every query is scoped to the acting user; cross-user tests are mandatory for every endpoint.
- **Injection:** SQLAlchemy with bound parameters only; no shell invocation with user-controlled strings (subprocess with argument lists).
- **XSS:** React escaping, strict Content Security Policy, sanitised e-mail HTML, PDF preview without script execution.
- **CSRF:** `SameSite=Lax` cookies plus a per-session CSRF token. The token is delivered in a readable cookie, must be echoed in the `X-CSRF-Token` header on every state-changing session request (POST, PUT, PATCH, DELETE), and is compared in constant time against its stored hash. API-key requests are not cookie-authenticated.
- **SSRF:** outbound targets (AI providers, Paperless) are validated after DNS resolution, and the connection goes to the checked address. Private address ranges are allowed only through an allowlist in the environment (ADR-0011); loopback, link-local and metadata addresses are always blocked. Public targets require HTTPS, and redirects are never followed.
- **Path traversal / uploads:** server-generated UUID paths, magic-byte checks, size and page limits, encrypted or malformed PDFs handled safely.
- **Prompt injection:**
  - Document text is passed as clearly delimited data. Fence-like markers in any spelling are neutralised: case, spaces, fullwidth look-alikes, and invisible zero-width or bidi characters.
  - The model has no tools.
  - Output must match a JSON schema and known Paperless IDs.
  - Approval and export are never triggered by AI output.
- **Prompt-injection test corpus** (`backend/tests/fixtures/synthetic/prompt_injection/`, #34): synthetic attack documents (PDF and e-mail).
  - Each one runs through upload, the real text extraction and a suggestion by a *compromised* model that obeys the text.
  - The tests assert that the result is only a validated suggestion revision: no approval, no export, no outbound request, no change to users, API keys, sessions, connections, providers or settings, no access to other users' data, and only the expected audit entries.
  - New attack ideas are added as files there.
- **Secrets:** API keys hashed; external credentials encrypted at rest; the encryption key is provided as a separate file/secret, never stored in the database or the repository.
- **Passwords:** Argon2id with the RFC 9106 low-memory profile (t=3, m=64 MiB, p=4). Hashes are upgraded on login when parameters change. Passwords must have 12 to 256 characters, with no composition rules (NIST SP 800-63B). Unknown users are verified against a dummy hash so response times do not reveal whether an account exists, and all failures return the same message. There is no default account or password; the first admin is created with the CLI.
- **Sessions:** server-side in PostgreSQL, and only the SHA-256 of the 256-bit session token is stored. Cookie `__Host-digarta_session` is `HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, without `Domain`. A new session is created at every login (rotation). Idle timeout is 2 h and absolute timeout 24 h (configurable). Sessions end immediately when the account is deactivated. Insecure cookies are only possible outside production.
- **API keys:** format `dgk_<prefix>_<secret>`; the 12-character prefix is public (lookup, display, audit), the secret has 256 bits. Only the SHA-256 of the whole key is stored (a slow hash is unnecessary at this entropy) and compared in constant time. The key is shown once at creation. Keys carry the scope `upload`, expire after 30, 90 or 365 days or never (default 365), and are revoked rather than deleted. Keys are sent as `Authorization: Bearer …` and are accepted only by endpoints that explicitly require a scope; they can never sign in, read the profile or manage keys. A request with an `Authorization` header is never authenticated by its session cookie: session endpoints reject it, and scoped endpoints check only the key. Invalid, expired and revoked keys, and keys of deactivated users, all receive the same 401 response. Rejections are logged with the prefix only and are not written to the audit log, to keep it from being flooded.
- **Document preview (#23):** `GET /api/v1/documents/{id}/preview` is owner-only and session-only. It serves the OCR PDF, the original PDF or the generated e-mail body PDF, never the raw e-mail. The response carries `Content-Disposition: attachment`, so opening the URL directly downloads the file and the browser's own PDF viewer (with its own JavaScript) never renders it. It also carries `Content-Security-Policy: sandbox; default-src 'none'`, `Cache-Control: private, no-store` and `nosniff`. In the app, PDF.js renders pages to a canvas with scripting, XFA, WebAssembly and the annotation layer disabled, so JavaScript in PDFs is never executed and links are not clickable. The app's strict CSP is unchanged.
- **E-mail processing (#22, ADR-0010):** e-mails are parsed with the Python standard library inside the same sandbox as PDFs.
  - Limits: at most 200 MIME parts and nesting depth 10. Each decoded attachment may be at most the upload limit, and all attachments together at most four times that.
  - HTML is never rendered. It is reduced to plain text with a stdlib parser that keeps only text content; scripts, styles, attributes, links and remote images are dropped, and nothing is fetched.
  - Headers are decoded, stripped of control characters and truncated.
  - Attachments are classified by content, not by the claimed type or name, and their names are display-only.
  - Only PDF attachments can become documents. The take-over is owner-only, re-checks the SHA-256 of the stored copy and is audited.
- **PDF processing sandbox:** PDFs are parsed only in a separate subprocess, never in the worker. This covers native text extraction as well as OCR. The subprocess runs with hard limits on memory, CPU time, file size and processes, a wall-clock timeout that kills the whole process group, a private work directory and an environment without secrets. Its output is treated as untrusted: it is size-limited, schema-validated and cleaned before storage. The original is verified by hash before and after processing. Details are in ADR-0006.
- **File storage:** all paths are generated by the server from the document UUID and an allowlisted kind or name; user-supplied file names never reach the filesystem. Paths are checked to stay below the data directory and never pass through symbolic links; originals are opened read-only with `O_NOFOLLOW`. Originals are written once: streamed to `tmp/` with a size limit and SHA-256, then published with `link`, which fails if the target exists. Their mode is 0440. The hash can be re-verified before processing, in constant time. Deleting a document removes its original and all derived files. Writes are refused when free space falls below a configurable minimum.
- **Uploads:** `POST /api/v1/documents/upload` accepts a Bearer API key with scope `upload` or a session with CSRF. The multipart body is parsed as a stream: nothing is spooled to `/tmp` (RAM), and exactly one `file` field is allowed, with limited part headers. The type is detected from the content only. PDF needs a `%PDF-1.x`/`%PDF-2.x` header within the first 1024 bytes. E-mail needs no NUL bytes, RFC 5322 headers and `From` plus `Date` or `Subject`. Everything else gets 415. The client's file name and content type are ignored, and the file name is kept for display only (base name, NFC, no control characters, at most 255 characters). Size limits apply to `Content-Length` and while streaming (413). There are per-user rate limits that count every attempt (429 with `Retry-After`), a free-space guard (507) and per-user duplicate detection over SHA-256 with a unique index (409). Every rejection removes the partial file. Uploads and rejections are audited without file names or content.
- **Rate limiting:** login is limited per username (5 failures in 15 min → 15 min lock) and per client IP (20 failures in 15 min → 15 min lock). Locks are temporary, so attackers cannot permanently lock out users. The limits are stored in PostgreSQL and therefore work across processes. `X-Forwarded-For` is honoured only from `DIGARTA_TRUSTED_PROXIES`. Upload and AI endpoints follow in later milestones.
- **Dependencies and containers:** lockfiles, automated updates, pip-audit, pnpm audit, Trivy; images run as non-root with minimal capabilities.
- **Privacy with external AI:** explicit per-document model choice, visible labelling, global admin switch, audit entry for every external call.
- **Audit logging:** security-relevant events without document content.
- **Backup and recovery:** documented and tested before version 1.0.

## Repository hygiene

No secrets, `.env` files, production credentials, real or personal documents in the repository. Gitleaks runs in pre-commit and CI. Test fixtures are synthetic.
