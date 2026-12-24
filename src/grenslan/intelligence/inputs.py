"""The material of one model request, held in memory for that request: a model provider reads it and stages
nothing."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator

from grenslan.providers import contract as pc


class HeldInputs:
    """Resources served from memory by handle, for the one request that sends them."""

    def __init__(self, items: tuple[tuple[bytes, str], ...]) -> None:
        self.data: dict[str, bytes] = {}
        self.resources: list[pc.InputResource] = []
        for data, media_type in items:
            handle = f"unit-{len(self.resources)}"
            self.data[handle] = data
            self.resources.append(pc.InputResource(handle, media_type, len(data), hashlib.sha256(data).hexdigest()))

    async def read(self, resource: pc.InputResource) -> AsyncIterator[bytes]:
        yield self.data[resource.handle]

    async def stage(self, chunks: AsyncIterator[bytes], media_type: str) -> pc.StagedResource:
        raise PermissionError("an intelligence provider may not stage resources")
