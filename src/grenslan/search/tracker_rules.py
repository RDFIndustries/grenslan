"""Tracker removal from result URLs with ClearURLs rules (SEARXNG-EGRESS.md T1-T5).

The rules come from the bundled, pinned copy of the ClearURLs database
(``clearurls/``, recorded in ``SOURCE.json``) or from an operator rules file
(service configuration ``tracker_rules_file``). Grenslan never downloads
them itself; ``grenslan tracker-rules update`` is the operator's way to fetch
a newer copy.

A rules file is accepted only if it is strict JSON of at most
``MAX_RULES_BYTES``, has exactly the ClearURLs structure, stays within the
provider and pattern bounds, and every pattern compiles. Otherwise the whole
file is refused, and the rules in use stay as they were.

For each URL, every provider whose ``urlPattern`` matches and none of whose
``exceptions`` match is applied in file order:

1. A ``redirections`` pattern whose first group captures an ``http`` or
   ``https`` URL replaces the URL with that target, percent-decoded, and
   cleaning starts again on it (at most ``MAX_REDIRECT_DEPTH`` times).
2. Each ``rawRules`` match is removed from the URL.
3. Query and fragment parameters whose name fully matches a ``rules`` or
   ``referralMarketing`` pattern are removed. The remaining parameters keep
   their original order and encoding.

``completeProvider`` (blocking whole URLs) and ``forceRedirection`` (a browser
behaviour) are not applied: removal never drops a result. Patterns are
matched without regard to case and with ASCII character classes, as the
rules are written for JavaScript. URLs longer than ``MAX_URL_CHARS`` are left
unchanged, which also bounds the matching work.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit

MAX_RULES_BYTES = 4 * 1024 * 1024
MAX_PROVIDERS = 2000
MAX_PATTERNS = 50_000
MAX_PATTERN_CHARS = 2000
MAX_URL_CHARS = 8192
MAX_REDIRECT_DEPTH = 5
_FLAGS = re.IGNORECASE | re.ASCII
_LISTS = ("rules", "referralMarketing", "rawRules", "exceptions", "redirections")
_FLAGS_FIELDS = ("completeProvider", "forceRedirection")
_BUNDLE = "clearurls"


class TrackerRulesError(ValueError):
    """A rules file was refused. The message names the location of the problem, never file content."""


@dataclass(frozen=True, slots=True)
class _Provider:
    pattern: re.Pattern[str]
    exceptions: tuple[re.Pattern[str], ...]
    redirections: tuple[re.Pattern[str], ...]
    raw: tuple[re.Pattern[str], ...]
    parameters: re.Pattern[str] | None


@dataclass(frozen=True, slots=True)
class RuleSet:
    providers: tuple[_Provider, ...]
    description: str
    sha256: str


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError("duplicate member")
    return members


def _no_constants(_name: str) -> Any:
    raise ValueError("non-finite number")


def _compile(pattern: Any, location: str, *, whole: bool = False) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_PATTERN_CHARS:
        raise TrackerRulesError(f"{location}: a pattern must be a string of 1 to {MAX_PATTERN_CHARS} characters")
    try:
        return re.compile(f"(?:{pattern})" if whole else pattern, _FLAGS)
    except re.error:
        raise TrackerRulesError(f"{location}: the pattern does not compile") from None


def parse_rules(raw: bytes, *, description: str) -> RuleSet:
    """Validate and compile a ClearURLs rules document; raises ``TrackerRulesError``."""
    if len(raw) > MAX_RULES_BYTES:
        raise TrackerRulesError(f"the rules file exceeds {MAX_RULES_BYTES} bytes")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_no_constants)
    except (UnicodeDecodeError, ValueError):
        raise TrackerRulesError("the rules file is not strict UTF-8 JSON") from None
    if not isinstance(document, dict) or set(document) != {"providers"} or not isinstance(document["providers"], dict):
        raise TrackerRulesError('the rules file must be one object with a "providers" object')
    entries: Mapping[str, Any] = document["providers"]
    if not entries or len(entries) > MAX_PROVIDERS:
        raise TrackerRulesError(f"the rules file must define 1 to {MAX_PROVIDERS} providers")
    providers: list[_Provider] = []
    count = 0
    for index, (name, entry) in enumerate(entries.items()):
        location = f"/providers/{index}"
        if not isinstance(name, str) or not 1 <= len(name) <= 200:
            raise TrackerRulesError(f"{location}: a provider name must be 1 to 200 characters")
        if not isinstance(entry, dict) or "urlPattern" not in entry:
            raise TrackerRulesError(f"{location}: a provider must be an object with a urlPattern")
        unknown = set(entry) - {"urlPattern", *_LISTS, *_FLAGS_FIELDS}
        if unknown:
            raise TrackerRulesError(f"{location}: unknown provider field")
        for flag in _FLAGS_FIELDS:
            if flag in entry and not isinstance(entry[flag], bool):
                raise TrackerRulesError(f"{location}/{flag}: must be true or false")
        lists: dict[str, list[Any]] = {}
        for field in _LISTS:
            value = entry.get(field, [])
            if not isinstance(value, list):
                raise TrackerRulesError(f"{location}/{field}: must be a list of patterns")
            lists[field] = value
            count += len(value)
        count += 1
        if count > MAX_PATTERNS:
            raise TrackerRulesError(f"the rules file has more than {MAX_PATTERNS} patterns")
        names = lists["rules"] + lists["referralMarketing"]
        for position, rule in enumerate(names):
            _compile(rule, f"{location}/rules/{position}", whole=True)
        parameters = re.compile("(?:" + "|".join(f"(?:{rule})" for rule in names) + ")", _FLAGS) if names else None
        providers.append(
            _Provider(
                pattern=_compile(entry["urlPattern"], f"{location}/urlPattern"),
                exceptions=tuple(_compile(p, f"{location}/exceptions/{i}") for i, p in enumerate(lists["exceptions"])),
                redirections=tuple(
                    _compile(p, f"{location}/redirections/{i}") for i, p in enumerate(lists["redirections"])
                ),
                raw=tuple(_compile(p, f"{location}/rawRules/{i}") for i, p in enumerate(lists["rawRules"])),
                parameters=parameters,
            )
        )
    return RuleSet(tuple(providers), description, hashlib.sha256(raw).hexdigest())


def load_rules_file(path: Path) -> RuleSet:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_RULES_BYTES + 1)
    except OSError:
        raise TrackerRulesError("the rules file cannot be read") from None
    rules = parse_rules(raw, description="operator rules file")
    return RuleSet(rules.providers, f"operator rules file (SHA-256 {rules.sha256[:12]})", rules.sha256)


def bundled_rules() -> RuleSet:
    """The pinned ClearURLs copy, checked against the digest recorded in its ``SOURCE.json``."""
    bundle = files("grenslan.search") / _BUNDLE
    source = json.loads(bundle.joinpath("SOURCE.json").read_text(encoding="utf-8"))
    raw = bundle.joinpath(source["file"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != source["sha256"]:
        raise TrackerRulesError("the bundled rules do not match their recorded digest")
    return parse_rules(raw, description=f"bundled ClearURLs rules, commit {source['commit'][:12]}")


# Cleaning


def _decoded(target: str) -> str:
    for _ in range(MAX_REDIRECT_DEPTH):
        decoded = unquote(target)
        if decoded == target:
            break
        target = decoded
    return target


def _is_web_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc) and not any(c.isspace() for c in value)


def _strip(section: str, parameters: re.Pattern[str]) -> str | None:
    """The section without matching parameters; ``None`` when nothing was removed."""
    parts = section.split("&")
    kept = [part for part in parts if not parameters.fullmatch(unquote_plus(part.split("=", 1)[0]))]
    return None if len(kept) == len(parts) else "&".join(part for part in kept if part)


def _remove_parameters(url: str, parameters: re.Pattern[str]) -> str:
    rest, hash_mark, fragment = url.partition("#")
    base, question_mark, query = rest.partition("?")
    if question_mark:
        stripped = _strip(query, parameters)
        if stripped is not None:
            query = stripped
            question_mark = "?" if query else ""
    if hash_mark and "=" in fragment:
        stripped = _strip(fragment, parameters)
        if stripped is not None:
            fragment = stripped
            hash_mark = "#" if fragment else ""
    return base + question_mark + query + hash_mark + fragment


def clean_url(rules: RuleSet, url: str, depth: int = 0) -> str:
    if len(url) > MAX_URL_CHARS:
        return url
    for provider in rules.providers:
        if not provider.pattern.search(url) or any(exception.search(url) for exception in provider.exceptions):
            continue
        for redirection in provider.redirections:
            match = redirection.search(url)
            if match is None or not match.groups() or not match.group(1):
                continue
            target = _decoded(match.group(1))
            if depth < MAX_REDIRECT_DEPTH and _is_web_url(target):
                return clean_url(rules, target, depth + 1)
        for raw in provider.raw:
            url = raw.sub("", url)
        if provider.parameters is not None:
            url = _remove_parameters(url, provider.parameters)
    return url


class TrackerCleaner:
    """A ``UrlCleaner`` over the rules in use, which a reload may replace at any time."""

    def __init__(self, rules: RuleSet) -> None:
        self._rules = rules
        self._lock = threading.Lock()

    @property
    def rules(self) -> RuleSet:
        return self._rules

    def replace(self, rules: RuleSet) -> None:
        with self._lock:
            self._rules = rules

    def clean(self, url: str) -> str:
        return clean_url(self._rules, url)

    def statement(self) -> str:
        return f"Tracking parameters are removed from result URLs using the {self._rules.description}."
