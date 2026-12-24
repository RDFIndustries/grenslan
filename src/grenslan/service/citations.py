"""Citations: owner-scoped references to a located passage of a retained artifact (TC-038, TC-037, AD-391 to AD-394).

A citation is made once per owner, cited artifact and locator; finding the same passage again answers the same
``citation_id``. It keeps only the locator and the excerpt read when it was made. Its identity (source,
capture, representation, digest, processing) and its availability are read from the artifact store each time
it is resolved, so a citation answers exactly what the store knows of its artifact: available with its
excerpt, or expired, corrupt or unavailable (released included) without one, since ended bytes are never served
from a copy. Once the store forgets the artifact's record, the citation is forgotten with it, and its ID then
answers as one never issued. Another owner's ID answers the same way. Nothing survives a restart.
"""

from __future__ import annotations

import copy
import json
import secrets
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from grenslan.contracts.envelope import Issue, IssueCode
from grenslan.search.cursors import Owner, owner_of
from grenslan.service.artifacts import ArtifactStore
from grenslan.service.context import InvocationContext
from grenslan.service.locating import HeldText

__all__ = ["MAX_CITATIONS", "MAX_PER_ARTIFACT", "NOT_FOUND", "CitationIndex"]

MAX_PER_ARTIFACT = 4096
"""Citations kept per cited artifact; past it the least recently made one is forgotten."""
MAX_CITATIONS = 65536
"""The most citations kept in all; past it, the least recently made or answered is forgotten first."""

NOT_FOUND = Issue(IssueCode.NOT_FOUND, "no citation with this ID is available to this context", retryable=False)

_PUBLIC_AVAILABILITY = frozenset({"available", "expired", "corrupt"})


@dataclass(frozen=True, slots=True)
class _Record:
    citation_id: str
    owner: Owner
    artifact_id: str
    locator: Mapping[str, Any]
    excerpt: str


def _new_id() -> str:
    return "cit_" + secrets.token_urlsafe(16)


def _canonical(locator: Mapping[str, Any]) -> str:
    return json.dumps(locator, sort_keys=True, separators=(",", ":"))


class CitationIndex:
    """Every citation made, by ID and by (owner, artifact, locator), forgotten with its artifact's record."""

    def __init__(self, store: ArtifactStore) -> None:
        self._store = store
        self._records: OrderedDict[str, _Record] = OrderedDict()
        self._by_artifact: dict[str, OrderedDict[tuple[Owner, str], str]] = {}
        store.add_forget_listener(self._forgotten)

    def __len__(self) -> int:
        return len(self._records)

    def mint(
        self, context: InvocationContext, held: HeldText, locator: Mapping[str, Any], excerpt: str
    ) -> dict[str, Any] | None:
        """The public ``Citation`` of ``locator`` in ``held``'s cited artifact, made now or the one made before;
        None when the store no longer holds that artifact for ``context``, and then nothing is kept."""
        owner = owner_of(context)
        artifact_id = str(held.artifact["artifact_id"])
        key = (owner, _canonical(locator))
        cited = self._by_artifact.setdefault(artifact_id, OrderedDict())
        citation_id = cited.get(key)
        if citation_id is not None:
            cited.move_to_end(key)
            self._records.move_to_end(citation_id)
            return self._wire(context, self._records[citation_id])
        record = _Record(_new_id(), owner, artifact_id, copy.deepcopy(dict(locator)), excerpt)
        answer = self._wire(context, record)
        if answer is None:
            if not cited:
                del self._by_artifact[artifact_id]
            return None
        self._records[record.citation_id] = record
        cited[key] = record.citation_id
        while len(cited) > MAX_PER_ARTIFACT:
            _, dropped = cited.popitem(last=False)
            del self._records[dropped]
        while len(self._records) > MAX_CITATIONS:
            _, oldest = self._records.popitem(last=False)
            self._drop(oldest)
        return answer

    def preview(
        self, context: InvocationContext, held: HeldText, locator: Mapping[str, Any], excerpt: str
    ) -> dict[str, Any] | None:
        """The citation ``mint`` would answer, as large, with a placeholder ID; nothing is made or kept."""
        cited = self._by_artifact.get(str(held.artifact["artifact_id"]))
        known = cited.get((owner_of(context), _canonical(locator))) if cited is not None else None
        citation_id = known if known is not None else _new_id()
        record = _Record(citation_id, owner_of(context), str(held.artifact["artifact_id"]), dict(locator), excerpt)
        return self._wire(context, record)

    def _drop(self, record: _Record) -> None:
        """Forget ``record`` from its artifact's citations, once it was evicted from the index."""
        cited = self._by_artifact.get(record.artifact_id)
        if cited is None:
            return
        for key, citation_id in list(cited.items()):
            if citation_id == record.citation_id:
                del cited[key]
        if not cited:
            del self._by_artifact[record.artifact_id]

    def resolve(self, context: InvocationContext, citation_id: str) -> dict[str, Any] | Issue:
        """The public ``Citation`` ``citation_id`` names for ``context``'s owner, or the not-found issue."""
        record = self._records.get(citation_id)
        if record is None or record.owner != owner_of(context):
            return NOT_FOUND
        self._records.move_to_end(citation_id)
        answer = self._wire(context, record)
        return NOT_FOUND if answer is None else answer

    def _wire(self, context: InvocationContext, record: _Record) -> dict[str, Any] | None:
        descriptor = self._store.record_of(context, record.artifact_id)
        capture = self._store.capture_of(context, record.artifact_id)
        if descriptor is None or capture is None:
            return None
        availability = str(descriptor["availability"])
        wire: dict[str, Any] = {
            "citation_id": record.citation_id,
            "source_id": descriptor["source_id"],
            "capture_id": descriptor["capture_id"],
            "artifact_id": record.artifact_id,
            "representation": descriptor["representation"],
            "captured_at": capture["captured_at"],
            "locator": copy.deepcopy(dict(record.locator)),
            "sha256": descriptor["sha256"],
            "expires_at": descriptor["expires_at"],
            "availability": availability if availability in _PUBLIC_AVAILABILITY else "unavailable",
        }
        if "final_url" in capture:
            wire["source_url"] = capture["final_url"]
        elif "supplied_label" in capture:
            wire["supplied_label"] = capture["supplied_label"]
        if "metadata" in capture:
            wire["metadata"] = copy.deepcopy(capture["metadata"])
        if "processing" in descriptor:
            wire["processing"] = descriptor["processing"]
        if wire["availability"] == "available":
            wire["excerpt"] = record.excerpt
        return wire

    def _forgotten(self, artifact_id: str) -> None:
        for citation_id in self._by_artifact.pop(artifact_id, {}).values():
            self._records.pop(citation_id, None)
