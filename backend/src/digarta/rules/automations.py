"""Automation rules of a user: management, checks and the step at upload (0.7.0, ADR-0019).

A user manages only their own automations; they act only on the user's own uploads. The
sensitive actions need ``users.automation_allowed`` (set by an admin), checked when a rule is
saved and again whenever it is executed. References (API keys, model, instance, Paperless-ngx
IDs) are checked when saving and again before use.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from digarta.ai import admin, privacy
from digarta.ai.models import AIModel, AIProviderRecord
from digarta.audit.service import Outcome, record_event
from digarta.auth.models import ApiKey
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.documents.metadata import KnownMetadata
from digarta.ingestion.models import Document
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection
from digarta.rules.automation import (
    MAX_AUTOMATIONS,
    Automation,
    AutomationBody,
    Plan,
    plan,
    sensitive,
)
from digarta.rules.evaluate import Facts
from digarta.rules.model import ApiKeyIs
from digarta.rules.models import AutomationRule, AutomationRun
from digarta.rules.validate import consequence_problems
from digarta.users.models import User

INTAKE_STEP: Final = "intake"


class AutomationError(Exception):
    """``reason``: invalid_rule (with ``problems``), not_allowed (with the sensitive actions in
    ``problems``), too_many_rules, conflict, invalid_order."""

    def __init__(self, reason: str, problems: Sequence[str] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.problems = list(problems)


def body_of(rule: AutomationRule) -> AutomationBody | None:
    try:
        return AutomationBody.model_validate(rule.body)
    except ValidationError:
        return None


async def rules_of(db: AsyncSession, owner_id: uuid.UUID) -> list[AutomationRule]:
    return list(
        await db.scalars(
            select(AutomationRule)
            .where(AutomationRule.owner_id == owner_id)
            .order_by(AutomationRule.position, AutomationRule.created_at)
        )
    )


def as_automations(rules: Sequence[AutomationRule]) -> list[Automation]:
    """Enabled rules in order; a rule whose stored body no longer parses is left out."""
    result = []
    for rule in rules:
        body = body_of(rule)
        if rule.enabled and body is not None:
            result.append(Automation(id=str(rule.id), version=rule.version, body=body))
    return result


async def allowed(db: AsyncSession, owner_id: uuid.UUID) -> bool:
    """Read fresh: an admin's change applies at once, also to waiting work."""
    value = await db.scalar(
        select(User.automation_allowed)
        .where(User.id == owner_id)
        .execution_options(populate_existing=True)
    )
    return bool(value)


async def problems(db: AsyncSession, owner_id: uuid.UUID, body: AutomationBody) -> list[str]:
    """Why the rule's references are not usable for this user now (empty: fine)."""
    from digarta.documents.revisions import RevisionError, known_metadata
    from digarta.rules.learned import task_field_of

    found: list[str] = []
    for condition in body.conditions:
        if isinstance(condition, ApiKeyIs):
            key = await db.scalar(
                select(ApiKey.id).where(
                    ApiKey.id == condition.id,
                    ApiKey.user_id == owner_id,
                    ApiKey.revoked_at.is_(None),
                )
            )
            if key is None:
                found.append("unknown_api_key")
    actions = body.actions
    if actions.ocr is not None:
        row = (
            await db.execute(
                select(AIModel, AIProviderRecord)
                .join(AIProviderRecord)
                .where(AIModel.id == actions.ocr.model_id)
            )
        ).one_or_none()
        if row is None or not row[0].ocr_enabled or not admin.usable(row[0], row[1], True):
            found.append("ocr_model_unavailable")
    if actions.suggest.model_id is not None:
        row = (
            await db.execute(
                select(AIModel, AIProviderRecord)
                .join(AIProviderRecord)
                .where(AIModel.id == actions.suggest.model_id)
            )
        ).one_or_none()
        if row is None or not admin.usable(row[0], row[1], True):
            found.append("model_unavailable")
    if actions.instance_id is not None:
        try:
            known: KnownMetadata = await known_metadata(db, owner_id, actions.instance_id)
        except RevisionError as exc:
            found.append(exc.reason)
        else:
            task_field = await task_field_of(db, actions.instance_id)
            found.extend(consequence_problems(actions.consequences, known, task_field))
            for type_id in actions.auto_approve.document_types:
                if type_id not in known.ids.get(MetadataKind.DOCUMENT_TYPE, set()):
                    found.append(f"unknown_document_type:{type_id}")
    return found


async def _audit(
    db: AsyncSession,
    principal: Principal,
    action: str,
    object_id: str,
    **details: object,
) -> None:
    await record_event(
        db,
        action=action,
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="automation_rule",
        object_id=object_id,
        details=details,
    )


async def _check(db: AsyncSession, principal: Principal, body: AutomationBody) -> None:
    found = await problems(db, principal.user_id, body)
    if found:
        raise AutomationError("invalid_rule", found)
    needs = sensitive(body.actions, await admin.default_document_class(db))
    if needs and not await allowed(db, principal.user_id):
        raise AutomationError("not_allowed", needs)


async def create(db: AsyncSession, principal: Principal, body: AutomationBody) -> AutomationRule:
    await _check(db, principal, body)
    count = await db.scalar(
        select(func.count())
        .select_from(AutomationRule)
        .where(AutomationRule.owner_id == principal.user_id)
    )
    if (count or 0) >= MAX_AUTOMATIONS:
        raise AutomationError("too_many_rules")
    last = await db.scalar(
        select(func.max(AutomationRule.position)).where(
            AutomationRule.owner_id == principal.user_id
        )
    )
    rule = AutomationRule(
        id=uuid.uuid7(),
        owner_id=principal.user_id,
        position=(last or 0) + 1,
        enabled=True,
        body=body.model_dump(mode="json"),
    )
    db.add(rule)
    await db.flush()
    await _audit(db, principal, "automation.create", str(rule.id))
    await db.commit()
    await db.refresh(rule)
    return rule


async def owned(db: AsyncSession, principal: Principal, rule_id: uuid.UUID) -> AutomationRule:
    rule = await db.scalar(
        select(AutomationRule).where(
            AutomationRule.id == rule_id, AutomationRule.owner_id == principal.user_id
        )
    )
    if rule is None:
        raise ObjectNotFoundError
    return rule


async def change(
    db: AsyncSession,
    principal: Principal,
    rule_id: uuid.UUID,
    *,
    version: int,
    body: AutomationBody | None,
    enabled: bool | None,
) -> AutomationRule:
    rule = await owned(db, principal, rule_id)
    if rule.version != version:
        raise AutomationError("conflict")
    if body is not None:
        await _check(db, principal, body)
        rule.body = body.model_dump(mode="json")
    if enabled is not None:
        if enabled and not rule.enabled:
            current = body or body_of(rule)
            if current is None:
                raise AutomationError("invalid_rule", ["invalid_rule"])
            await _check(db, principal, current)
        rule.enabled = enabled
    try:
        await db.flush()
    except StaleDataError:
        await db.rollback()
        raise AutomationError("conflict") from None
    await _audit(db, principal, "automation.update", str(rule.id), updated=True)
    await db.commit()
    await db.refresh(rule)
    return rule


async def delete(db: AsyncSession, principal: Principal, rule_id: uuid.UUID) -> None:
    rule = await owned(db, principal, rule_id)
    await _audit(db, principal, "automation.delete", str(rule.id))
    await db.delete(rule)
    await db.commit()


async def reorder(db: AsyncSession, principal: Principal, ids: Sequence[uuid.UUID]) -> None:
    """Set the order; ``ids`` must be exactly the user's rules."""
    rules = {rule.id: rule for rule in await rules_of(db, principal.user_id)}
    if len(ids) != len(set(ids)) or set(ids) != set(rules):
        raise AutomationError("invalid_order")
    for position, rule_id in enumerate(ids, start=1):
        rules[rule_id].position = position
    await db.flush()
    await _audit(db, principal, "automation.reorder", str(principal.user_id), count=len(ids))
    await db.commit()


# --- At upload -------------------------------------------------------------------------------


def _step(name: str, now: datetime, **details: object) -> dict[str, object]:
    return {"step": name, "at": now.isoformat(), **details}


async def intake(db: AsyncSession, document: Document, *, now: datetime) -> AutomationRun | None:
    """At upload, in the upload's transaction: decide the privacy class from the rules whose
    conditions are known now (way in, API key, file kind) before anything can reach an AI,
    and record the document's one automation run. No-op without enabled automations."""
    rules = as_automations(await rules_of(db, document.owner_id))
    if not rules:
        return None
    base = int(document.privacy_class)
    facts = Facts.of(
        title=document.original_filename or "",
        source=document.source,
        api_key_id=document.api_key_id,
        file_kind=document.kind,
    )
    result = plan(rules, facts, base_class=base, allowed=await allowed(db, document.owner_id))
    if not result.matched and not result.pending:
        return None
    step = _step(
        INTAKE_STEP,
        now,
        status="done",
        base_class=base,
        matched=result.matched,
        pending=result.pending,
        blocked=result.blocked,
    )
    if result.privacy_class is not None and result.privacy_class != base:
        document.privacy_class = result.privacy_class
        step["privacy_class"] = result.privacy_class
        step["previous_class"] = base
        await record_event(
            db,
            action="automation.privacy_class",
            outcome=Outcome.SUCCESS,
            actor_user_id=document.owner_id,
            object_type="document",
            object_id=str(document.id),
            details={
                "privacy_class": result.privacy_class,
                "previous_class": base,
                "target": ",".join(result.privacy_rules)[:200],
            },
        )
    run = AutomationRun(
        id=uuid.uuid7(),
        document_id=document.id,
        owner_id=document.owner_id,
        status="waiting" if result.pending or result.matched else "done",
        rules=[{"id": r.id, "version": r.version} for r in rules],
        steps=[step],
        created_at=now,
        updated_at=now,
    )
    db.add(run)
    for rule in await rules_of(db, document.owner_id):
        if str(rule.id) in result.matched:
            rule.last_run_at = now
            rule.last_status = "matched"
    return run


# --- Test ------------------------------------------------------------------------------------


@dataclass
class TestReport:
    """What the automations would do for one of the user's documents; nothing happens."""

    plan: Plan
    base_class: int
    resulting_class: int
    allowed: bool
    model: str | None = None
    model_problem: str | None = None
    problems: dict[str, list[str]] = field(default_factory=dict)


async def test(db: AsyncSession, principal: Principal, document_id: uuid.UUID) -> TestReport:
    """Dry run against a real document of the user: no change, no AI call, no transfer."""
    from digarta.documents import ocr
    from digarta.rules.learned import pages_of, sender_for

    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == principal.user_id)
    )
    if document is None:
        raise ObjectNotFoundError
    rows = await rules_of(db, principal.user_id)
    rules = as_automations(rows)
    pages = await pages_of(db, document.id)
    facts = Facts.of(
        title=document.original_filename or "",
        pages=pages,
        sender=await sender_for(db, document, pages),
        source=document.source,
        api_key_id=document.api_key_id,
        file_kind=document.kind,
        missing_text=bool(await ocr.pages_for(db, document.id, "missing")),
    )
    may = await allowed(db, principal.user_id)
    base = await admin.default_document_class(db)
    result = plan(rules, facts, base_class=base, allowed=may)
    resulting = result.privacy_class if result.privacy_class is not None else base
    report = TestReport(plan=result, base_class=base, resulting_class=resulting, allowed=may)
    for rule in rows:
        body = body_of(rule)
        if body is None:
            report.problems[str(rule.id)] = ["invalid_rule"]
        elif str(rule.id) in result.matched:
            found = await problems(db, principal.user_id, body)
            if found:
                report.problems[str(rule.id)] = found
    if result.suggest.model_id is not None:
        row = (
            await db.execute(
                select(AIModel, AIProviderRecord)
                .join(AIProviderRecord)
                .where(AIModel.id == result.suggest.model_id)
            )
        ).one_or_none()
        if row is None:
            report.model_problem = "model_unavailable"
        else:
            model, provider = row
            report.model = model.display_name
            if not admin.usable(model, provider, await admin.external_enabled(db)):
                report.model_problem = "model_unavailable"
            else:
                denial = privacy.decide(model.privacy_class, resulting)
                report.model_problem = denial.value if denial is not None else None
    if result.instance_id is not None:
        connected = await db.scalar(
            select(PaperlessConnection.id).where(
                PaperlessConnection.user_id == principal.user_id,
                PaperlessConnection.instance_id == result.instance_id,
            )
        )
        if connected is None:
            report.problems.setdefault("instance", []).append("not_connected")
    return report
