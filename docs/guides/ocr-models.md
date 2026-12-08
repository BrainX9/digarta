# Text recognition with OCR models (LM Studio, Ollama, LLM hosts)

DIGARTA recognises scanned pages with Tesseract. For poor scans, a vision model usually reads much better. This guide shows how to use one, without an extra container: the model runs where it runs today, for example in LM Studio on a Mac in your network, in Ollama, or at an LLM host. All values are examples.

## 1. Provide the model

- **LM Studio (Mac):** load a vision model (for example a Qwen VL or another model with image input), start the local server and allow connections from the network. The address is `http://<mac-address>:1234/v1`.
- **Ollama:** pull a vision or OCR model (for example `ollama pull qwen2.5vl` or `deepseek-ocr`). The address is `http://ollama:11434`.
- **LLM host:** use its OpenAI-compatible address (HTTPS) and an API key. Keys of up to 4096 characters are supported.

A model in your own network needs an allowlist entry, like Paperless-ngx, for example `DIGARTA_OUTBOUND_ALLOWED_PRIVATE=paperless,192.168.1.30` (the Mac's address, without port). Restart the stack afterwards.

## 2. Set it up in DIGARTA (admin)

1. Under **Administration → AI providers**, add the provider (LM Studio: type "OpenAI-compatible"), fetch the models and add the vision model.
2. Set its **privacy class**. A model in your own network that keeps no data can be class 1; a host usually class 2 or 3. An unclassified model never receives document data.
3. Under **Use**, switch on **Text recognition (OCR, image input)**. Switch off **Suggestions and chat** if the model should only read text.
4. Click **Test OCR**. DIGARTA sends a synthetic image with the number 4711 (never a document) and shows what the model read.

## 3. Use it

- **In a document:** under **Text recognition with an OCR model**, choose the model and the pages ("only pages without a text layer" or "all pages"), then **Recognise text**. The progress is shown; afterwards the text view marks the pages with "OCR model". The file stays unchanged. Start the AI suggestion when the recognition has finished.
- **Automatically:** in an automation (Rules → Automations), add the condition **Pages without a text layer** and the action **Recognise the text with an OCR model before the suggestion**. This needs the admin's "automation allowed" permission, because page images may leave DIGARTA.

Models that the privacy class does not allow are shown but cannot be chosen; the server checks the class again before every page.

## Troubleshooting

| Message | What to do |
|---|---|
| model not reachable | Check the address, that the server listens on the network, and the allowlist entry. |
| timeout | Large pages take long on small machines; raise the model's timeout under AI providers. |
| answer cut off | Raise the model's output limit (tokens). |
| Nothing was sent | The privacy class of the model does not allow this document, or the model was switched off. |
| All pages have their own text layer | Choose "all pages" to recognise them anyway. |
