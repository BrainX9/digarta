"""Command line interface.

- ``digarta serve``: apply migrations (unless disabled) and run the API server.
- ``digarta worker``: run the background workers.
- ``digarta healthcheck app|worker``: container health checks.
- ``digarta openapi``: print the OpenAPI schema (input for the generated frontend client).
- ``digarta generate-key``: print a new master key for ``DIGARTA_SECRET_KEY_FILE`` (ADR-0005).
- ``digarta create-user``: create a local account. There is no default administrator
  and no default password; the first admin is created with ``--admin``.
"""

import argparse
import asyncio
import getpass
import logging
import os
import sys
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Final

# Heavy imports happen inside the commands: `digarta healthcheck` runs every 30 s and must
# stay cheap (standard library plus psycopg only).
if TYPE_CHECKING:
    from digarta.core.config import Settings

# Relative to the working directory: /app in the image, backend/ during development.
ALEMBIC_INI: Final = Path("alembic.ini")
HEALTH_TIMEOUT_SECONDS: Final = 3
WORKER_HEARTBEAT_MAX_AGE_SECONDS: Final = 60


def _read_password(from_stdin: bool) -> str:
    from digarta.auth.passwords import PasswordPolicyError

    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        msg = "passwords do not match"
        raise PasswordPolicyError(msg)
    return first


async def _create_user(settings: Settings, args: argparse.Namespace, password: str) -> int:
    from sqlalchemy.ext.asyncio import create_async_engine

    from digarta.audit.service import Outcome, record_event
    from digarta.auth.passwords import hash_password
    from digarta.auth.service import find_user
    from digarta.core.db import create_session_factory
    from digarta.users.models import Role, User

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


def _cmd_create_user(args: argparse.Namespace) -> int:
    from digarta.auth.passwords import PasswordPolicyError, check_policy
    from digarta.core.config import Settings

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


def _migrate() -> None:
    # Alembic logs one INFO line per built-in plugin when it is imported.
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)
    from alembic import command
    from alembic.config import Config

    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logger"] = False  # keep our JSON logging
    command.upgrade(config, "head")


def _prepare_storage(data_dir: Path) -> bool:
    """Create the storage layout; print a clear message if the directory is not usable."""
    from digarta.storage.layout import StorageLayout, StorageUnavailableError

    try:
        StorageLayout(data_dir).ensure()
    except StorageUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return False
    return True


def _check_secret_key(path: Path | None) -> bool:
    """A configured key file must be usable; refuse to start otherwise (ADR-0005)."""
    from digarta.core.crypto import SecretKeyError, load_secret_box

    try:
        load_secret_box(path)
    except SecretKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return False
    return True


async def _rotate_key(settings: Settings, new_path: Path) -> int:
    from sqlalchemy.ext.asyncio import create_async_engine

    from digarta.core.crypto import SecretKeyError, read_key_file
    from digarta.core.db import create_session_factory
    from digarta.key_rotation import RotationError, rotate

    if settings.secret_key_file is None:
        print("error: DIGARTA_SECRET_KEY_FILE is not set", file=sys.stderr)
        return 2
    try:
        old, new = read_key_file(settings.secret_key_file), read_key_file(new_path)
    except SecretKeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if old.key_id == new.key_id:
        print("error: the new key is the current key", file=sys.stderr)
        return 2
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        async with create_session_factory(engine)() as db:
            result = await rotate(db, old, new)
    except RotationError:
        print(
            "error: a stored secret can be read with neither key; nothing was changed",
            file=sys.stderr,
        )
        return 1
    finally:
        await engine.dispose()
    print(
        f"re-encrypted {result.rotated} secrets ({result.already_new} already used the new key)."
        " Now stop the stack, replace the key file with the new key, start the stack and back"
        " up the new key."
    )
    return 0


def _cmd_rotate_key(args: argparse.Namespace) -> int:
    from digarta.core.config import Settings

    return asyncio.run(_rotate_key(Settings(), Path(args.new_key_file)))


def _cmd_generate_key(_: argparse.Namespace) -> int:
    from digarta.core.crypto import generate_key

    print(generate_key())
    return 0


def _cmd_serve(_: argparse.Namespace) -> int:
    import uvicorn

    from digarta.core.config import Settings
    from digarta.core.logging import configure_logging
    from digarta.main import create_app

    settings = Settings()  # values come from the environment
    configure_logging(settings.log_level)
    if not _prepare_storage(settings.data_dir) or not _check_secret_key(settings.secret_key_file):
        return 1
    if settings.auto_migrate:
        _migrate()
    uvicorn.run(
        create_app(settings),
        host=settings.listen_host,
        port=settings.listen_port,
        proxy_headers=False,  # client IPs are resolved with DIGARTA_TRUSTED_PROXIES
        server_header=False,
        access_log=False,  # our middleware logs requests without query strings
        log_config=None,  # keep the JSON logging configured above
    )
    return 0


def _cmd_worker(_: argparse.Namespace) -> int:
    from digarta.core.config import Settings
    from digarta.core.logging import configure_logging
    from digarta.jobs.worker import run_workers

    settings = Settings()  # values come from the environment
    configure_logging(settings.log_level)
    if not _prepare_storage(settings.data_dir) or not _check_secret_key(settings.secret_key_file):
        return 1
    asyncio.run(run_workers(settings))
    return 0


def _check_app() -> bool:
    port = int(os.environ.get("DIGARTA_LISTEN_PORT", "8000"))
    url = f"http://127.0.0.1:{port}/healthz"
    try:
        # Fixed http://127.0.0.1 URL with an integer port; no user-controlled scheme.
        with urllib.request.urlopen(url, timeout=HEALTH_TIMEOUT_SECONDS) as response:  # nosec B310
            return bool(response.status == 200)
    except OSError:
        return False


def _check_worker() -> bool:
    """The database is reachable and at least one worker sent a recent heartbeat."""
    import psycopg

    url = os.environ.get("DIGARTA_DATABASE_URL", "").replace(
        "postgresql+psycopg://", "postgresql://", 1
    )
    try:
        with psycopg.connect(url, connect_timeout=HEALTH_TIMEOUT_SECONDS) as connection:
            row = connection.execute(
                "SELECT count(*) FROM procrastinate_workers "
                "WHERE last_heartbeat > now() - make_interval(secs => %s)",
                (WORKER_HEARTBEAT_MAX_AGE_SECONDS,),
            ).fetchone()
            return bool(row and row[0])
    except psycopg.Error:
        return False


def _cmd_healthcheck(args: argparse.Namespace) -> int:
    healthy = _check_app() if args.target == "app" else _check_worker()
    return 0 if healthy else 1


def _cmd_openapi(_args: argparse.Namespace) -> int:
    import json

    from digarta.core.config import Settings
    from digarta.main import create_app

    # The schema does not depend on runtime settings; no database connection is made.
    settings = Settings(database_url="postgresql+psycopg://openapi@localhost/openapi")
    schema = create_app(settings).openapi()
    sys.stdout.write(json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return 0


def _cmd_ocr_selftest(_args: argparse.Namespace) -> int:
    from digarta.core.config import Settings
    from digarta.processing import selftest

    # Needs no database; limits and languages come from the environment as in the worker.
    return selftest.main(Settings(database_url="postgresql+psycopg://selftest@localhost/x"))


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
    create.set_defaults(handler=_cmd_create_user)

    serve = commands.add_parser("serve", help="apply migrations and run the API server")
    serve.set_defaults(handler=_cmd_serve)

    worker = commands.add_parser("worker", help="run the background workers")
    worker.set_defaults(handler=_cmd_worker)

    openapi = commands.add_parser("openapi", help="print the OpenAPI schema as JSON")
    openapi.set_defaults(handler=_cmd_openapi)

    keygen = commands.add_parser(
        "generate-key", help="print a new master key for DIGARTA_SECRET_KEY_FILE"
    )
    keygen.set_defaults(handler=_cmd_generate_key)

    rotate = commands.add_parser(
        "rotate-key", help="re-encrypt stored secrets with a new master key (ADR-0005)"
    )
    rotate.add_argument("--new-key-file", required=True, help="file created by generate-key")
    rotate.set_defaults(handler=_cmd_rotate_key)

    selftest = commands.add_parser(
        "ocr-selftest", help="run text extraction and OCR on a synthetic PDF (image check)"
    )
    selftest.set_defaults(handler=_cmd_ocr_selftest)

    health = commands.add_parser("healthcheck", help="container health check (exit code)")
    health.add_argument("target", choices=["app", "worker"])
    health.set_defaults(handler=_cmd_healthcheck)

    args = parser.parse_args(argv)
    result: int = args.handler(args)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
