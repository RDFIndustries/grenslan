"""The synthetic government-records provider and its registration."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from grenslan.providers.contract import (
    CapabilityDeclaration,
    ConstraintDisposition,
    Discovery,
    Health,
    LifecycleContext,
    ProviderDescription,
    ProviderExecutionContext,
    ProviderResult,
    SearchRequest,
    SearchResult,
)
from grenslan.providers.registry import Implementation, InstanceSettings

IMPLEMENTATION_ID = "example_government_records"
MANIFEST = Path(__file__).with_name("manifest.json")
NOTICE = Path(__file__).with_name("notice.txt")
RECORDS_PER_SEARCH = 2
SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"agency": {"type": "string", "minLength": 1, "maxLength": 200}},
    "required": ["agency"],
    "additionalProperties": False,
}


class GovernmentRecordsProvider:
    def __init__(self, provider_id: str, agency: str) -> None:
        self.provider_id = provider_id
        self.agency = agency

    @classmethod
    def from_settings(cls, settings: InstanceSettings) -> GovernmentRecordsProvider:
        return cls(settings.provider_id, str(settings.settings["adapter_settings"]["agency"]))

    def describe(self) -> ProviderDescription:
        return ProviderDescription(
            implementation_id=IMPLEMENTATION_ID,
            family="search",
            contract_version="1.0",
            implementation_version="0-synthetic",
            capabilities=(CapabilityDeclaration(capability="search.query", categories=("government",)),),
            supported_platforms=("any",),
            dependency_manifest_id=IMPLEMENTATION_ID,
        )

    async def initialize(self, context: LifecycleContext) -> ProviderResult[Health]:
        return ProviderResult(outcome="completed", value=Health(state="ready"))

    async def health(self, context: LifecycleContext) -> Health:
        return Health(state="ready")

    async def shutdown(self, context: LifecycleContext) -> ProviderResult[None]:
        return ProviderResult(outcome="completed", value=None)

    async def search(self, request: SearchRequest, context: ProviderExecutionContext) -> ProviderResult[SearchResult]:
        count = min(RECORDS_PER_SEARCH, request.max_results)
        items = tuple(
            Discovery(
                original_rank=rank,
                url=f"https://records.gov.example/{self.provider_id}/{rank}",
                title=f"Synthetic record {rank}: {request.query}",
                snippet=f"A synthetic record of {self.agency}, not a real government document.",
            )
            for rank in range(1, count + 1)
        )
        constraints = (ConstraintDisposition("category", "locally_applied", "the adapter serves government records"),)
        observed = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return ProviderResult(
            outcome="completed", value=SearchResult(items=items, constraints=constraints, observed_at=observed)
        )


def implementation(manifest: Path = MANIFEST) -> Implementation:
    return Implementation(
        implementation_id=IMPLEMENTATION_ID,
        family="search",
        factory=GovernmentRecordsProvider.from_settings,
        manifest=manifest,
        settings_schema=SETTINGS_SCHEMA,
    )
