"""Validation errors without the submitted values (0.8.0).

FastAPI's default 422 answer echoes every rejected value in ``input``. For secrets (API keys,
Paperless-ngx tokens, passwords) that would send them back in plain text, and into any log
or proxy that records responses. DIGARTA answers with the location, type, message and limits
only; clients never need the value they just sent.
"""

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

# Keys of a pydantic error that never contain the submitted value.
SAFE_KEYS = ("type", "loc", "msg")
SAFE_CONTEXT = ("max_length", "min_length", "ge", "le", "gt", "lt", "pattern", "expected")


def _clean(error: Any) -> dict[str, Any]:
    if not isinstance(error, dict):
        return {"msg": "invalid"}
    cleaned = {key: error[key] for key in SAFE_KEYS if key in error}
    context = error.get("ctx")
    if isinstance(context, dict):
        safe = {key: context[key] for key in SAFE_CONTEXT if key in context}
        if safe:
            cleaned["ctx"] = safe
    return cleaned


async def validation_error(_: Request, exc: Exception) -> JSONResponse:
    errors = exc.errors() if isinstance(exc, RequestValidationError) else []
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": jsonable_encoder([_clean(error) for error in errors])},
    )


def install(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error)
