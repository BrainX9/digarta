"""Tasks (0.6.0, ADR-0015): documents marked as tasks in Paperless-ngx, and open invoices."""

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from digarta.api.v1.invoices import InvoiceSyncInfo, NamedRef, _edit_error, _syncs
from digarta.api.v1.paperless import get_outbound_client, get_secret_box
from digarta.auth.dependencies import CurrentPrincipal, DbSession
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.invoices import editing, listing, tasklist
from digarta.outbound.client import OutboundClient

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
    due_on: dt.date | None = Field(default=None, description="Only for open invoices")
    due_state: listing.DueState = listing.DueState.NONE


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
                due_on=r.due_on if kind is not tasklist.TaskKind.TASK else None,
                due_state=r.due_state
                if kind is not tasklist.TaskKind.TASK
                else listing.DueState.NONE,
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
