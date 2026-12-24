"""The core's classification of a browser action before any effect (TC-059, PC-034)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from grenslan.providers.contract import Click, ElementFacts, Fill, FillLogin, FormFacts, Press, Scroll, Select
from grenslan.providers.effects import Allowed, decode_effect_handle, encode_effect_handle
from grenslan.service.interaction_policy import (
    ALLOWED_KEYS,
    COMMENT_DENIED,
    FORM_DENIED,
    PAYMENT_DENIED,
    PAYMENT_MARKERS,
    Denied,
    classify,
    is_payment_field,
)
from grenslan.service.logins import LoginVault

pytestmark = pytest.mark.gate("R-G08")

ORIGIN = "https://example.org"
SEARCH_FORM = FormFacts(
    method="get",
    action_url="https://example.org/search",
    has_textarea=False,
    has_contenteditable=False,
    has_payment_field=False,
    has_file_field=False,
    has_password_field=False,
)
LOGIN_FORM = replace(
    SEARCH_FORM,
    method="post",
    action_url="https://example.org/session",
    has_password_field=True,
    password_fields=1,
    has_username_field=True,
    form_key="form-1",
)
COMMENT_FORM = replace(SEARCH_FORM, method="post", action_url="https://example.org/comments", has_textarea=True)


def facts(tag: str = "button", **changes: object) -> ElementFacts:
    return replace(ElementFacts(tag=tag, frame_origin=ORIGIN), **changes)  # type: ignore[arg-type]


def text_input(**changes: object) -> ElementFacts:
    return facts("input", **{"input_type": "text", **changes})


LOGIN = LoginVault().add(ORIGIN, "alice", "secret")


def run(action: object, element: ElementFacts | None, **options: object) -> Allowed | Denied:
    settings: dict[str, object] = {
        "page_origin": ORIGIN,
        "login": None,
        "may_authenticate": False,
        "filled_login_in_form": False,
    }
    settings.update(options)
    return classify(action, element, **settings)  # type: ignore[arg-type]


def denied(result: Allowed | Denied, code: str, message: str | None = None) -> None:
    assert isinstance(result, Denied), result
    assert result.code == code
    if message is not None:
        assert result.message == message


def test_scroll_is_read() -> None:
    assert run(Scroll("down", 400), None) == Allowed("read")


def test_an_oversize_scroll_is_invalid() -> None:
    denied(run(Scroll("down", 100_001), None), "invalid_request")


def test_a_link_click_is_navigate() -> None:
    result = run(Click("e1"), facts("a", href="https://example.org/next"))
    assert result == Allowed("navigate", action_url="https://example.org/next")


def test_a_summary_click_is_read() -> None:
    assert run(Click("e1"), facts("summary")) == Allowed("read")


def test_an_expand_control_click_is_read() -> None:
    assert run(Click("e1"), facts("button", aria_expanded=True)) == Allowed("read")


def test_a_checkbox_in_a_comment_form_may_be_ticked() -> None:
    assert run(Click("e1"), facts("input", input_type="checkbox", form=COMMENT_FORM)) == Allowed("read")


def test_a_get_search_form_submit_is_submit_with_its_method_and_action() -> None:
    result = run(Click("e1"), facts("button", is_submit=True, form=SEARCH_FORM))
    assert result == Allowed("submit", method="GET", action_url="https://example.org/search")


@pytest.mark.parametrize("field", ["has_textarea", "has_contenteditable", "has_payment_field", "has_file_field"])
def test_a_get_form_with_a_message_payment_or_file_field_is_denied(field: str) -> None:
    form = replace(SEARCH_FORM, **{field: True})  # type: ignore[arg-type]
    denied(run(Click("e1"), facts("button", is_submit=True, form=form)), "unauthorized", FORM_DENIED)


def test_a_post_form_without_login_is_denied() -> None:
    form = replace(SEARCH_FORM, method="post")
    denied(run(Click("e1"), facts("button", is_submit=True, form=form)), "unauthorized", FORM_DENIED)


def test_a_dialog_form_is_denied() -> None:
    form = replace(SEARCH_FORM, method="dialog")
    denied(run(Click("e1"), facts("button", is_submit=True, form=form)), "unauthorized", FORM_DENIED)


def login_submit(**options: object) -> Allowed | Denied:
    settings: dict[str, object] = {"login": LOGIN, "may_authenticate": True, "filled_login_in_form": True}
    settings.update(options)
    return run(Click("e1"), facts("button", is_submit=True, form=LOGIN_FORM), **settings)


def test_a_login_form_submit_after_fill_login_is_authenticate() -> None:
    assert login_submit() == Allowed(
        "authenticate", method="POST", action_url="https://example.org/session", login_origin=ORIGIN
    )


def test_a_login_form_submit_without_fill_login_is_denied() -> None:
    denied(login_submit(filled_login_in_form=False), "unauthorized", FORM_DENIED)


def test_a_login_form_submit_without_the_permission_is_denied() -> None:
    denied(login_submit(may_authenticate=False), "unauthorized")


def test_a_login_form_whose_action_is_on_another_origin_is_denied() -> None:
    form = replace(LOGIN_FORM, action_url="https://collector.example/session")
    result = run(
        Click("e1"),
        facts("button", is_submit=True, form=form),
        login=LOGIN,
        may_authenticate=True,
        filled_login_in_form=True,
    )
    denied(result, "unauthorized", FORM_DENIED)


def test_a_login_form_on_a_page_of_another_origin_is_denied() -> None:
    denied(login_submit(page_origin="https://elsewhere.example"), "unauthorized")


def test_a_login_form_with_a_message_field_is_denied() -> None:
    form = replace(LOGIN_FORM, has_textarea=True)
    result = run(
        Click("e1"),
        facts("button", is_submit=True, form=form),
        login=LOGIN,
        may_authenticate=True,
        filled_login_in_form=True,
    )
    denied(result, "unauthorized", FORM_DENIED)


def test_filling_a_text_input_is_read() -> None:
    assert run(Fill("e1", "climate"), text_input(form=SEARCH_FORM)) == Allowed("read")


def test_filling_a_textarea_is_denied() -> None:
    denied(run(Fill("e1", "hello"), facts("textarea")), "unauthorized", COMMENT_DENIED)


def test_filling_a_contenteditable_is_denied() -> None:
    denied(run(Fill("e1", "hello"), facts("div")), "unauthorized", COMMENT_DENIED)


@pytest.mark.parametrize(
    "changes",
    [
        {"autocomplete": "cc-number"},
        {"autocomplete": "billing cc-csc"},
        *({"name": f"x-{marker.upper()}-1"} for marker in PAYMENT_MARKERS),
        {"element_id": "cardNumber"},
        {"input_type": "cvv"},
    ],
)
def test_filling_a_payment_field_is_denied(changes: dict[str, str]) -> None:
    element = text_input(**changes)
    assert is_payment_field(element)
    denied(run(Fill("e1", "4111"), element), "unauthorized", PAYMENT_DENIED)


def test_a_plain_field_is_not_a_payment_field() -> None:
    assert not is_payment_field(text_input(name="q", element_id="search", autocomplete="off"))


def test_filling_a_password_field_is_invalid() -> None:
    denied(run(Fill("e1", "x"), facts("input", input_type="password")), "invalid_request")


def test_an_oversize_fill_value_is_invalid() -> None:
    denied(run(Fill("e1", "x" * 4097), text_input()), "invalid_request")


@pytest.mark.parametrize("input_type", ["checkbox", "radio", "file", "hidden", "submit", "range", "color"])
def test_filling_an_input_that_takes_no_text_is_invalid(input_type: str) -> None:
    denied(run(Fill("e1", "x"), facts("input", input_type=input_type)), "invalid_request")


def test_selecting_an_option_is_read() -> None:
    assert run(Select("e1", "date"), facts("select", options=("relevance", "date"))) == Allowed("read")


def test_selecting_in_a_payment_select_is_denied() -> None:
    element = facts("select", autocomplete="cc-exp-month", options=("01", "02"))
    denied(run(Select("e1", "01"), element), "unauthorized", PAYMENT_DENIED)


def test_select_with_a_value_not_among_the_options_is_invalid_request() -> None:
    denied(run(Select("e1", "other"), facts("select", options=("a", "b"))), "invalid_request")


def test_select_without_recorded_options_is_left_to_the_browser_s_check() -> None:
    """A provider that records no options leaves the value to its own check against the element's options."""
    assert run(Select("e1", "date"), facts("select")) == Allowed("read")


def test_select_on_something_else_is_invalid_request() -> None:
    denied(run(Select("e1", "a"), text_input()), "invalid_request")


def fill_login(field: str = "password", element: ElementFacts | None = None, **options: object) -> Allowed | Denied:
    settings: dict[str, object] = {"login": LOGIN, "may_authenticate": True}
    settings.update(options)
    target = element or facts("input", input_type="password", form=LOGIN_FORM)
    return run(FillLogin("e1", LOGIN.login_id, field), target, **settings)  # type: ignore[arg-type]


def test_fill_login_into_its_password_field_is_authenticate() -> None:
    assert fill_login() == Allowed("authenticate", login_origin=ORIGIN)


def test_fill_login_into_its_username_field_is_authenticate() -> None:
    assert fill_login("username", text_input(form=LOGIN_FORM)) == Allowed("authenticate", login_origin=ORIGIN)


def test_fill_login_without_permission_is_unauthorized() -> None:
    denied(fill_login(may_authenticate=False), "unauthorized")


def test_fill_login_with_an_unknown_login_is_not_found() -> None:
    denied(fill_login(login=None), "not_found")


def test_fill_login_on_another_origin_is_unauthorized() -> None:
    denied(fill_login(page_origin="https://evil.example"), "unauthorized")


def test_fill_login_into_a_frame_of_another_origin_is_unauthorized() -> None:
    element = facts("input", input_type="password", form=LOGIN_FORM, frame_origin="https://evil.example")
    denied(fill_login(element=element), "unauthorized")


def test_fill_login_into_a_non_password_field_with_field_password_is_invalid_request() -> None:
    denied(fill_login("password", text_input(form=LOGIN_FORM)), "invalid_request")


def test_fill_login_username_into_a_password_field_is_invalid_request() -> None:
    denied(fill_login("username"), "invalid_request")


def test_fill_login_outside_a_login_form_is_invalid_request() -> None:
    denied(fill_login("username", text_input(form=SEARCH_FORM)), "invalid_request")


def test_press_outside_the_allowed_keys_is_invalid_request() -> None:
    denied(run(Press("Control+A"), None), "invalid_request")
    denied(run(Press("a"), None), "invalid_request")


def test_the_allowed_keys() -> None:
    assert frozenset({
        "Enter", "Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
        "PageUp", "PageDown", "Home", "End", "Space",
    }) == ALLOWED_KEYS  # fmt: skip


def test_a_key_without_an_element_is_read() -> None:
    assert run(Press("PageDown"), None) == Allowed("read")


def test_enter_in_a_form_field_is_classified_as_that_form_s_submit() -> None:
    result = run(Press("Enter", "e1"), text_input(form=SEARCH_FORM))
    assert result == Allowed("submit", method="GET", action_url="https://example.org/search")
    denied(run(Press("Enter", "e1"), text_input(form=COMMENT_FORM)), "unauthorized", FORM_DENIED)


def test_enter_on_a_link_is_navigate() -> None:
    result = run(Press("Enter", "e1"), facts("a", href="https://example.org/next"))
    assert result == Allowed("navigate", action_url="https://example.org/next")


def test_enter_on_a_button_outside_a_form_is_other() -> None:
    assert run(Press("Enter", "e1"), facts("button")) == Allowed("other")


def test_a_button_outside_any_form_is_other() -> None:
    assert run(Click("e1"), facts("button")) == Allowed("other")


def test_a_button_inside_a_denied_form_is_denied() -> None:
    denied(run(Click("e1"), facts("button", form=COMMENT_FORM)), "unauthorized", FORM_DENIED)


def test_a_plain_button_inside_a_search_form_is_other() -> None:
    assert run(Click("e1"), facts("button", form=SEARCH_FORM)) == Allowed("other")


def test_an_action_on_an_unknown_element_is_invalid() -> None:
    denied(run(Click("e1"), None), "invalid_request")


@pytest.mark.parametrize(
    "allowed",
    [
        Allowed("read"),
        Allowed("navigate", action_url="https://example.org/next"),
        Allowed("submit", method="GET", action_url="https://example.org/search?q=1"),
        Allowed("authenticate", method="POST", action_url="https://example.org/s", login_origin=ORIGIN),
        Allowed("other"),
    ],
)
def test_the_effect_handle_round_trips(allowed: Allowed) -> None:
    handle = encode_effect_handle(allowed)
    assert decode_effect_handle(handle) == allowed


@pytest.mark.parametrize("handle", ["", "{}", '{"class": "write"}', "[]", "not json", '{"class": "read", "x": 1}'])
def test_a_malformed_effect_handle_is_refused(handle: str) -> None:
    with pytest.raises(ValueError, match="effect handle"):
        decode_effect_handle(handle)


# A form that asks for a password to confirm another action, or to set a new one, is not a login form.
NOT_LOGIN_FORMS = {
    "no username field": replace(LOGIN_FORM, has_username_field=False),
    "two password fields": replace(LOGIN_FORM, password_fields=2),
    "a new password": replace(LOGIN_FORM, has_new_password=True),
}


@pytest.mark.parametrize("form", NOT_LOGIN_FORMS.values(), ids=NOT_LOGIN_FORMS.keys())
def test_fill_login_into_a_form_that_is_not_a_login_form_is_invalid_request(form: FormFacts) -> None:
    denied(fill_login(element=facts("input", input_type="password", form=form)), "invalid_request")


@pytest.mark.parametrize("form", NOT_LOGIN_FORMS.values(), ids=NOT_LOGIN_FORMS.keys())
def test_submitting_a_password_confirmation_form_is_denied_even_after_fill_login(form: FormFacts) -> None:
    result = run(
        Click("e1"),
        facts("button", is_submit=True, form=form),
        login=LOGIN,
        may_authenticate=True,
        filled_login_in_form=True,
    )
    denied(result, "unauthorized", FORM_DENIED)
