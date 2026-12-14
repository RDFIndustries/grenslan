"""Asynchronous web_open and web_traverse operations: scoped status, results and cancel (AD-411, T-443, R-G21)."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest
from test_web_open_handler import OPERATOR, STATIC, STATIC_URL, Page, operations, rig
from test_web_traverse import ORIGIN, article

from grenslan.providers import contract as pc
from grenslan.service.execution import LEDGER
from grenslan.service.web_traverse import WebTraverseHandler

pytestmark = pytest.mark.gate("R-G21")

TRAVERSER = dataclasses.replace(OPERATOR, permissions=OPERATOR.permissions | {"web_traverse"})
STRANGER = dataclasses.replace(OPERATOR, application_id="app-b")
SAME_APP_OTHER_USER = dataclasses.replace(OPERATOR, user_id="user-2")


async def test_an_async_traversal_is_accepted_then_completes_with_its_pages(tmp_path: Any) -> None:
    async with rig(tmp_path) as r:
        r.site.pages[f"{ORIGIN}/start"] = Page(body=article("Start.", ("/next", "Next")))
        r.site.pages[f"{ORIGIN}/next"] = Page(body=article("Next."))
        async with operations(r, handlers={"web_traverse": WebTraverseHandler(r.handler)}) as dispatch:
            arguments = {"url": f"{ORIGIN}/start", "max_depth": 1, "max_pages": 5, "execution": {"mode": "async"}}
            output = await dispatch.finished(arguments, TRAVERSER, "web_traverse")
    assert output["status"] == "completed", output
    assert [item["requested_url"] for item in output["result"]["items"]] == [f"{ORIGIN}/start", f"{ORIGIN}/next"]


async def test_canceling_an_async_traversal_keeps_what_it_read(tmp_path: Any) -> None:
    gate = asyncio.Event()
    async with rig(tmp_path) as r:
        r.site.pages[f"{ORIGIN}/start"] = Page(body=article("Start.", ("/held", "Held"), ("/after", "After")))
        r.site.pages[f"{ORIGIN}/held"] = Page(body=article("Held."), gate=gate)
        async with operations(r, handlers={"web_traverse": WebTraverseHandler(r.handler)}) as dispatch:
            arguments = {"url": f"{ORIGIN}/start", "max_depth": 1, "max_pages": 5, "execution": {"mode": "async"}}
            operation_id = await dispatch.start(arguments, TRAVERSER, "web_traverse")
            while f"{ORIGIN}/held" not in r.site.requested:
                await asyncio.sleep(0.005)
            canceled = await dispatch.dispatcher.invoke("operation_cancel", {"operation_id": operation_id}, TRAVERSER)
            assert canceled.envelope is not None
            assert canceled.envelope["result"]["disposition"] == "requested"
            output = await dispatch.ended(operation_id, TRAVERSER, "web_traverse")
            await dispatch.idle()
    assert output["status"] == "cancelled"
    assert [item["requested_url"] for item in output["result"]["items"]] == [f"{ORIGIN}/start"]
    reasons = {entry["url"]: entry["reason"] for entry in output["result"]["unvisited"]}
    assert reasons == {f"{ORIGIN}/held": "cancelled", f"{ORIGIN}/after": "cancelled"}
    r.nothing_open()


@pytest.mark.parametrize("caller", [STRANGER, SAME_APP_OTHER_USER], ids=["other application", "other user"])
async def test_another_caller_cannot_see_or_cancel_an_async_open(tmp_path: Any, caller: Any) -> None:
    gate = asyncio.Event()
    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page(body=STATIC, gate=gate)
        async with operations(r) as dispatch:
            operation_id = await dispatch.start({"url": STATIC_URL, "execution": {"mode": "async"}}, OPERATOR)
            for tool in ("operation_status", "operation_results", "operation_cancel"):
                answer = await dispatch.dispatcher.invoke(tool, {"operation_id": operation_id}, caller)
                assert answer.envelope is not None
                assert [issue["code"] for issue in answer.envelope["issues"]] == ["not_found"], tool
            gate.set()
            output = await dispatch.ended(operation_id, OPERATOR)
    assert output["status"] == "completed"


@pytest.mark.gate("R-G22")
async def test_a_shutdown_ends_an_async_open_interrupted_with_what_it_had(tmp_path: Any) -> None:
    """A shutdown stops a running operation: it ends interrupted, never completed, with the item it finished
    and the rest stopped (AD-411, T-445); nothing is run again."""
    gate = asyncio.Event()
    held = "https://static.example/held"
    # One item at a time: the held page is requested only once the first item has finished.
    async with rig(tmp_path, retrieval={"batch_concurrency": 1}) as r:
        r.site.pages[STATIC_URL] = Page(body=STATIC)
        r.site.pages[held] = Page(body=STATIC, gate=gate)
        async with operations(r) as dispatch:
            arguments = {"urls": [STATIC_URL, held], "execution": {"mode": "async"}}
            operation_id = await dispatch.start(arguments, OPERATOR)
            while held not in r.site.requested:
                await asyncio.sleep(0.005)
            dispatch.store.interrupt_all()
            output = await dispatch.ended(operation_id, OPERATOR)
            await dispatch.idle()
    assert output["status"] == "interrupted", output
    first, second = output["result"]["items"]
    assert first["status"] == "completed"
    assert second["status"] != "completed"
    assert r.site.requested.count(held) == 1
    r.nothing_open()


@pytest.mark.gate("R-G20")
@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_web_open_is_admitted_as_heavy_work(tmp_path: Any, mode: str) -> None:
    """Both ways a call is admitted, a synchronous slot and a queued operation, mark web_open heavy."""
    gate = asyncio.Event()
    async with rig(tmp_path) as r:
        r.site.pages[STATIC_URL] = Page(body=STATIC, gate=gate)
        async with operations(r) as dispatch:
            arguments = {"url": STATIC_URL, "execution": {"mode": mode}}
            call = asyncio.ensure_future(
                dispatch.dispatcher.invoke("web_open", arguments, OPERATOR, principal="principal-a")
            )
            while STATIC_URL not in r.site.requested:
                await asyncio.sleep(0.005)
            assert dispatch.admission.running_heavy() == 1
            gate.set()
            await call
            await dispatch.idle()
            assert dispatch.admission.running_heavy() == 0


@pytest.mark.gate("R-G20")
async def test_a_web_open_batch_shares_one_retry_budget(tmp_path: Any) -> None:
    """Every item of a batch takes its retries from the one budget the call holds (AD-412)."""
    taken: list[bool] = []

    async def retrieval(request: pc.RetrievalRequest, context: pc.ProviderExecutionContext) -> Any:
        taken.append(LEDGER.take_retry(context.budget_handle))
        return pc.ProviderResult("failed", None, (pc.Issue("retrieval_failed", "the fixture failed"),))

    async with rig(tmp_path) as r:
        retries = int(r.handler._limits["max_retries"])
        r.site.behind = retrieval
        urls = [f"https://static.example/{n}" for n in range(retries + 1)]
        await r.open(urls=urls, route="http")
    assert sorted(taken, reverse=True) == [True] * retries + [False]
