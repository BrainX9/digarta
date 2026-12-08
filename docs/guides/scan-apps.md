# Sending documents from scan apps (ScanPush and similar)

Scan apps that can upload a file by HTTP send documents straight to DIGARTA. This guide lists the settings, explains the answers, and contains a manual test for a real device. All values are examples: replace `https://digarta.example.org` with your address and use your own key.

## Settings

| Setting | Value |
|---|---|
| Method | `POST` |
| URL | `https://digarta.example.org/api/v1/documents/upload` |
| Header | `Authorization: Bearer <your API key>` (the word `Bearer`, one space, the key) |
| Body | `multipart/form-data` with exactly one file field named `file` |
| File type | PDF (or an e-mail as `.eml`) |
| Success | HTTP **201** (new) and **200** (already uploaded, `"duplicate": true`) |

Create one API key per app and device on the **API keys** page, with an expiry. A key can only upload; it cannot read documents or sign in. Use HTTPS only. If the app offers a "Paperless-ngx" mode, do not use it: DIGARTA has its own address, field name and header.

## What the answers mean

- **201 and 200** confirm that the file is stored in DIGARTA. Text recognition, the AI suggestion and the transfer to Paperless-ngx follow in the background and are shown in the web UI.
- **A repeated upload is safe.** The same file is recognised by its checksum, and DIGARTA answers 200 with the existing document instead of creating a second one. If an app says the delivery is unclear, sending again is the right thing to do.
- **Errors:** 400 (not a multipart upload with one `file` field), 401 (key missing, wrong or expired), 413 (file too large), 415 (neither PDF nor e-mail), 429 (too many uploads, wait `Retry-After` seconds), 507 (server storage full).

## Large scans and reverse proxies

DIGARTA answers as soon as the file is stored; it does not wait for text recognition. Large scans take as long as the upload itself. If uploads through a reverse proxy fail while direct uploads work, compare both with the same file:

```sh
curl -sS -o /dev/null -w "%{http_code} %{time_total}s\n" \
     -H "Authorization: Bearer $DIGARTA_API_KEY" -F "file=@large-scan.pdf" \
     https://digarta.example.org/api/v1/documents/upload
curl -sS -o /dev/null -w "%{http_code} %{time_total}s\n" \
     -H "Authorization: Bearer $DIGARTA_API_KEY" -F "file=@large-scan.pdf" \
     http://nas.local:8030/api/v1/documents/upload
```

The second call answers 200 (`duplicate`) because the file is already there. If only the proxy fails, raise its upload size and timeout (for example `client_max_body_size` and `proxy_read_timeout` in nginx, or the reverse proxy settings of your NAS), not DIGARTA's.

## Manual test on a device

Use synthetic test documents only (for example a printed sample page).

1. **First upload:** scan a page and send it. The app shows a successful delivery; the document appears in DIGARTA under **Documents** with the source "API".
2. **Repeat:** send the same file again (resend from the app's queue). The app shows success again; DIGARTA still has exactly one document.
3. **Interrupted connection:** start an upload and switch on flight mode during the transfer, then switch it off and retry. Afterwards DIGARTA has exactly one document.
4. **Large scan:** send a scan of 20 or more pages. The app confirms the delivery; processing continues in DIGARTA.
5. **Wrong key:** change one character of the key. The app reports an error (401); nothing appears in DIGARTA.

Record the app version, the result of each step and, for failures, the HTTP status the app shows.
