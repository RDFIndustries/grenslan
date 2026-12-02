"""A configured service started in-process from files on disk, for end-to-end tests."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx2
import uvicorn
import yaml

from grenslan.providers.registry import Implementation, ImplementationRegistry
from grenslan.server.runner import run_service
from grenslan.service.artifacts import ArtifactStore

from fixture_providers import FixtureSet, fixture_config
from service_fixtures import service_data, write_service_file
from tls_fixtures import TlsMaterial, make_tls_material


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Deployment:
    def __init__(
        self,
        tmp_path: Path,
        fixtures: FixtureSet,
        provider_ids: tuple[str, ...] = (),
        *,
        implementations: Sequence[Implementation] = (),
    ) -> None:
        """``implementations`` registers further fixture implementations beside the search fixtures."""
        self.material: TlsMaterial = make_tls_material(tmp_path)
        self.fixtures = fixtures
        self.registry = ImplementationRegistry([fixtures.implementation(), *implementations])
        self.port = free_port()
        self.service_path = tmp_path / "service.yaml"
        self.provider_path = tmp_path / "providers.yaml"
        self.write_providers(fixture_config(*provider_ids))
        self.write(service_data())
        self.artifacts: ArtifactStore | None = None
        """The running service's artifact store, for tests that publish into it directly."""
        self.environ = {
            "GRENSLAN_SERVICE_CONFIG": str(self.service_path),
            "GRENSLAN_PROVIDER_CONFIG": str(self.provider_path),
            "GRENSLAN_LISTEN_PORT": str(self.port),
        }

    def write(self, data: dict[str, Any]) -> None:
        write_service_file(self.service_path, data, self.material)

    def write_providers(self, data: dict[str, Any]) -> None:
        self.provider_path.write_text(yaml.safe_dump(data), encoding="utf-8")

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[httpx2.AsyncClient]:
        ready: asyncio.Future[uvicorn.Server] = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(
            run_service(
                self.environ, implementations=self.registry, started=ready.set_result, on_artifacts=self._keep_artifacts
            )
        )
        self._task = task
        server = await asyncio.wait_for(asyncio.shield(ready), 10)
        self._server = server
        try:
            async with httpx2.AsyncClient(
                base_url=f"https://localhost:{self.port}", verify=self.material.client_context(), trust_env=False
            ) as client:
                yield client
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)

    def _keep_artifacts(self, store: ArtifactStore) -> None:
        self.artifacts = store

    def draining(self) -> bool:
        """Whether the running service has begun draining after ``SIGTERM``."""
        return bool(self._server.draining)  # type: ignore[attr-defined]

    async def stopped(self) -> None:
        """Wait for the running service to stop by itself."""
        await asyncio.shield(self._task)
