"""robots.txt rules for the links a traversal discovers (Tool Contract TC-018, RFC 9309).

Each origin's ``/robots.txt`` is fetched at most once per call. A 4xx answer allows every path; a 5xx answer,
or none, disallows the origin. The group naming the product token ``grenslan`` applies, else the group ``*``;
within it the longest matching rule decides, and ``allow`` wins a tie. ``*`` matches any run of characters and a
trailing ``$`` anchors the end of the path. Patterns are matched segment by segment with plain string search, in
time linear in the path, so no rule a site writes can make matching slow.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

ROBOTS_AGENT = "grenslan"
# RFC 9309 asks crawlers to parse at least 500 KiB.
MAX_ROBOTS_BYTES = 512 * 1024

Fetch = Callable[[str], Awaitable[tuple[int, bytes] | None]]


@dataclass(frozen=True, slots=True)
class _Rule:
    allow: bool
    pattern: str
    # The literal runs between ``*`` wildcards, and whether the pattern ends with ``$``.
    segments: tuple[str, ...]
    anchored: bool

    def matches(self, path: str) -> bool:
        """Whether the path starts with the pattern (ends with it, when anchored), ``*`` matching any run.

        Leftmost matching of each literal run is exact for patterns whose only wildcard is ``*``.
        """
        first, *rest = self.segments
        if not path.startswith(first):
            return False
        if not rest:
            return not self.anchored or path == first
        position = len(first)
        middle, last = rest[:-1], rest[-1]
        for segment in middle:
            found = path.find(segment, position)
            if found < 0:
                return False
            position = found + len(segment)
        if self.anchored:
            return path.endswith(last) and len(path) - len(last) >= position
        return path.find(last, position) >= 0


@dataclass(frozen=True, slots=True)
class _Rules:
    everything: bool | None  # True allows everything, False disallows everything, None means use the rules
    rules: tuple[_Rule, ...] = ()

    def allows(self, path: str) -> bool:
        if self.everything is not None:
            return self.everything
        best: _Rule | None = None
        for rule in self.rules:
            if rule.matches(path) and (
                best is None
                or len(rule.pattern) > len(best.pattern)
                or (len(rule.pattern) == len(best.pattern) and rule.allow)
            ):
                best = rule
        return best is None or best.allow


def _rule(allow: bool, pattern: str) -> _Rule:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    return _Rule(allow, pattern, tuple(body.split("*")), anchored)


def _parse(text: str) -> _Rules:
    groups: dict[str, list[_Rule]] = {}
    agents: list[str] = []
    in_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if in_rules:
                agents = []
                in_rules = False
            agent = value.lower()
            agents.append(agent)
            groups.setdefault(agent, [])
        elif key in ("allow", "disallow") and agents:
            in_rules = True
            if not value:
                continue
            rule = _rule(key == "allow", value)
            for agent in agents:
                groups[agent].append(rule)
    chosen = groups.get(ROBOTS_AGENT, groups.get("*"))
    return _Rules(None, tuple(chosen or ()))


class RobotsRules:
    """The robots.txt rules of every origin one call meets, fetched through ``fetch`` at most once each.

    ``fetch`` takes a robots.txt URL and returns its status and body, or None when the origin did not answer.
    """

    def __init__(self, fetch: Fetch) -> None:
        self._fetch = fetch
        self._origins: dict[str, _Rules] = {}

    async def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme.lower()}://{parts.netloc.lower()}"
        rules = self._origins.get(origin)
        if rules is None:
            answer = await self._fetch(origin + "/robots.txt")
            if answer is None or answer[0] >= 500:
                rules = _Rules(False)
            elif answer[0] >= 400:
                rules = _Rules(True)
            elif answer[0] >= 300:
                # A redirect the fetch did not follow leaves no rules to read: treated as unreachable.
                rules = _Rules(False)
            else:
                rules = _parse(answer[1][:MAX_ROBOTS_BYTES].decode("utf-8", errors="replace"))
            self._origins[origin] = rules
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        return rules.allows(path)
