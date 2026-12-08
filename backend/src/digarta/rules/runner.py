"""Executing automation rules (0.7.0, ADR-0019).

One run per document (``automation_runs``, unique) moves through these states:

``waiting``   intake done, waiting for text recognition
``suggesting`` an AI suggestion was started by the automation
``ready``     the automation's suggestion is stored; approval is decided next
``approval_wait``  automatic export is configured, the user approves by hand
``done``      nothing left to do
``stopped``   a step could not run; the reason is in the log, nothing was worked around

Every step re-reads the document, the run and the owner's permission and acts only if the
document is still in the state the step expects, so repeated or late jobs change nothing. The
worker acts for the owner (``auth_method = "automation"``) with exactly the owner's rights;
the central privacy policy (ADR-0014), the state machine (ADR-0003) and the export's
reconciliation (ADR-0007) apply unchanged.
"""

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final

import structlog
from procrastinate.exceptions import AlreadyEnqueued
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from digarta.audit.service import Outcome, record_event
from digarta.auth.principal import Principal
from digarta.documents.metadata import KnownMetadata, RevisionContent, validate
from digarta.documents.models import DocumentRevision, RevisionSource
from digarta.documents.service import DOCUMENT_LOCK, change_state
from digarta.ingestion.models import Document, DocumentState
from digarta.jobs.enqueue import defer_in_transaction
from digarta.paperless.models import PaperlessConnection
from digarta.rules import automations, learned
from digarta.rules.automation import Plan, plan
from digarta.rules.evaluate import Facts, Resolution, resolve
from digarta.rules.model import AddTags, Consequence, target
from digarta.rules.models import AutomationRun
from digarta.rules.provenance import Origin, Provenance, apply, mark_rules
from digarta.rules.validate import consequence_problems
from digarta.storage.layout import StorageLayout
from digarta.users.models import Role, User

log = structlog.get_logger(__name__)

S = DocumentState
AUTOMATE_LOCK: Final = "automate:{id}"
CONTINUE_LOCK: Final = "automate-continue:{id}"
_CONSEQUENCES: Final = TypeAdapter(list[Consequence])
# Report entries that do not stand in the way of an automatic approval.
_HARMLESS: Final = frozenset({("task", "task")})

Factory = async_sessionmaker[AsyncSession]


def step(name: str, now: datetime, status: str, **details: object) -> dict[str, object]:
    return {"step": name, "at": now.isoformat(), "status": status, **details}


def _add(run: AutomationRun, entry: dict[str, object], now: datetime) -> None:
    run.steps = [*run.steps, entry]  # a new list: JSONB changes are tracked on assignment
    run.updated_at = now


def _find(run: AutomationRun, name: str) -> dict[str, Any] | None:
    for entry in reversed(run.steps):
        if entry.get("step") == name:
            return entry
    return None


async def system_principal(db: AsyncSession, owner_id: uuid.UUID) -> Principal:
    user = await db.get_one(User, owner_id)
    return Principal(
        user_id=user.id, username=user.username, role=Role(user.role), auth_method="automation"
    )


async def locked(db: AsyncSession, document_id: uuid.UUID) -> tuple[Document, AutomationRun] | None:
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if document is None:
        return None
    run = await db.scalar(
        select(AutomationRun)
        .where(AutomationRun.document_id == document_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (document, run) if run is not None else None


async def run_of(db: AsyncSession, document_id: uuid.UUID) -> AutomationRun | None:
    return await db.scalar(select(AutomationRun).where(AutomationRun.document_id == document_id))


# --- After text recognition ----------------------------------------------------------------


async def on_text_ready(db: AsyncSession, document: Document) -> None:
    """Called in the transaction that makes a document READY_FOR_ANALYSIS: start the waiting
    automation run, if there is one. Retries of a failed AI stage do not start it again."""
    from digarta.rules.tasks import automate_document  # tasks import this module

    run = await run_of(db, document.id)
    if run is None or run.status != "waiting":
        return
    try:
        async with db.begin_nested():
            await defer_in_transaction(
                db,
                automate_document,
                queueing_lock=AUTOMATE_LOCK.format(id=document.id),
                lock=DOCUMENT_LOCK.format(id=document.id),
                document_id=str(document.id),
            )
    except AlreadyEnqueued:
        pass


def _plan_step(result: Plan, now: datetime, base_class: int) -> dict[str, object]:
    return step(
        "plan",
        now,
        "done",
        matched=result.matched,
        blocked=result.blocked,
        privacy_class=result.privacy_class,
        base_class=base_class,
        instance_id=str(result.instance_id) if result.instance_id else None,
        consequences=[c.model_dump(mode="json") for c in result.consequences],
        sources=result.sources,
        tags={str(k): v for k, v in result.tags.items()},
        ocr=result.ocr.model_dump(mode="json") if result.ocr else None,
        ocr_rule=result.ocr_rule,
        suggest=result.suggest.model_dump(mode="json"),
        suggest_rule=result.suggest_rule,
        approve=result.auto_approve.model_dump(mode="json"),
        approve_rule=result.approve_rule,
        export=result.auto_export,
        export_rule=result.export_rule,
    )


async def _stop(
    db: AsyncSession, run: AutomationRun, name: str, reason: str, now: datetime
) -> None:
    _add(run, step(name, now, "stopped", reason=reason), now)
    run.status = "stopped"
    await record_event(
        db,
        action="automation.stopped",
        outcome=Outcome.FAILURE,
        actor_user_id=run.owner_id,
        object_type="document",
        object_id=str(run.document_id),
        details={"stage": name, "reason": reason},
    )


async def _instance(
    db: AsyncSession, owner_id: uuid.UUID, wanted: uuid.UUID | None
) -> uuid.UUID | None:
    """The plan's instance, or the owner's only connection."""
    connections = list(
        await db.scalars(
            select(PaperlessConnection.instance_id).where(PaperlessConnection.user_id == owner_id)
        )
    )
    if wanted is not None:
        return wanted if wanted in connections else None
    return connections[0] if len(connections) == 1 else None


async def automate(db: AsyncSession, document_id: uuid.UUID, *, now: datetime) -> None:
    """The step after text recognition: final privacy class, then the suggestion."""
    from digarta.documents import suggestions

    found = await locked(db, document_id)
    if found is None:
        return
    document, run = found
    if run.status != "waiting" or document.state != S.READY_FOR_ANALYSIS:
        return  # done by an earlier delivery, or the user acted meanwhile
    intake = _find(run, automations.INTAKE_STEP) or {}
    base_class = int(intake.get("base_class", document.privacy_class))
    rules = automations.as_automations(await automations.rules_of(db, document.owner_id))
    allowed = await automations.allowed(db, document.owner_id)
    from digarta.documents import ocr

    pages = await learned.pages_of(db, document.id)
    facts = Facts.of(
        title=document.original_filename or "",
        pages=pages,
        sender=await learned.sender_for(db, document, pages),
        source=document.source,
        api_key_id=document.api_key_id,
        file_kind=document.kind,
        missing_text=bool(await ocr.pages_for(db, document.id, "missing")),
    )
    result = plan(rules, facts, base_class=base_class, allowed=allowed)
    _add(run, _plan_step(result, now, base_class), now)
    for rule in await automations.rules_of(db, document.owner_id):
        if str(rule.id) in result.matched:
            rule.last_run_at, rule.last_status = now, "matched"

    if result.privacy_class is not None and result.privacy_class != document.privacy_class:
        previous = document.privacy_class
        document.privacy_class = result.privacy_class
        await record_event(
            db,
            action="automation.privacy_class",
            outcome=Outcome.SUCCESS,
            actor_user_id=document.owner_id,
            object_type="document",
            object_id=str(document.id),
            details={
                "privacy_class": result.privacy_class,
                "previous_class": previous,
                "target": ",".join(result.privacy_rules)[:200],
            },
        )

    # 0.8.0 (ADR-0023): text recognition with an OCR model first, once per run. The run
    # continues with this function when the OCR job has finished (``after_ocr``).
    if result.ocr is not None and _find(run, "ocr") is None:
        try:
            await ocr.start(
                db,
                document,
                model_id=result.ocr.model_id,
                scope=result.ocr.scope,
                origin="automation",
                requested_by=None,
                now=now,
            )
        except ocr.OcrError as exc:
            await _stop(db, run, "ocr", exc.reason, now)
            await db.commit()
            return
        run.status = "ocr"
        _add(
            run,
            step("ocr", now, "started", model_id=str(result.ocr.model_id), scope=result.ocr.scope),
            now,
        )
        await db.commit()
        return

    wants_metadata = bool(result.consequences or result.tags)
    if result.suggest.mode == "none" and not wants_metadata:
        run.status = "approval_wait" if result.auto_export else "done"
        await db.commit()
        return
    instance = await _instance(db, document.owner_id, result.instance_id)
    if instance is None:
        await _stop(db, run, "suggest", "instance_unavailable", now)
        await db.commit()
        return

    if result.suggest.mode == "ai" and result.suggest.model_id is not None:
        model_id = result.suggest.model_id
        # The central policy decides, with the class just set; no other model is tried.
        denial = await suggestions.ai_denial(db, model_id, document.id)
        if denial is not None:
            await suggestions.audit_denial(db, document.owner_id, document.id, model_id, denial)
            await _stop(db, run, "suggest", denial, now)
            await db.commit()
            return
        from digarta.ai.tasks import suggest_metadata

        change_state(document, S.AI_PROCESSING, now=now)
        run.status = "suggesting"
        _add(run, step("suggest", now, "started", mode="ai", model_id=str(model_id)), now)
        try:
            await db.flush()
            await defer_in_transaction(
                db,
                suggest_metadata,
                queueing_lock=suggestions.SUGGEST_QUEUEING_LOCK.format(id=document.id),
                lock=DOCUMENT_LOCK.format(id=document.id),
                document_id=str(document.id),
                model_id=str(model_id),
                instance_id=str(instance),
            )
            await db.commit()
        except StaleDataError, AlreadyEnqueued:
            await db.rollback()
        return

    # A suggestion from learned rules (or only the automation's metadata): no AI at all.
    await _local_suggestion(
        db, document, run, instance, now, use_rules=result.suggest.mode == "rules"
    )


async def _local_suggestion(
    db: AsyncSession,
    document: Document,
    run: AutomationRun,
    instance: uuid.UUID,
    now: datetime,
    *,
    use_rules: bool,
) -> None:
    from digarta.documents import revisions, suggestions

    principal = await system_principal(db, document.owner_id)
    previous = await db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.number == document.revision_count,
        )
    )
    same = previous if previous is not None and previous.instance_id == instance else None
    base = (
        RevisionContent.model_validate({**previous.content, "instance_id": str(instance)})
        if previous is not None
        else RevisionContent(instance_id=instance, title=suggestions.filename_title(document))
    ).canonical()
    try:
        known = await revisions.known_metadata(db, document.owner_id, instance)
    except revisions.RevisionError as exc:
        await _stop(db, run, "suggest", exc.reason, now)
        await db.commit()
        return
    task_field = await learned.task_field_of(db, instance)
    provenance = learned.provenance_after(
        same, base, Origin.MANUAL, suggestions.filename_title(document)
    )
    content: dict[str, object] = dict(base)
    report: list[dict[str, object]] = []
    applied: list[str] = []
    if use_rules:
        checked = await learned.usable(db, document.owner_id, instance, known, task_field)
        resolution = resolve(learned.as_rules(checked), await learned.facts_for(db, document, base))
        ruled = learned.apply_resolution(base, provenance, resolution, task_field)
        content, provenance, report, applied = (
            ruled.content,
            ruled.provenance,
            ruled.report,
            ruled.applied,
        )
    overlaid = overlay(content, provenance, _find(run, "plan") or {}, known, task_field)
    if overlaid is not None:
        content, provenance = overlaid
    try:
        saved = await revisions.save_revision(
            db,
            principal,
            document.id,
            RevisionContent.model_validate(content),
            base_revision=document.revision_count,
            now=now,
            source=RevisionSource.RULES,
            provenance=provenance,
            report=report,
        )
    except (revisions.RevisionError, revisions.InvalidMetadataError, ValidationError) as exc:
        reason = getattr(exc, "reason", "invalid_metadata")
        await db.rollback()
        found = await locked(db, document.id)
        if found is not None:
            await _stop(db, found[1], "suggest", reason, now)
            await db.commit()
        return
    await learned.count_applied(db, applied, now)
    found = await locked(db, document.id)
    if found is None:
        return
    _, run = found
    _add(
        run,
        step(
            "suggest",
            now,
            "done",
            mode="rules" if use_rules else "metadata",
            revision=saved.revision.number,
            created=saved.created,
        ),
        now,
    )
    run.status = "ready"
    await _continue_later(db, document.id)
    await db.commit()


# --- Metadata of the automation -------------------------------------------------------------


def overlay(
    content: Mapping[str, object],
    provenance: Provenance,
    plan_step: Mapping[str, Any],
    known: KnownMetadata,
    task_field: int | None,
) -> tuple[dict[str, object], Provenance] | None:
    """The automation's metadata on top of a suggestion (automation before learned rule before
    AI). ``None`` if there is nothing to apply or a reference is no longer valid (then nothing
    of it is applied, like a stale learned rule)."""
    try:
        consequences = _CONSEQUENCES.validate_python(plan_step.get("consequences") or [])
    except ValidationError:
        return None
    raw_tags = plan_step.get("tags") or {}
    tags = {int(k): list(v) for k, v in raw_tags.items()} if isinstance(raw_tags, dict) else {}
    if not consequences and not tags:
        return None
    if consequence_problems(
        [*consequences, *([AddTags(kind="add_tags", ids=sorted(tags))] if tags else [])],
        known,
        task_field,
    ):
        return None
    sources: dict[str, list[str]] = plan_step.get("sources") or {}
    resolution = Resolution(tags=tags)
    for consequence in consequences:
        name = target(consequence)
        value = getattr(consequence, "id", None)
        if value is None:
            value = consequence.value  # type: ignore[union-attr]
        resolution.values[name] = value
        resolution.sources[name] = list(sources.get(name, []))
    result = apply(content, resolution, task_field)
    return result, mark_rules(provenance, resolution, task_field, Origin.AUTOMATION)


async def overlay_for(
    db: AsyncSession,
    document_id: uuid.UUID,
    content: Mapping[str, object],
    provenance: Provenance,
    known: KnownMetadata,
    task_field: int | None,
) -> tuple[dict[str, object], Provenance] | None:
    """For the AI path: the overlay if this document's automation started the suggestion."""
    run = await run_of(db, document_id)
    if run is None or run.status != "suggesting":
        return None
    return overlay(content, provenance, _find(run, "plan") or {}, known, task_field)


async def after_suggestion(db: AsyncSession, document_id: uuid.UUID, now: datetime) -> None:
    """In the transaction that stored the AI suggestion: the run continues."""
    run = await run_of(db, document_id)
    if run is None or run.status != "suggesting":
        return
    _add(run, step("suggest", now, "done", mode="ai"), now)
    run.status = "ready"
    await _continue_later(db, document_id)


async def after_suggestion_failed(
    factory: Factory, document_id: uuid.UUID, code: str, now: datetime
) -> None:
    """The automation's AI suggestion failed: stop the run (the user retries by hand)."""
    async with factory() as db:
        found = await locked(db, document_id)
        if found is None or found[1].status != "suggesting":
            return
        await _stop(db, found[1], "suggest", code, now)
        await db.commit()


async def after_ocr(
    db: AsyncSession, document_id: uuid.UUID, status: str, error: str | None, now: datetime
) -> None:
    """In the OCR run's last transaction: continue the automation with the new text (plan
    again, then the suggestion), or stop it visibly. No other model is tried."""
    from digarta.rules.tasks import automate_document

    run = await run_of(db, document_id)
    if run is None or run.status != "ocr":
        return
    if status not in ("done", "partial"):
        await _stop(db, run, "ocr", error or status, now)
        return
    _add(run, step("ocr", now, status, **({"error_code": error} if error else {})), now)
    run.status = "waiting"
    try:
        async with db.begin_nested():
            await defer_in_transaction(
                db,
                automate_document,
                queueing_lock=AUTOMATE_LOCK.format(id=document_id),
                lock=DOCUMENT_LOCK.format(id=document_id),
                document_id=str(document_id),
            )
    except AlreadyEnqueued:
        pass


# --- Approval and export ----------------------------------------------------------------------


async def _continue_later(db: AsyncSession, document_id: uuid.UUID) -> None:
    from digarta.rules.tasks import continue_automation

    try:
        async with db.begin_nested():
            await defer_in_transaction(
                db,
                continue_automation,
                queueing_lock=CONTINUE_LOCK.format(id=document_id),
                lock=DOCUMENT_LOCK.format(id=document_id),
                document_id=str(document_id),
            )
    except AlreadyEnqueued:
        pass


async def after_manual_approval(db: AsyncSession, document_id: uuid.UUID) -> None:
    """In the approval's transaction: if an automation wants the export, continue."""
    run = await run_of(db, document_id)
    if run is not None and run.status == "approval_wait":
        await _continue_later(db, document_id)


def approvable(
    revision: DocumentRevision,
    known: KnownMetadata,
    approve: Mapping[str, Any],
) -> str | None:
    """Why the suggestion must not be approved automatically (``None``: it may). The AI's own
    confidence is never used."""
    if revision.source not in {RevisionSource.AI.value, RevisionSource.RULES.value}:
        return "not_a_suggestion"
    for item in revision.report or []:
        key = (str(item.get("field")), str(item.get("code")))
        if key in _HARMLESS:
            continue
        if key[0] == "text":
            return "text_truncated"
        if key[1] == "rule_conflict":
            return "rule_conflict"
        if key[1] == "new_correspondent":
            return "correspondent_unresolved"
        return "incomplete_suggestion"
    content = RevisionContent.model_validate(revision.content)
    if content.correspondent is None or content.document_type is None:
        return "missing_fields"
    types = approve.get("document_types") or []
    if types and content.document_type not in types:
        return "document_type_not_allowed"
    if validate(content, known):
        return "invalid_metadata"
    return None


async def proceed(
    db: AsyncSession, document_id: uuid.UUID, *, now: datetime, layout: StorageLayout
) -> None:
    """After a suggestion (automatic approval) and after an approval (automatic export)."""
    from digarta.documents import export, revisions

    found = await locked(db, document_id)
    if found is None:
        return
    document, run = found
    plan_step = _find(run, "plan") or {}
    approve: Mapping[str, Any] = plan_step.get("approve") or {}
    wants_export = bool(plan_step.get("export"))

    if run.status == "ready":
        if document.state != S.REVIEW_REQUIRED:
            run.status = "done"
            await db.commit()
            return
        if approve.get("enabled"):
            if not await automations.allowed(db, document.owner_id):
                _add(run, step("approve", now, "skipped", reason="not_allowed"), now)
            else:
                current = await db.scalar(
                    select(DocumentRevision).where(
                        DocumentRevision.document_id == document.id,
                        DocumentRevision.number == document.revision_count,
                    )
                )
                reason = "no_revision"
                if current is not None:
                    try:
                        known = await revisions.known_metadata(
                            db, document.owner_id, current.instance_id
                        )
                    except revisions.RevisionError as exc:
                        reason = exc.reason
                    else:
                        reason = approvable(current, known, approve) or ""
                if reason or current is None:
                    _add(run, step("approve", now, "skipped", reason=reason), now)
                else:
                    principal = await system_principal(db, document.owner_id)
                    number = current.number
                    await db.commit()  # release the run lock: approve takes its own
                    try:
                        document = await revisions.approve(
                            db, principal, document_id, number, now=now, layout=layout
                        )
                    except revisions.RevisionError as exc:
                        found = await locked(db, document_id)
                        if found is not None:
                            _add(found[1], step("approve", now, "skipped", reason=exc.reason), now)
                            found[1].status = "approval_wait" if wants_export else "done"
                            await db.commit()
                        return
                    found = await locked(db, document_id)
                    if found is None:
                        return
                    document, run = found
                    _add(run, step("approve", now, "done", revision=number), now)
                    await record_event(
                        db,
                        action="automation.approve",
                        outcome=Outcome.SUCCESS,
                        actor_user_id=document.owner_id,
                        object_type="document",
                        object_id=str(document.id),
                        details={
                            "revision": number,
                            "target": str(plan_step.get("approve_rule") or "")[:200],
                        },
                    )
        run.status = "approval_wait" if wants_export else "done"

    if run.status == "approval_wait" and document.state == S.APPROVED:
        if not wants_export:
            run.status = "done"
        elif not await automations.allowed(db, document.owner_id):
            _add(run, step("export", now, "skipped", reason="not_allowed"), now)
            run.status = "done"
        else:
            principal = await system_principal(db, document.owner_id)
            await db.commit()
            try:
                await export.start_export(db, principal, document_id, now=now)
            except export.ExportError as exc:
                found = await locked(db, document_id)
                if found is not None:
                    await _stop(db, found[1], "export", exc.reason, now)
                    await db.commit()
                return
            found = await locked(db, document_id)
            if found is None:
                return
            _, run = found
            _add(run, step("export", now, "started"), now)
            run.status = "done"
            await record_event(
                db,
                action="automation.export",
                outcome=Outcome.SUCCESS,
                actor_user_id=document.owner_id,
                object_type="document",
                object_id=str(document_id),
                details={"target": str(plan_step.get("export_rule") or "")[:200]},
            )
    await db.commit()
