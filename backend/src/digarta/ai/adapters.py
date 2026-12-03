"""Adapters for OpenAI-compatible APIs and Ollama (ADR-0008).

Both go through ``OutboundClient`` (SSRF checks, pinned address, no redirects, no proxies,
size and time limits). Provider error texts are never passed on.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from digarta.ai.provider import (
    MAX_RESPONSE_BYTES,
    AIError,
    AIErrorCode,
    DiscoveredModel,
    StructuredOutput,
    StructuredRequest,
    StructuredResult,
    check_budget,
    error_for_status,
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

    async def complete_structured(self, request: StructuredRequest) -> StructuredResult:
        check_budget(request)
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
        body = await self._http().call(
            "POST",
            "chat/completions",
            json_body={
                "model": request.model,
                "messages": [
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": request.user},
                ],
                "temperature": 0,
                "max_tokens": request.limits.max_output_tokens,
                "response_format": response_format,
                "stream": False,
            },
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

    async def complete_structured(self, request: StructuredRequest) -> StructuredResult:
        check_budget(request)
        output_format: object = (
            dict(request.schema)
            if request.limits.structured_output is StructuredOutput.JSON_SCHEMA
            else "json"
        )
        body = await self._http().call(
            "POST",
            "api/chat",
            json_body={
                "model": request.model,
                "messages": [
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": request.user},
                ],
                "stream": False,
                "format": output_format,
                "options": {
                    "temperature": 0,
                    "num_predict": request.limits.max_output_tokens,
                    "num_ctx": request.limits.context_tokens,
                },
            },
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
