from unittest.mock import MagicMock

import pytest
import structlog

from digarta.audit.models import AuditEvent
from digarta.audit.service import (
    MAX_DETAIL_VALUE_LENGTH,
    InvalidAuditEventError,
    Outcome,
    record_event,
    validate_details,
)


def test_accepts_allowlisted_scalars() -> None:
    details = {"reason": "bad password", "attempt": 3, "count": 1.5, "scope": None, "role": True}
    assert validate_details(details) == details


@pytest.mark.parametrize(
    ("details", "message"),
    [
        ({"document_text": "Invoice …"}, "not allowed"),
        ({"reason": "x" * (MAX_DETAIL_VALUE_LENGTH + 1)}, "exceeds"),
        ({"reason": {"nested": "value"}}, "scalar"),
        ({"reason": ["list"]}, "scalar"),
    ],
)
def test_rejects_unsafe_details(details: dict[str, object], message: str) -> None:
    with pytest.raises(InvalidAuditEventError, match=message):
        validate_details(details)


async def test_record_event_adds_to_session_with_request_id() -> None:
    session = MagicMock()
    structlog.contextvars.bind_contextvars(request_id="req-12345678")
    try:
        event = await record_event(
            session, action="auth.login.failed", outcome=Outcome.FAILURE, details={"attempt": 2}
        )
    finally:
        structlog.contextvars.clear_contextvars()
    session.add.assert_called_once_with(event)
    assert isinstance(event, AuditEvent)
    assert event.request_id == "req-12345678"
    assert event.outcome == "failure"
    assert event.details == {"attempt": 2}


@pytest.mark.parametrize("action", ["login", "Auth.Login", "auth..x", "auth.login; drop", ""])
async def test_rejects_invalid_action(action: str) -> None:
    with pytest.raises(InvalidAuditEventError, match="invalid audit action"):
        await record_event(MagicMock(), action=action, outcome=Outcome.SUCCESS)
