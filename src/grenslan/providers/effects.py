"""The class of effect the core allows a browser action, and its encoding as an effect handle (PC-034, TC-059).

The core classifies every action before any effect and passes the result to
the browser provider as ``InteractionRequest.authorized_effect_handle``. The
provider decodes it to open exactly the write guard's allowance for that
action: none for ``read``, ``navigate`` and ``other``; one request with the
submission's method to its action URL for ``submit``; data-changing requests to the
login's origin for ``authenticate``. The handle never carries a login's value.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, get_args

EffectClass = Literal["read", "navigate", "submit", "authenticate", "other"]
_CLASSES = frozenset(get_args(EffectClass))
_KEYS = frozenset({"class", "method", "action_url", "login_origin"})
MAX_EFFECT_HANDLE_CHARS = 8192


PAYMENT_MARKERS = (
    "cardnumber", "card-number", "card_number", "ccnum", "cc-number", "cvc", "cvv", "csc",
    "securitycode", "security-code", "expiry", "exp-date", "expdate", "cc-exp",
)  # fmt: skip
"""Substrings of an input's type, name or ID that mark it as a payment field, compared case-insensitively.

An ``autocomplete`` token starting with ``cc-`` marks one as well.
"""


@dataclass(frozen=True, slots=True)
class Allowed:
    effect_class: EffectClass
    method: str | None = None
    action_url: str | None = None
    login_origin: str | None = None


def encode_effect_handle(allowed: Allowed) -> str:
    data = {
        "class": allowed.effect_class,
        "method": allowed.method,
        "action_url": allowed.action_url,
        "login_origin": allowed.login_origin,
    }
    return json.dumps(data, separators=(",", ":"), sort_keys=True)


def decode_effect_handle(handle: str) -> Allowed:
    """The allowance ``handle`` encodes; ``ValueError`` for anything ``encode_effect_handle`` cannot produce."""
    if len(handle) > MAX_EFFECT_HANDLE_CHARS:
        raise ValueError("the effect handle is too long")
    try:
        data = json.loads(handle)
    except ValueError:
        raise ValueError("the effect handle is not valid JSON") from None
    if not isinstance(data, dict) or set(data) != _KEYS or data["class"] not in _CLASSES:
        raise ValueError("the effect handle has the wrong shape")
    values = [data[key] for key in ("method", "action_url", "login_origin")]
    if not all(value is None or isinstance(value, str) for value in values):
        raise ValueError("the effect handle has the wrong shape")
    return Allowed(data["class"], *values)
