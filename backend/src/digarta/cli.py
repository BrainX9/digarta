"""Command line interface: ``digarta create-user``.

There is no default administrator and no default password. The first admin is created
with ``digarta create-user --username <name> --admin``.
"""

import argparse
import asyncio
import getpass
import sys
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import create_async_engine

from digarta.audit.service import Outcome, record_event
from digarta.auth.passwords import PasswordPolicyError, check_policy, hash_password
from digarta.auth.service import find_user
from digarta.core.config import Settings
from digarta.core.db import create_session_factory
from digarta.users.models import Role, User


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        msg = "passwords do not match"
        raise PasswordPolicyError(msg)
    return first


async def _create_user(settings: Settings, args: argparse.Namespace, password: str) -> int:
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        async with create_session_factory(engine)() as db:
            if await find_user(db, args.username) is not None:
                print(f"error: user {args.username!r} already exists", file=sys.stderr)
                return 1
            role = Role.ADMIN if args.admin else Role.USER
            user = User(
                username=args.username.strip(),
                display_name=args.display_name or "",
                email=args.email,
                password_hash=hash_password(password),
                role=role.value,
            )
            db.add(user)
            await db.flush()
            await record_event(
                db,
                action="users.user.created",
                outcome=Outcome.SUCCESS,
                object_type="user",
                object_id=str(user.id),
                details={"role": role.value, "reason": "cli"},
            )
            await db.commit()
            print(f"created {role.value} {user.username!r} ({user.id})")
            return 0
    finally:
        await engine.dispose()


def _run_worker() -> int:
    from digarta.core.logging import configure_logging
    from digarta.jobs.worker import run_workers

    settings = Settings()  # values come from the environment
    configure_logging(settings.log_level)
    asyncio.run(run_workers(settings))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="digarta", description="DIGARTA administration")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-user", help="create a local user account")
    create.add_argument("--username", required=True)
    create.add_argument("--display-name")
    create.add_argument("--email")
    create.add_argument("--admin", action="store_true", help="grant the admin role")
    create.add_argument(
        "--password-stdin", action="store_true", help="read the password from standard input"
    )
    commands.add_parser("worker", help="run the background workers (OCR, AI, export, maintenance)")
    args = parser.parse_args(argv)

    if args.command == "worker":
        return _run_worker()
    if not 1 <= len(args.username.strip()) <= 64:
        print("error: username must have 1 to 64 characters", file=sys.stderr)
        return 2
    try:
        password = _read_password(args.password_stdin)
        check_policy(password)
    except PasswordPolicyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return asyncio.run(_create_user(Settings(), args, password))  # settings from the environment


if __name__ == "__main__":
    raise SystemExit(main())
