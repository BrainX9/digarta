"""Tasks (0.6.0, ADR-0015): documents marked as tasks in Paperless-ngx, and open invoices."""

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from digarta.api.v1.invoices import (
    FieldValueInfo,
    InvoiceSyncInfo,
    NamedRef,
    _edit_error,
    _syncs,
)
from digarta.api.v1.paperless import get_outbound_client, get_secret_box
from digarta.auth.dependencies import AdminPrincipal, CurrentPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.documents.metadata import CustomFieldValue
from digarta.invoices import editing, history, listing, notes, taskdetail, tasklist
from digarta.outbound.client import OutboundClient
from digarta.paperless.models import PaperlessConnection

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


class TaskItem(BaseModel):
    instance_id: uuid.UUID
    instance_name: str
    paperless_id: int
    paperless_url: str
    title: str
    correspondent: NamedRef | None
    document_type: NamedRef | None
    created: dt.date | None
    kind: tasklist.TaskKind = Field(
        description="task (marked), invoice (open invoice only) or both"
    )
    due_on: dt.date | None = Field(default=None, description="Due date (invoices and tasks)")
    due_state: listing.DueState = listing.DueState.NONE
    status: tasklist.TaskStatus = Field(
        default=tasklist.TaskStatus.OPEN, description="open or done (0.7.0)"
    )
    done_at: dt.datetime | None = Field(
        default=None, description="When it was done (None: open, or not known)"
    )


class TaskList(BaseModel):
    items: list[TaskItem] = Field(description="Only the requested page")
    total: int
    page: int
    page_size: int
    show_invoices: bool = Field(description="Open invoices are included (the user's choice)")
    correspondents: list[NamedRef]
    document_types: list[NamedRef]
    syncs: list[InvoiceSyncInfo]


@router.get("", response_model=TaskList)
async def list_tasks(
    principal: CurrentPrincipal,
    db: DbSession,
    show_invoices: Annotated[
        bool | None, Query(description="Omitted: the user's stored choice (default true)")
    ] = None,
    correspondent: int | None = None,
    document_type: int | None = None,
    instance: uuid.UUID | None = None,
    sort: listing.SortOrder = listing.SortOrder.CREATED,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(description="25, 50 or 100")] = 25,
    today: Annotated[dt.date | None, Query(description="The user's calendar day")] = None,
    task_status: Annotated[
        tasklist.TaskStatus,
        Query(alias="status", description="open (default), done or all (0.7.0)"),
    ] = tasklist.TaskStatus.OPEN,
) -> TaskList:
    """One page of the user's tasks from the own connections (cached; see POST /invoices/sync)."""
    if page_size not in listing.PAGE_SIZES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "page_size must be 25, 50 or 100"
        )
    if show_invoices is None:
        show_invoices = await tasklist.show_invoices(db, principal.user_id)
    result = await tasklist.list_tasks(
        db,
        principal.user_id,
        show_invoices=show_invoices,
        correspondent_id=correspondent,
        document_type_id=document_type,
        instance_id=instance,
        sort=sort,
        page=page,
        page_size=page_size,
        today=today,
        status=task_status,
    )
    return TaskList(
        items=[
            TaskItem(
                instance_id=r.instance_id,
                instance_name=r.instance_name,
                paperless_id=r.paperless_id,
                paperless_url=r.paperless_url,
                title=r.title,
                correspondent=NamedRef(id=r.correspondent.id, name=r.correspondent.name)
                if r.correspondent
                else None,
                document_type=NamedRef(id=r.document_type.id, name=r.document_type.name)
                if r.document_type
                else None,
                created=r.created,
                kind=kind,
                # 0.6.5: the due date is shared by invoices and tasks ("due on").
                due_on=r.due_on,
                due_state=listing.DueState.NONE
                if kind is tasklist.TaskKind.TASK and r.due_state is listing.DueState.PAID
                else r.due_state,
                status=tasklist.TaskStatus.DONE
                if (r.instance_id, r.paperless_id) in result.done
                else tasklist.TaskStatus.OPEN,
                done_at=result.done.get((r.instance_id, r.paperless_id)),
            )
            for r, kind in result.items
        ],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        show_invoices=show_invoices,
        correspondents=[NamedRef(id=n.id, name=n.name) for n in result.correspondents],
        document_types=[NamedRef(id=n.id, name=n.name) for n in result.document_types],
        syncs=_syncs(list(await listing.sync_states(db, principal.user_id))),
    )


class TaskView(BaseModel):
    show_invoices: bool


@router.put("/view", response_model=TaskView)
async def save_task_view(body: TaskView, principal: CurrentPrincipal, db: DbSession) -> TaskView:
    """Store whether the current user's task list includes open invoices."""
    await tasklist.save_show_invoices(db, principal.user_id, body.show_invoices)
    return body


class CompleteResult(BaseModel):
    changed: bool = Field(description="false: the task was already done in Paperless-ngx")


_COMPLETE_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Not a synced document of the user"},
    409: {
        "description": "not_configured, encryption_unavailable, token_unreadable, "
        "or a Paperless-ngx code (permission_denied, unavailable, …): nothing was changed"
    },
}


@router.post(
    "/{instance_id}/{paperless_id}/complete",
    response_model=CompleteResult,
    responses=_COMPLETE_ERRORS,
)
async def complete_task(
    instance_id: uuid.UUID,
    paperless_id: int,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> CompleteResult:
    """Set only the task field to false in Paperless-ngx (with the user's own token)."""
    try:
        changed = await tasklist.complete(
            db, principal, instance_id, paperless_id, box=box, client=client
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return CompleteResult(changed=changed)


# --- Task detail view (0.6.5, ADR-0017) -------------------------------------------------------


class TaskDetailInfo(BaseModel):
    instance_id: uuid.UUID
    instance_name: str
    paperless_id: int
    paperless_url: str
    modified: str = Field(description="Send it back when saving (conflict check)")
    title: str
    created: dt.date | None
    correspondent: int | None
    document_type: int | None
    tags: list[int]
    archive_serial_number: int | None
    added: dt.datetime | None
    custom_fields: list[FieldValueInfo] = Field(
        description="Values DIGARTA can show; send them all back (a missing one is removed)"
    )
    locked_fields: list[int] = Field(
        description="Custom fields with a value DIGARTA cannot show; always kept unchanged"
    )
    task_field: int | None = Field(description="None: no task field for this instance")
    due_field: int | None = Field(description="The due date (shared with invoices)")
    is_invoice: bool = Field(description="The document type is an invoice type")
    is_open: bool = Field(description="Marked as a task (task field true)")
    preview: taskdetail.Preview = Field(description="thumbnail or link (admin setting)")

    @classmethod
    def of(cls, d: taskdetail.TaskDetail) -> TaskDetailInfo:
        return cls(
            instance_id=d.instance.id,
            instance_name=d.instance.name,
            paperless_id=d.paperless_id,
            paperless_url=f"{d.instance.base_url.rstrip('/')}/documents/{d.paperless_id}/details",
            modified=d.modified,
            title=d.title,
            created=d.created,
            correspondent=d.correspondent,
            document_type=d.document_type,
            tags=d.tags,
            archive_serial_number=d.archive_serial_number,
            added=d.added,
            custom_fields=[
                FieldValueInfo(field=int(str(f["field"])), value=f.get("value"))
                for f in d.custom_fields
            ],
            locked_fields=d.locked_fields,
            task_field=d.task_field,
            due_field=d.due_field,
            is_invoice=d.is_invoice,
            is_open=d.is_open,
            preview=d.preview,
        )


class SaveTask(BaseModel):
    """The whole form; only fields that differ from Paperless-ngx are written."""

    model_config = ConfigDict(extra="forbid")

    modified: str = Field(max_length=64)
    title: str = Field(min_length=1, max_length=128)
    created: dt.date | None = None
    correspondent: int | None = Field(default=None, ge=1)
    document_type: int | None = Field(default=None, ge=1)
    tags: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list, max_length=100)
    archive_serial_number: int | None = Field(default=None, ge=0, le=4_294_967_295)
    custom_fields: list[CustomFieldValue] = Field(default_factory=list, max_length=100)
    task: bool | None = Field(
        default=None, description="false: done, true: reopen, null: leave the task field alone"
    )


class SavedTask(BaseModel):
    task: TaskDetailInfo
    changed: int = Field(description="Number of changed fields; 0: nothing was written")


_DETAIL_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Not a synced or transferred document of the user"},
    409: {
        "description": "conflict (changed in Paperless-ngx meanwhile), invalid_metadata with "
        "errors, not_configured, not_connected, metadata_unavailable, encryption_unavailable, "
        "token_unreadable, or a Paperless-ngx code"
    },
}


@router.get(
    "/{instance_id}/{paperless_id}", response_model=TaskDetailInfo, responses=_DETAIL_ERRORS
)
async def get_task(
    instance_id: uuid.UUID,
    paperless_id: int,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> TaskDetailInfo:
    """The document as Paperless-ngx has it now (live, with the user's own token)."""
    try:
        detail = await taskdetail.load(
            db, principal, instance_id, paperless_id, box=box, client=client
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return TaskDetailInfo.of(detail)


@router.put("/{instance_id}/{paperless_id}", response_model=SavedTask, responses=_DETAIL_ERRORS)
async def save_task(
    instance_id: uuid.UUID,
    paperless_id: int,
    body: SaveTask,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> SavedTask:
    """Write the form to Paperless-ngx; with ``task`` also done/reopen, all in one PATCH."""
    try:
        detail, changed = await taskdetail.save(
            db,
            principal,
            instance_id,
            paperless_id,
            taskdetail.TaskChanges(
                title=body.title,
                created=body.created,
                correspondent=body.correspondent,
                document_type=body.document_type,
                tags=body.tags,
                archive_serial_number=body.archive_serial_number,
                custom_fields=body.custom_fields,
                task=body.task,
            ),
            modified=body.modified,
            box=box,
            client=client,
            now=now,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return SavedTask(task=TaskDetailInfo.of(detail), changed=changed)


@router.get(
    "/{instance_id}/{paperless_id}/thumbnail",
    response_class=Response,
    responses={
        200: {"content": {"image/webp": {}, "image/png": {}, "image/jpeg": {}}},
        **_DETAIL_ERRORS,
    },
)
async def get_task_thumbnail(
    instance_id: uuid.UUID,
    paperless_id: int,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> Response:
    """The Paperless-ngx thumbnail (only if admins chose thumbnails); never cached."""
    try:
        image = await taskdetail.thumbnail(
            db, principal, instance_id, paperless_id, box=box, client=client
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "thumbnail not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return Response(
        content=image.body,
        media_type=image.media_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


# --- Paperless-ngx notes (0.6.5, ADR-0017) ------------------------------------------------------


class NoteInfo(BaseModel):
    id: int
    text: str = Field(description="Untrusted; render as Markdown without HTML")
    markdown: bool = Field(description="false: stored as plain text")
    created: dt.datetime | None
    author: str | None
    own: bool = Field(description="Written by the user's own Paperless-ngx account")


class NoteList(BaseModel):
    notes: list[NoteInfo] = Field(description="Newest first")


class NewNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=notes.MAX_NOTE_LENGTH)


_NOTE_ERRORS: dict[int | str, dict[str, Any]] = {
    403: {"description": "not_own or owner_unknown: only own notes can be deleted"},
    404: {"description": "Not a synced or transferred document of the user, or no such note"},
    409: {
        "description": "empty_note, not_connected, encryption_unavailable, token_unreadable, "
        "or a Paperless-ngx code (permission_denied, rejected, …): nothing was changed"
    },
}


def _notes(items: list[notes.Note]) -> NoteList:
    return NoteList(
        notes=[
            NoteInfo(
                id=n.id,
                text=n.text,
                markdown=n.markdown,
                created=n.created,
                author=n.author,
                own=n.own,
            )
            for n in items
        ]
    )


@router.get("/{instance_id}/{paperless_id}/notes", response_model=NoteList, responses=_NOTE_ERRORS)
async def get_notes(
    instance_id: uuid.UUID,
    paperless_id: int,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> NoteList:
    """All notes of the document in Paperless-ngx (live, with the user's own token)."""
    try:
        items = await notes.list_notes(
            db, principal, instance_id, paperless_id, box=box, client=client
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return _notes(items)


@router.post(
    "/{instance_id}/{paperless_id}/notes",
    response_model=NoteList,
    status_code=status.HTTP_201_CREATED,
    responses=_NOTE_ERRORS,
)
async def create_note(
    instance_id: uuid.UUID,
    paperless_id: int,
    body: NewNote,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> NoteList:
    """Add a Markdown note in Paperless-ngx; returns all notes afterwards."""
    try:
        items = await notes.add_note(
            db, principal, instance_id, paperless_id, body.text, box=box, client=client
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return _notes(items)


@router.delete(
    "/{instance_id}/{paperless_id}/notes/{note_id}",
    response_model=NoteList,
    responses=_NOTE_ERRORS,
)
async def delete_note(
    instance_id: uuid.UUID,
    paperless_id: int,
    note_id: int,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> NoteList:
    """Delete one of the user's own notes; returns all notes afterwards."""
    try:
        items = await notes.delete_note(
            db, principal, instance_id, paperless_id, note_id, box=box, client=client
        )
    except ObjectNotFoundError, notes.NoteNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "note not found") from None
    except notes.NoteForbiddenError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, exc.reason) from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return _notes(items)


class TaskEventInfo(BaseModel):
    event: str = Field(description="flagged, edited, due_changed, done, reopened, removed")
    outcome: str = Field(description="success or failure")
    origin: str = Field(description="digarta, paperless (seen by the sync) or import")
    by_me: bool = Field(description="Done by the signed-in user in DIGARTA")
    fields: list[str] = Field(description="Changed fields (names only)")
    error_code: str | None
    created_at: dt.datetime


class TaskHistoryInfo(BaseModel):
    status: str | None = Field(description="open, done or None (DIGARTA has no record yet)")
    flagged_at: dt.datetime | None = Field(description="None: not known")
    done_at: dt.datetime | None
    events: list[TaskEventInfo] = Field(description="Newest first, at most 200")


@router.get(
    "/{instance_id}/{paperless_id}/history",
    response_model=TaskHistoryInfo,
    responses={404: {"description": "No connection of the user to this instance"}},
)
async def get_task_history(
    instance_id: uuid.UUID, paperless_id: int, principal: CurrentPrincipal, db: DbSession
) -> TaskHistoryInfo:
    """The history of one task of the user (0.7.0, ADR-0021); only the user's own records."""
    connection_id = await db.scalar(
        select(PaperlessConnection.id).where(
            PaperlessConnection.user_id == principal.user_id,
            PaperlessConnection.instance_id == instance_id,
        )
    )
    if connection_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found")
    task = await history.record_of(db, connection_id, paperless_id)
    events = await history.events(db, connection_id, paperless_id)
    return TaskHistoryInfo(
        status=task.status if task else None,
        flagged_at=task.flagged_at if task else None,
        done_at=task.done_at if task else None,
        events=[
            TaskEventInfo(
                event=e.event,
                outcome=e.outcome,
                origin=e.origin,
                by_me=e.actor_user_id == principal.user_id,
                fields=list(e.fields),
                error_code=e.error_code,
                created_at=e.created_at,
            )
            for e in events
        ],
    )


settings_router = APIRouter(prefix="/api/v1/admin/settings", tags=["admin"])


class TaskSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview: taskdetail.Preview = Field(
        description="thumbnail: DIGARTA shows the Paperless-ngx thumbnail; link: only a link"
    )


@settings_router.get("/tasks", response_model=TaskSettings)
async def get_task_settings(_: AdminPrincipal, db: DbSession) -> TaskSettings:
    return TaskSettings(preview=await taskdetail.preview_mode(db))


@settings_router.put("/tasks", response_model=TaskSettings)
async def update_task_settings(
    body: TaskSettings, principal: AdminPrincipal, db: DbSession, now: Now
) -> TaskSettings:
    """How the task detail view shows the document (for all users)."""
    return TaskSettings(
        preview=await taskdetail.set_preview_mode(db, principal, body.preview, now=now)
    )
