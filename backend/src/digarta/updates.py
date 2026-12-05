"""Update hint for admins (0.3.0): is there a newer stable DIGARTA release?

The latest stable release is read from the public GitHub API at most once per ``CHECK_EVERY``
(a failure is retried after ``RETRY_AFTER``), with a short timeout, through the outbound client
(SSRF policy). Nothing but a plain request is sent: no user, instance or configuration data.
The result lives in memory; without internet the hint simply does not appear. Nothing is
installed automatically.
"""

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from digarta import __version__
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundError

LATEST_URL: Final = "https://api.github.com/repos/BrainX9/digarta/releases/latest"
RELEASE_URL: Final = "https://github.com/BrainX9/digarta/releases/tag/v{version}"
CHECK_EVERY: Final = timedelta(hours=24)
RETRY_AFTER: Final = timedelta(hours=1)
TIMEOUT_SECONDS: Final = 5.0
_STABLE: Final = re.compile(r"^v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})$")
_HEADERS: Final = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "DIGARTA-update-check",
    "X-GitHub-Api-Version": "2022-11-28",
}


def parse(version: str) -> tuple[int, int, int] | None:
    """``(0, 3, 0)`` for a stable version such as ``0.3.0`` or ``v0.3.0``; else ``None``."""
    match = _STABLE.fullmatch(version)
    if match is None:
        return None
    return int(match[1]), int(match[2]), int(match[3])


def is_newer(candidate: str, current: str) -> bool:
    new, old = parse(candidate), parse(current)
    return new is not None and old is not None and new > old


@dataclass(frozen=True)
class UpdateInfo:
    current: str
    latest: str | None
    update_available: bool
    release_url: str | None
    checked_at: datetime | None


@dataclass
class _State:
    latest: str | None = None
    checked_at: datetime | None = None
    next_check: datetime | None = None


_state = _State()
_lock = asyncio.Lock()


def reset() -> None:
    """Forget the cached result (tests)."""
    global _state
    _state = _State()


async def _fetch(client: OutboundClient) -> str | None:
    try:
        response = await client.request("GET", LATEST_URL, headers=_HEADERS)
    except OutboundError:
        return None
    if response.status_code != 200:
        return None
    try:
        body = json.loads(response.body)
    except ValueError:
        return None
    tag = body.get("tag_name") if isinstance(body, dict) else None
    if not isinstance(tag, str) or (version := parse(tag)) is None:
        return None
    return "{}.{}.{}".format(*version)


async def check(client: OutboundClient, *, now: datetime, current: str = __version__) -> UpdateInfo:
    async with _lock:
        if _state.next_check is None or now >= _state.next_check:
            latest = await _fetch(client)
            if latest is None:
                _state.next_check = now + RETRY_AFTER
            else:
                _state.latest, _state.checked_at = latest, now
                _state.next_check = now + CHECK_EVERY
    latest = _state.latest
    newer = latest is not None and is_newer(latest, current)
    return UpdateInfo(
        current=current,
        latest=latest,
        update_available=newer,
        release_url=RELEASE_URL.format(version=latest) if newer else None,
        checked_at=_state.checked_at,
    )
