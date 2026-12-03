"""Streamed structured answers of both adapters and the fake provider (#35)."""

import json
from collections.abc import Sequence
from typing import Any

import httpx2
import pytest

from digarta.ai.adapters import OllamaProvider, OpenAICompatibleProvider
from digarta.ai.provider import (
    AIError,
    AIErrorCode,
    ChatMessage,
    FakeProvider,
    ModelLimits,
    StructuredRequest,
    StructuredResult,
)
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist

ANSWER: dict[str, object] = {"reply": "Erledigt", "metadata": {"title": "Rechnung März"}}
TEXT = json.dumps(ANSWER, ensure_ascii=False)
PIECES = [TEXT[:9], TEXT[9:20], TEXT[20:]]
REQUEST = StructuredRequest(
    model="m1",
    system="Return JSON.",
    user="Titel kürzer",
    schema={"type": "object"},
    limits=ModelLimits(context_tokens=4096, max_output_tokens=256),
    history=[ChatMessage("user", "context"), ChatMessage("assistant", "Hallo")],
)


async def _resolve(host: str, port: int) -> Sequence[str]:
    return ["172.18.0.9"]


def _client(status: int, body: str, seen: list[httpx2.Request]) -> OutboundClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(status, content=body.encode())

    return OutboundClient(
        Allowlist.parse(["llm"]), 5, resolver=_resolve, transport=httpx2.MockTransport(handler)
    )


async def _collect(provider: Any) -> tuple[list[str], StructuredResult]:
    pieces: list[str] = []
    result = None
    async for item in provider.stream_structured(REQUEST):
        if isinstance(item, str):
            pieces.append(item)
        else:
            result = item
    assert result is not None
    return pieces, result


def _sse(*chunks: object, done: bool = True) -> str:
    lines = [": keep-alive", ""]
    lines += [f"data: {json.dumps(c)}\n" for c in chunks]
    return "\n".join(lines + (["data: [DONE]", ""] if done else []))


def _openai(status: int, body: str, seen: list[httpx2.Request]) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(_client(status, body, seen), "http://llm:8000/v1", "k")


def _ollama(status: int, body: str, seen: list[httpx2.Request]) -> OllamaProvider:
    return OllamaProvider(_client(status, body, seen), "http://llm:11434")


async def test_openai_server_sent_events() -> None:
    seen: list[httpx2.Request] = []
    body = _sse(
        {"choices": [{"delta": {"role": "assistant"}}]},
        *({"choices": [{"delta": {"content": p}, "finish_reason": None}]} for p in PIECES),
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 9}},
        {"choices": "x"},
    )
    pieces, result = await _collect(_openai(200, body, seen))
    assert pieces == PIECES
    assert (result.data, result.finish_reason) == (ANSWER, "stop")
    assert (result.input_tokens, result.output_tokens) == (50, 9)
    sent = json.loads(seen[0].content)
    assert (sent["stream"], sent["stream_options"]) == (True, {"include_usage": True})
    assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "user"]
    assert sent["messages"][-1]["content"] == "Titel kürzer"
    assert seen[0].headers["authorization"] == "Bearer k"


async def test_openai_without_done_marker() -> None:
    body = _sse({"choices": [{"delta": {"content": TEXT}}]}, done=False)
    pieces, result = await _collect(_openai(200, body, []))
    assert (pieces, result.data, result.finish_reason) == ([TEXT], ANSWER, None)


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (
            200,
            _sse({"choices": [{"delta": {"content": "{"}, "finish_reason": "length"}]}),
            AIErrorCode.OUTPUT_TRUNCATED,
        ),
        (200, "data: {broken\n", AIErrorCode.INVALID_RESPONSE),
        (200, "data: [1]\n", AIErrorCode.INVALID_RESPONSE),
        (200, _sse(), AIErrorCode.INVALID_RESPONSE),
        (401, "nope", AIErrorCode.KEY_REJECTED),
        (429, "slow down", AIErrorCode.RATE_LIMITED),
    ],
)
async def test_openai_stream_errors(status: int, body: str, code: AIErrorCode) -> None:
    with pytest.raises(AIError) as caught:
        await _collect(_openai(status, body, []))
    assert caught.value.code is code


async def test_ollama_lines() -> None:
    seen: list[httpx2.Request] = []
    lines = [
        json.dumps({"message": {"role": "assistant", "content": p}, "done": False}) for p in PIECES
    ]
    lines += [
        "",
        json.dumps(
            {
                "message": {"content": ""},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 70,
                "eval_count": 12,
            }
        ),
    ]
    pieces, result = await _collect(_ollama(200, "\n".join(lines) + "\n", seen))
    assert pieces == PIECES
    assert (result.data, result.input_tokens, result.output_tokens) == (ANSWER, 70, 12)
    sent = json.loads(seen[0].content)
    assert sent["stream"] is True
    assert len(sent["messages"]) == 4


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (
            200,
            json.dumps({"message": {"content": "{"}, "done": True, "done_reason": "length"}),
            AIErrorCode.OUTPUT_TRUNCATED,
        ),
        (
            200,
            json.dumps({"message": {"content": TEXT}, "done": False}),
            AIErrorCode.INVALID_RESPONSE,
        ),  # the stream ended early
        (200, "not json", AIErrorCode.INVALID_RESPONSE),
        (404, "{}", AIErrorCode.MODEL_NOT_FOUND),
    ],
)
async def test_ollama_stream_errors(status: int, body: str, code: AIErrorCode) -> None:
    with pytest.raises(AIError) as caught:
        await _collect(_ollama(status, body, []))
    assert caught.value.code is code


async def test_unreachable_and_budget() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    client = OutboundClient(
        Allowlist.parse(["llm"]), 5, resolver=_resolve, transport=httpx2.MockTransport(handler)
    )
    with pytest.raises(AIError) as caught:
        await _collect(OllamaProvider(client, "http://llm:11434"))
    assert caught.value.code is AIErrorCode.UNREACHABLE
    big = StructuredRequest(
        model="m1",
        system="s",
        user="u",
        schema={},
        limits=ModelLimits(context_tokens=600, max_output_tokens=256),
        history=[ChatMessage("user", "x" * 3000)],
    )
    with pytest.raises(AIError) as caught:
        async for _ in OpenAICompatibleProvider(client, "http://llm:8000/v1").stream_structured(
            big
        ):
            pass  # pragma: no cover
    assert caught.value.code is AIErrorCode.CONTEXT_TOO_LONG


async def test_fake_provider_streams_in_pieces() -> None:
    fake = FakeProvider(answers=[ANSWER], chunk=5)
    pieces, result = await _collect(fake)
    assert "".join(pieces) == TEXT
    assert all(len(p) <= 5 for p in pieces)
    assert result.data == ANSWER
    assert fake.requests == [REQUEST]
