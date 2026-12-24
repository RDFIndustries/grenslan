"""``browser_interact`` in the core's session store: ownership, page states, classification and logins (TC-059)."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
from browser_session_support import (
    BROWSER_CAPABILITIES,
    OBSERVED_AT,
    PROVIDER,
    FakeBrowser,
    browser_config,
    browser_settings,
    registry,
    validated,
)
from test_browser_sessions import (
    LOGIN_PASSWORD,
    Harness,
    add_login,
    caller,
    invocation,
    login_harness,
    providers_and_fake,
)

from grenslan.contracts.envelope import IssueCode
from grenslan.network.backend import system_resolver
from grenslan.providers import contract as pc
from grenslan.providers.effects import decode_effect_handle
from grenslan.providers.runtime import ProviderSet
from grenslan.service.browser_sessions import InteractAnswer, InteractRequest, ObserveRequest
from grenslan.service.context import InvocationContext
from grenslan.service.interaction_policy import COMMENT_DENIED, FORM_DENIED

pytestmark = pytest.mark.gate("R-G08")

__all__ = ["providers_and_fake"]

ORIGIN = "https://example.org"
LOGIN_FORM = pc.FormFacts(
    "post", f"{ORIGIN}/session", False, False, False, False, True, 1, has_username_field=True, form_key="form-1"
)
# A second login form posting to the same URL, such as a page that shows a sign-in form twice.
OTHER_LOGIN_FORM = replace(LOGIN_FORM, form_key="form-2")
SEARCH_FORM = pc.FormFacts("get", f"{ORIGIN}/results", False, False, False, False, False)
COMMENT_FORM = pc.FormFacts("post", f"{ORIGIN}/comment", True, False, False, False, False)
STATE = "provider.page.10"
NO_LOGINS = caller(user="no-logins")


def element(index: int, role: str, name: str, actions: tuple[str, ...], **facts: Any) -> pc.Element:
    return pc.Element(
        f"{STATE}:e{index}",
        role,
        name,
        None,
        actions,  # type: ignore[arg-type]
        pc.ElementFacts(frame_origin=ORIGIN, **facts),
    )


PAGE = pc.Observation(
    page=pc.BrowserPage("handle", STATE, f"{ORIGIN}/login", OBSERVED_AT, True, "Sign in"),
    elements=(
        element(1, "searchbox", "Query", ("fill", "press"), tag="input", input_type="search", form=SEARCH_FORM),
        element(2, "button", "Search", ("click",), tag="button", is_submit=True, form=SEARCH_FORM),
        element(3, "textbox", "Username", ("fill", "press"), tag="input", input_type="text", form=LOGIN_FORM),
        element(4, "textbox", "Password", ("press",), tag="input", input_type="password", form=LOGIN_FORM),
        element(5, "button", "Sign in", ("click",), tag="button", is_submit=True, form=LOGIN_FORM),
        element(6, "textbox", "Comment", ("fill",), tag="textarea", form=COMMENT_FORM),
        element(7, "button", "Sign in again", ("click",), tag="button", is_submit=True, form=OTHER_LOGIN_FORM),
        element(8, "link", "Router admin", ("click",), tag="a", href="http://192.168.1.1/admin"),
    ),
)


async def observed(h: Harness, context: InvocationContext | None = None) -> tuple[str, str, dict[str, str]]:
    """A new session of ``context`` on the login page, observed: its ID, page state and element IDs by name."""
    session_id = await h.open(context)
    navigated = await h.navigate(session_id, context, url=f"{ORIGIN}/login")
    assert navigated.outcome == "completed", navigated.issues
    h.fake.observation = PAGE
    answer = await observe(h, session_id, context)
    assert answer.page is not None
    assert answer.content is not None
    assert answer.content.elements is not None
    return session_id, answer.page.page_state_id, {e.name or "": e.element_id for e in answer.content.elements}


async def observe(h: Harness, session_id: str, context: InvocationContext | None = None) -> Any:
    call = invocation(context or caller(), tool="browser_observe")
    return await h.store.observe(call, session_id, ObserveRequest(("elements",), 16000))


async def act(
    h: Harness,
    session_id: str,
    page_state_id: str,
    action: dict[str, Any],
    context: InvocationContext | None = None,
    refused: Any = None,
) -> InteractAnswer:
    call = invocation(context or caller(), tool="browser_interact")
    return await h.store.interact(call, session_id, InteractRequest(page_state_id, action, refused))


def codes(answer: InteractAnswer) -> list[str]:
    return [issue.code for issue in answer.issues]


async def test_a_denied_action_never_reaches_the_provider(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    fill = await act(h, session_id, state, {"type": "fill", "element_id": ids["Comment"], "value": "hello"})
    assert (fill.outcome, codes(fill)) == ("failed", [IssueCode.UNAUTHORIZED])
    assert fill.issues[0].message == COMMENT_DENIED
    assert h.fake.interactions == []


async def test_an_allowed_action_reaches_the_provider_with_its_effect_handle(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    answer = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert (answer.outcome, answer.effect, answer.irreversible) == ("completed", "observed", False)
    ((request, _),) = h.fake.interactions
    assert request.page_state == STATE
    assert request.action == pc.Click(f"{STATE}:e2")
    assert request.secret_value is None
    allowed = decode_effect_handle(request.authorized_effect_handle)
    assert (allowed.effect_class, allowed.method, allowed.action_url) == ("submit", "GET", f"{ORIGIN}/results")


@pytest.fixture
async def without_interaction() -> AsyncIterator[tuple[ProviderSet, FakeBrowser]]:
    fake = FakeBrowser()
    fake.declared = tuple(capability for capability in BROWSER_CAPABILITIES if capability != "browser.interact")
    config = validated(browser_config({PROVIDER: browser_settings(max_sessions=8)}), fake)
    providers = await ProviderSet.start(config, registry(fake), resolver=system_resolver)
    try:
        yield providers, fake
    finally:
        await providers.shutdown()


async def test_a_session_whose_browser_does_not_declare_interaction_refuses_it(
    without_interaction: tuple[ProviderSet, FakeBrowser],
) -> None:
    h = login_harness(without_interaction)
    session_id, state, ids = await observed(h)
    answer = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert (answer.outcome, codes(answer)) == ("failed", [IssueCode.UNSUPPORTED_CAPABILITY])
    assert answer.issues[0].message == "this browser session's browser does not support interaction"
    assert h.fake.interactions == []


@pytest.mark.gate("R-G07")
async def test_another_owner_s_session_answers_not_found(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    other = caller(application="app-b")
    answer = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]}, other)
    assert (answer.outcome, codes(answer)) == ("failed", [IssueCode.NOT_FOUND])
    assert h.fake.interactions == []


@pytest.mark.gate("R-G06", "R-G07")
async def test_a_stale_page_state_answers_stale_handle(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, _, ids = await observed(h)
    answer = await act(h, session_id, "ps_" + secrets.token_hex(16), {"type": "click", "element_id": ids["Search"]})
    assert (answer.outcome, codes(answer)) == ("failed", [IssueCode.STALE_HANDLE])
    unknown = await act(h, session_id, "ps_x", {"type": "scroll", "direction": "down", "pixels": 10})
    assert codes(unknown) == [IssueCode.STALE_HANDLE]
    assert h.fake.interactions == []


@pytest.mark.gate("R-G06", "R-G07")
async def test_an_unknown_element_answers_stale_handle(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, _ = await observed(h)
    answer = await act(h, session_id, state, {"type": "click", "element_id": "el_unknown"})
    assert (answer.outcome, codes(answer)) == ("failed", [IssueCode.STALE_HANDLE])
    assert h.fake.interactions == []


@pytest.mark.gate("R-G07")
async def test_another_session_s_element_answers_stale_handle(providers_and_fake: Any) -> None:
    """An element ID observed in another session of the same caller is not an element of this page state."""
    h = login_harness(providers_and_fake)
    session_id, state, _ = await observed(h)
    _, _, foreign = await observed(h)
    answer = await act(h, session_id, state, {"type": "click", "element_id": foreign["Search"]})
    assert (answer.outcome, codes(answer)) == ("failed", [IssueCode.STALE_HANDLE])
    assert h.fake.interactions == []


async def test_two_concurrent_actions_one_answers_conflict(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    h.fake.interact_gate = asyncio.Event()
    first = asyncio.ensure_future(act(h, session_id, state, {"type": "click", "element_id": ids["Search"]}))
    while not h.fake.interactions:
        await asyncio.sleep(0.005)
    second = await act(h, session_id, state, {"type": "scroll", "direction": "down", "pixels": 10})
    h.fake.interact_gate.set()
    assert (second.outcome, codes(second)) == ("failed", [IssueCode.CONFLICT])
    assert (await first).outcome == "completed"


async def test_handles_stay_valid_while_the_page_state_is_kept(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    filled = await act(h, session_id, state, {"type": "fill", "element_id": ids["Query"], "value": "cats"})
    assert filled.page is not None
    assert filled.page.page_state_id == state
    clicked = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert clicked.outcome == "completed"


@pytest.mark.gate("R-G06", "R-G07")
async def test_old_handles_are_stale_after_a_new_page_state(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    h.fake.interact_navigates = True
    clicked = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert clicked.page is not None
    new_state = clicked.page.page_state_id
    assert new_state.startswith("ps_")
    assert new_state != state
    old_state = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    old_element = await act(h, session_id, new_state, {"type": "click", "element_id": ids["Search"]})
    assert codes(old_state) == codes(old_element) == [IssueCode.STALE_HANDLE]
    assert len(h.fake.interactions) == 1


async def test_fill_login_with_an_unknown_login_id_answers_not_found(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    action = {"type": "fill_login", "element_id": ids["Password"], "login_id": "lg_unknown", "field": "password"}
    answer = await act(h, session_id, state, action)
    assert (answer.outcome, codes(answer)) == ("failed", [IssueCode.NOT_FOUND])
    assert h.fake.interactions == []


async def test_a_closed_session_s_login_id_answers_not_found_in_a_new_session(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    first, _, _ = await observed(h)
    login = add_login(h, first).login
    assert login is not None
    await h.close(first)
    session_id, state, ids = await observed(h)
    action = {"type": "fill_login", "element_id": ids["Password"], "login_id": login.login_id, "field": "password"}
    answer = await act(h, session_id, state, action)
    assert codes(answer) == [IssueCode.NOT_FOUND]
    assert h.fake.interactions == []


async def test_read_only_permission_cannot_submit_a_login_form(providers_and_fake: Any) -> None:
    """T-395: without browser_authenticate, neither fill_login nor a login form's submit is allowed."""
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h, NO_LOGINS)
    action = {"type": "fill_login", "element_id": ids["Password"], "login_id": "lg_any", "field": "password"}
    typed = await act(h, session_id, state, action, NO_LOGINS)
    submitted = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]}, NO_LOGINS)
    assert codes(typed) == codes(submitted) == [IssueCode.UNAUTHORIZED]
    assert h.fake.interactions == []


async def test_a_typed_login_lets_its_form_submit_and_never_reaches_an_answer(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    login = add_login(h, session_id).login
    assert login is not None
    before = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
    assert (codes(before), before.issues[0].message) == ([IssueCode.UNAUTHORIZED], FORM_DENIED)
    answers = []
    for name, field in (("Username", "username"), ("Password", "password")):
        action = {"type": "fill_login", "element_id": ids[name], "login_id": login.login_id, "field": field}
        answers.append(await act(h, session_id, state, action))
    answers.append(await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]}))
    assert [answer.outcome for answer in answers] == ["completed"] * 3
    secrets_sent = [request.secret_value for request, _ in h.fake.interactions]
    assert secrets_sent == ["alice", LOGIN_PASSWORD, None]
    allowed = decode_effect_handle(h.fake.interactions[-1][0].authorized_effect_handle)
    assert (allowed.effect_class, allowed.login_origin) == ("authenticate", ORIGIN)
    for request, _ in h.fake.interactions:
        assert LOGIN_PASSWORD not in request.authorized_effect_handle
        assert LOGIN_PASSWORD not in repr(request)
    assert all(LOGIN_PASSWORD not in repr(answer) for answer in answers)


async def observed_again(h: Harness, session_id: str) -> tuple[str, str, dict[str, str]]:
    answer = await observe(h, session_id)
    assert answer.page is not None
    assert answer.content is not None
    return session_id, answer.page.page_state_id, {e.name or "": e.element_id for e in answer.content.elements}


async def test_a_navigation_forgets_what_was_typed(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    login = add_login(h, session_id).login
    assert login is not None
    action = {"type": "fill_login", "element_id": ids["Password"], "login_id": login.login_id, "field": "password"}
    await act(h, session_id, state, action)
    await h.navigate(session_id, url=f"{ORIGIN}/login")
    h.fake.observation = PAGE
    _, state, ids = await observed_again(h, session_id)
    answer = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
    assert (codes(answer), answer.issues[0].message) == ([IssueCode.UNAUTHORIZED], FORM_DENIED)


@pytest.mark.gate("R-G22")
async def test_an_interrupted_action_answers_interrupted_with_an_uncertain_effect_issue(
    providers_and_fake: Any,
) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    h.fake.lost.update(h.fake.handles)
    answer = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert (answer.outcome, answer.page, answer.effect) == ("interrupted", None, None)
    assert codes(answer) == [IssueCode.INTERRUPTED]
    assert "uncertain" in answer.issues[0].message
    again = await act(h, session_id, state, {"type": "scroll", "direction": "down", "pixels": 10})
    assert codes(again) == [IssueCode.NOT_FOUND]


async def test_a_failed_action_keeps_the_page_state_and_its_handles(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    covered = pc.Issue("invalid_request", "the element is not visible at its position, or another element covers it")
    h.fake.interact_result = pc.ProviderResult("failed", None, (covered,))
    failed = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert (failed.outcome, codes(failed)) == ("failed", [IssueCode.INVALID_REQUEST])
    h.fake.interact_result = None
    again = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert again.outcome == "completed"


async def test_refusals_between_actions_are_reported_by_observe(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, _, _ = await observed(h)
    message = f"the browser refused 1 request(s) that would change data on a server: POST {ORIGIN}"
    h.fake.observation_issues = (pc.Issue("access_restricted", message),)
    answer = await observe(h, session_id)
    assert answer.outcome == "partial"
    assert [(issue.code, issue.message) for issue in answer.issues] == [(IssueCode.ACCESS_RESTRICTED, message)]
    assert answer.omitted is False


async def test_a_refused_write_during_an_action_is_reported_with_an_uncertain_effect(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    message = f"the browser refused 1 request(s) that would change data on a server: POST {ORIGIN}"
    page = pc.BrowserPage("handle", STATE, f"{ORIGIN}/login", OBSERVED_AT, True, "Sign in")
    h.fake.interact_result = pc.ProviderResult(
        "partial", pc.InteractionResult(page, "uncertain", False), (pc.Issue("access_restricted", message),)
    )
    answer = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]})
    assert (answer.outcome, answer.effect, codes(answer)) == ("partial", "uncertain", [IssueCode.ACCESS_RESTRICTED])


async def test_a_typed_login_lets_only_the_form_it_was_typed_into_submit(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    login = add_login(h, session_id).login
    assert login is not None
    for name, field in (("Username", "username"), ("Password", "password")):
        action = {"type": "fill_login", "element_id": ids[name], "login_id": login.login_id, "field": field}
        await act(h, session_id, state, action)
    other = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in again"]})
    own = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
    assert (codes(other), other.issues[0].message) == ([IssueCode.UNAUTHORIZED], FORM_DENIED)
    assert own.outcome == "completed"


async def test_a_login_form_is_submitted_once_per_typing(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    login = add_login(h, session_id).login
    assert login is not None
    action = {"type": "fill_login", "element_id": ids["Password"], "login_id": login.login_id, "field": "password"}
    await act(h, session_id, state, action)
    first = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
    second = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
    assert first.outcome == "completed"
    assert (codes(second), second.issues[0].message) == ([IssueCode.UNAUTHORIZED], FORM_DENIED)


async def test_a_partial_fill_login_still_counts_as_typed(providers_and_fake: Any) -> None:
    """A refusal of the page's own background request makes the answer partial; the login was still typed."""
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    login = add_login(h, session_id).login
    assert login is not None
    page = pc.BrowserPage("handle", STATE, f"{ORIGIN}/login", OBSERVED_AT, True, "Sign in")
    refused = pc.Issue("access_restricted", f"the browser refused 1 request(s) that would change data: POST {ORIGIN}")
    h.fake.interact_result = pc.ProviderResult("partial", pc.InteractionResult(page, "uncertain", False), (refused,))
    action = {"type": "fill_login", "element_id": ids["Password"], "login_id": login.login_id, "field": "password"}
    typed = await act(h, session_id, state, action)
    h.fake.interact_result = None
    submitted = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
    assert typed.outcome == "partial"
    assert submitted.outcome == "completed", submitted.issues


async def test_an_observe_after_typing_needs_the_login_typed_again(providers_and_fake: Any) -> None:
    """Form keys belong to one page state, so a new observation forgets what was typed."""
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    login = add_login(h, session_id).login
    assert login is not None
    action = {"type": "fill_login", "element_id": ids["Password"], "login_id": login.login_id, "field": "password"}
    await act(h, session_id, state, action)
    _, state, ids = await observed_again(h, session_id)
    answer = await act(h, session_id, state, {"type": "click", "element_id": ids["Sign in"]})
    assert (codes(answer), answer.issues[0].message) == ([IssueCode.UNAUTHORIZED], FORM_DENIED)


async def test_a_link_to_a_destination_the_network_scope_refuses_is_not_clicked(providers_and_fake: Any) -> None:
    h = login_harness(providers_and_fake)
    session_id, state, ids = await observed(h)
    checked: list[str] = []

    def refused(url: str) -> bool:
        checked.append(url)
        return url.startswith("http://192.168.")

    link = await act(h, session_id, state, {"type": "click", "element_id": ids["Router admin"]}, refused=refused)
    button = await act(h, session_id, state, {"type": "click", "element_id": ids["Search"]}, refused=refused)
    assert (link.outcome, codes(link)) == ("failed", [IssueCode.ACCESS_RESTRICTED])
    assert button.outcome == "completed"
    assert checked == ["http://192.168.1.1/admin"]
    assert len(h.fake.interactions) == 1
