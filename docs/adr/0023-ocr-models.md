# ADR-0023: OCR models through the AI providers

- Status: accepted (0.8.0 sprint 3)
- Date: 2026-12-08
- Version: 0.8.0

## Context

DIGARTA recognises text with Tesseract (OCRmyPDF in the sandbox, ADR-0006) on pages without a text layer of their own. For poor scans the result is not always good enough. Current vision language models read such pages much better, and the Product Owner runs them in **LM Studio on a Mac** or uses an **LLM host**. Both offer an OpenAI-compatible API with image input. DIGARTA must not require an extra container.

## Decision

Decided by the Product Owner on 2026-12-08.

1. **No OCR service of DIGARTA's own, no extra container.** An OCR model is a model of an existing AI provider (OpenAI-compatible: LM Studio, hosts, vLLM; or Ollama) that the admin marks for text recognition. Per model there are two switches: "suggestions and chat" (`text_enabled`, default on) and "text recognition" (`ocr_enabled`, default off). An OCR-only model is not offered for suggestions, and a text-only model is not used for OCR. Tesseract stays the built-in default; nothing changes without an OCR model.
2. **Reuse:** provider address with SSRF protection and allowlist, encrypted key, the external switch and the **privacy class per model** (ADR-0014) apply unchanged. The connection test sends a synthetic image with a known number (`POST …/models/{id}/ocr-test`), never a user's document.
3. **Rendering:** the pages are rendered to PNG in the existing sandbox (`pypdfium2`, 200 dpi, at most 2400 pixels on the longer side) with its resource limits. The original file is never changed, and no new PDF is created.
4. **Sending:** one page per request (OpenAI-compatible: `chat/completions` with an `image_url` data URI; Ollama: `api/chat` with `images`), with a fixed transcription prompt and the model's timeout and output limit.
5. **Privacy before every page:** the central check `ai_denial` (model and provider enabled, external switch, model class ≤ document class, purpose `ocr`) runs before each page. The document's class is read fresh each time. A refusal sends nothing; already recognised pages stay. No other model is tried.
6. **Storage:** `document_ocr_pages` (one text per page with model and time). It takes precedence over the page's native or Tesseract text, which stays unchanged in `document_texts`. A new run replaces the page's model text. The text is untrusted: control and invisible characters are removed, and its length is limited (50,000 characters per page). It follows the document's class and is purged with the document's content.
7. **Runs:** `ocr_runs` (queued, running, done, partial, failed, refused; scope; origin manual or automation; error code; pages). The job `ocr_document` runs on the `ocr` queue, one at a time, under the document lock. A repeated delivery of a finished job does nothing. While a run is queued or running, no AI suggestion can be started (`ocr_running`).
8. **Triggers:**
   - **Manual:** "Recognise text" in the document (PDF, state "ready for analysis" or "review required"), with the scope "only pages without a text layer" or "all pages".
   - **Automation:** action `ocr` (model, scope) and condition `missing_text` ("at least one page without a text layer").
     - The OCR step runs after Tesseract and before the suggestion. The plan is evaluated again with the new text, but the OCR step does not run a second time.
     - Because page images may leave DIGARTA, the action needs the admin's "automation allowed" for the owner (like the AI suggestion).
     - A failed or refused run stops the automation visibly.
   - There is no global default OCR model and no retroactive run.
9. **Use of the text:** AI suggestions, the chat, learned rules and automations read the effective text per page.

## Consequences

- Scans can be read by strong vision models in the home network (LM Studio, Ollama) or at a host, under the same privacy rules as AI suggestions.
- Recognition costs one model request per page; large documents take a while. The upload is confirmed before that, and the run is visible in the document.
- Exactly-once is not promised. If the worker stops during a run, the pages recognised so far stay; a run that is still queued or running after 6 hours counts as interrupted (`ocr_interrupted`), is marked failed when the document is next used, and blocks neither a new run nor a suggestion.

## Threat model

| Threat | Mitigation |
|---|---|
| Page images go to a model not allowed for the document | `ai_denial` before every page with the current class; nine class combinations tested, the fake provider proves that nothing was sent. |
| Class made stricter while a run waits | Checked again before the first and every further page; the run ends as "refused". |
| Prompt injection in the scan | The OCR prompt is fixed; the text is stored as data and later fenced like all document text. It cannot change classes, rules or permissions. |
| Malformed PDF crashes or exhausts the worker | Rendering in the sandbox with memory, CPU, file and process limits and a timeout. |
| Huge or binary answer | Response size limit (2 MB), text cleaned and cut to 50,000 characters per page. |
| SSRF through the provider address | Existing outbound policy; LM Studio in the LAN needs an allowlist entry. |
| Another user starts or reads runs | Owner check on every endpoint (404 for others). |
