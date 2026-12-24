"""``source_verify``: integrity of retained bytes against their digests (TC-040, AD-392, T-413), and fresh and
compare observations of a source (TC-039, TC-055, T-416)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from artifact_support import APP_A, APP_B, LIFETIME_SECONDS, Harness, make_harness
from inspect_support import call, inspection, original
from netns_fixtures import run_in_namespace
from network_fixtures import sentinel
from test_web_open_handler import BASE, STATIC_URL, Page, Rig, items, rig, until

from grenslan.network.backend import system_resolver
from grenslan.network.policy import NetworkPolicy
from grenslan.providers import contract as pc
from grenslan.retrieval.http import DirectHttpProvider
from grenslan.server.runner import TOOL_NOTES
from grenslan.service.context import InvocationContext
from grenslan.service.documents import output_size
from grenslan.service.evidence_tools import INTEGRITY_LIMITATION, SourceVerifyHandler
from grenslan.service.profiles import RENDER_PERMISSION

pytestmark = pytest.mark.gate("A-G04")

OTHER_DIGEST = "0" * 64
REFUSED = pc.Issue("network_error", "the connection was refused")


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[Harness]:
    h = make_harness(tmp_path)
    yield h
    await h.store.shutdown(drain_seconds=0)


async def integrity_setup(h: Harness) -> tuple[SourceVerifyHandler, str]:
    core = await inspection(h)
    return SourceVerifyHandler(core, None, core._derivations), await original(h)


async def integrity(handler: SourceVerifyHandler, context: Any = APP_A, **arguments: Any) -> Any:
    return await call(handler, "source_verify", context, mode="integrity", **arguments)


def tamper(h: Harness, uri: str) -> None:
    path = h.store._live[uri.rsplit("/", 1)[1]].blob.path
    path.chmod(0o600)
    path.write_bytes(b"<p>changed</p>")
    path.chmod(0o400)


async def test_integrity_match_against_recorded_digest(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    answer = await integrity(handler, artifact_uri=uri)
    assert answer.status.value == "completed", answer.issues
    result = answer.result
    assert result["finding"] == "match"
    assert result["expected_sha256"] == result["actual_sha256"] == result["artifact"]["sha256"]


async def test_integrity_mismatch_against_caller_digest_leaves_artifact_available(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    answer = await integrity(handler, artifact_uri=uri, expected_sha256=OTHER_DIGEST)
    result = answer.result
    assert result["finding"] == "mismatch"
    assert result["expected_sha256"] == OTHER_DIGEST
    assert result["actual_sha256"] == result["artifact"]["sha256"]
    assert result["artifact"]["availability"] == "available"


async def test_integrity_of_corrupted_bytes_marks_corrupt(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    recorded = harness.store.record_of(APP_A, uri.rsplit("/", 1)[1])
    assert recorded is not None
    tamper(harness, uri)
    answer = await integrity(handler, artifact_uri=uri)
    result = answer.result
    assert result["finding"] == "mismatch"
    assert result["expected_sha256"] == recorded["sha256"] != result["actual_sha256"]
    assert result["artifact"]["availability"] == "corrupt"


async def test_integrity_of_missing_or_released_is_unavailable(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    harness.store._live[uri.rsplit("/", 1)[1]].blob.path.unlink()
    missing = await integrity(handler, artifact_uri=uri)
    assert missing.result["finding"] == "unavailable"
    assert [issue.code.value for issue in missing.issues] == ["artifact_unavailable"]
    _, released_uri = await integrity_setup(harness)
    harness.store.release(APP_A, released_uri.rsplit("/", 1)[1])
    released = await integrity(handler, artifact_uri=released_uri)
    assert released.result["finding"] == "unavailable"
    assert released.issues


async def test_integrity_wrong_context(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    foreign = await integrity(handler, APP_B, artifact_uri=uri)
    unknown = await integrity(handler, APP_B, artifact_uri="grenslan://artifacts/art_neverissued")
    assert foreign.result == unknown.result == {"mode": "integrity", "finding": "unavailable"}
    assert foreign.issues == unknown.issues
    assert [issue.code.value for issue in foreign.issues] == ["not_found"]


async def test_integrity_never_claims_truth(harness: Harness) -> None:
    handler, uri = await integrity_setup(harness)
    answer = await integrity(handler, artifact_uri=uri)
    assert set(answer.result) == {"mode", "finding", "artifact", "expected_sha256", "actual_sha256"}
    assert INTEGRITY_LIMITATION in TOOL_NOTES["source_verify"]()


VERIFIER = InvocationContext(
    "app-a", "user-1", "agent-1", "i-1", permissions=BASE | {RENDER_PERMISSION, "source_verify"}
)
DIRECT = InvocationContext("app-a", "user-1", "agent-1", "i-1", permissions=BASE | {"source_verify"})
OUTSIDER = InvocationContext(
    "app-b", "user-1", "agent-1", "i-1", permissions=BASE | {RENDER_PERMISSION, "source_verify"}
)
PARAGRAPHS = ("One", "Two", "Three", "Four", "Five")


def article(*paragraphs: str) -> bytes:
    return b"<html><body>" + b"".join(f"<p>{text}</p>".encode() for text in paragraphs) + b"</body></html>"


@contextlib.asynccontextmanager
async def verifying(tmp_path: Path, **options: Any) -> AsyncIterator[tuple[Rig, SourceVerifyHandler]]:
    async with rig(tmp_path, **options) as r:
        core = await inspection(r.artifacts)
        yield r, SourceVerifyHandler(core, r.handler, core._derivations)


async def captured(r: Rig, context: InvocationContext = VERIFIER, **arguments: Any) -> dict[str, Any]:
    (item,) = items(await r.open(context, url=STATIC_URL, **arguments))
    return dict(item["retrieval"]["capture"])


async def test_fresh_observes_and_records_conditions(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        answer = await call(handler, "source_verify", VERIFIER, url=STATIC_URL)
    assert answer.status.value == "completed", answer.issues
    assert answer.result["finding"] == "observed"
    assert answer.result["observation"]["capture"]["cache_status"] == "live"
    assert r.site.requested == [STATIC_URL]


async def test_fresh_requests_the_site_despite_cache_and_flight(tmp_path: Path) -> None:
    async with verifying(tmp_path, cached=True) as (r, handler):
        await captured(r)
        assert len(r.site.requested) == 1
        cached = await captured(r)
        assert cached["cache_status"] == "hit"
        assert len(r.site.requested) == 1
        answer = await call(handler, "source_verify", VERIFIER, url=STATIC_URL)
        assert answer.result["finding"] == "observed"
        assert len(r.site.requested) == 2
        gate = asyncio.Event()
        r.site.pages["https://example.org/held"] = Page(gate=gate)
        opening = asyncio.create_task(r.open(VERIFIER, url="https://example.org/held"))
        await until(lambda: r.site.requested.count("https://example.org/held") == 1)
        observing = asyncio.create_task(call(handler, "source_verify", VERIFIER, url="https://example.org/held"))
        await until(lambda: r.site.requested.count("https://example.org/held") == 2)
        gate.set()
        await opening
        assert (await observing).result["finding"] == "observed"


async def test_compare_identical_and_changed(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        reference = await captured(r)
        same = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
        r.site.pages[STATIC_URL] = Page(body=article("Changed"))
        changed = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            source_id=reference["source_id"],
            reference_capture_id=reference["capture_id"],
        )
    assert same.status.value == "completed", same.issues
    assert same.result["finding"] == "identical"
    assert changed.result["finding"] == "changed"
    assert changed.result["reference_capture"]["capture_id"] == reference["capture_id"]
    assert changed.result["observation"]["capture"]["capture_id"] != reference["capture_id"]


async def test_compare_after_reference_expired_uses_recorded_digest(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        reference = await captured(r)
        r.artifacts.clock.advance(LIFETIME_SECONDS + 1)
        same = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
        r.site.pages[STATIC_URL] = Page(body=article("Changed"))
        changed = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
            include_differences=True,
        )
    assert same.result["finding"] == "identical"
    assert changed.result["finding"] == "changed"
    messages = [issue.message for issue in same.issues]
    assert any("no longer held; it is compared by its recorded digest" in message for message in messages)
    assert "differences" not in changed.result
    assert any("reference capture's text is no longer held" in issue.message for issue in changed.issues)


async def test_compare_uses_the_reference_route(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        reference = await captured(r, route="browser")
        assert reference["method"] == "browser"
        rendered = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
        assert rendered.result["observation"]["capture"]["method"] == "browser"
        assert rendered.result["finding"] == "identical"
        navigations = len(r.browser.handles)
        refused = await call(
            handler,
            "source_verify",
            DIRECT,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
        assert refused.result["finding"] == "inconclusive"
        assert "captured over the browser route" in refused.issues[0].message
        assert len(r.browser.handles) == navigations
        assert r.site.requested == []


async def test_differences_list_changed_blocks_without_suppression(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        r.site.pages[STATIC_URL] = Page(body=article(*PARAGRAPHS))
        reference = await captured(r)
        r.site.pages[STATIC_URL] = Page(body=article("One", "Two!", "Three", "Four", "Five."))
        edited = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
            include_differences=True,
        )
        r.site.pages[STATIC_URL] = Page(body=article("One", "Two", "Four", "Five"))
        removed = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
            include_differences=True,
        )
    assert edited.status.value == "completed", edited.issues
    assert [(item["text"], item["locator"]["paragraph"]) for item in edited.result["differences"]] == [
        ("Two!", 2),
        ("Five.", 5),
    ]
    assert removed.status.value == "completed", removed.issues
    assert removed.result["differences"] == []
    assert [(issue.code.value, issue.message) for issue in removed.issues] == [
        ("informational", "the reference capture's paragraph 3 no longer appears in the source")
    ]


async def test_same_text_under_changed_bytes_is_informational(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        r.site.pages[STATIC_URL] = Page(body=article(*PARAGRAPHS))
        reference = await captured(r)
        r.site.pages[STATIC_URL] = Page(body=article(*PARAGRAPHS) + b"<!-- revised -->")
        same = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
            include_differences=True,
        )
    assert same.status.value == "completed", same.issues
    assert same.result["finding"] == "changed"
    assert same.result["differences"] == []
    assert [issue.code.value for issue in same.issues] == ["informational"]
    assert "extracted text is identical" in same.issues[0].message


async def test_different_final_url_is_informational(tmp_path: Path) -> None:
    moved = STATIC_URL + "?moved"
    async with verifying(tmp_path) as (r, handler):
        reference = await captured(r)
        r.site.pages[STATIC_URL] = Page(final_url=moved)
        elsewhere = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
    assert elsewhere.status.value == "completed", elsewhere.issues
    assert [(issue.code.value, issue.message) for issue in elsewhere.issues] == [
        ("informational", f"the source now ends at {moved}; the reference capture ended at {STATIC_URL}")
    ]


async def test_informational_issues_do_not_hide_a_partial_comparison(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        r.site.pages[STATIC_URL] = Page(body=article(*PARAGRAPHS))
        reference = await captured(r)
        r.artifacts.clock.advance(LIFETIME_SECONDS + 1)
        r.site.pages[STATIC_URL] = Page(body=article("One", "Two"), final_url=STATIC_URL + "?moved")
        compared = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
    assert compared.status.value == "partial"
    assert sorted(issue.code.value for issue in compared.issues) == ["artifact_expired", "informational"]


@pytest.mark.parametrize(
    "gone",
    [
        Page(body=None, outcome="failed", issues=(REFUSED,)),
        Page(body=b"gone", status=404, outcome="failed", issues=(pc.Issue("retrieval_failed", "not found"),)),
    ],
    ids=["refused", "404"],
)
async def test_disappeared_source_is_unavailable(tmp_path: Path, gone: Page) -> None:
    async with verifying(tmp_path) as (r, handler):
        reference = await captured(r)
        r.site.pages[STATIC_URL] = gone
        answer = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
    assert answer.result["finding"] == "unavailable"
    assert answer.result["reference_capture"]["capture_id"] == reference["capture_id"]
    assert answer.issues


async def test_source_id_and_capture_wrong_context(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        reference = await captured(r)
        before = list(r.site.requested)
        foreign_source = await call(handler, "source_verify", OUTSIDER, source_id=reference["source_id"])
        unknown_source = await call(handler, "source_verify", OUTSIDER, source_id="src_neverissued")
        foreign_capture = await call(
            handler,
            "source_verify",
            OUTSIDER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
        )
        unknown_capture = await call(
            handler, "source_verify", OUTSIDER, mode="compare", url=STATIC_URL, reference_capture_id="cap_neverissued"
        )
        assert r.site.requested == before
    assert foreign_source.issues == unknown_source.issues
    assert foreign_capture.issues == unknown_capture.issues
    assert foreign_source.result == unknown_source.result
    assert foreign_capture.result == unknown_capture.result
    assert [issue.code.value for issue in (*foreign_source.issues, *foreign_capture.issues)] == ["not_found"] * 2


async def test_compare_uses_the_reference_page_not_its_screenshot(tmp_path: Path) -> None:
    async with verifying(tmp_path) as (r, handler):
        (item,) = items(await r.open(VERIFIER, url=STATIC_URL, route="browser", representation="image"))
        page, screenshot = item["retrieval"]["artifacts"]
        assert screenshot["media_type"] == "image/png"
        r.artifacts.store.release(VERIFIER, page["artifact_id"])
        answer = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=item["retrieval"]["capture"]["capture_id"],
        )
    assert answer.result["finding"] == "identical"
    assert any("compared by its recorded digest" in issue.message for issue in answer.issues)


async def test_differences_fit_the_whole_answer_to_the_output_limit(tmp_path: Path) -> None:
    before = [f"Paragraph {index} as it was first published." for index in range(200)]
    after = [f"Paragraph {index} as it reads now, rewritten." for index in range(200)]
    async with verifying(tmp_path) as (r, handler):
        r.site.pages[STATIC_URL] = Page(body=article(*before))
        reference = await captured(r)
        r.site.pages[STATIC_URL] = Page(body=article(*after))
        answer = await call(
            handler,
            "source_verify",
            VERIFIER,
            mode="compare",
            url=STATIC_URL,
            reference_capture_id=reference["capture_id"],
            include_differences=True,
            execution={"max_output_bytes": 8192},
        )
    assert answer.result["finding"] == "changed"
    assert 0 < len(answer.result["differences"]) < 200
    assert output_size(answer.result) <= 8192
    assert "resource_limit" in [issue.code.value for issue in answer.issues]


# Prohibited destinations (T-426)

PROHIBITED = {
    "loopback": ("https://127.0.0.1/", "127.0.0.1"),
    "metadata": ("https://169.254.169.254/latest/meta-data/", "169.254.169.254"),
    "mapped-loopback": ("https://[::ffff:127.0.0.1]/", "127.0.0.1"),
    "private": ("https://10.0.0.5/", "10.0.0.5"),
}


@pytest.mark.gate("I-G02")
@pytest.mark.parametrize("case", sorted(PROHIBITED))
def test_fresh_verification_never_reaches_a_prohibited_address(tmp_path: Path, case: str) -> None:
    """A fresh observation goes through the direct provider's network rules: nothing reaches the address."""
    url, address = PROHIBITED[case]
    public = NetworkPolicy.from_scope(
        {"destinations": [], "public_web": True, "allow_outbound_http": False}, retrieval=True
    )

    async def scenario() -> dict[str, Any]:
        async with verifying(tmp_path) as (r, handler):
            r.site.behind = DirectHttpProvider(public, resolver=system_resolver).retrieve
            answer = await call(handler, "source_verify", VERIFIER, url=url)
        return {
            "status": answer.status.value,
            "codes": [issue.code.value for issue in answer.issues],
            "result": answer.result,
        }

    def body() -> tuple[dict[str, Any], int]:
        with sentinel((address,), port=443) as watch:
            observed = anyio.run(scenario)
            watch.assert_untouched()
            return observed, len(watch.contacts)

    observed, contacts = run_in_namespace([address], body)
    assert contacts == 0
    # The source could not be observed: the provider refused the destination as not permitted.
    assert observed["result"]["finding"] == "unavailable", observed
    assert observed["codes"] == ["invalid_request"]
