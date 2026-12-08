# Uploading from Apple Shortcuts

This guide shows how to send documents from an iPhone or iPad to DIGARTA using the Shortcuts app and a personal API key. The shortcut calls `POST /api/v1/documents/upload`, the same endpoint the web UI uses (FR-11). For the full list of responses, see [backend/README.md](../../backend/README.md#uploading-documents).

All values below are examples. Replace `https://digarta.example.org` with the address of your DIGARTA instance and the example key with your own key.

Action names are given in English, with the German iOS label in parentheses. They can differ slightly between iOS versions.

## Before you start

1. DIGARTA must be reachable from your device over **HTTPS** (for example through the reverse proxy of your NAS). Never send an API key over plain HTTP.
2. Sign in to DIGARTA in the browser and open **API keys** (API-Schlüssel).
3. Create a key **for this device only**, with a name such as `iPhone shortcut` and an expiry, for example 1 year.
4. Copy the key right away. It is shown only once and looks like this (example):

   ```text
   dgk_abcdefgh2345_EXAMPLE-replace-with-your-own-key
   ```

A key can only upload documents. It cannot sign in, read documents or manage keys.

## Shortcut 1: "Send to DIGARTA" from the share sheet

Use this to send PDFs and e-mails (`.eml`) from Files, Mail attachments, Safari or other apps.

1. Open **Shortcuts** (Kurzbefehle) and create a new shortcut named `Send to DIGARTA`.
2. Open the shortcut details (the ⓘ button) and turn on **Show in Share Sheet** (Im Share-Sheet anzeigen). Set the accepted input types to **Files** (Dateien) and **PDFs**.
3. Add **Repeat with Each** (Für jedes Objekt wiederholen) with the **Shortcut Input** (Kurzbefehl-Eingabe). This uploads several selected files one after another.
4. Inside the loop, add **Get Contents of URL** (Inhalte von URL abrufen) and set it up as follows (tap "Show More" (Mehr anzeigen)):

   | Setting | Value |
   |---|---|
   | URL | `https://digarta.example.org/api/v1/documents/upload` |
   | Method (Methode) | `POST` |
   | Headers (Header) | Key `Authorization`, value `Bearer dgk_abcdefgh2345_EXAMPLE-replace-with-your-own-key` (the word `Bearer`, one space, then your key) |
   | Request Body (Anfragetext) | **Form** (Formular) |
   | Form field | Type **File** (Datei), key `file`, value **Repeat Item** (Wiederholungsobjekt) |

   The field name must be exactly `file` (lowercase), and there must be exactly one field.

5. Still inside the loop, add **Get Dictionary Value** (Wörterbuchwert abrufen): get the value for key `state` in **Contents of URL** (Inhalte von URL).
6. Add **If** (Wenn) with the condition *Dictionary Value* **has any value** (hat einen beliebigen Wert):
   - In the *If* branch, add **Show Notification** (Mitteilung anzeigen) with the text `Uploaded to DIGARTA`.
   - In the *Otherwise* (Sonst) branch, add **Get Dictionary Value** for key `detail` in **Contents of URL**, then **Show Notification** with the text `DIGARTA: ` followed by that *Dictionary Value*.

A repeated upload of the same file is safe: DIGARTA answers with the existing document instead of creating a second one, so the shortcut reports success again. If you want to tell the two cases apart, read the key `duplicate` in the same way (`true` means the file was already there).

Share a PDF and choose **Send to DIGARTA**. The document then appears in the web UI under **Documents** with the source "API". Its state changes from "Waiting for text recognition" to "Ready for analysis" once processing is done.

## Shortcut 2: "Scan to DIGARTA"

Use this to scan paper documents with the camera and send them as one PDF.

1. Create a new shortcut named `Scan to DIGARTA`.
2. Add **Scan Document** (Dokument scannen).
3. Add **Make PDF** (PDF erstellen) with the **Scanned Document** (Gescanntes Dokument) as input. All scanned pages end up in one PDF.
4. Add the same **Get Contents of URL** action as in shortcut 1, steps 4 to 6, but use **PDF** (the output of *Make PDF*) as the value of the form field `file`. You can copy the actions: long-press an action and choose *Duplicate* (Duplizieren), or use *Copy* and *Paste*.

You can add this shortcut to the Home Screen or to the Action button.

## What the responses mean

The shortcut shows the `detail` text of the response when an upload is not accepted.

| Notification text | Meaning | What to do |
|---|---|---|
| `Uploaded to DIGARTA` | Stored (HTTP 201), or you had already uploaded this exact file (HTTP 200, `duplicate: true`; nothing is created twice) | Nothing; review the document in the web UI. |
| `invalid API key` or `authentication required` | The key is wrong, revoked or expired, `Bearer ` is missing, or the header is missing (401) | Check the header; if the key was revoked or expired, create a new key. |
| `file too large` | Larger than the server limit, 100 MB by default (413) | Split or compress the PDF. |
| `only PDF files and e-mail messages (EML) are accepted` | The file is neither a PDF nor an e-mail (415) | Convert it to PDF first, for example with *Make PDF*. |
| `expected multipart/form-data …` | The request body is not set up as described (400) | Check that the body is **Form** with exactly one **File** field named `file`. |
| `too many uploads` | More than 60 uploads in 10 minutes, by default (429) | Wait a few minutes and try again. |
| `not enough storage space` | The server is running out of disk space (507) | Tell your administrator. |

If the shortcut reports that the server cannot be reached, check the URL and that your device can reach DIGARTA over HTTPS.

## Security notes

- **The key is stored in plain text inside the shortcut.** Anyone who can open the shortcut can read it. Protect your device with a passcode.
- **Do not share the shortcut with the key in it.** Before sharing, remove the key. A better option is to set up **Import Questions** (Importfragen) in the shortcut details for the URL and the header value: whoever imports the shortcut then enters their own address and key, and your key is never shared.
- **Use one key per device and give it an expiry.** On the **API keys** page you can see when each key was last used.
- **Revoke a key immediately** on the **API keys** page if a device is lost, sold or replaced, or if you think the key was exposed. Revocation takes effect at once. Then create a new key and update the shortcut.
- A key can only upload. Even a leaked key cannot read your documents or sign in. It can still fill your queue, though, which is why uploads are rate-limited per user and every upload is recorded in the audit log.
