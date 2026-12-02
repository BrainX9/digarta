"""Instance service details that need no database (#26)."""

import pytest
from sqlalchemy.exc import IntegrityError

from digarta.paperless import instances


class _Session:
    def __init__(self, error: IntegrityError) -> None:
        self.error = error
        self.rolled_back = False

    async def commit(self) -> None:
        raise self.error

    async def rollback(self) -> None:
        self.rolled_back = True


async def test_unexpected_integrity_errors_are_raised() -> None:
    session = _Session(IntegrityError("INSERT", {}, Exception("ck_paperless_instances_x")))
    with pytest.raises(IntegrityError):
        await instances._commit(session)  # type: ignore[arg-type]
    assert session.rolled_back


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://Paperless.Example.org/", "https://paperless.example.org"),
        (" http://paperless:8000/base// ", "http://paperless:8000/base"),
        ("http://[FD00::1]:8000", "http://[fd00::1]:8000"),
    ],
)
def test_normalise_base_url(url: str, expected: str) -> None:
    assert instances.normalise_base_url(url) == expected
