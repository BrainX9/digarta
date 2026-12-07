"""Automation rules of the signed-in user and the admin's permission switch (0.7.0, ADR-0019).

Web session with CSRF only (no API keys). Every rule belongs to its owner; foreign IDs answer
404. Admins see the user list with one switch, "automation allowed"; they never see other
users' rules or documents.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from digarta.audit.service import Outcome, record_event
from digarta.auth.dependencies import AdminPrincipal, CurrentPrincipal, DbSession
from digarta.auth.permissions import ObjectNotFoundError
from digarta.ingestion.models import Document
from digarta.rules import automations, runner
from digarta.rules.automation import Actions, AutomationBody
from digarta.rules.model import AutomationCondition, Consequence
from digarta.rules.models import AutomationRule
from digarta.users.models import Role, User

router = APIRouter(prefix="/api/v1/rules/automations", tags=["rules"])
admin_router = APIRouter(prefix="/api/v1/admin/users", tags=["admin"])


class AutomationInfo(BaseModel):
    id: uuid.UUID
    position: int
    enabled: bool
    name: str
    conditions: list[AutomationCondition]
    actions: Actions | None = Field(description="None if the stored rule is no longer valid")
    valid: bool
    last_run_at: datetime | None
    last_status: str | None
    created_at: datetime
    updated_at: datetime
    version: int


def _info(rule: AutomationRule) -> AutomationInfo:
    body = automations.body_of(rule)
    return AutomationInfo(
        id=rule.id,
        position=rule.position,
        enabled=rule.enabled,
        name=body.name if body else str(rule.body.get("name", "")),
        conditions=list(body.conditions) if body else [],
        actions=body.actions if body else None,
        valid=body is not None,
        last_run_at=rule.last_run_at,
        last_status=rule.last_status,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
        version=rule.version,
    )


class AutomationProblem(BaseModel):
    detail: str
    problems: list[str] = []


def _problem(exc: automations.AutomationError) -> JSONResponse:
    code = {
        "invalid_rule": status.HTTP_422_UNPROCESSABLE_CONTENT,
        "not_allowed": status.HTTP_403_FORBIDDEN,
    }.get(exc.reason, status.HTTP_409_CONFLICT)
    body = AutomationProblem(detail=exc.reason, problems=exc.problems)
    return JSONResponse(status_code=code, content=body.model_dump())


_ERRORS: dict[int | str, dict[str, Any]] = {
    403: {
        "model": AutomationProblem,
        "description": "not_allowed: sensitive actions need the admin's permission (problems: "
        "lower_class, ai, approve, export)",
    },
    404: {"description": "Unknown or foreign rule or document"},
    409: {"model": AutomationProblem, "description": "too_many_rules, conflict, invalid_order"},
    422: {"model": AutomationProblem, "description": "invalid_rule with problems"},
}


@router.get("", response_model=list[AutomationInfo])
async def list_automations(principal: CurrentPrincipal, db: DbSession) -> list[AutomationInfo]:
    """The user's automation rules in their order."""
    return [_info(rule) for rule in await automations.rules_of(db, principal.user_id)]


@router.post(
    "", response_model=AutomationInfo, status_code=status.HTTP_201_CREATED, responses=_ERRORS
)
async def create_automation(
    body: AutomationBody, principal: CurrentPrincipal, db: DbSession
) -> AutomationInfo | JSONResponse:
    try:
        rule = await automations.create(db, principal, body)
    except automations.AutomationError as exc:
        return _problem(exc)
    return _info(rule)


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[uuid.UUID] = Field(max_length=100, description="All of the user's rules, in order")


@router.put("/order", response_model=list[AutomationInfo], responses=_ERRORS)
async def order_automations(
    body: Order, principal: CurrentPrincipal, db: DbSession
) -> list[AutomationInfo] | JSONResponse:
    try:
        await automations.reorder(db, principal, body.ids)
    except automations.AutomationError as exc:
        return _problem(exc)
    return [_info(rule) for rule in await automations.rules_of(db, principal.user_id)]


class ChangeAutomation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    enabled: bool | None = None
    name: str | None = None
    conditions: list[AutomationCondition] | None = None
    actions: Actions | None = None


@router.put("/{rule_id}", response_model=AutomationInfo, responses=_ERRORS)
async def change_automation(
    rule_id: uuid.UUID, body: ChangeAutomation, principal: CurrentPrincipal, db: DbSession
) -> AutomationInfo | JSONResponse:
    try:
        rule = await automations.owned(db, principal, rule_id)
        new_body = None
        if body.name is not None or body.conditions is not None or body.actions is not None:
            current = automations.body_of(rule)
            try:
                new_body = AutomationBody(
                    name=body.name if body.name is not None else (current.name if current else ""),
                    conditions=body.conditions
                    if body.conditions is not None
                    else list(current.conditions if current else []),
                    actions=body.actions
                    if body.actions is not None
                    else (current.actions if current else Actions()),
                )
            except ValidationError:
                return _problem(automations.AutomationError("invalid_rule", ["invalid_rule"]))
        rule = await automations.change(
            db, principal, rule_id, version=body.version, body=new_body, enabled=body.enabled
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rule not found") from None
    except automations.AutomationError as exc:
        return _problem(exc)
    return _info(rule)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT, responses={404: _ERRORS[404]})
async def delete_automation(
    rule_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> Response:
    try:
        await automations.delete(db, principal, rule_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rule not found") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class AutomationTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID


class AutomationTestInfo(BaseModel):
    """What would happen; nothing is changed, no AI is asked, nothing is transferred."""

    matched: list[str]
    pending: list[str] = Field(description="Rules that need the document's text first")
    base_class: int
    privacy_class: int = Field(description="The class the document would get")
    privacy_rules: list[str]
    instance_id: uuid.UUID | None
    consequences: list[Consequence]
    tags: list[int]
    suggest: str = Field(description="none, ai or rules")
    model: str | None
    model_problem: str | None = Field(
        description="Why the model would not receive the document (privacy_class, …)"
    )
    auto_approve: bool
    auto_export: bool
    allowed: bool = Field(description="The user has the admin's permission for automation")
    blocked: list[dict[str, str]] = Field(description="Actions left out: rule, action, reason")
    problems: dict[str, list[str]] = Field(description="Problems of matching rules")


@router.post("/test", response_model=AutomationTestInfo, responses={404: _ERRORS[404]})
async def test_automations(
    body: AutomationTest, principal: CurrentPrincipal, db: DbSession
) -> AutomationTestInfo:
    try:
        report = await automations.test(db, principal, body.document_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    plan = report.plan
    return AutomationTestInfo(
        matched=plan.matched,
        pending=plan.pending,
        base_class=report.base_class,
        privacy_class=report.resulting_class,
        privacy_rules=plan.privacy_rules,
        instance_id=plan.instance_id,
        consequences=plan.consequences,
        tags=sorted(plan.tags),
        suggest=plan.suggest.mode,
        model=report.model,
        model_problem=report.model_problem,
        auto_approve=plan.auto_approve.enabled,
        auto_export=plan.auto_export,
        allowed=report.allowed,
        blocked=plan.blocked,
        problems=report.problems,
    )


class AutomationRunInfo(BaseModel):
    """The automation log of one document: steps with status, time and reason; no content."""

    status: str = Field(description="waiting, suggesting, ready, approval_wait, done, stopped")
    steps: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


@router.get(
    "/runs/{document_id}",
    response_model=AutomationRunInfo | None,
    responses={404: _ERRORS[404]},
)
async def automation_run(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> AutomationRunInfo | None:
    """``null`` if no automation acted on this document."""
    owner = await db.scalar(select(Document.owner_id).where(Document.id == document_id))
    if owner is None or owner != principal.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    run = await runner.run_of(db, document_id)
    if run is None:
        return None
    return AutomationRunInfo(
        status=run.status, steps=run.steps, created_at=run.created_at, updated_at=run.updated_at
    )


# --- Admin: users and the automation permission ---------------------------------------------


class UserInfo(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    role: Role
    is_active: bool
    automation_allowed: bool


@admin_router.get("", response_model=list[UserInfo])
async def list_users(_: AdminPrincipal, db: DbSession) -> list[UserInfo]:
    """All accounts with the automation permission (accounts are created on the command line)."""
    users = await db.scalars(select(User).order_by(User.username))
    return [
        UserInfo(
            id=u.id,
            username=u.username,
            display_name=u.display_name,
            role=Role(u.role),
            is_active=u.is_active,
            automation_allowed=u.automation_allowed,
        )
        for u in users
    ]


class AutomationPermission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed: bool


@admin_router.put("/{user_id}/automation", response_model=UserInfo, responses={404: _ERRORS[404]})
async def set_automation(
    user_id: uuid.UUID, body: AutomationPermission, principal: AdminPrincipal, db: DbSession
) -> UserInfo:
    """Allow or forbid the sensitive automation actions for one user; takes effect at once."""
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    if user.automation_allowed != body.allowed:
        user.automation_allowed = body.allowed
        await record_event(
            db,
            action="user.automation",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="user",
            object_id=str(user.id),
            details={"updated": body.allowed},
        )
        await db.commit()
        await db.refresh(user)
    return UserInfo(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=Role(user.role),
        is_active=user.is_active,
        automation_allowed=user.automation_allowed,
    )
