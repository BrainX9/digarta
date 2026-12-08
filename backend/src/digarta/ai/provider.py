"""The provider interface (ADR-0008): one contract for local and external AI providers.

Adapters translate it to a provider's API. Business logic only sees this module, so it is
testable with ``FakeProvider``. Provider answers are untrusted: only the JSON object of a
structured completion is returned, and errors are reduced to codes.
"""

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, Protocol

# Deliberately cautious: about 3 characters per token for German and English text.
CHARS_PER_TOKEN: Final = 3
MAX_RESPONSE_BYTES: Final = 2 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS: Final = 120
MAX_TIMEOUT_SECONDS: Final = 600


class ProviderKind(StrEnum):
    OPENAI_COMPATIBLE = "openai_compatible"
    OLLAMA = "ollama"


class StructuredOutput(StrEnum):
    JSON_SCHEMA = "json_schema"  # the provider enforces the schema
    JSON_OBJECT = "json_object"  # JSON only; the schema is checked afterwards


class AIErrorCode(StrEnum):
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    TARGET_BLOCKED = "target_blocked"
    HTTPS_REQUIRED = "https_required"
    KEY_REJECTED = "key_rejected"
    MODEL_NOT_FOUND = "model_not_found"
    REJECTED = "rejected"
    RATE_LIMITED = "rate_limited"
    INVALID_RESPONSE = "invalid_response"
    OUTPUT_TRUNCATED = "output_truncated"
    CONTEXT_TOO_LONG = "context_too_long"


class AIError(Exception):
    def __init__(self, code: AIErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


@dataclass(frozen=True)
class DiscoveredModel:
    name: str
    context_tokens: int | None = None


@dataclass(frozen=True)
class ModelLimits:
    context_tokens: int
    max_output_tokens: int
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    structured_output: StructuredOutput = StructuredOutput.JSON_SCHEMA


@dataclass(frozen=True)
class ChatMessage:
    role: str  # "user" or "assistant"
    content: str


@dataclass(frozen=True)
class StructuredRequest:
    model: str
    system: str
    user: str
    schema: Mapping[str, object]
    limits: ModelLimits
    schema_name: str = "result"
    # Earlier turns between the system text and ``user`` (the chat, #35).
    history: Sequence[ChatMessage] = ()

    def messages(self) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": self.system},
            *({"role": m.role, "content": m.content} for m in self.history),
            {"role": "user", "content": self.user},
        ]


@dataclass(frozen=True)
class StructuredResult:
    data: dict[str, object]
    finish_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


# Text recognition from a page image (0.8.0, ADR-0023). The answer is plain text, treated as
# untrusted like every provider answer; the caller cleans and limits it.
OCR_PROMPT: Final = (
    "Transcribe all text in this image exactly as written, line by line, in reading order. "
    "Keep the original language, spelling, numbers and line breaks. Do not translate, "
    "summarise, explain or add anything. If the image contains no text, answer with nothing."
)


@dataclass(frozen=True)
class OcrRequest:
    model: str
    image_png: bytes
    max_output_tokens: int
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    prompt: str = OCR_PROMPT


def ocr_text(content: object) -> str:
    """The text of an OCR answer (a string), else ``invalid_response``."""
    if not isinstance(content, str):
        raise AIError(AIErrorCode.INVALID_RESPONSE)
    return content


def estimate_tokens(*texts: str) -> int:
    return sum(len(text) for text in texts) // CHARS_PER_TOKEN + 1


def check_budget(request: StructuredRequest) -> None:
    """Refuse requests that cannot fit before anything is sent."""
    schema = json.dumps(request.schema, separators=(",", ":"))
    needed = estimate_tokens(
        request.system, request.user, schema, *(m.content for m in request.history)
    )
    if needed + request.limits.max_output_tokens > request.limits.context_tokens:
        raise AIError(AIErrorCode.CONTEXT_TOO_LONG)


def parse_object(content: object) -> dict[str, object]:
    """The JSON object in ``content`` (a string from the provider), else ``invalid_response``."""
    if not isinstance(content, str):
        raise AIError(AIErrorCode.INVALID_RESPONSE)
    text = content.strip()
    if text.startswith("```"):  # some models wrap JSON in a code fence despite JSON mode
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
    except ValueError:
        raise AIError(AIErrorCode.INVALID_RESPONSE) from None
    if not isinstance(data, dict):
        raise AIError(AIErrorCode.INVALID_RESPONSE)
    return data


def error_for_status(status: int) -> AIError:
    if status in {401, 403}:
        return AIError(AIErrorCode.KEY_REJECTED)
    if status == 404:
        return AIError(AIErrorCode.MODEL_NOT_FOUND)
    if status == 429:
        return AIError(AIErrorCode.RATE_LIMITED)
    if 400 <= status < 500:
        return AIError(AIErrorCode.REJECTED)
    return AIError(AIErrorCode.INVALID_RESPONSE)


class AIProvider(Protocol):
    """What every adapter offers."""

    async def list_models(self) -> list[DiscoveredModel]: ...

    async def complete_structured(self, request: StructuredRequest) -> StructuredResult: ...

    def stream_structured(
        self, request: StructuredRequest
    ) -> AsyncIterator[str | StructuredResult]:
        """Pieces of the raw JSON answer as they arrive, then the complete result (#35)."""
        ...

    async def recognize_text(self, request: OcrRequest) -> str:
        """The text in a page image (models with image input, 0.8.0)."""
        ...


@dataclass
class FakeProvider:
    """A provider without network: returns ``answers`` in order and records the requests."""

    answers: list[dict[str, object] | AIError] = field(default_factory=list)
    models: list[DiscoveredModel] = field(default_factory=list)
    requests: list[StructuredRequest] = field(default_factory=list)
    chunk: int = 7
    ocr_answers: list[str | AIError] = field(default_factory=list)
    ocr_requests: list[OcrRequest] = field(default_factory=list)

    async def list_models(self) -> list[DiscoveredModel]:
        return list(self.models)

    async def complete_structured(self, request: StructuredRequest) -> StructuredResult:
        check_budget(request)
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else AIError(AIErrorCode.INVALID_RESPONSE)
        if isinstance(answer, AIError):
            raise answer
        return StructuredResult(data=answer, finish_reason="stop")

    async def stream_structured(
        self, request: StructuredRequest
    ) -> AsyncIterator[str | StructuredResult]:
        """Streams the JSON of the next answer in pieces of ``chunk`` characters."""
        result = await self.complete_structured(request)
        text = json.dumps(result.data, ensure_ascii=False)
        for start in range(0, len(text), self.chunk):
            yield text[start : start + self.chunk]
        yield result

    async def recognize_text(self, request: OcrRequest) -> str:
        self.ocr_requests.append(request)
        answer = self.ocr_answers.pop(0) if self.ocr_answers else AIError(AIErrorCode.TIMEOUT)
        if isinstance(answer, AIError):
            raise answer
        return answer
