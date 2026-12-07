"""Learned rules: confirmed by the user, personal per user and Paperless-ngx instance
(0.7.0, ADR-0018).

A rule is created only through an explicit, authenticated confirmation (``create``); a
candidate derived from the user's own correction is only a proposal shown in a dialog. Neither
document text nor an AI answer can create, change or enable a rule. Rules are applied by
DIGARTA itself (``evaluate.resolve``) when a suggestion is made; a rule whose references are no
longer valid is skipped as a whole.
"""

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from digarta.ai import privacy
from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.documents.metadata import KnownMetadata, RevisionContent
from digarta.documents.models import DocumentRevision, RevisionSource
from digarta.ingestion.models import Document
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.processing.models import DocumentText
from digarta.rules import examples as example_module
from digarta.rules.evaluate import Facts, Resolution, Rule, resolve, sender_of
from digarta.rules.examples import Example, ExampleQuery
from digarta.rules.model import (
    AddTags,
    Condition,
    Consequence,
    CorrespondentIs,
    RuleBody,
    SenderIs,
    SetCorrespondent,
    SetCustomField,
    SetDocumentType,
    SetTask,
    fingerprint,
)
from digarta.rules.models import LearnedRule, RevisionCorrection
from digarta.rules.provenance import Origin, Provenance, apply, derive, flatten, mark_rules
from digarta.rules.validate import problems
from digarta.storage.layout import FileKind

if TYPE_CHECKING:  # the revisions module imports this one
    from digarta.documents.revisions import SavedRevision

MAX_RULES_PER_INSTANCE: Final = 200


class RuleError(Exception):
    """``reason``: rule_exists (with ``rule_id``), too_many_rules, invalid_rule (with
    ``problems``), not_connected, confirm_required, conflict, no_matching_rules, wrong_state."""

    def __init__(
        self, reason: str, *, rule_id: uuid.UUID | None = None, details: Sequence[str] = ()
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.rule_id = rule_id
        self.problems = list(details)


def body_of(rule: LearnedRule) -> RuleBody | None:
    """The stored rule as typed data; ``None`` if it no longer parses (shown as invalid)."""
    try:
        return RuleBody.model_validate(
            {"conditions": rule.conditions, "consequences": rule.consequences}
        )
    except ValidationError:
        return None


@dataclass(frozen=True)
class Checked:
    rule: LearnedRule
    body: RuleBody | None
    problems: list[str]

    @property
    def usable(self) -> bool:
        return self.body is not None and not self.problems and self.rule.enabled


def check(rule: LearnedRule, known: KnownMetadata, task_field: int | None) -> Checked:
    body = body_of(rule)
    if body is None:
        return Checked(rule, None, ["invalid_rule"])
    return Checked(rule, body, problems(body, known, task_field))


async def task_field_of(db: AsyncSession, instance_id: uuid.UUID) -> int | None:
    """The instance's task field (0.6.0), read here to keep the import graph acyclic."""
    from digarta.invoices.models import InvoiceSettings

    return await db.scalar(
        select(InvoiceSettings.task_field_id).where(InvoiceSettings.instance_id == instance_id)
    )


async def rules_of(
    db: AsyncSession, owner_id: uuid.UUID, instance_id: uuid.UUID | None = None
) -> list[LearnedRule]:
    query = select(LearnedRule).where(LearnedRule.owner_id == owner_id)
    if instance_id is not None:
        query = query.where(LearnedRule.instance_id == instance_id)
    return list(await db.scalars(query.order_by(LearnedRule.created_at, LearnedRule.id)))


async def usable(
    db: AsyncSession,
    owner_id: uuid.UUID,
    instance_id: uuid.UUID,
    known: KnownMetadata,
    task_field: int | None,
) -> list[Checked]:
    """Enabled rules of exactly this user and instance whose references are all valid."""
    checked = [check(r, known, task_field) for r in await rules_of(db, owner_id, instance_id)]
    return [c for c in checked if c.usable]


def as_rules(checked: Sequence[Checked]) -> list[Rule]:
    return [Rule(id=str(c.rule.id), body=c.body) for c in checked if c.body is not None]


async def pages_of(db: AsyncSession, document_id: uuid.UUID) -> list[str]:
    return list(
        await db.scalars(
            select(DocumentText.text)
            .where(DocumentText.document_id == document_id)
            .order_by(DocumentText.page)
        )
    )


async def sender_for(db: AsyncSession, document: Document, pages: Sequence[str]) -> str | None:
    """The e-mail sender of an e-mail, or of the e-mail an attachment came with."""
    if document.kind == FileKind.EML.value:
        return sender_of(pages[0] if pages else None)
    if document.parent_id is not None:
        first = await db.scalar(
            select(DocumentText.text)
            .where(DocumentText.document_id == document.parent_id)
            .order_by(DocumentText.page)
            .limit(1)
        )
        return sender_of(first)
    return None


async def facts_for(
    db: AsyncSession,
    document: Document,
    content: Mapping[str, object],
    pages: Sequence[str] | None = None,
) -> Facts:
    text_pages = list(pages) if pages is not None else await pages_of(db, document.id)
    title = content.get("title")
    correspondent = content.get("correspondent")
    document_type = content.get("document_type")
    return Facts.of(
        title=f"{title if isinstance(title, str) else ''}\n{document.original_filename or ''}",
        pages=text_pages,
        sender=await sender_for(db, document, text_pages),
        correspondent=correspondent if isinstance(correspondent, int) else None,
        document_type=document_type if isinstance(document_type, int) else None,
    )


@dataclass
class Applied:
    """``content`` with the rules applied, its provenance and the report of conflicts."""

    content: dict[str, object]
    provenance: Provenance
    report: list[dict[str, object]] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)


def conflict_report(resolution: Resolution, task_field: int | None) -> list[dict[str, object]]:
    report: list[dict[str, object]] = []
    for name, rules in sorted(resolution.conflicts.items()):
        path = f"custom_fields.{task_field}" if name == "task" else name
        report.append({"field": path, "code": "rule_conflict", "rules": list(rules)})
    return report


def apply_resolution(
    content: Mapping[str, object],
    provenance: Provenance,
    resolution: Resolution,
    task_field: int | None,
) -> Applied:
    result = apply(content, resolution, task_field)
    return Applied(
        content=result,
        provenance=mark_rules(provenance, resolution, task_field),
        report=conflict_report(resolution, task_field),
        applied=resolution.applied,
    )


async def count_applied(db: AsyncSession, rule_ids: Sequence[str], now: datetime) -> None:
    if not rule_ids:
        return
    await db.execute(
        update(LearnedRule)
        .where(LearnedRule.id.in_([uuid.UUID(r) for r in rule_ids]))
        .values(applied_count=LearnedRule.applied_count + 1, last_applied_at=now)
        .execution_options(synchronize_session=False)
    )


async def names_of(
    db: AsyncSession, owner_id: uuid.UUID, instance_id: uuid.UUID
) -> dict[tuple[MetadataKind, int], str]:
    rows = await db.execute(
        select(PaperlessMetadata.kind, PaperlessMetadata.paperless_id, PaperlessMetadata.name)
        .join(PaperlessConnection, PaperlessConnection.id == PaperlessMetadata.connection_id)
        .where(
            PaperlessConnection.user_id == owner_id,
            PaperlessConnection.instance_id == instance_id,
        )
    )
    return {(MetadataKind(kind), pid): name for kind, pid, name in rows.all()}


@dataclass(frozen=True)
class RuleExamples:
    """The 0.7.0 example source: the user's usable rules that plausibly fit the document."""

    known: KnownMetadata

    async def examples(self, db: AsyncSession, query: ExampleQuery) -> list[Example]:
        checked = await usable(db, query.owner_id, query.instance_id, self.known, query.task_field)
        found = []
        for item in checked:
            if item.body is None or not example_module.plausible(
                item.body, query.facts, query.names
            ):
                continue
            found.append(
                Example(
                    text=example_module.describe(item.body, query.names, query.task_field),
                    source="learned_rule",
                    reference=str(item.rule.id),
                    privacy_class=item.rule.privacy_class,
                )
            )
        # The most specific rules first: they say most about this document.
        found.sort(key=lambda e: -len(e.text))
        return found


# --- Managing rules ----------------------------------------------------------------------


async def _connected(db: AsyncSession, owner_id: uuid.UUID, instance_id: uuid.UUID) -> None:
    found = await db.scalar(
        select(PaperlessConnection.id).where(
            PaperlessConnection.user_id == owner_id,
            PaperlessConnection.instance_id == instance_id,
        )
    )
    if found is None:
        raise RuleError("not_connected")


async def _source_class(
    db: AsyncSession, owner_id: uuid.UUID, document_id: uuid.UUID | None
) -> int | None:
    if document_id is None:
        return None
    value = await db.scalar(
        select(Document.privacy_class).where(
            Document.id == document_id, Document.owner_id == owner_id
        )
    )
    if value is None:
        raise ObjectNotFoundError
    return int(privacy.parse(value) or privacy.DEFAULT_DOCUMENT_CLASS)


async def _audit(
    db: AsyncSession, principal: Principal, action: str, rule: LearnedRule, **details: object
) -> None:
    await record_event(
        db,
        action=action,
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="learned_rule",
        object_id=str(rule.id),
        details=details,
    )


async def create(
    db: AsyncSession,
    principal: Principal,
    *,
    instance_id: uuid.UUID,
    body: RuleBody,
    known: KnownMetadata,
    task_field: int | None,
    source_document_id: uuid.UUID | None,
    privacy_class: int | None,
) -> LearnedRule:
    """Store a rule the user confirmed. Its references must be valid now; the same conditions
    for the same instance exist only once (``rule_exists``)."""
    await _connected(db, principal.user_id, instance_id)
    found = problems(body, known, task_field)
    if found:
        raise RuleError("invalid_rule", details=found)
    source_class = await _source_class(db, principal.user_id, source_document_id)
    if privacy_class is None:
        privacy_class = source_class or int(privacy.DEFAULT_DOCUMENT_CLASS)
    elif source_class is not None and privacy_class > source_class:
        raise RuleError("confirm_required")  # lower than the source document: edit explicitly
    print_ = fingerprint(body.conditions)
    existing = await db.scalar(
        select(LearnedRule.id).where(
            LearnedRule.owner_id == principal.user_id,
            LearnedRule.instance_id == instance_id,
            LearnedRule.fingerprint == print_,
        )
    )
    if existing is not None:
        raise RuleError("rule_exists", rule_id=existing)
    count = await db.scalar(
        select(func.count())
        .select_from(LearnedRule)
        .where(LearnedRule.owner_id == principal.user_id, LearnedRule.instance_id == instance_id)
    )
    if (count or 0) >= MAX_RULES_PER_INSTANCE:
        raise RuleError("too_many_rules")
    rule = LearnedRule(
        id=uuid.uuid7(),
        owner_id=principal.user_id,
        instance_id=instance_id,
        enabled=True,
        privacy_class=privacy_class,
        conditions=[c.model_dump(mode="json") for c in body.conditions],
        consequences=[c.model_dump(mode="json") for c in body.consequences],
        fingerprint=print_,
        source_document_id=source_document_id,
    )
    db.add(rule)
    try:
        await db.flush()
    except IntegrityError:  # the same rule was confirmed twice at the same moment
        await db.rollback()
        existing = await db.scalar(
            select(LearnedRule.id).where(
                LearnedRule.owner_id == principal.user_id,
                LearnedRule.instance_id == instance_id,
                LearnedRule.fingerprint == print_,
            )
        )
        raise RuleError("rule_exists", rule_id=existing) from None
    await _audit(db, principal, "rule.create", rule, count=len(body.consequences))
    await db.commit()
    await db.refresh(rule)
    return rule


async def owned(db: AsyncSession, principal: Principal, rule_id: uuid.UUID) -> LearnedRule:
    rule = await db.scalar(
        select(LearnedRule).where(
            LearnedRule.id == rule_id, LearnedRule.owner_id == principal.user_id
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
    body: RuleBody | None,
    enabled: bool | None,
    privacy_class: int | None,
    confirm_lower: bool,
    known: KnownMetadata | None,
    task_field: int | None,
) -> LearnedRule:
    """Edit, enable/disable or reclassify a rule (optimistic ``version``). Lowering the class
    (a higher number) needs ``confirm_lower``, like lowering a document's class."""
    rule = await owned(db, principal, rule_id)
    if rule.version != version:
        raise RuleError("conflict")
    if body is not None:
        if known is None:
            raise RuleError("invalid_rule")
        found = problems(body, known, task_field)
        if found:
            raise RuleError("invalid_rule", details=found)
        print_ = fingerprint(body.conditions)
        if print_ != rule.fingerprint:
            other = await db.scalar(
                select(LearnedRule.id).where(
                    LearnedRule.owner_id == rule.owner_id,
                    LearnedRule.instance_id == rule.instance_id,
                    LearnedRule.fingerprint == print_,
                )
            )
            if other is not None:
                raise RuleError("rule_exists", rule_id=other)
        rule.conditions = [c.model_dump(mode="json") for c in body.conditions]
        rule.consequences = [c.model_dump(mode="json") for c in body.consequences]
        rule.fingerprint = print_
    if enabled is not None:
        rule.enabled = enabled
    previous_class = rule.privacy_class
    if privacy_class is not None and privacy_class != rule.privacy_class:
        if privacy_class > rule.privacy_class and not confirm_lower:
            raise RuleError("confirm_required")
        rule.privacy_class = privacy_class
    try:
        await db.flush()
    except StaleDataError, IntegrityError:
        await db.rollback()
        raise RuleError("conflict") from None
    if previous_class != rule.privacy_class:
        await _audit(
            db,
            principal,
            "rule.privacy_class",
            rule,
            privacy_class=rule.privacy_class,
            previous_class=previous_class,
        )
    await _audit(db, principal, "rule.update", rule, updated=True)
    await db.commit()
    await db.refresh(rule)
    return rule


async def delete(db: AsyncSession, principal: Principal, rule_id: uuid.UUID) -> None:
    rule = await owned(db, principal, rule_id)
    await _audit(db, principal, "rule.delete", rule)
    await db.delete(rule)
    await db.commit()


# --- Candidate from a correction ---------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """A rule proposal from the user's last correction; nothing is stored."""

    instance_id: uuid.UUID
    document_id: uuid.UUID
    conditions: list[Condition]
    consequences: list[Consequence]
    privacy_class: int


def _values(content: Mapping[str, object]) -> dict[int, object]:
    fields = content.get("custom_fields")
    return (
        {int(str(f["field"])): f.get("value") for f in fields if isinstance(f, dict)}
        if isinstance(fields, list)
        else {}
    )


def consequences_from(
    before: Mapping[str, object],
    after: Mapping[str, object],
    known: KnownMetadata,
    task_field: int | None,
) -> list[Consequence]:
    """What the correction changed, as rule consequences (only values a rule can set)."""
    found: list[Consequence] = []
    correspondent, document_type = after.get("correspondent"), after.get("document_type")
    if isinstance(correspondent, int) and correspondent != before.get("correspondent"):
        found.append(SetCorrespondent(kind="set_correspondent", id=correspondent))
    if isinstance(document_type, int) and document_type != before.get("document_type"):
        found.append(SetDocumentType(kind="set_document_type", id=document_type))
    old_tags = set(before.get("tags") or [])  # type: ignore[call-overload]
    added = sorted(set(after.get("tags") or []) - old_tags)  # type: ignore[call-overload]
    if added:
        found.append(AddTags(kind="add_tags", ids=added[:20]))
    old_values, new_values = _values(before), _values(after)
    for field_id, value in sorted(new_values.items()):
        if value is None or old_values.get(field_id) == value:
            continue
        if field_id == task_field and isinstance(value, bool):
            found.append(SetTask(kind="set_task", value=value))
            continue
        data_type = known.custom_field_types.get(field_id)
        # Free text, dates and amounts are document content, not something to repeat.
        if data_type in {"select", "boolean"}:
            found.append(SetCustomField(kind="set_custom_field", field=field_id, value=value))
    return found


KnownFor = Callable[[uuid.UUID], Awaitable[tuple[KnownMetadata, int | None]]]


async def candidate(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID, known_for: KnownFor
) -> Candidate | None:
    """A proposal from the difference between the current revision and the one before, if the
    current one is a correction by the user (manual or chat)."""
    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == principal.user_id)
    )
    if document is None:
        raise ObjectNotFoundError
    if document.revision_count < 2:
        return None
    rows = list(
        await db.scalars(
            select(DocumentRevision)
            .where(
                DocumentRevision.document_id == document.id,
                DocumentRevision.number >= document.revision_count - 1,
            )
            .order_by(DocumentRevision.number)
        )
    )
    if len(rows) != 2:
        return None
    previous, current = rows
    if current.source not in {RevisionSource.MANUAL.value, RevisionSource.CHAT.value}:
        return None
    if previous.instance_id != current.instance_id:
        return None
    known, task_field = await known_for(current.instance_id)
    consequences = consequences_from(previous.content, current.content, known, task_field)
    if not consequences:
        return None
    conditions: list[Condition] = []
    correspondent = current.content.get("correspondent")
    changes_correspondent = any(isinstance(c, SetCorrespondent) for c in consequences)
    if isinstance(correspondent, int) and not changes_correspondent:
        conditions.append(CorrespondentIs(kind="correspondent", id=correspondent))
    else:
        sender = await sender_for(db, document, await pages_of(db, document.id))
        if sender is not None:
            conditions.append(SenderIs(kind="sender", value=sender))
    return Candidate(
        instance_id=current.instance_id,
        document_id=document.id,
        conditions=conditions,
        consequences=consequences,
        privacy_class=int(privacy.parse(document.privacy_class) or 1),
    )


# --- Learning basis at approval --------------------------------------------------------------

_SUGGESTIONS: Final = frozenset({RevisionSource.AI.value, RevisionSource.RULES.value})
_ID_KEYS: Final = ("correspondent", "document_type")


def correction(
    suggested: Mapping[str, object],
    approved: Mapping[str, object],
    known: KnownMetadata,
    task_field: int | None,
) -> list[dict[str, object]]:
    """Changed fields between suggestion and approval; IDs for references, select options and
    the task flag, only ``changed`` for free values (title, dates, amounts, text)."""
    before, after = flatten(suggested), flatten(approved)
    changes: list[dict[str, object]] = []
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        if key in _ID_KEYS:
            changes.append({"field": key, "from": old, "to": new})
        elif key.startswith("tags."):
            changes.append({"field": key, "change": "added" if new else "removed"})
        elif key.startswith("custom_fields."):
            field_id = int(key.split(".", 1)[1])
            data_type = known.custom_field_types.get(field_id)
            if field_id == task_field or data_type in {"select", "boolean"}:
                changes.append({"field": key, "from": old, "to": new})
            else:
                changes.append({"field": key, "change": "changed"})
        else:
            changes.append({"field": key, "change": "changed"})
    return changes


async def record_correction(
    db: AsyncSession,
    document: Document,
    approved: DocumentRevision,
    known: KnownMetadata,
    task_field: int | None,
    now: datetime,
) -> None:
    """Store the learning basis for this approval (in the caller's transaction)."""
    suggested = await db.scalar(
        select(DocumentRevision)
        .where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.number <= approved.number,
            DocumentRevision.source.in_(_SUGGESTIONS),
            DocumentRevision.instance_id == approved.instance_id,
        )
        .order_by(DocumentRevision.number.desc())
        .limit(1)
    )
    if suggested is None:
        return
    exists = await db.scalar(
        select(RevisionCorrection.id).where(
            RevisionCorrection.document_id == document.id,
            RevisionCorrection.approved_revision == approved.number,
        )
    )
    if exists is not None:
        return
    db.add(
        RevisionCorrection(
            id=uuid.uuid7(),
            document_id=document.id,
            owner_id=document.owner_id,
            instance_id=approved.instance_id,
            suggested_revision=suggested.number,
            suggestion_source=suggested.source,
            approved_revision=approved.number,
            changes=correction(suggested.content, approved.content, known, task_field),
            created_at=now,
        )
    )


# --- Test ------------------------------------------------------------------------------------


@dataclass
class TestResult:
    matched: list[str]
    stale: dict[str, list[str]]
    values: dict[str, object]
    tags: list[int]
    conflicts: dict[str, list[str]]


async def test(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    instance_id: uuid.UUID,
    known: KnownMetadata,
    task_field: int | None,
) -> TestResult:
    """Which rules would apply to one of the user's documents and what they would set; no
    change is stored, no AI is asked, nothing leaves DIGARTA."""
    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == principal.user_id)
    )
    if document is None:
        raise ObjectNotFoundError
    current = await db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.number == document.revision_count,
        )
    )
    content: Mapping[str, object] = (
        current.content
        if current is not None and current.instance_id == instance_id
        else {"title": document.original_filename or ""}
    )
    checked = [
        check(r, known, task_field) for r in await rules_of(db, principal.user_id, instance_id)
    ]
    resolution = resolve(
        as_rules([c for c in checked if c.usable]), await facts_for(db, document, content)
    )
    return TestResult(
        matched=resolution.matched,
        stale={str(c.rule.id): c.problems for c in checked if c.problems},
        values=resolution.values,
        tags=sorted(resolution.tags),
        conflicts=resolution.conflicts,
    )


# --- Suggestion from rules only -----------------------------------------------------------


ORIGIN_OF_SOURCE: Final = {
    RevisionSource.MANUAL.value: Origin.MANUAL,
    RevisionSource.AI.value: Origin.AI,
    RevisionSource.CHAT.value: Origin.CHAT,
    RevisionSource.RULES.value: Origin.RULE,
}


def provenance_after(
    previous: DocumentRevision | None,
    content: Mapping[str, object],
    origin: Origin,
    filename_title: str | None = None,
) -> Provenance:
    """Provenance of ``content`` saved on top of ``previous``: changed values get ``origin``,
    unchanged ones keep theirs. Values of revisions from before 0.7.0 (no provenance) count as
    coming from that revision's source; a first revision's file-name title as ``filename``."""
    if previous is None:
        result = derive(None, None, content, origin)
        if filename_title is not None and content.get("title") == filename_title:
            result["title"] = {"source": Origin.FILENAME.value}
        return result
    earlier: Provenance = dict(previous.provenance or {})
    if not earlier:
        legacy = ORIGIN_OF_SOURCE.get(previous.source, Origin.MANUAL)
        earlier = {key: {"source": legacy.value} for key in flatten(previous.content)}
    return derive(previous.content, earlier, content, origin)


async def suggest_from_rules(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    instance_id: uuid.UUID | None,
    now: datetime,
) -> SavedRevision:
    """A new revision from the user's rules alone (no AI, nothing leaves DIGARTA)."""
    from digarta.documents import revisions, suggestions  # suggestions import this module

    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == principal.user_id)
    )
    if document is None:
        raise ObjectNotFoundError
    if document.state not in suggestions.STARTABLE:
        raise RuleError("wrong_state")
    instance = await suggestions.connected_instance(db, principal.user_id, instance_id)
    previous = await db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.number == document.revision_count,
        )
    )
    base = (
        RevisionContent.model_validate({**previous.content, "instance_id": str(instance)})
        if previous is not None
        else RevisionContent(instance_id=instance, title=suggestions.filename_title(document))
    ).canonical()
    known = await revisions.known_metadata(db, principal.user_id, instance)
    task_field = await task_field_of(db, instance)
    checked = await usable(db, principal.user_id, instance, known, task_field)
    resolution = resolve(as_rules(checked), await facts_for(db, document, base))
    if not resolution.applied and not resolution.conflicts:
        raise RuleError("no_matching_rules")
    same = previous if previous is not None and previous.instance_id == instance else None
    start = provenance_after(same, base, Origin.MANUAL, suggestions.filename_title(document))
    result = apply_resolution(base, start, resolution, task_field)
    saved = await revisions.save_revision(
        db,
        principal,
        document.id,
        RevisionContent.model_validate(result.content),
        base_revision=document.revision_count,
        now=now,
        source=RevisionSource.RULES,
        provenance=result.provenance,
        report=result.report,
    )
    if saved.created:
        await count_applied(db, result.applied, now)
        await db.commit()
    return saved
