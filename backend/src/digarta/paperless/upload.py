"""Uploading to Paperless-ngx and following the consumption task (ADR-0007, #29).

Paperless-ngx 3.x: ``POST /api/documents/post_document/`` returns a task UUID; the task
(``/api/tasks/?task_id=``) reports ``success`` with ``result_data.document_id`` or ``failure``,
with ``result_data.duplicate_of`` for files it already has. Its document checksum is the
SHA-256 of the original file, so a lost upload can be found again by checksum.
"""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from digarta.documents.metadata import RevisionContent
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import NOT_SENT, OutboundError, OutboundErrorCode
from digarta.paperless.api import ACCEPT, PaperlessError, api_url, get_json

UPLOAD_TIMEOUT_SECONDS: Final = 120.0
_TASK_ID: Final = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_MAX_ID: Final = 2**63 - 1


class UploadOutcome(StrEnum):
    REJECTED = "rejected"  # Paperless-ngx refused it: definitely not stored
    NOT_SENT = "not_sent"  # never reached Paperless-ngx
    UNCLEAR = "unclear"  # may have arrived: reconcile before any new upload


class UploadError(Exception):
    def __init__(self, outcome: UploadOutcome, code: str) -> None:
        super().__init__(f"{outcome.value}: {code}")
        self.outcome = outcome
        self.code = code


class TaskStatus(StrEnum):
    PENDING = "pending"
    STARTED = "started"
    SUCCESS = "success"
    FAILURE = "failure"
    REVOKED = "revoked"


@dataclass(frozen=True)
class TaskState:
    status: TaskStatus
    document_id: int | None = None
    duplicate_of: int | None = None


def form_fields(content: RevisionContent) -> dict[str, str | list[str]]:
    """The ``post_document`` form for exactly this revision (IDs were validated in #28)."""
    fields: dict[str, str | list[str]] = {"title": str(content.canonical()["title"])}
    if content.created is not None:
        # A datetime is expected; Paperless-ngx keeps the date in its own time zone.
        fields["created"] = f"{content.created.isoformat()}T00:00:00"
    if content.correspondent is not None:
        fields["correspondent"] = str(content.correspondent)
    if content.document_type is not None:
        fields["document_type"] = str(content.document_type)
    if content.tags:
        fields["tags"] = [str(tag) for tag in sorted(set(content.tags))]
    if content.archive_serial_number is not None:
        fields["archive_serial_number"] = str(content.archive_serial_number)
    if content.custom_fields:
        fields["custom_fields"] = json.dumps(
            {str(item.field): item.value for item in content.custom_fields}, sort_keys=True
        )
    return fields


async def upload(
    client: OutboundClient,
    base_url: str,
    token: str,
    path: Path,
    filename: str,
    content: RevisionContent,
) -> str:
    """Upload the file with the revision's metadata; return the Paperless-ngx task ID."""
    headers = {"Authorization": f"Token {token}", "Accept": ACCEPT}
    try:
        with path.open("rb") as handle:
            response = await client.request(
                "POST",
                api_url(base_url, "documents/post_document/"),
                headers=headers,
                data=form_fields(content),
                files={"document": (filename, handle, "application/pdf")},
                timeout_seconds=UPLOAD_TIMEOUT_SECONDS,
            )
    except OutboundError as exc:
        outcome = UploadOutcome.NOT_SENT if exc.code in NOT_SENT else UploadOutcome.UNCLEAR
        raise UploadError(outcome, exc.code.value) from None
    if 400 <= response.status_code < 500:
        code = "token_rejected" if response.status_code in {401, 403} else "paperless_rejected"
        raise UploadError(UploadOutcome.REJECTED, code)
    if response.status_code != 200:
        raise UploadError(UploadOutcome.UNCLEAR, OutboundErrorCode.INVALID_RESPONSE.value)
    try:
        task_id = json.loads(response.body)
    except ValueError:
        task_id = None
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise UploadError(UploadOutcome.UNCLEAR, OutboundErrorCode.INVALID_RESPONSE.value)
    return task_id


def _positive_id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= _MAX_ID:
        return None
    return value


def parse_task(body: object) -> TaskState | None:
    """The task from a ``/api/tasks/`` answer (list or paginated), ``None`` if not listed."""
    items = body.get("results") if isinstance(body, dict) else body
    if not isinstance(items, list):
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    if not items:
        return None
    task = items[0]
    if not isinstance(task, dict):
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    try:
        status = TaskStatus(str(task.get("status", "")).lower())
    except ValueError:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE) from None
    result = task.get("result_data")
    result = result if isinstance(result, dict) else {}
    return TaskState(
        status=status,
        document_id=_positive_id(result.get("document_id")),
        duplicate_of=_positive_id(result.get("duplicate_of")),
    )


async def get_task(
    client: OutboundClient, base_url: str, token: str, task_id: str
) -> TaskState | None:
    body, _ = await get_json(client, base_url, "tasks/", token, {"task_id": task_id})
    return parse_task(body)


async def find_by_checksum(
    client: OutboundClient, base_url: str, token: str, sha256: str
) -> int | None:
    """The Paperless-ngx document with this checksum that the token's user can see."""
    body, _ = await get_json(
        client,
        base_url,
        "documents/",
        token,
        {"checksum__iexact": sha256, "page_size": 1, "fields": "id"},
    )
    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    if not results or not isinstance(results[0], dict):
        return None
    return _positive_id(results[0].get("id"))
