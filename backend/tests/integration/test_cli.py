"""``digarta create-user`` against PostgreSQL."""

import asyncio
import io
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from digarta import cli
from digarta.audit.models import AuditEvent
from digarta.auth.passwords import verify_password
from digarta.users.models import User

pytestmark = pytest.mark.integration

PASSWORD = "a long enough passphrase"


def _stored(database_url: str, username: str) -> tuple[User | None, list[str]]:
    async def load() -> tuple[User | None, list[str]]:
        engine = create_async_engine(database_url)
        async with engine.connect() as connection:
            user = (await connection.execute(select(User).where(User.username == username))).first()
            actions = (
                list(
                    await connection.scalars(
                        select(AuditEvent.action).where(AuditEvent.object_id == str(user.id))
                    )
                )
                if user
                else []
            )
        await engine.dispose()
        return (User(**user._mapping) if user else None), actions

    return asyncio.run(load())


def _name() -> str:
    return f"cli-{uuid.uuid4().hex[:8]}"


def test_create_admin_from_stdin(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    name = _name()
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    assert cli.main(["create-user", "--username", name, "--admin", "--password-stdin"]) == 0
    assert "created admin" in capsys.readouterr().out
    user, actions = _stored(database_url, name)
    assert user is not None
    assert user.role == "admin"
    assert verify_password(user.password_hash, PASSWORD)
    assert actions == ["users.user.created"]


def test_create_user_interactively(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    name = _name()
    monkeypatch.setattr("getpass.getpass", lambda _prompt: PASSWORD)
    assert (
        cli.main(
            [
                "create-user",
                "--username",
                name,
                "--display-name",
                "Test",
                "--email",
                "t@example.org",
            ]
        )
        == 0
    )
    user, _ = _stored(database_url, name)
    assert user is not None
    assert user.role == "user"
    assert user.email == "t@example.org"


def test_duplicate_username_is_rejected(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    name = _name()
    monkeypatch.setattr("getpass.getpass", lambda _prompt: PASSWORD)
    assert cli.main(["create-user", "--username", name]) == 0
    assert cli.main(["create-user", "--username", name.upper()]) == 1


@pytest.mark.parametrize(
    "answers", [["short", "short"], [PASSWORD, PASSWORD + "x"]], ids=["weak", "mismatch"]
)
def test_weak_or_mismatched_password_is_rejected(
    database_url: str, monkeypatch: pytest.MonkeyPatch, answers: list[str]
) -> None:
    replies = iter(answers)
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(replies))
    name = _name()
    assert cli.main(["create-user", "--username", name]) == 2
    assert _stored(database_url, name)[0] is None


def test_invalid_username_is_rejected(database_url: str) -> None:
    assert cli.main(["create-user", "--username", "x" * 65, "--password-stdin"]) == 2
