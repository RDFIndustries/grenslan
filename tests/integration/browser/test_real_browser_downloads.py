"""Files a browser session downloads, over the real confined Chromium, through the public handlers (R-G10).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``), in the lab of ``test_browser_provider``
with the downloads lab of ``browser_fixtures.add_download_routes``. A session
opens the ``/downloads`` page through ``browser_navigate`` and starts its
downloads by clicking its controls through ``browser_interact``, each call
carrying a principal as an authenticated request does. Every kept file is
fetched back through ``artifact_get`` (or, for the large ones, read through the
artifact store's verified delivery, as an HTTPS download reads it) and checked
against a SHA-256 computed independently of the download. Every answer is
checked against the packaged ``TOOL_SCHEMAS.json``.

What a download must never leave behind is checked from outside the worker:
the artifact store's budget, the worker's ``downloads/`` directory and the
worker's process list. The worker's directory is read by the test only; it is
never part of an answer, an issue or a log line.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from test_browser_provider import FORBIDDEN, ORIGIN, PORT, Lab, in_lab, namespace_members, wait_until
from test_interact_tool import elements
from test_real_browser_sessions import (
    APP_A,
    APP_B,
    PRINCIPAL,
    UNDETERMINED_ISSUE,
    Service,
    invocation,
    service,
)

from grenslan.browser.controller import POPUP_DOWNLOAD_MESSAGE
from grenslan.browser.sandbox import BROWSER_EXECUTABLE
from grenslan.contracts.registry import PACKAGED_REGISTRY
from grenslan.service.browser_tools import BrowserInteractHandler, BrowserNavigateHandler
from grenslan.service.context import InvocationContext
from grenslan.service.dispatch import Invocation, ToolOutcome
from grenslan.service.execution import CancelReason

from browser_fixtures import (
    CSV_EXPORT,
    DATA_EXPORT,
    NINE,
    REPORT,
    SCRIPT,
    add_download_routes,
    generated_digest,
    refusal_log,
)

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G10")]

REPORT_URL = f"{ORIGIN}/download/report.pdf"
REFUSED_URL = f"https://{FORBIDDEN}:{PORT}/download/report.pdf"
MIB = 1024**2
GIB = 1024**3
LARGE_BYTES = 512 * MIB
SEVERAL_BYTES = 300 * MIB
LARGE_LAB_SECONDS = 1200.0
LARGE_TIMEOUT_MS = 600_000
SMALLER_BYTES = 128 * MIB
# How much more the service's peak memory may grow for the larger file than for the smaller one, and at most.
RSS_GROWTH_SLACK = 32 * MIB
RSS_GROWTH_LIMIT = 128 * MIB
RSS_SAMPLE_S = 0.02
SLOW_DEADLINE_S = 6.0
LATE_WAIT_S = 3.5
LATE_ISSUE = ("access_restricted", f"a download started while no action was running was not kept ({ORIGIN})")
TIMEOUT_MESSAGE = "a download did not finish before the deadline and was not kept"
TOO_MANY_ISSUE = ("resource_limit", "more than 8 downloads were started by one action; the rest were not kept")


def _validator(definition: str) -> Draft202012Validator:
    document = json.loads(PACKAGED_REGISTRY.read_text(encoding="utf-8"))
    schema = {"$schema": document["$schema"], "$defs": document["$defs"], **document["$defs"][definition]}
    return Draft202012Validator(schema, format_checker=FormatChecker())


NAVIGATE_RESULT = _validator("browser_navigate_result")
INTERACT_RESULT = _validator("browser_interact_result")


def plain(outcome: ToolOutcome, validator: Draft202012Validator) -> dict[str, Any]:
    """An outcome as plain data, its result checked against the public result schema."""
    result = None if outcome.result is None else json.loads(json.dumps(outcome.result))
    if result is not None:
        validator.validate(result)
    return {
        "status": outcome.status.value,
        "result": result,
        "issues": [issue.to_wire() for issue in outcome.issues],
    }


def issues_of(answer: dict[str, Any]) -> list[tuple[str, str]]:
    return [(issue["code"], issue["message"]) for issue in answer["issues"]]


def codes_of(answer: dict[str, Any]) -> list[str]:
    return [issue["code"] for issue in answer["issues"]]


def downloads_of(answer: dict[str, Any]) -> list[dict[str, Any]]:
    result = answer["result"] or {}
    return list(result.get("downloads", []))


async def navigate(running: Service, session_id: str, url: str, context: InvocationContext = APP_A) -> dict[str, Any]:
    """``browser_navigate`` through its handler, with a principal."""
    arguments = {"browser_session_id": session_id, "url": url}
    handler = BrowserNavigateHandler(running.store, running.config)
    assert handler.semantic_issues(arguments) == ()
    outcome = await handler(invocation(context, "browser_navigate", PRINCIPAL, arguments))
    return plain(outcome, NAVIGATE_RESULT)


def click_call(
    session_id: str,
    page_state_id: str,
    element_id: str,
    *,
    max_download_bytes: int | None = None,
    seconds: float | None = None,
) -> Invocation:
    """The ``browser_interact`` invocation of a click, with a principal; ``seconds`` fixes its deadline."""
    arguments: dict[str, Any] = {
        "browser_session_id": session_id,
        "page_state_id": page_state_id,
        "action": {"type": "click", "element_id": element_id},
    }
    if max_download_bytes is not None:
        arguments["execution"] = {"max_download_bytes": max_download_bytes}
    call = invocation(APP_A, "browser_interact", PRINCIPAL, arguments)
    if seconds is not None:
        call = replace(call, deadline=time.monotonic() + seconds)
    return call


async def run_click(running: Service, call: Invocation) -> dict[str, Any]:
    handler = BrowserInteractHandler(running.store, running.config)
    assert handler.semantic_issues(call.arguments) == ()
    return plain(await handler(call), INTERACT_RESULT)


async def click(
    running: Service,
    session_id: str,
    page_state_id: str,
    element_id: str,
    *,
    max_download_bytes: int | None = None,
    seconds: float | None = None,
) -> dict[str, Any]:
    """Click ``element_id`` through ``browser_interact``'s handler."""
    call = click_call(session_id, page_state_id, element_id, max_download_bytes=max_download_bytes, seconds=seconds)
    return await run_click(running, call)


async def opened(running: Service, query: str = "") -> tuple[str, str, dict[str, str]]:
    """A session on the downloads page: its ID, the observed page state and the element IDs by name."""
    session_id = await running.open(APP_A)
    navigated = await navigate(running, session_id, f"{ORIGIN}/downloads{query}")
    assert navigated["status"] == "completed", navigated
    page_state, ids = await elements(running, session_id)
    return session_id, page_state, ids


async def fetch(running: Service, item: dict[str, Any], context: InvocationContext = APP_A) -> dict[str, Any]:
    """``artifact_get`` of a listed download, inline, with the bytes it returned."""
    return await running.artifact_bytes(context, item["artifact"]["uri"])


async def streamed_digest(running: Service, item: dict[str, Any]) -> dict[str, Any]:
    """``artifact_get`` of a large download by reference, and the SHA-256 and size of its bytes read through the
    store's verified delivery, a chunk at a time."""
    described = await running.artifact_bytes(APP_A, item["artifact"]["uri"])
    artifact_id = item["artifact"]["artifact_id"]
    digest = hashlib.sha256()
    size = 0
    async with running.artifacts.deliver(APP_A, artifact_id) as delivery:
        async for chunk in delivery.chunks(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return {"status": described["status"], "issues": described["issues"], "sha256": digest.hexdigest(), "size": size}


def held(running: Service) -> int:
    """The bytes the artifact store holds."""
    return running.artifacts._budget.used


def left_in(directory: str) -> list[str]:
    """The names in a worker's ``downloads/`` directory, read from outside the worker."""
    return sorted(entry.name for entry in (Path(directory) / "downloads").iterdir())


async def emptied(directory: str) -> bool:
    """Whether the worker's ``downloads/`` directory becomes empty; its files are deleted in the background."""
    return await wait_until(lambda: not left_in(directory), seconds=10)


def parsed_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def assert_kept(item: dict[str, Any], fetched: dict[str, Any], data: bytes) -> None:
    """A listed download whose fetched bytes are exactly ``data``, by an independent digest."""
    artifact, capture = item["artifact"], item["capture"]
    assert fetched["status"] == "completed", fetched
    assert fetched["data"] == data
    expected = hashlib.sha256(data).hexdigest()
    assert hashlib.sha256(fetched["data"]).hexdigest() == expected
    assert artifact["sha256"] == expected
    assert artifact["size_bytes"] == len(data)
    assert artifact["representation"] == "original"
    assert artifact["capture_id"] == capture["capture_id"]
    assert artifact["source_id"] == capture["source_id"]
    assert capture["method"] == "browser"


@contextmanager
def collected_logs() -> Iterator[list[str]]:
    """Every log record of the service while the block runs, formatted with its arguments."""
    found: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            found.append(f"{record.name} {record.getMessage()} {record.exc_text or ''}")

    handler = Collect(logging.DEBUG)
    root = logging.getLogger()
    service_logger = logging.getLogger("grenslan")
    level = service_logger.level
    root.addHandler(handler)
    service_logger.setLevel(logging.DEBUG)
    try:
        yield found
    finally:
        service_logger.setLevel(level)
        root.removeHandler(handler)


def lab_with_downloads(lab: Lab) -> None:
    add_download_routes(lab.server.routes, REFUSED_URL)


def test_a_download_button_publishes_the_exact_bytes() -> None:
    """A button whose target is an attachment publishes the exact bytes as an original of a browser capture (T-411,
    T-413): an independent SHA-256 and the size match, both URLs are the file's, the capture time is the
    download's, and the filename and media type are the response's."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            before = datetime.now(UTC).replace(microsecond=0)
            clicked = await click(running, session_id, page_state, ids["Report"])
            after = datetime.now(UTC)
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "fetched": fetched, "before": before, "after": after}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "completed", clicked
    assert clicked["result"]["page"]["url"] == f"{ORIGIN}/downloads"
    (item,) = downloads_of(clicked)
    assert_kept(item, result["fetched"][0], REPORT)
    artifact, capture = item["artifact"], item["capture"]
    assert capture["requested_url"] == REPORT_URL
    assert capture["final_url"] == REPORT_URL
    assert capture.get("retrieval_conditions", []) == []
    assert result["before"] <= parsed_time(capture["captured_at"]) <= result["after"]
    assert artifact["metadata"]["filename"] == "report.pdf"
    assert artifact["media_type"] == "application/pdf"


def test_two_identical_downloads_are_two_captures() -> None:
    """One click downloading the same file twice gives two captures and two artifacts of identical bytes
    (T-412)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            clicked = await click(running, session_id, page_state, ids["Twice"])
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "fetched": fetched}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "completed", clicked
    first, second = downloads_of(clicked)
    for item, fetched in zip((first, second), result["fetched"], strict=True):
        assert_kept(item, fetched, REPORT)
    assert first["capture"]["capture_id"] != second["capture"]["capture_id"]
    assert first["artifact"]["artifact_id"] != second["artifact"]["artifact_id"]


def test_a_redirected_download_reports_both_urls() -> None:
    """A navigation that was redirected to an attachment records the URL first requested and the URL its bytes came
    from, with the media type of the response that carried them."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            clicked = await click(running, session_id, page_state, ids["Redirected"])
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "fetched": fetched}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "completed", clicked
    (item,) = downloads_of(clicked)
    assert_kept(item, result["fetched"][0], REPORT)
    assert item["capture"]["requested_url"] == f"{ORIGIN}/download/redirect"
    assert item["capture"]["final_url"] == REPORT_URL
    assert item["artifact"]["media_type"] == "application/pdf"


def test_a_download_link_records_its_own_url_when_its_request_is_not_seen() -> None:
    """Chromium does not report the request of a link's ``download`` attribute, so such a download is recorded
    under the URL its bytes came from, as both URLs, with the generic media type: a redirect it followed, or an
    earlier request for the same URL, is never claimed."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            # An earlier action requests the same file, so a remembered request could be mistaken for this one's.
            earlier = await click(running, session_id, page_state, ids["Report"])
            page_state = earlier["result"]["page"]["page_state_id"]
            clicked = await click(running, session_id, page_state, ids["Redirected link"])
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            await running.close(APP_A, session_id)
            return {"earlier": earlier, "clicked": clicked, "fetched": fetched}

    result = in_lab(scenario)
    assert result["earlier"]["status"] == "completed", result["earlier"]
    clicked = result["clicked"]
    assert clicked["status"] == "completed", clicked
    (item,) = downloads_of(clicked)
    assert_kept(item, result["fetched"][0], REPORT)
    assert item["capture"]["requested_url"] == REPORT_URL
    assert item["capture"]["final_url"] == REPORT_URL
    assert item["artifact"]["media_type"] == "application/octet-stream"
    assert item["artifact"]["metadata"]["filename"] == "report.pdf"


def test_a_redirect_to_a_refused_address_keeps_nothing() -> None:
    """A download link redirected to a private address never reaches it: the worker's egress proxy refuses the
    hop and nothing is published (T-426, T-427).

    Chromium ignores a link's ``download`` attribute once a redirect leaves the page's origin, so the main frame
    navigates to the refused address and the action answers that its page could not be loaded.
    """

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            directory = running.worker(session_id).directory
            with refusal_log() as log:
                clicked = await click(running, session_id, page_state, ids["Refused"])
                refusals = await log.wait_for(FORBIDDEN)
            empty = await emptied(directory)
            kept = held(running)
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "refusals": len(refusals), "empty": empty, "held": kept}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "failed", clicked
    assert clicked["result"] is None
    assert codes_of(clicked) == ["network_error"], clicked
    assert result["refusals"] >= 1
    assert result["held"] == 0
    assert result["empty"] is True


@pytest.mark.gate("R-G06", "R-G11", "R-G19")
@pytest.mark.gate("R-G22")
def test_a_download_over_the_limit_is_discarded() -> None:
    """A file larger than the request's ``max_download_bytes`` is discarded with ``resource_limit``: nothing is
    published and the worker's ``downloads/`` directory is empty afterwards (T-440)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running, f"?bytes={2 * MIB}")
            directory = running.worker(session_id).directory
            clicked = await click(running, session_id, page_state, ids["Sized"], max_download_bytes=MIB)
            empty = await emptied(directory)
            kept = held(running)
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "empty": empty, "held": kept}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "partial", clicked
    assert downloads_of(clicked) == []
    assert codes_of(clicked) == ["resource_limit"], clicked
    assert result["held"] == 0
    assert result["empty"] is True


@pytest.mark.gate("R-G19")
def test_the_shared_budget_stops_the_second_file() -> None:
    """Two files that each fit ``max_download_bytes`` but not together: the first is kept, the second is
    discarded with ``resource_limit`` (T-440)."""
    size = 640 * 1024

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running, f"?bytes={size}")
            directory = running.worker(session_id).directory
            clicked = await click(running, session_id, page_state, ids["Pair"], max_download_bytes=MIB)
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            empty = await emptied(directory)
            kept = held(running)
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "fetched": fetched, "empty": empty, "held": kept}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "partial", clicked
    (item,) = downloads_of(clicked)
    assert item["artifact"]["sha256"] in {generated_digest(size, 0), generated_digest(size, 1)}
    assert hashlib.sha256(result["fetched"][0]["data"]).hexdigest() == item["artifact"]["sha256"]
    assert codes_of(clicked) == ["resource_limit"], clicked
    assert result["held"] == size
    assert result["empty"] is True


def test_a_slow_download_past_the_deadline_is_discarded() -> None:
    """A download still arriving at the call's deadline is canceled and discarded with ``timeout`` (T-439)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            directory = running.worker(session_id).directory
            began = time.monotonic()
            clicked = await click(running, session_id, page_state, ids["Slow"], seconds=SLOW_DEADLINE_S)
            seconds = time.monotonic() - began
            empty = await emptied(directory)
            kept = held(running)
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "seconds": seconds, "empty": empty, "held": kept}

    result = in_lab(scenario)
    assert result["held"] == 0
    assert result["empty"] is True
    assert result["seconds"] < SLOW_DEADLINE_S + 5
    clicked = result["clicked"]
    assert downloads_of(clicked) == []
    # The click happened: the answer reports its page, with the download that was not kept.
    assert clicked["status"] == "partial", clicked
    assert clicked["result"]["page"]["url"] == f"{ORIGIN}/downloads"
    assert issues_of(clicked) == [("timeout", TIMEOUT_MESSAGE)], clicked


@pytest.mark.gate("R-G06", "R-G11", "R-G19")
@pytest.mark.gate("R-G22")
def test_a_dropped_download_is_discarded() -> None:
    """A download whose server closes the connection mid-body is discarded, never kept in part (T-439)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            directory = running.worker(session_id).directory
            clicked = await click(running, session_id, page_state, ids["Drop"])
            empty = await emptied(directory)
            kept = held(running)
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "empty": empty, "held": kept}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "partial", clicked
    assert downloads_of(clicked) == []
    assert codes_of(clicked) == ["network_error"], clicked
    assert result["held"] == 0
    assert result["empty"] is True


@pytest.mark.gate("R-G06", "R-G11")
def test_a_canceled_call_releases_its_download() -> None:
    """A call canceled while its download arrives answers ``cancelled``, keeps nothing and leaves no file; the
    session then loads the next page (T-439)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            directory = running.worker(session_id).directory
            call = click_call(session_id, page_state, ids["Slow"])
            clicking = asyncio.ensure_future(run_click(running, call))
            assert await wait_until(lambda: lab.count("/download/slow") == 1)
            assert await wait_until(lambda: bool(left_in(directory)))
            began = time.monotonic()
            call.cancellation.cancel(CancelReason.DISCONNECTED)
            clicked = await asyncio.wait_for(clicking, 30)
            seconds = time.monotonic() - began
            empty = await emptied(directory)
            kept = held(running)
            after = await navigate(running, session_id, f"{ORIGIN}/downloads?after")
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "seconds": seconds, "empty": empty, "held": kept, "after": after}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "cancelled", clicked
    assert codes_of(clicked) == ["cancelled"], clicked
    assert result["seconds"] < 5
    assert result["held"] == 0
    assert result["empty"] is True
    assert result["after"]["status"] == "completed", result["after"]


def test_more_downloads_than_allowed_are_reported() -> None:
    """Nine downloads from one click: the operator's default of eight are kept, the ninth is discarded and
    reported once with ``resource_limit``."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            directory = running.worker(session_id).directory
            clicked = await click(running, session_id, page_state, ids["Nine"])
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            empty = await emptied(directory)
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "fetched": fetched, "empty": empty}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "partial", clicked
    kept = downloads_of(clicked)
    assert len(kept) == NINE - 1
    expected = {generated_digest(1024, seed) for seed in range(NINE)}
    digests = [item["artifact"]["sha256"] for item in kept]
    assert len(set(digests)) == NINE - 1
    assert set(digests) <= expected
    for item, fetched in zip(kept, result["fetched"], strict=True):
        assert hashlib.sha256(fetched["data"]).hexdigest() == item["artifact"]["sha256"]
    assert issues_of(clicked) == [TOO_MANY_ISSUE], clicked
    assert result["empty"] is True


@pytest.mark.parametrize(
    ("control", "data", "filename"),
    [("Export CSV", CSV_EXPORT.encode(), "export.csv"), ("Export data", DATA_EXPORT.encode(), "data.csv")],
    ids=["blob", "data"],
)
def test_a_script_generated_export_is_attributed_to_the_page(control: str, data: bytes, filename: str) -> None:
    """A file the page's script generated (a ``blob:`` or ``data:`` URL) is kept as the page's: both URLs are the
    page's address, and the capture says ``generated_by_page``."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            clicked = await click(running, session_id, page_state, ids[control])
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "fetched": fetched}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "completed", clicked
    (item,) = downloads_of(clicked)
    assert_kept(item, result["fetched"][0], data)
    page_url = f"{ORIGIN}/downloads"
    assert item["capture"]["requested_url"] == page_url
    assert item["capture"]["final_url"] == page_url
    assert item["capture"]["retrieval_conditions"] == ["generated_by_page"]
    assert item["artifact"]["metadata"]["filename"] == filename


def test_a_navigation_to_an_attachment_keeps_the_page() -> None:
    """Navigating a session with a page to an attachment lists the download and leaves the session's document
    and URL as they were."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, _, _ = await opened(running)
            navigated = await navigate(running, session_id, REPORT_URL)
            fetched = [await fetch(running, item) for item in downloads_of(navigated)]
            observed = await running.observe(APP_A, session_id, ("text",))
            await running.close(APP_A, session_id)
            return {"navigated": navigated, "fetched": fetched, "observed": observed}

    result = in_lab(scenario)
    navigated = result["navigated"]
    assert navigated["status"] == "completed", navigated
    assert navigated["result"]["page"]["url"] == f"{ORIGIN}/downloads"
    assert navigated["result"]["page"]["title"] == "downloads"
    (item,) = downloads_of(navigated)
    assert_kept(item, result["fetched"][0], REPORT)
    assert item["capture"]["requested_url"] == REPORT_URL
    observed = result["observed"]
    assert observed["status"] == "partial", observed
    assert issues_of(observed) == [UNDETERMINED_ISSUE]
    assert observed["result"]["page"]["url"] == f"{ORIGIN}/downloads"


def test_a_first_navigation_to_an_attachment_has_no_page() -> None:
    """A session's first navigation, to an attachment, answers ``completed`` with the download and no page; the
    session still has no page, so an action is refused."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            navigated = await navigate(running, session_id, REPORT_URL)
            fetched = [await fetch(running, item) for item in downloads_of(navigated)]
            acted = await click(running, session_id, "ps_none", "el_none")
            await running.close(APP_A, session_id)
            return {"navigated": navigated, "fetched": fetched, "acted": acted}

    result = in_lab(scenario)
    navigated = result["navigated"]
    assert navigated["status"] == "completed", navigated
    assert "page" not in navigated["result"]
    (item,) = downloads_of(navigated)
    assert_kept(item, result["fetched"][0], REPORT)
    acted = result["acted"]
    assert acted["status"] == "failed", acted
    assert issues_of(acted) == [("invalid_request", "the session has no page")]


def test_downloads_from_new_tabs_are_captured() -> None:
    """A download from a ``target=_blank`` link and one from ``window.open`` are captured from the new page,
    which is then closed and reported."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True, hosted=True) as running:
            session_id, page_state, ids = await opened(running)
            answers = {}
            fetched = {}
            for control in ("New tab", "Window"):
                answers[control] = await click(running, session_id, page_state, ids[control])
                fetched[control] = [await fetch(running, item) for item in downloads_of(answers[control])]
                page_state = answers[control]["result"]["page"]["page_state_id"]
            pages = len(running.hosted.context(running.handle(session_id)).pages)
            await running.close(APP_A, session_id)
            return {"answers": answers, "fetched": fetched, "pages": pages}

    result = in_lab(scenario)
    for control, answer in result["answers"].items():
        assert answer["status"] == "partial", (control, answer)
        (item,) = downloads_of(answer)
        assert_kept(item, result["fetched"][control][0], REPORT)
        assert item["capture"]["final_url"] == REPORT_URL
        assert issues_of(answer) == [("unsupported_capability", POPUP_DOWNLOAD_MESSAGE)], (control, answer)
    assert result["pages"] == 1


def test_a_late_download_is_reported_next() -> None:
    """A download that starts after the action answered is discarded and reported, by origin only, in the next
    answer."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            directory = running.worker(session_id).directory
            clicked = await click(running, session_id, page_state, ids["Later"])
            await asyncio.sleep(LATE_WAIT_S)
            observed = await running.observe(APP_A, session_id, ("text",))
            empty = await emptied(directory)
            kept = held(running)
            requested = lab.count("/download/report.pdf")
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "observed": observed, "empty": empty, "held": kept, "requested": requested}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "completed", clicked
    assert downloads_of(clicked) == []
    assert result["requested"] == 1
    assert issues_of(result["observed"]) == [UNDETERMINED_ISSUE, LATE_ISSUE], result["observed"]
    assert result["held"] == 0
    assert result["empty"] is True


def processes(namespace: str) -> dict[int, str]:
    """The command lines of the running processes in a worker's PID namespace, by PID."""
    found = {}
    for pid in namespace_members(namespace):
        try:
            found[pid] = (Path("/proc") / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode()
        except OSError:
            continue
    return found


def worker_home(namespace: str, directory: str) -> list[str] | None:
    """The names in a running worker's ``home/``, an in-memory mount seen only inside the worker, read through a
    worker process's root; None when no process's root can be read."""
    for pid in namespace_members(namespace):
        try:
            return sorted(
                entry.name for entry in (Path("/proc") / str(pid) / "root" / directory.lstrip("/") / "home").iterdir()
            )
        except OSError:
            continue
    return None


def test_a_script_download_is_never_executed() -> None:
    """A shell script served as an attachment is kept as bytes and never run: no new process other than the
    browser's own appears in the worker, and no answer, issue or log line names the worker's directory or its
    ``downloads/``."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        with collected_logs() as logs:
            async with service(lab, navigable=True) as running:
                session_id, page_state, ids = await opened(running)
                worker = running.worker(session_id)
                before = processes(worker.namespace)
                clicked = await click(running, session_id, page_state, ids["Script"])
                fetched = [await fetch(running, item) for item in downloads_of(clicked)]
                observed = await running.observe(APP_A, session_id, ("text", "links"))
                await asyncio.sleep(1)
                after = processes(worker.namespace)
                home = worker_home(worker.namespace, worker.directory)
                closed = await running.close(APP_A, session_id)
        return {
            "clicked": clicked,
            "fetched": fetched,
            "observed": observed,
            "closed": closed,
            "before": before,
            "after": after,
            "home": home,
            "directory": worker.directory,
            "logs": list(logs),
        }

    result = in_lab(scenario)
    clicked = result["clicked"]
    new = {pid: line for pid, line in result["after"].items() if pid not in result["before"]}
    assert all(BROWSER_EXECUTABLE in line for line in new.values()), new
    assert not any("run.sh" in line or line.startswith(("/bin/sh", "sh ")) for line in result["after"].values())
    home = result["home"]
    assert home is not None, "the worker's home could not be read"
    assert ".pki" in home, home
    assert "ran" not in home, home
    answers = json.dumps([clicked, result["observed"], result["closed"]])
    directory = result["directory"]
    assert directory not in answers
    assert "downloads/" not in answers
    assert result["logs"], "no log record was collected"
    assert not [line for line in result["logs"] if directory in line or "downloads/" in line]
    assert clicked["status"] == "completed", clicked
    (item,) = downloads_of(clicked)
    assert_kept(item, result["fetched"][0], SCRIPT)
    assert item["artifact"]["metadata"]["filename"] == "run.sh"
    assert item["artifact"]["media_type"] == "application/x-sh"


@pytest.mark.gate("R-G06")
@pytest.mark.gate("R-G11")
@pytest.mark.gate("R-G22")
def test_another_context_cannot_read_a_download() -> None:
    """A download kept for one application is ``not_found`` to another one's ``artifact_get``."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            clicked = await click(running, session_id, page_state, ids["Report"])
            (item,) = downloads_of(clicked)
            other = await fetch(running, item, APP_B)
            own = await fetch(running, item, APP_A)
            await running.close(APP_A, session_id)
            return {"other": other, "own": own}

    result = in_lab(scenario)
    other = result["other"]
    assert other["status"] == "failed", other
    assert [issue["code"] for issue in other["issues"]] == ["not_found"]
    assert other["data"] is None
    assert result["own"]["data"] == REPORT


class PeakRss:
    """The service process's peak resident memory, sampled from ``/proc/self/status`` in a thread."""

    def __init__(self) -> None:
        self.baseline = self.read()
        self.peak = self.baseline
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    @staticmethod
    def read() -> int:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
        raise AssertionError("no VmRSS in /proc/self/status")

    def _sample(self) -> None:
        while not self._stop.wait(RSS_SAMPLE_S):
            self.peak = max(self.peak, self.read())

    def __enter__(self) -> PeakRss:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self.peak = max(self.peak, self.read())


def large_limits(max_download_bytes: int) -> Any:
    """A configuration change allowing downloads of ``max_download_bytes`` and calls of ``LARGE_TIMEOUT_MS``."""

    def configure(data: dict[str, Any]) -> None:
        data["limits"]["max_download_bytes"] = max_download_bytes
        data["limits"]["timeout_ms"] = LARGE_TIMEOUT_MS
        data["cache"]["max_artifact_bytes"] = GIB
        data["cache"]["max_bytes"] = max(data["cache"]["max_bytes"], GIB)

    return configure


@pytest.mark.slow
def test_a_large_download_completes() -> None:
    """A 512 MiB file, larger than the worker's in-memory directories and its first egress allowance, is kept
    whole with ``max_download_bytes`` at 1 GiB. The service streams it and never holds the whole file: its peak
    memory growth while a 512 MiB file streams is within 32 MiB of that for a 128 MiB file, and both stay under
    128 MiB."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True, configure=large_limits(GIB)) as running:
            session_id = await running.open(APP_A)
            answers, read, growth = {}, {}, {}
            for size in (SMALLER_BYTES, LARGE_BYTES):
                navigated = await navigate(running, session_id, f"{ORIGIN}/downloads?bytes={size}")
                assert navigated["status"] == "completed", navigated
                page_state, ids = await elements(running, session_id)
                with PeakRss() as rss:
                    answers[size] = await click(running, session_id, page_state, ids["Sized"])
                growth[size] = rss.peak - rss.baseline
                read[size] = [await streamed_digest(running, item) for item in downloads_of(answers[size])]
            await running.close(APP_A, session_id)
            return {"answers": answers, "read": read, "growth": growth}

    result = in_lab(scenario, seconds=LARGE_LAB_SECONDS)
    for size in (SMALLER_BYTES, LARGE_BYTES):
        clicked = result["answers"][size]
        assert clicked["status"] == "completed", clicked
        (item,) = downloads_of(clicked)
        (read,) = result["read"][size]
        expected = generated_digest(size)
        assert read["status"] == "partial", read  # too large to inline: described by reference
        assert (read["sha256"], read["size"]) == (expected, size)
        assert (item["artifact"]["sha256"], item["artifact"]["size_bytes"]) == (expected, size)
    growth = result["growth"]
    assert growth[LARGE_BYTES] <= growth[SMALLER_BYTES] + RSS_GROWTH_SLACK, growth
    assert max(growth.values()) <= RSS_GROWTH_LIMIT, growth


@pytest.mark.slow
def test_several_large_downloads_in_one_session() -> None:
    """Three 300 MiB files in three actions of one session are all kept: together they pass one action's egress
    allowance (the page allowance plus a 400 MiB download limit), so the allowance is renewed for each action."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True, configure=large_limits(400 * MIB)) as running:
            session_id, page_state, ids = await opened(running, f"?bytes={SEVERAL_BYTES}")
            answers = []
            for _ in range(3):
                answers.append(await click(running, session_id, page_state, ids["Sized"]))
                page_state = answers[-1]["result"]["page"]["page_state_id"]
            read = [await streamed_digest(running, item) for answer in answers for item in downloads_of(answer)]
            await running.close(APP_A, session_id)
            return {"answers": answers, "read": read}

    result = in_lab(scenario, seconds=LARGE_LAB_SECONDS)
    expected = generated_digest(SEVERAL_BYTES)
    for answer in result["answers"]:
        assert answer["status"] == "completed", answer
        (item,) = downloads_of(answer)
        assert (item["artifact"]["sha256"], item["artifact"]["size_bytes"]) == (expected, SEVERAL_BYTES)
    assert [(read["sha256"], read["size"]) for read in result["read"]] == [(expected, SEVERAL_BYTES)] * 3


def test_a_downloads_capture_names_the_page_its_action_ran_on() -> None:
    """A clicked download's capture records the session and the page state the click was sent with, and
    ``artifact_get`` returns that capture with the artifact (TC-061)."""

    async def scenario(lab: Lab) -> dict[str, Any]:
        lab_with_downloads(lab)
        async with service(lab, navigable=True) as running:
            session_id, page_state, ids = await opened(running)
            clicked = await click(running, session_id, page_state, ids["Report"])
            fetched = [await fetch(running, item) for item in downloads_of(clicked)]
            await running.close(APP_A, session_id)
            return {"session_id": session_id, "page_state": page_state, "clicked": clicked, "fetched": fetched}

    result = in_lab(scenario)
    clicked = result["clicked"]
    assert clicked["status"] == "completed", clicked
    (item,) = downloads_of(clicked)
    browser = {"browser_session_id": result["session_id"], "page_state_id": result["page_state"]}
    assert item["capture"]["browser"] == browser
    (fetched,) = result["fetched"]
    assert fetched["status"] == "completed", fetched
    assert fetched["capture"]["capture_id"] == item["capture"]["capture_id"]
    assert fetched["capture"]["browser"] == browser
