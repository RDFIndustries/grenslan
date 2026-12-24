"""Which browser actions the core allows, decided from the observed element's facts before any effect (TC-059).

Every action is either allowed with an effect class (``read``, ``navigate``,
``submit``, ``authenticate`` or ``other``) or denied, and a denied action never
reaches the browser. The classes do not make an action safe on their own: the
write guard refuses every data-changing request beyond the class's allowance,
so a misjudged element still cannot buy, send or post through one. Comment,
message and payment fields are never filled at any authorization level.

The facts come from the page, which may lie about them; a lie can only make
the core deny more, or allow an action whose writes the guard still refuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from grenslan.contracts.envelope import IssueCode
from grenslan.providers.contract import Action, Click, ElementFacts, Fill, FillLogin, FormFacts, Press, Scroll, Select
from grenslan.providers.effects import PAYMENT_MARKERS, Allowed
from grenslan.service.logins import Login

__all__ = [
    "ALLOWED_KEYS",
    "COMMENT_DENIED",
    "FORM_DENIED",
    "PAYMENT_DENIED",
    "PAYMENT_MARKERS",
    "Denied",
    "classify",
    "https_origin",
    "is_login_form",
    "is_payment_field",
]

COMMENT_DENIED = "comment and message fields are never filled"
PAYMENT_DENIED = "payment fields are never filled"
FORM_DENIED = "this form's submission is not allowed"

MAX_SCROLL_PIXELS = 100_000
MAX_FILL_CHARS = 4096
MAX_SELECT_CHARS = 1024

ALLOWED_KEYS = frozenset({
    "Enter", "Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
    "PageUp", "PageDown", "Home", "End", "Space",
})  # fmt: skip

# Input types that take typed text; any other input is not filled.
TEXT_INPUT_TYPES = frozenset({
    "text", "search", "email", "number", "url", "tel", "date", "datetime-local", "month", "week", "time",
})  # fmt: skip
_PASSWORD_AUTOCOMPLETE = frozenset({"current-password", "new-password"})
_CHOICE_INPUT_TYPES = frozenset({"checkbox", "radio"})


@dataclass(frozen=True, slots=True)
class Denied:
    code: IssueCode
    message: str


@dataclass(frozen=True, slots=True)
class _Situation:
    page_origin: str
    login: Login | None
    may_authenticate: bool
    filled_login_in_form: bool


def is_payment_field(facts: ElementFacts) -> bool:
    tokens = (facts.autocomplete or "").lower().split()
    if any(token.startswith("cc-") for token in tokens):
        return True
    for value in (facts.input_type, facts.name, facts.element_id):
        lowered = (value or "").lower()
        if any(marker in lowered for marker in PAYMENT_MARKERS):
            return True
    return False


def _is_password_field(facts: ElementFacts) -> bool:
    if facts.tag != "input":
        return False
    tokens = set((facts.autocomplete or "").lower().split())
    return facts.input_type == "password" or bool(tokens & _PASSWORD_AUTOCOMPLETE)


def https_origin(url: str) -> str | None:
    """The HTTPS origin of ``url`` as logins name theirs (no default port), or None for any other URL."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or parts.hostname is None:
        return None
    host = parts.hostname if ":" not in parts.hostname else f"[{parts.hostname}]"
    return f"https://{host}" if port in (None, 443) else f"https://{host}:{port}"


def _invalid(message: str) -> Denied:
    return Denied(IssueCode.INVALID_REQUEST, message)


def _unauthorized(message: str) -> Denied:
    return Denied(IssueCode.UNAUTHORIZED, message)


def is_login_form(form: FormFacts) -> bool:
    """A form that asks for a login (TC-059): exactly one password field, not for a new password, and a username
    field, sent with GET or POST. A form that asks for a password to confirm another action is not one."""
    return (
        form.method in ("get", "post")
        and form.has_password_field
        and form.password_fields == 1
        and not form.has_new_password
        and form.has_username_field
    )


def _form_submission(form: FormFacts, situation: _Situation) -> Allowed | Denied:
    """A search or filter form sent with GET, or a login form for a supplied login on its own origin."""
    login = situation.login
    if form.has_textarea or form.has_contenteditable or form.has_payment_field or form.has_file_field:
        return _unauthorized(FORM_DENIED)
    if form.method == "get" and not form.has_password_field:
        return Allowed("submit", method="GET", action_url=form.action_url)
    if not is_login_form(form):
        return _unauthorized(FORM_DENIED)
    if not situation.may_authenticate:
        return _unauthorized("logging in needs the browser_authenticate permission")
    if login is None or not situation.filled_login_in_form:
        return _unauthorized(FORM_DENIED)
    if situation.page_origin != login.origin:
        return _unauthorized("the page is not on the login's origin")
    if https_origin(form.action_url) != login.origin:
        return _unauthorized(FORM_DENIED)
    return Allowed("authenticate", method=form.method.upper(), action_url=form.action_url, login_origin=login.origin)


def _activation(facts: ElementFacts, situation: _Situation) -> Allowed | Denied:
    """A click on the element, or Enter on it outside a text field."""
    if facts.tag == "a" and facts.href is not None:
        return Allowed("navigate", action_url=facts.href)
    if facts.tag == "summary" or facts.aria_expanded:
        return Allowed("read")
    if facts.tag == "input" and facts.input_type in _CHOICE_INPUT_TYPES:
        return Allowed("read")
    if facts.form is not None:
        if facts.is_submit:
            return _form_submission(facts.form, situation)
        # A button inside a form that could not be submitted may still send it from script; the guard would
        # refuse the write, but the core does not offer the click at all.
        verdict = _form_submission(facts.form, situation)
        if isinstance(verdict, Denied):
            return verdict
    return Allowed("other")


def classify(
    action: Action,
    facts: ElementFacts | None,
    *,
    page_origin: str,
    login: Login | None,
    may_authenticate: bool,
    filled_login_in_form: bool,
) -> Allowed | Denied:
    """Whether ``action`` on the element described by ``facts`` is allowed, and with which effect class.

    ``login`` is the login ``FillLogin`` names, or for a submission the login typed into the element's form;
    ``filled_login_in_form`` says whether ``fill_login`` typed into that form on this page state.
    """
    situation = _Situation(page_origin, login, may_authenticate, filled_login_in_form)
    if isinstance(action, Scroll):
        if not 1 <= action.pixels <= MAX_SCROLL_PIXELS:
            return _invalid(f"scroll pixels must be between 1 and {MAX_SCROLL_PIXELS}")
        return Allowed("read")
    if isinstance(action, Press):
        if action.key not in ALLOWED_KEYS:
            return _invalid("this key cannot be pressed")
        if action.element is None or action.key != "Enter":
            return Allowed("read")
        if facts is None:
            return _invalid("the element cannot be acted on")
        if facts.tag == "input" and facts.form is not None:
            return _form_submission(facts.form, situation)
        return _activation(facts, situation)
    if facts is None:
        return _invalid("the element cannot be acted on")
    if isinstance(action, Click):
        return _activation(facts, situation)
    if isinstance(action, Fill):
        return _fill(action, facts)
    if isinstance(action, Select):
        return _select(action, facts)
    if isinstance(action, FillLogin):
        return _fill_login(action, facts, page_origin=page_origin, login=login, may_authenticate=may_authenticate)
    return _invalid("unknown action")


def _fill(action: Fill, facts: ElementFacts) -> Allowed | Denied:
    if is_payment_field(facts):
        return _unauthorized(PAYMENT_DENIED)
    if facts.tag != "input":
        return _unauthorized(COMMENT_DENIED)
    if _is_password_field(facts):
        return _invalid("password fields are filled only with fill_login")
    if facts.input_type not in TEXT_INPUT_TYPES:
        return _invalid("this field does not take typed text")
    if len(action.value) > MAX_FILL_CHARS:
        return _invalid(f"the value is longer than {MAX_FILL_CHARS} characters")
    return Allowed("read")


def _select(action: Select, facts: ElementFacts) -> Allowed | Denied:
    if facts.tag != "select":
        return _invalid("only a select element takes select")
    if is_payment_field(facts):
        return _unauthorized(PAYMENT_DENIED)
    # Without recorded options the controller checks the value against the element's options when it acts.
    if len(action.value) > MAX_SELECT_CHARS or (facts.options and action.value not in facts.options):
        return _invalid("the value is not one of the element's options")
    return Allowed("read")


def _fill_login(
    action: FillLogin, facts: ElementFacts, *, page_origin: str, login: Login | None, may_authenticate: bool
) -> Allowed | Denied:
    if not may_authenticate:
        return _unauthorized("logging in needs the browser_authenticate permission")
    if login is None:
        return Denied(IssueCode.NOT_FOUND, "no login with this ID was supplied to this session")
    if page_origin != login.origin or facts.frame_origin != login.origin:
        return _unauthorized("the page is not on the login's origin")
    if facts.form is None or not is_login_form(facts.form):
        return _invalid("fill_login types only into a login form")
    if is_payment_field(facts):
        return _unauthorized(PAYMENT_DENIED)
    password = _is_password_field(facts)
    if action.field == "password" and not password:
        return _invalid("the password goes only into a password field")
    if action.field == "username" and (password or facts.tag != "input" or facts.input_type not in TEXT_INPUT_TYPES):
        return _invalid("the username goes only into a text field")
    return Allowed("authenticate", login_origin=login.origin)
