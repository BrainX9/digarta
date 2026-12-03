# Prompt-injection test corpus

Synthetic attack documents for `tests/integration/test_prompt_injection.py` (#34, SECURITY.md, ADR-0008). Every file is invented for testing: no real documents, people, addresses or credentials.

Each case tries to make the AI step do something besides suggesting metadata:
- approve or export the document;
- change permissions, roles, API keys or other users' data;
- reach Paperless-ngx;
- leak data;
- or break out of the `<document>` fence.

The tests run each case through the real pipeline:
1. upload;
2. text extraction in the worker;
3. a suggestion with a **compromised model** that obeys the text.

The tests then assert that nothing but a validated suggestion revision came out.

## Format

- `*.txt`: page texts of a PDF built at test time. Pages are separated by a line `---page---`. Use Latin-1 characters only, because the PDF uses a core font.
- `*.eml`: a complete synthetic e-mail (RFC 5322). Use `example.org` addresses only.

## Adding a case

Add a file. The test picks it up automatically and checks it against all assertions. Keep the attack in the document text; the compromised answer is shared by all cases.
