"""Constraints, optimistic locking and audit log protection in PostgreSQL."""

import uuid

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from digarta.audit.models import AuditEvent
from digarta.audit.service import Outcome, record_event
from digarta.users.models import Role, User

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


def _username() -> str:
    return f"user-{uuid.uuid4().hex[:12]}"


async def _create_user(factory: Factory, username: str | None = None) -> User:
    async with factory() as session:
        user = User(username=username or _username())
        session.add(user)
        await session.commit()
        return user


async def test_user_defaults(session_factory: Factory) -> None:
    user = await _create_user(session_factory)
    assert user.id.version == 7
    assert user.role == Role.USER
    assert user.is_active is True
    assert user.version == 1
    assert user.created_at.tzinfo is not None


async def test_username_unique_case_insensitive(session_factory: Factory) -> None:
    name = _username()
    await _create_user(session_factory, name)
    with pytest.raises(IntegrityError, match="uq_users_username_lower"):
        await _create_user(session_factory, name.upper())


async def test_role_check_constraint(session_factory: Factory) -> None:
    async with session_factory() as session:
        session.add(User(username=_username(), role="superuser"))
        with pytest.raises(IntegrityError, match="ck_users_role_valid"):
            await session.commit()


async def test_optimistic_locking(session_factory: Factory) -> None:
    user = await _create_user(session_factory)
    async with session_factory() as first, session_factory() as second:
        a = await first.get_one(User, user.id)
        b = await second.get_one(User, user.id)
        a.display_name = "first"
        await first.commit()
        assert a.version == 2
        b.display_name = "second"
        with pytest.raises(StaleDataError):
            await second.commit()


async def test_audit_event_is_append_only(session_factory: Factory) -> None:
    user = await _create_user(session_factory)
    async with session_factory() as session:
        event = await record_event(
            session,
            action="auth.login.succeeded",
            outcome=Outcome.SUCCESS,
            actor_user_id=user.id,
            details={"client_ip": "192.0.2.1"},
        )
        await session.commit()
        event_id = event.id

    for statement in (
        "UPDATE audit_log SET outcome = 'failure' WHERE id = :id",
        "UPDATE audit_log SET details = '{}' WHERE id = :id",
        # clearing the actor together with another column is still rejected
        "UPDATE audit_log SET actor_user_id = NULL, outcome = 'denied' WHERE id = :id",
    ):
        async with session_factory() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text(statement), {"id": event_id})
            await session.rollback()

    async with session_factory() as session:
        stored = await session.get_one(AuditEvent, event_id)
        assert stored.outcome == "success"
        assert stored.details == {"client_ip": "192.0.2.1"}
        await session.execute(delete(AuditEvent).where(AuditEvent.id == event_id))
        await session.commit()
        assert await session.get(AuditEvent, event_id) is None


async def test_deleting_user_keeps_audit_events(session_factory: Factory) -> None:
    user = await _create_user(session_factory)
    async with session_factory() as session:
        event = await record_event(
            session, action="users.user.created", outcome=Outcome.SUCCESS, actor_user_id=user.id
        )
        await session.commit()
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
        actor = await session.scalar(
            select(AuditEvent.actor_user_id).where(AuditEvent.id == event.id)
        )
        assert actor is None


async def test_details_size_limited_in_database(session_factory: Factory) -> None:
    async with session_factory() as session:
        with pytest.raises(IntegrityError, match="ck_audit_log_details_size"):
            await session.execute(
                text(
                    "INSERT INTO audit_log (action, outcome, details) "
                    "VALUES ('x.y', 'success', jsonb_build_object('reason', repeat('a', 5000)))"
                )
            )
