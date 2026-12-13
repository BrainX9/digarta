"""One contract for every AI provider (ADR-0008, #31).

The same scenarios run against ``FakeProvider`` and both adapters, each behind a simulated
server, so business logic can rely on identical behaviour whichever provider is chosen.
"""

import base64
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest

from digarta.ai.adapters import OllamaProvider, OpenAICompatibleProvider
from digarta.ai.provider import (
    AIError,
    AIErrorCode,
    AIProvider,
    DiscoveredModel,
    FakeProvider,
    ModelLimits,
    OcrRequest,
    StructuredOutput,
    StructuredRequest,
)
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
    "additionalProperties": False,
}
ANSWER = {"title": "Rechnung März"}


@dataclass
class Scenario:
    """What the simulated provider does."""

    answer: object = None  # JSON content of the model's message (str = raw text)
    status: int = 200
    truncated: bool = False
    raise_: Exception | None = None
    body: object = None  # replaces the whole response body


def _request(**limits: Any) -> StructuredRequest:
    return StructuredRequest(
        model="m1",
        system="Return JSON.",
        user="Synthetic document text.",
        schema=SCHEMA,
        limits=ModelLimits(**{"context_tokens": 4096, "max_output_tokens": 256, **limits}),
    )


async def _resolve(host: str, port: int) -> Sequence[str]:
    return ["172.18.0.9"]


def _client(handler: Callable[[httpx2.Request], httpx2.Response]) -> OutboundClient:
    return OutboundClient(
        allowlist=Allowlist.parse(["llm"]),
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(handler),
    )


def _content(scenario: Scenario) -> str:
    return scenario.answer if isinstance(scenario.answer, str) else json.dumps(scenario.answer)


def _openai(scenario: Scenario, seen: list[httpx2.Request]) -> AIProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if scenario.raise_:
            raise scenario.raise_
        if request.url.path.endswith("/models"):
            body: object = {"data": [{"id": "m1", "context_length": 8192}, {"id": "m0"}, {"x": 1}]}
        else:
            body = {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": _content(scenario)},
                        "finish_reason": "length" if scenario.truncated else "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            }
        content = json.dumps(scenario.body if scenario.body is not None else body)
        return httpx2.Response(scenario.status, content=content)

    return OpenAICompatibleProvider(_client(handler), "http://llm:8000/v1", api_key="k" * 20)


def _ollama(scenario: Scenario, seen: list[httpx2.Request]) -> AIProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if scenario.raise_:
            raise scenario.raise_
        path = request.url.path
        if path.endswith("/api/tags"):
            body: object = {"models": [{"name": "m1"}, {"name": "m0"}, {"name": ""}]}
        elif path.endswith("/api/show"):
            name = json.loads(request.read())["model"]
            info = {"llama.context_length": 8192} if name == "m1" else {"other": 1}
            body = {"model_info": info}
        else:
            body = {
                "message": {"role": "assistant", "content": _content(scenario)},
                "done": True,
                "done_reason": "length" if scenario.truncated else "stop",
                "prompt_eval_count": 20,
                "eval_count": 5,
            }
        content = json.dumps(scenario.body if scenario.body is not None else body)
        return httpx2.Response(scenario.status, content=content)

    return OllamaProvider(_client(handler), "http://llm:11434")


def _fake(scenario: Scenario, seen: list[httpx2.Request]) -> AIProvider:
    answer: dict[str, object] | AIError
    if scenario.raise_ is not None:
        answer = AIError(
            AIErrorCode.TIMEOUT
            if "Timeout" in type(scenario.raise_).__name__
            else AIErrorCode.UNREACHABLE
        )
    elif scenario.status in {401, 403}:
        answer = AIError(AIErrorCode.KEY_REJECTED)
    elif scenario.status == 404:
        answer = AIError(AIErrorCode.MODEL_NOT_FOUND)
    elif scenario.status == 429:
        answer = AIError(AIErrorCode.RATE_LIMITED)
    elif scenario.status == 400:
        answer = AIError(AIErrorCode.REJECTED)
    elif scenario.status != 200 or scenario.body is not None:
        answer = AIError(AIErrorCode.INVALID_RESPONSE)
    elif scenario.truncated:
        answer = AIError(AIErrorCode.OUTPUT_TRUNCATED)
    elif isinstance(scenario.answer, dict):
        answer = scenario.answer
    else:
        answer = AIError(AIErrorCode.INVALID_RESPONSE)
    return FakeProvider(
        answers=[answer],
        models=[DiscoveredModel("m0"), DiscoveredModel("m1", context_tokens=8192)],
    )


PROVIDERS = {"fake": _fake, "openai": _openai, "ollama": _ollama}


@pytest.fixture(params=list(PROVIDERS))
def make(
    request: pytest.FixtureRequest,
) -> Callable[[Scenario], tuple[AIProvider, list[httpx2.Request]]]:
    def build(scenario: Scenario) -> tuple[AIProvider, list[httpx2.Request]]:
        seen: list[httpx2.Request] = []
        return PROVIDERS[request.param](scenario, seen), seen

    return build


async def test_structured_answer(make: Any) -> None:
    provider, _ = make(Scenario(answer=ANSWER))
    result = await provider.complete_structured(_request())
    assert result.data == ANSWER


async def test_list_models_with_context_size(make: Any) -> None:
    provider, _ = make(Scenario())
    models = await provider.list_models()
    assert models == [DiscoveredModel("m0"), DiscoveredModel("m1", context_tokens=8192)]


@pytest.mark.parametrize(
    ("scenario", "code"),
    [
        (Scenario(answer=ANSWER, truncated=True), AIErrorCode.OUTPUT_TRUNCATED),
        (Scenario(answer="not json"), AIErrorCode.INVALID_RESPONSE),
        (Scenario(answer=["a list"]), AIErrorCode.INVALID_RESPONSE),
        (Scenario(status=401), AIErrorCode.KEY_REJECTED),
        (Scenario(status=403), AIErrorCode.KEY_REJECTED),
        (Scenario(status=404), AIErrorCode.MODEL_NOT_FOUND),
        (Scenario(status=429), AIErrorCode.RATE_LIMITED),
        (Scenario(status=400), AIErrorCode.REJECTED),
        (Scenario(status=500), AIErrorCode.INVALID_RESPONSE),
        (Scenario(body={"unexpected": True}), AIErrorCode.INVALID_RESPONSE),
        (Scenario(raise_=httpx2.ReadTimeout("slow")), AIErrorCode.TIMEOUT),
        (Scenario(raise_=httpx2.ConnectError("refused")), AIErrorCode.UNREACHABLE),
    ],
)
async def test_errors_are_codes(make: Any, scenario: Scenario, code: AIErrorCode) -> None:
    provider, _ = make(scenario)
    with pytest.raises(AIError) as caught:
        await provider.complete_structured(_request())
    assert caught.value.code is code
    assert caught.value.__cause__ is None


async def test_too_long_input_is_never_sent(make: Any) -> None:
    provider, seen = make(Scenario(answer=ANSWER))
    with pytest.raises(AIError) as caught:
        await provider.complete_structured(_request(context_tokens=300))
    assert caught.value.code is AIErrorCode.CONTEXT_TOO_LONG
    assert seen == []


# --- Adapter details -----------------------------------------------------------------------


async def test_openai_request() -> None:
    seen: list[httpx2.Request] = []
    provider = _openai(Scenario(answer=ANSWER), seen)
    result = await provider.complete_structured(_request(timeout_seconds=42))
    sent = seen[0]
    assert sent.url.path == "/v1/chat/completions"
    assert sent.headers["authorization"] == "Bearer " + "k" * 20
    body = json.loads(sent.read())
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "result", "schema": SCHEMA, "strict": True},
    }
    assert (body["temperature"], body["max_tokens"], body["stream"]) == (0, 256, False)
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert (result.input_tokens, result.output_tokens, result.finish_reason) == (20, 5, "stop")


async def test_openai_json_object_fallback_and_code_fence() -> None:
    seen: list[httpx2.Request] = []
    provider = _openai(Scenario(answer='```json\n{"title": "x"}\n```'), seen)
    result = await provider.complete_structured(
        _request(structured_output=StructuredOutput.JSON_OBJECT)
    )
    assert result.data == {"title": "x"}
    assert json.loads(seen[0].read())["response_format"] == {"type": "json_object"}


def _answering(body: object, seen: list[httpx2.Request] | None = None) -> OutboundClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return httpx2.Response(200, content=json.dumps(body))

    return _client(handler)


async def test_openai_without_key_and_odd_answers() -> None:
    seen: list[httpx2.Request] = []
    provider = OpenAICompatibleProvider(_answering({"choices": []}, seen), "http://llm:8000/v1")
    with pytest.raises(AIError):
        await provider.complete_structured(_request())
    assert "authorization" not in seen[0].headers
    for body in [{"data": "x"}, ["list"]]:
        bad = OpenAICompatibleProvider(_answering(body), "http://llm:8000/v1")
        with pytest.raises(AIError):
            await bad.list_models()


async def test_ollama_request() -> None:
    seen: list[httpx2.Request] = []
    provider = _ollama(Scenario(answer=ANSWER), seen)
    await provider.complete_structured(_request())
    body = json.loads(seen[0].read())
    assert seen[0].url.path == "/api/chat"
    assert body["format"] == SCHEMA
    assert body["options"] == {"temperature": 0, "num_predict": 256, "num_ctx": 4096}
    assert body["stream"] is False
    assert "authorization" not in seen[0].headers


async def test_ollama_json_mode_and_odd_answers() -> None:
    seen: list[httpx2.Request] = []
    provider = _ollama(Scenario(answer=ANSWER), seen)
    await provider.complete_structured(_request(structured_output=StructuredOutput.JSON_OBJECT))
    assert json.loads(seen[0].read())["format"] == "json"
    with pytest.raises(AIError):
        await OllamaProvider(_answering(["list"]), "http://llm:11434").complete_structured(
            _request()
        )
    with pytest.raises(AIError):
        await OllamaProvider(_answering({"models": "x"}), "http://llm:11434").list_models()


async def test_ollama_context_lookup_is_optional() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/tags"):
            return httpx2.Response(200, content=b'{"models": [{"name": "a"}, {"name": "b"}]}')
        name = json.loads(request.read())["model"]
        return (
            httpx2.Response(500)
            if name == "a"
            else httpx2.Response(200, content=b'{"model_info": "x"}')
        )

    provider = OllamaProvider(_client(handler), "http://llm:11434", api_key="proxy-key")
    assert await provider.list_models() == [DiscoveredModel("a"), DiscoveredModel("b")]


async def test_blocked_target() -> None:
    provider = OpenAICompatibleProvider(
        OutboundClient(allowlist=Allowlist(), timeout_seconds=5, resolver=_resolve),
        "http://llm:8000/v1",
    )
    with pytest.raises(AIError) as caught:
        await provider.complete_structured(_request())
    assert caught.value.code is AIErrorCode.TARGET_BLOCKED
    public = OpenAICompatibleProvider(
        OutboundClient(allowlist=Allowlist(), timeout_seconds=5, resolver=lambda h, p: _public()),
        "http://api.example/v1",
    )
    with pytest.raises(AIError) as caught:
        await public.list_models()
    assert caught.value.code is AIErrorCode.HTTPS_REQUIRED


async def _public() -> Sequence[str]:
    return ["93.184.215.14"]


def test_model_names_are_checked() -> None:
    from digarta.ai.adapters import _model_name

    assert _model_name(" llama3.2:3b ") == "llama3.2:3b"
    for bad in [None, 3, "", "x" * 201, "bad\nname"]:
        assert _model_name(bad) is None


@pytest.mark.parametrize("adapter", [OpenAICompatibleProvider, OllamaProvider])
async def test_non_json_body(adapter: Any) -> None:
    provider = adapter(
        _client(lambda r: httpx2.Response(200, content=b"<html>")), "http://llm:1/v1"
    )
    with pytest.raises(AIError) as caught:
        await provider.list_models()
    assert caught.value.code is AIErrorCode.INVALID_RESPONSE


async def test_unexpected_integrity_errors_are_raised() -> None:
    from sqlalchemy.exc import IntegrityError

    from digarta.ai import admin

    class Session:
        async def commit(self) -> None:
            raise IntegrityError("INSERT", {}, Exception("ck_ai_models_timeout_range"))

        async def rollback(self) -> None:
            pass

    with pytest.raises(IntegrityError):
        await admin._commit(Session(), "name_taken")  # type: ignore[arg-type]


PNG = b"\x89PNG\r\n\x1a\nsynthetic"


def _ocr() -> OcrRequest:
    return OcrRequest(model="vision", image_png=PNG, max_output_tokens=64, timeout_seconds=9)


async def test_openai_ocr_sends_one_valid_data_uri() -> None:
    seen: list[httpx2.Request] = []
    answer = {"choices": [{"message": {"content": "4711"}, "finish_reason": "stop"}]}
    provider = OpenAICompatibleProvider(_answering(answer, seen), "http://llm:8000/v1")
    assert await provider.recognize_text(_ocr()) == "4711"
    body = json.loads(seen[0].read())
    parts = body["messages"][0]["content"]
    url = next(p["image_url"]["url"] for p in parts if p["type"] == "image_url")
    prefix = "data:image/png;base64,"
    assert url.startswith(prefix)
    assert base64.b64decode(url.removeprefix(prefix), validate=True) == PNG
    assert (body["model"], body["max_tokens"]) == ("vision", 64)


async def test_ollama_ocr_sends_raw_base64() -> None:
    seen: list[httpx2.Request] = []
    answer = {"message": {"content": "4711"}, "done_reason": "stop"}
    provider = OllamaProvider(_answering(answer, seen), "http://llm:11434")
    assert await provider.recognize_text(_ocr()) == "4711"
    body = json.loads(seen[0].read())
    assert base64.b64decode(body["messages"][0]["images"][0], validate=True) == PNG
