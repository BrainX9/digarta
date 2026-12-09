"""Adapters for OpenAI-compatible APIs and Ollama (ADR-0008).

Both go through ``OutboundClient`` (SSRF checks, pinned address, no redirects, no proxies,
size and time limits). Provider error texts are never passed on.
"""

import base64
import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Final

from digarta.ai.provider import (
    MAX_RESPONSE_BYTES,
    AIError,
    AIErrorCode,
    DiscoveredModel,
    OcrRequest,
    StructuredOutput,
    StructuredRequest,
    StructuredResult,
    check_budget,
    error_for_status,
    ocr_text,
    parse_object,
)
from digarta.outbound.client import OutboundClient, OutboundResponse
from digarta.outbound.policy import OutboundError, OutboundErrorCode

LIST_TIMEOUT_SECONDS: Final = 30
MAX_MODELS: Final = 500
MAX_MODEL_NAME_LENGTH: Final = 200

_OUTBOUND_CODES: Final = {
    OutboundErrorCode.TIMEOUT: AIErrorCode.TIMEOUT,
    OutboundErrorCode.TARGET_BLOCKED: AIErrorCode.TARGET_BLOCKED,
    OutboundErrorCode.INVALID_URL: AIErrorCode.TARGET_BLOCKED,
    OutboundErrorCode.HTTPS_REQUIRED: AIErrorCode.HTTPS_REQUIRED,
    OutboundErrorCode.INVALID_RESPONSE: AIErrorCode.INVALID_RESPONSE,
}


def _join(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _model_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > MAX_MODEL_NAME_LENGTH or not name.isprintable():
        return None
    return name


@dataclass(frozen=True)
class _Http:
    client: OutboundClient
    base_url: str
    headers: Mapping[str, str]

    async def call(
        self,
        method: str,
        path: str,
        *,
        json_body: object = None,
        timeout_seconds: float = LIST_TIMEOUT_SECONDS,
    ) -> object:
        try:
            response: OutboundResponse = await self.client.request(
                method,
                _join(self.base_url, path),
                headers={**self.headers, "Accept": "application/json"},
                json_body=json_body,
                max_bytes=MAX_RESPONSE_BYTES,
                timeout_seconds=timeout_seconds,
            )
        except OutboundError as exc:
            raise AIError(_OUTBOUND_CODES.get(exc.code, AIErrorCode.UNREACHABLE)) from None
        if response.status_code != 200:
            raise error_for_status(response.status_code)
        try:
            body: object = json.loads(response.body)
        except ValueError:
            raise AIError(AIErrorCode.INVALID_RESPONSE) from None
        return body

    async def stream(
        self, path: str, *, json_body: object, timeout_seconds: float
    ) -> AsyncIterator[str]:
        """The response lines of a streamed request (#35); errors as ``AIError``."""
        try:
            async with self.client.stream(
                "POST",
                _join(self.base_url, path),
                headers=self.headers,
                json_body=json_body,
                max_bytes=MAX_RESPONSE_BYTES,
                timeout_seconds=timeout_seconds,
            ) as response:
                if response.status_code != 200:
                    raise error_for_status(response.status_code)
                async for line in response.lines:
                    yield line
        except OutboundError as exc:
            raise AIError(_OUTBOUND_CODES.get(exc.code, AIErrorCode.UNREACHABLE)) from None


def _json_line(line: str) -> dict[str, object]:
    try:
        data: object = json.loads(line)
    except ValueError:
        raise AIError(AIErrorCode.INVALID_RESPONSE) from None
    if not isinstance(data, dict):
        raise AIError(AIErrorCode.INVALID_RESPONSE)
    return data


@dataclass(frozen=True)
class OpenAICompatibleProvider:
    """OpenAI, LM Studio, vLLM, LiteLLM and Ollama's ``/v1`` API. ``base_url`` ends in /v1."""

    client: OutboundClient
    base_url: str
    api_key: str | None = None

    def _http(self) -> _Http:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return _Http(self.client, self.base_url, headers)

    async def list_models(self) -> list[DiscoveredModel]:
        body = await self._http().call("GET", "models")
        items = body.get("data") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise AIError(AIErrorCode.INVALID_RESPONSE)
        models: dict[str, DiscoveredModel] = {}
        for item in items[:MAX_MODELS]:
            name = _model_name(item.get("id")) if isinstance(item, dict) else None
            if name:
                context = item.get("context_length") or item.get("context_window")
                models[name] = DiscoveredModel(name=name, context_tokens=_int(context))
        return sorted(models.values(), key=lambda m: m.name)

    async def recognize_text(self, request: OcrRequest) -> str:
        return await _openai_ocr(self._http(), request)

    async def complete_structured(self, request: StructuredRequest) -> StructuredResult:
        check_budget(request)
        body = await self._http().call(
            "POST",
            "chat/completions",
            json_body=_openai_body(request, stream=False),
            timeout_seconds=request.limits.timeout_seconds,
        )
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AIError(AIErrorCode.INVALID_RESPONSE)
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise AIError(AIErrorCode.OUTPUT_TRUNCATED)
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        usage = body.get("usage") if isinstance(body, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        finish = choice.get("finish_reason")
        return StructuredResult(
            data=parse_object(content),
            finish_reason=finish if isinstance(finish, str) else None,
            input_tokens=_int(usage.get("prompt_tokens")),
            output_tokens=_int(usage.get("completion_tokens")),
        )

    async def stream_structured(
        self, request: StructuredRequest
    ) -> AsyncIterator[str | StructuredResult]:
        """Server-sent events (``data: {chunk}`` lines, ``data: [DONE]`` at the end)."""
        check_budget(request)
        content: list[str] = []
        finish: str | None = None
        usage: dict[str, object] = {}
        async for line in self._http().stream(
            "chat/completions",
            json_body=_openai_body(request, stream=True),
            timeout_seconds=request.limits.timeout_seconds,
        ):
            if not line.startswith("data:"):
                continue  # blank lines, comments and other SSE fields
            payload = line.removeprefix("data:").strip()
            if payload == "[DONE]":
                break
            chunk = _json_line(payload)
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]  # type: ignore[assignment]
            choices = chunk.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                continue
            choice = choices[0]
            delta = choice.get("delta")
            piece = delta.get("content") if isinstance(delta, dict) else None
            if isinstance(piece, str) and piece:
                content.append(piece)
                yield piece
            if isinstance(choice.get("finish_reason"), str):
                finish = choice["finish_reason"]
        if finish == "length":
            raise AIError(AIErrorCode.OUTPUT_TRUNCATED)
        yield StructuredResult(
            data=parse_object("".join(content)),
            finish_reason=finish,
            input_tokens=_int(usage.get("prompt_tokens")),
            output_tokens=_int(usage.get("completion_tokens")),
        )


async def _openai_ocr(http: _Http, request: OcrRequest) -> str:
    image = "data:image/png;base64," + base64.b64encode(request.image_png).decode("ascii")
    body = await http.call(
        "POST",
        "chat/completions",
        json_body={
            "model": request.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": request.prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{image}"},
                        },
                    ],
                }
            ],
            "temperature": 0,
            "max_tokens": request.max_output_tokens,
            "stream": False,
        },
        timeout_seconds=request.timeout_seconds,
    )
    choices = body.get("choices") if isinstance(body, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AIError(AIErrorCode.INVALID_RESPONSE)
    if choices[0].get("finish_reason") == "length":
        raise AIError(AIErrorCode.OUTPUT_TRUNCATED)
    message = choices[0].get("message")
    return ocr_text(message.get("content") if isinstance(message, dict) else None)


async def _ollama_ocr(http: _Http, request: OcrRequest) -> str:
    body = await http.call(
        "POST",
        "api/chat",
        json_body={
            "model": request.model,
            "messages": [
                {
                    "role": "user",
                    "content": request.prompt,
                    "images": [base64.b64encode(request.image_png).decode("ascii")],
                }
            ],
            "stream": False,
            "options": {"temperature": 0, "num_predict": request.max_output_tokens},
        },
        timeout_seconds=request.timeout_seconds,
    )
    if not isinstance(body, dict):
        raise AIError(AIErrorCode.INVALID_RESPONSE)
    if body.get("done_reason") == "length":
        raise AIError(AIErrorCode.OUTPUT_TRUNCATED)
    message = body.get("message")
    return ocr_text(message.get("content") if isinstance(message, dict) else None)


def _openai_body(request: StructuredRequest, *, stream: bool) -> dict[str, object]:
    if request.limits.structured_output is StructuredOutput.JSON_SCHEMA:
        response_format: dict[str, object] = {
            "type": "json_schema",
            "json_schema": {
                "name": request.schema_name,
                "schema": dict(request.schema),
                "strict": True,
            },
        }
    else:
        response_format = {"type": "json_object"}
    body: dict[str, object] = {
        "model": request.model,
        "messages": request.messages(),
        "temperature": 0,
        "max_tokens": request.limits.max_output_tokens,
        "response_format": response_format,
        "stream": stream,
    }
    if stream:
        body["stream_options"] = {"include_usage": True}
    return body


def _ollama_body(request: StructuredRequest, *, stream: bool) -> dict[str, object]:
    output_format: object = (
        dict(request.schema)
        if request.limits.structured_output is StructuredOutput.JSON_SCHEMA
        else "json"
    )
    return {
        "model": request.model,
        "messages": request.messages(),
        "stream": stream,
        "format": output_format,
        "options": {
            "temperature": 0,
            "num_predict": request.limits.max_output_tokens,
            "num_ctx": request.limits.context_tokens,
        },
    }


@dataclass(frozen=True)
class OllamaProvider:
    """Ollama's native API (``/api/chat`` with ``format`` as JSON schema)."""

    client: OutboundClient
    base_url: str
    api_key: str | None = None  # Ollama has no keys; a reverse proxy in front may use one

    def _http(self) -> _Http:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return _Http(self.client, self.base_url, headers)

    async def _context(self, http: _Http, name: str) -> int | None:
        try:
            body = await http.call("POST", "api/show", json_body={"model": name})
        except AIError:
            return None
        info = body.get("model_info") if isinstance(body, dict) else None
        if not isinstance(info, dict):
            return None
        for key, value in info.items():
            if isinstance(key, str) and key.endswith(".context_length"):
                return _int(value)
        return None

    async def list_models(self) -> list[DiscoveredModel]:
        http = self._http()
        body = await http.call("GET", "api/tags")
        items = body.get("models") if isinstance(body, dict) else None
        if not isinstance(items, list):
            raise AIError(AIErrorCode.INVALID_RESPONSE)
        names = sorted(
            {
                name
                for item in items[:MAX_MODELS]
                if isinstance(item, dict) and (name := _model_name(item.get("name")))
            }
        )
        return [DiscoveredModel(name=n, context_tokens=await self._context(http, n)) for n in names]

    async def recognize_text(self, request: OcrRequest) -> str:
        return await _ollama_ocr(self._http(), request)

    async def complete_structured(self, request: StructuredRequest) -> StructuredResult:
        check_budget(request)
        body = await self._http().call(
            "POST",
            "api/chat",
            json_body=_ollama_body(request, stream=False),
            timeout_seconds=request.limits.timeout_seconds,
        )
        if not isinstance(body, dict):
            raise AIError(AIErrorCode.INVALID_RESPONSE)
        if body.get("done_reason") == "length":
            raise AIError(AIErrorCode.OUTPUT_TRUNCATED)
        message = body.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        done = body.get("done_reason")
        return StructuredResult(
            data=parse_object(content),
            finish_reason=done if isinstance(done, str) else None,
            input_tokens=_int(body.get("prompt_eval_count")),
            output_tokens=_int(body.get("eval_count")),
        )

    async def stream_structured(
        self, request: StructuredRequest
    ) -> AsyncIterator[str | StructuredResult]:
        """Newline-delimited JSON; the last object has ``done: true`` and the counts."""
        check_budget(request)
        content: list[str] = []
        last: dict[str, object] | None = None
        async for line in self._http().stream(
            "api/chat",
            json_body=_ollama_body(request, stream=True),
            timeout_seconds=request.limits.timeout_seconds,
        ):
            if not line.strip():
                continue
            chunk = _json_line(line)
            message = chunk.get("message")
            piece = message.get("content") if isinstance(message, dict) else None
            if isinstance(piece, str) and piece:
                content.append(piece)
                yield piece
            if chunk.get("done") is True:
                last = chunk
                break
        if last is None:
            raise AIError(AIErrorCode.INVALID_RESPONSE)  # the stream ended early
        if last.get("done_reason") == "length":
            raise AIError(AIErrorCode.OUTPUT_TRUNCATED)
        done = last.get("done_reason")
        yield StructuredResult(
            data=parse_object("".join(content)),
            finish_reason=done if isinstance(done, str) else None,
            input_tokens=_int(last.get("prompt_eval_count")),
            output_tokens=_int(last.get("eval_count")),
        )
