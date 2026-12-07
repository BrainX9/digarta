"""Learned rules of the signed-in user (0.7.0, ADR-0018).

Web session with CSRF only (no API keys): rules are created only by the user's explicit
confirmation. Every rule belongs to its owner; foreign IDs answer 404.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from digarta.auth.dependencies import CurrentPrincipal, DbSession
from digarta.auth.permissions import ObjectNotFoundError
from digarta.documents.metadata import KnownMetadata
from digarta.documents.revisions import RevisionError, known_metadata
from digarta.rules import learned
from digarta.rules.model import Condition, Consequence, RuleBody
from digarta.rules.models import LearnedRule

router = APIRouter(prefix="/api/v1/rules", tags=["rules"])

PrivacyClassValue = Annotated[int, Field(ge=1, le=3)]


class LearnedRuleInfo(BaseModel):
    id: uuid.UUID
    instance_id: uuid.UUID
    enabled: bool
    privacy_class: int
    conditions: list[Condition]
    consequences: list[Consequence]
    problems: list[str] = Field(
        description="Why the rule is stale (e.g. unknown_tag:7); a stale rule is not applied"
    )
    source_document_id: uuid.UUID | None
    applied_count: int
    last_applied_at: datetime | None
    created_at: datetime
    updated_at: datetime
    version: int


def _info(checked: learned.Checked) -> LearnedRuleInfo:
    rule = checked.rule
    body = checked.body
    return LearnedRuleInfo(
        id=rule.id,
        instance_id=rule.instance_id,
        enabled=rule.enabled,
        privacy_class=rule.privacy_class,
        conditions=list(body.conditions) if body else [],
        consequences=list(body.consequences) if body else [],
        problems=checked.problems,
        source_document_id=rule.source_document_id,
        applied_count=rule.applied_count,
        last_applied_at=rule.last_applied_at,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
        version=rule.version,
    )


async def _known(
    db: DbSession, owner_id: uuid.UUID, instance_id: uuid.UUID
) -> tuple[KnownMetadata, int | None]:
    """The user's metadata of the instance; ``RuleError`` (not_connected,
    metadata_unavailable) if there is none."""
    try:
        known = await known_metadata(db, owner_id, instance_id)
    except RevisionError as exc:
        raise learned.RuleError(exc.reason) from None
    return known, await learned.task_field_of(db, instance_id)


async def _checked(db: DbSession, owner_id: uuid.UUID, rule: LearnedRule) -> learned.Checked:
    try:
        known, task_field = await _known(db, owner_id, rule.instance_id)
    except learned.RuleError as exc:
        return learned.Checked(rule, learned.body_of(rule), [exc.reason])
    return learned.check(rule, known, task_field)


class RuleProblem(BaseModel):
    detail: str
    rule_id: uuid.UUID | None = None
    problems: list[str] = []


def _problem(exc: learned.RuleError) -> JSONResponse:
    code = {
        "invalid_rule": status.HTTP_422_UNPROCESSABLE_CONTENT,
        "not_connected": status.HTTP_409_CONFLICT,
    }.get(exc.reason, status.HTTP_409_CONFLICT)
    body = RuleProblem(detail=exc.reason, rule_id=exc.rule_id, problems=exc.problems)
    return JSONResponse(status_code=code, content=body.model_dump(mode="json"))


_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown or foreign rule or document"},
    409: {
        "model": RuleProblem,
        "description": "rule_exists (rule_id), too_many_rules, not_connected, "
        "confirm_required (lowering the privacy class), conflict (edited meanwhile)",
    },
    422: {"model": RuleProblem, "description": "invalid_rule with problems"},
}


@router.get("/learned", response_model=list[LearnedRuleInfo])
async def list_learned(
    principal: CurrentPrincipal, db: DbSession, instance: uuid.UUID | None = None
) -> list[LearnedRuleInfo]:
    """The user's rules (optionally of one instance), each with its stale reasons."""
    rules = await learned.rules_of(db, principal.user_id, instance)
    return [_info(await _checked(db, principal.user_id, rule)) for rule in rules]


class CreateLearnedRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instance_id: uuid.UUID
    document_id: uuid.UUID | None = Field(
        default=None, description="The corrected document; its privacy class becomes the rule's"
    )
    privacy_class: PrivacyClassValue | None = Field(
        default=None, description="Only stricter (lower) than the document's class"
    )
    conditions: list[Condition] = Field(min_length=1)
    consequences: list[Consequence] = Field(min_length=1)


@router.post(
    "/learned",
    response_model=LearnedRuleInfo,
    status_code=status.HTTP_201_CREATED,
    responses=_ERRORS,
)
async def create_learned(
    body: CreateLearnedRule, principal: CurrentPrincipal, db: DbSession
) -> LearnedRuleInfo | JSONResponse:
    """Store a rule the user confirmed (the only way a rule comes into being)."""
    rule_body = RuleBody(conditions=body.conditions, consequences=body.consequences)
    try:
        known, task_field = await _known(db, principal.user_id, body.instance_id)
        rule = await learned.create(
            db,
            principal,
            instance_id=body.instance_id,
            body=rule_body,
            known=known,
            task_field=task_field,
            source_document_id=body.document_id,
            privacy_class=body.privacy_class,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except learned.RuleError as exc:
        return _problem(exc)
    return _info(learned.check(rule, known, task_field))


class ChangeLearnedRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    enabled: bool | None = None
    privacy_class: PrivacyClassValue | None = None
    confirm_lower: bool = Field(
        default=False, description="Required to lower the protection (higher class number)"
    )
    conditions: list[Condition] | None = None
    consequences: list[Consequence] | None = None


@router.put("/learned/{rule_id}", response_model=LearnedRuleInfo, responses=_ERRORS)
async def change_learned(
    rule_id: uuid.UUID, body: ChangeLearnedRule, principal: CurrentPrincipal, db: DbSession
) -> LearnedRuleInfo | JSONResponse:
    """Edit, enable/disable or reclassify a rule."""
    try:
        rule = await learned.owned(db, principal, rule_id)
        rule_body = None
        known = None
        task_field = await learned.task_field_of(db, rule.instance_id)
        if body.conditions is not None or body.consequences is not None:
            known, task_field = await _known(db, principal.user_id, rule.instance_id)
            current = learned.body_of(rule)
            rule_body = RuleBody(
                conditions=body.conditions
                if body.conditions is not None
                else list(current.conditions if current else []),
                consequences=body.consequences
                if body.consequences is not None
                else list(current.consequences if current else []),
            )
        rule = await learned.change(
            db,
            principal,
            rule_id,
            version=body.version,
            body=rule_body,
            enabled=body.enabled,
            privacy_class=body.privacy_class,
            confirm_lower=body.confirm_lower,
            known=known,
            task_field=task_field,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rule not found") from None
    except learned.RuleError as exc:
        return _problem(exc)
    except ValueError:  # an edited body that is not a valid rule
        return _problem(learned.RuleError("invalid_rule"))
    return _info(await _checked(db, principal.user_id, rule))


@router.delete(
    "/learned/{rule_id}", status_code=status.HTTP_204_NO_CONTENT, responses={404: _ERRORS[404]}
)
async def delete_learned(
    rule_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> Response:
    try:
        await learned.delete(db, principal, rule_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rule not found") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class RuleTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID
    instance_id: uuid.UUID


class RuleTestInfo(BaseModel):
    matched: list[str] = Field(description="Rules whose conditions hold")
    stale: dict[str, list[str]] = Field(description="Rules skipped because they are stale")
    values: dict[str, Any] = Field(description="What would be set, per field")
    tags: list[int] = Field(description="Tags that would be added")
    conflicts: dict[str, list[str]] = Field(description="Fields the rules disagree on")


@router.post("/learned/test", response_model=RuleTestInfo, responses=_ERRORS)
async def test_learned(
    body: RuleTestRequest, principal: CurrentPrincipal, db: DbSession
) -> RuleTestInfo | JSONResponse:
    """Which rules would apply to one of the user's documents; nothing is changed or sent."""
    try:
        known, task_field = await _known(db, principal.user_id, body.instance_id)
        result = await learned.test(
            db, principal, body.document_id, body.instance_id, known, task_field
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except learned.RuleError as exc:
        return _problem(exc)
    return RuleTestInfo(
        matched=result.matched,
        stale=result.stale,
        values=result.values,
        tags=result.tags,
        conflicts=result.conflicts,
    )
