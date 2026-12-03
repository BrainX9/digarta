"""A simulated OpenAI-compatible AI provider for the end-to-end test (#36). Test only.

Standard library only. Answers are deterministic: IDs are taken from the "ID: name" lists that
DIGARTA puts into the prompt, so the test does not depend on the IDs Paperless-ngx assigns.
Streaming requests get server-sent events in small pieces, like a real model.
"""

import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "fake-e2e"
SECTIONS = ("Correspondents", "Document types", "Tags", "Custom fields")


def _lists(prompt: str) -> dict[str, dict[str, str]]:
    """{"Correspondents": {"Musterbank AG": "3"}, ...}; custom fields also map option labels."""
    found: dict[str, dict[str, str]] = {name: {} for name in SECTIONS}
    current = None
    for line in prompt.splitlines():
        heading = line.rstrip(":")
        if heading in SECTIONS:
            current = heading
            continue
        match = re.match(r"^(\d+): (.+)$", line)
        if current is None or match is None:
            current = None if not line.strip() else current
            continue
        pid, rest = match.groups()
        name = re.sub(r" \(.*$", "", rest)
        found[current][name] = pid
        options = re.search(r"select one of: (.*)\)$", rest)
        if options:
            for option in options.group(1).split(", "):
                option_id, _, label = option.partition("=")
                found[current][f"{name}={label}"] = option_id
    return found


def _metadata(lists: dict[str, dict[str, str]], *, chat: bool) -> dict[str, object]:
    ids = {k: {n: int(v) for n, v in d.items() if v.isdigit()} for k, d in lists.items()}
    fields: dict[str, object] = {}
    if "Betrag" in lists["Custom fields"]:
        fields[lists["Custom fields"]["Betrag"]] = "EUR12.50"
    if chat and "Status=Offen" in lists["Custom fields"]:
        fields[lists["Custom fields"]["Status"]] = lists["Custom fields"]["Status=Offen"]
    return {
        "title": "Rechnung 4711 Musterbank",
        "created": "2026-11-30",
        "correspondent": ids["Correspondents"].get("Musterbank AG"),
        "document_type": ids["Document types"].get("Rechnung"),
        "tags": [ids["Tags"]["Bank"]] if "Bank" in ids["Tags"] else [],
        "custom_fields": fields,
    }


def answer(body: dict[str, object]) -> dict[str, object]:
    messages = body.get("messages")
    if not isinstance(messages, list):
        raise ValueError("messages missing")
    prompt = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
    schema = body["response_format"]["json_schema"]["schema"]
    chat = "reply" in schema["properties"]
    metadata = _metadata(_lists(prompt), chat=chat)
    if chat:
        return {"reply": "Erledigt: Der Status ist jetzt „Offen“.", "metadata": metadata}
    return metadata


class Handler(BaseHTTPRequestHandler):
    def _json(self, status: int, payload: object) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/v1/models":
            self._json(200, {"data": [{"id": MODEL, "context_length": 32768}]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self._json(404, {"error": "not found"})
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        content = json.dumps(answer(body), ensure_ascii=False)
        if not body.get("stream"):
            self._json(
                200,
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                },
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for start in range(0, len(content), 6):
            chunk = {
                "choices": [
                    {"delta": {"content": content[start : start + 6]}, "finish_reason": None}
                ]
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.03)  # visible streaming in the browser
        done = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        usage = {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
        self.wfile.write(f"data: {json.dumps(done)}\n\ndata: {json.dumps(usage)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, format: str, *args: object) -> None:
        print(f"fake-ai: {self.command} {self.path}", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()  # noqa: S104 - test network
