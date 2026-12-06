"""``browser_interact`` over the real confined Chromium, through its handler and the core's session store (R-G08).

These tests need the pinned headless browser and run only in the browser test
image (``scripts/browser-gates.sh``), in the lab of ``test_browser_provider``.
The store classifies each action from the facts of the last observation before
the browser is called; the login is held by the store and typed by the
browser, and never appears in an answer.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_browser_provider import ORIGIN, Lab, in_lab
from test_real_browser_sessions import APP_A, PRINCIPAL, Service, invocation, service

from grenslan.service.browser_tools import BrowserInteractHandler
from grenslan.service.context import InvocationContext

pytestmark = [pytest.mark.browser, pytest.mark.gate("R-G08")]

USERNAME = "alice"
PASSWORD = "s3ntinel-Passw0rd"  # noqa: S105 - a sentinel, not a credential
LOGIN_PAGE = (
    b"<!doctype html><title>sign in</title><body>"
    b'<form action="/session" method="post">'
    b'<input name="username" autocomplete="username" aria-label="Username">'
    b'<input type="password" name="password" autocomplete="current-password" aria-label="Password">'
    b'<button type="submit">Sign in</button></form></body>'
)
WELCOME = b"<!doctype html><title>welcome</title><p>Welcome back</p>"
POSTING_PAGE = (
    b"<!doctype html><title>list</title><body>"
    b"<button onclick=\"fetch('/more', {method: 'POST', body: 'x'}).catch(() => {})\">More</button></body>"
)


def may_authenticate(context: InvocationContext) -> bool:
    return True


async def interact(running: Service, session_id: str, page_state_id: str, action: dict[str, Any]) -> dict[str, Any]:
    """``browser_interact`` through its handler, as plain data."""
    arguments = {"browser_session_id": session_id, "page_state_id": page_state_id, "action": action}
    handler = BrowserInteractHandler(running.store, running.config)
    assert handler.semantic_issues(arguments) == ()
    outcome = await handler(invocation(APP_A, "browser_interact", PRINCIPAL, arguments))
    return {
        "status": outcome.status.value,
        "result": None if outcome.result is None else json.loads(json.dumps(outcome.result)),
        "issues": [issue.to_wire() for issue in outcome.issues],
    }


async def elements(running: Service, session_id: str) -> tuple[str, dict[str, str]]:
    observed = await running.observe(APP_A, session_id, ("elements",))
    assert observed["status"] in ("completed", "partial"), observed
    names = {element.get("name", ""): element["element_id"] for element in observed["result"]["elements"]}
    return observed["result"]["page"]["page_state_id"], names


def seen(lab: Lab, path: str) -> list[tuple[str, bytes]]:
    return [(request.method, request.body) for request in lab.server.routes.seen if request.path == path]


def test_a_held_login_is_typed_and_its_form_submitted_without_appearing_in_any_answer() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/login", LOGIN_PAGE)
        lab.page("/session", WELCOME)
        async with service(lab, navigable=True, may_authenticate=may_authenticate) as running:
            session_id = await running.open(APP_A)
            added = running.store.add_login(
                invocation(APP_A, "browser_interact"), session_id, ORIGIN, USERNAME, PASSWORD
            )
            assert added.login is not None, added.issue
            login_id = added.login.login_id
            await running.navigate(APP_A, session_id, url, selector=None)
            state, ids = await elements(running, session_id)
            early = await interact(running, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
            answers = [early]
            for name, field in (("Username", "username"), ("Password", "password")):
                action = {"type": "fill_login", "element_id": ids[name], "login_id": login_id, "field": field}
                answers.append(await interact(running, session_id, state, action))
            answers.append(await interact(running, session_id, state, {"type": "click", "element_id": ids["Sign in"]}))
            observed = await running.observe(APP_A, session_id, ("text",))
            await running.close(APP_A, session_id)
            return {"answers": answers, "after": observed, "seen": seen(lab, "/session")}

    result = in_lab(scenario)
    early, user, password, submit = result["answers"]
    assert [issue["code"] for issue in early["issues"]] == ["unauthorized"]
    for answer in (user, password):
        assert answer["status"] == "completed", answer
        assert answer["result"]["effect"] == "observed"
    assert submit["status"] == "completed", submit
    assert submit["result"]["page"]["title"] == "welcome"
    assert submit["result"]["page"]["page_state_id"] != user["result"]["page"]["page_state_id"]
    assert result["after"]["result"]["page"]["url"] == f"{ORIGIN}/session"
    assert result["seen"] == [("POST", f"username={USERNAME}&password={PASSWORD}".encode())]
    everything = json.dumps([result["answers"], result["after"]])
    assert PASSWORD not in everything
    assert USERNAME not in everything


def test_a_click_whose_script_posts_is_refused_and_reported_by_method_and_origin() -> None:
    async def scenario(lab: Lab) -> dict[str, Any]:
        url = lab.page("/list", POSTING_PAGE)
        async with service(lab, navigable=True) as running:
            session_id = await running.open(APP_A)
            await running.navigate(APP_A, session_id, url, selector=None)
            state, ids = await elements(running, session_id)
            clicked = await interact(running, session_id, state, {"type": "click", "element_id": ids["More"]})
            observed = await running.observe(APP_A, session_id, ("text",))
            await running.close(APP_A, session_id)
            return {"clicked": clicked, "observed": observed, "seen": seen(lab, "/more")}

    result = in_lab(scenario)
    refused = f"the browser refused 1 request(s) that would change data on a server: POST {ORIGIN}"
    clicked, observed = result["clicked"], result["observed"]
    assert clicked["status"] == "partial", clicked
    assert clicked["result"]["effect"] == "uncertain"
    reported = [(issue["code"], issue["message"]) for issue in clicked["issues"] + observed["issues"]]
    assert reported.count(("access_restricted", refused)) == 1
    assert result["seen"] == []
