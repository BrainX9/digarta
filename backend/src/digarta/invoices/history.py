"""Task history and task records (0.7.0, ADR-0021).

The task field in Paperless-ngx stays the one truth for "open". DIGARTA keeps, per connection
(user and instance) and Paperless-ngx document, a record with the last known status and a
history of events: flagged, edited (field names only), due date changed, done, reopened,
removed in Paperless-ngx. Failed attempts are recorded with ``outcome = failure`` and never
change the status: "done" is stored only after Paperless-ngx confirmed it.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.invoices.models import TaskEvent, TaskRecord


class Event(StrEnum):
    FLAGGED = "flagged"
    EDITED = "edited"
    DUE_CHANGED = "due_changed"
    DONE = "done"
    REOPENED = "reopened"
    REMOVED = "removed"  # the task field was unset in Paperless-ngx (seen by the sync)


class Origin(StrEnum):
    DIGARTA = "digarta"
    PAPERLESS = "paperless"
    IMPORT = "import"


OPENING = frozenset({Event.FLAGGED, Event.REOPENED})
CLOSING = frozenset({Event.DONE, Event.REMOVED})


@dataclass(frozen=True)
class Snapshot:
    """What the list shows of a task that is no longer in the cache."""

    title: str | None = None
    correspondent_id: int | None = None
    document_type_id: int | None = None
    created: date | None = None

    @classmethod
    def of(cls, item: Mapping[str, object]) -> Snapshot:
        def number(key: str) -> int | None:
            value = item.get(key)
            return value if isinstance(value, int) and not isinstance(value, bool) else None

        title, created = item.get("title"), item.get("created")
        return cls(
            title=title[:255] if isinstance(title, str) else None,
            correspondent_id=number("correspondent_id"),
            document_type_id=number("document_type_id"),
            created=created if isinstance(created, date) else None,
        )


async def _upsert(
    db: AsyncSession,
    connection_id: uuid.UUID,
    paperless_id: int,
    *,
    now: datetime,
    status: str | None,
    snapshot: Snapshot | None,
    flagged: bool = False,
) -> None:
    values: dict[str, object] = {"updated_at": now}
    if status is not None:
        values["status"] = status
        values["done_at"] = now if status == "done" else None
        if status == "open" and flagged:
            values["flagged_at"] = now
    if snapshot is not None:
        values |= {
            "title": snapshot.title,
            "correspondent_id": snapshot.correspondent_id,
            "document_type_id": snapshot.document_type_id,
            "created": snapshot.created,
        }
    statement = insert(TaskRecord).values(
        connection_id=connection_id,
        paperless_id=paperless_id,
        status=values.get("status", "open"),
        **{k: v for k, v in values.items() if k != "status"},
    )
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[TaskRecord.connection_id, TaskRecord.paperless_id], set_=values
        )
    )


async def record(
    db: AsyncSession,
    connection_id: uuid.UUID,
    paperless_id: int,
    event: Event,
    *,
    now: datetime,
    origin: Origin = Origin.DIGARTA,
    actor: uuid.UUID | None = None,
    fields: Sequence[str] = (),
    error: str | None = None,
    snapshot: Snapshot | None = None,
) -> None:
    """Add an event (in the caller's transaction); a successful one updates the record."""
    db.add(
        TaskEvent(
            connection_id=connection_id,
            paperless_id=paperless_id,
            event=event.value,
            outcome="failure" if error else "success",
            origin=origin.value,
            actor_user_id=actor,
            fields=sorted(set(fields))[:50],
            error_code=error[:64] if error else None,
            created_at=now,
        )
    )
    if error:
        return
    status = "open" if event in OPENING else "done" if event in CLOSING else None
    await _upsert(
        db,
        connection_id,
        paperless_id,
        now=now,
        status=status,
        snapshot=snapshot,
        flagged=event is Event.FLAGGED,
    )


async def tracked(db: AsyncSession, connection_id: uuid.UUID, paperless_id: int) -> bool:
    found = await db.scalar(
        select(TaskRecord.paperless_id).where(
            TaskRecord.connection_id == connection_id, TaskRecord.paperless_id == paperless_id
        )
    )
    return found is not None


async def reconcile(
    db: AsyncSession,
    connection_id: uuid.UUID,
    items: Iterable[Mapping[str, object]],
    task_field: int | None,
    *,
    now: datetime,
) -> None:
    """After a complete sync (not truncated, no error): tasks Paperless-ngx has marked are
    open, tracked tasks no longer marked were done there. Called in the sync's transaction."""
    if task_field is None:
        return
    marked: dict[int, Snapshot] = {}
    for item in items:
        fields = item.get("custom_fields")
        values = (
            {f.get("field"): f.get("value") for f in fields if isinstance(f, dict)}
            if isinstance(fields, list)
            else {}
        )
        paperless_id = item.get("paperless_id")
        if values.get(task_field) is True and isinstance(paperless_id, int):
            marked[paperless_id] = Snapshot.of(item)
    known = {
        r.paperless_id: r.status
        for r in await db.scalars(
            select(TaskRecord).where(TaskRecord.connection_id == connection_id)
        )
    }
    for paperless_id, snapshot in marked.items():
        status = known.get(paperless_id)
        if status is None:
            await record(
                db, connection_id, paperless_id, Event.FLAGGED,
                now=now, origin=Origin.PAPERLESS, snapshot=snapshot,
            )  # fmt: skip
        elif status == "done":
            await record(
                db, connection_id, paperless_id, Event.REOPENED,
                now=now, origin=Origin.PAPERLESS, snapshot=snapshot,
            )  # fmt: skip
        else:
            await _upsert(db, connection_id, paperless_id, now=now, status=None, snapshot=snapshot)
    for paperless_id, status in known.items():
        if status == "open" and paperless_id not in marked:
            await record(
                db, connection_id, paperless_id, Event.REMOVED, now=now, origin=Origin.PAPERLESS
            )


async def events(
    db: AsyncSession, connection_id: uuid.UUID, paperless_id: int, *, limit: int = 200
) -> list[TaskEvent]:
    return list(
        await db.scalars(
            select(TaskEvent)
            .where(TaskEvent.connection_id == connection_id, TaskEvent.paperless_id == paperless_id)
            .order_by(TaskEvent.created_at.desc(), TaskEvent.id.desc())
            .limit(limit)
        )
    )


async def record_of(
    db: AsyncSession, connection_id: uuid.UUID, paperless_id: int
) -> TaskRecord | None:
    return await db.scalar(
        select(TaskRecord).where(
            TaskRecord.connection_id == connection_id, TaskRecord.paperless_id == paperless_id
        )
    )


async def refresh(
    db: AsyncSession, connection_id: uuid.UUID, paperless_id: int, snapshot: Snapshot, now: datetime
) -> None:
    """Update the list snapshot of a tracked task (e.g. when it is opened); nothing else."""
    if await tracked(db, connection_id, paperless_id):
        await _upsert(db, connection_id, paperless_id, now=now, status=None, snapshot=snapshot)
        await db.commit()
