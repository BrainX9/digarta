"""A real Paperless-ngx (with Valkey as broker) in Testcontainers (#29).

Slow (about 1 GB of images, a minute to start), so these tests only run with
``pytest -m paperless`` (``scripts/checks.sh paperless`` and the CI job
"Paperless-ngx integration"). Both images are pinned by digest; see docs/licensing.md.
"""

import json
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network

from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from tests.integration.conftest import database_url, engine, session_factory

__all__ = ["database_url", "engine", "session_factory"]  # shared PostgreSQL fixtures

PAPERLESS_IMAGE = (
    "ghcr.io/paperless-ngx/paperless-ngx:3.5.1"
    "@sha256:8508853b8a0f8394074260957d0be186c8c64f346973b24a7583de4580f306b9"
)
VALKEY_IMAGE = (
    "valkey/valkey:8.1.12@sha256:5032c4dd7abe08d6fd9382054608183e2bf1f7e3895ef619b8784698454325f7"
)
ADMIN = "verifier"
ADMIN_PASSWORD = "synthetic-Passw0rd-only-for-tests"  # nosec B105
START_TIMEOUT_SECONDS = 300


@dataclass(frozen=True)
class Paperless:
    """A running Paperless-ngx: reachable at ``base_url`` through ``client``."""

    base_url: str
    address: str
    token: str

    def client(self) -> OutboundClient:
        async def resolve(host: str, port: int) -> Sequence[str]:
            return [self.address]

        # The container's address is private: allowed explicitly, as an admin would.
        return OutboundClient(
            allowlist=Allowlist.parse([self.address]), timeout_seconds=30, resolver=resolve
        )

    def api(self, method: str, path: str, body: Any = None) -> Any:
        """Direct API call (test setup and checks), bypassing DIGARTA."""
        request = urllib.request.Request(
            f"http://{self.address}:8000/api/{path}",
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Token {self.token}",
                "Accept": "application/json; version=10",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
            return json.loads(response.read() or b"null")


def _wait_for_token(address: str) -> str:
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    body = json.dumps({"username": ADMIN, "password": ADMIN_PASSWORD}).encode()
    while time.monotonic() < deadline:
        request = urllib.request.Request(
            f"http://{address}:8000/api/token/",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310  # nosec B310
                token: str = json.loads(response.read())["token"]
                return token
        except urllib.error.URLError, ConnectionError, TimeoutError, KeyError:
            time.sleep(3)
    msg = "Paperless-ngx did not start in time"
    raise RuntimeError(msg)


def _address(container: DockerContainer, network: Network) -> str:
    container.get_wrapped_container().reload()
    networks = container.get_wrapped_container().attrs["NetworkSettings"]["Networks"]
    address: str = networks[network.name]["IPAddress"]
    return address


@pytest.fixture(scope="session")
def paperless() -> Iterator[Paperless]:
    with (
        Network() as network,
        DockerContainer(VALKEY_IMAGE)
        .with_network(network)
        .with_network_aliases("broker") as _broker,
        DockerContainer(PAPERLESS_IMAGE)
        .with_network(network)
        .with_envs(
            PAPERLESS_REDIS="redis://broker:6379",
            PAPERLESS_ADMIN_USER=ADMIN,
            PAPERLESS_ADMIN_PASSWORD=ADMIN_PASSWORD,
            PAPERLESS_SECRET_KEY="synthetic-secret-key-only-for-tests",
            PAPERLESS_OCR_LANGUAGE="eng",
            PAPERLESS_OCR_MODE="skip",
            # Paperless-ngx 3.x stores duplicates by default; this makes it reject them, so the
            # duplicate path of ADR-0007 is exercised.
            PAPERLESS_CONSUMER_DELETE_DUPLICATES="true",
        ) as container,
    ):
        address = _address(container, network)
        yield Paperless(
            base_url="http://paperless:8000", address=address, token=_wait_for_token(address)
        )
