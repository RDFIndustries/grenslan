"""robots.txt for discovered links under retrieval.robots: respect (TC-018 robots.txt, RFC 9309)."""

from __future__ import annotations

import time

from grenslan.retrieval.robots import RobotsRules

ROBOTS = b"""User-agent: grenslan
Disallow: /private/

User-agent: *
Disallow: /
"""


def fetcher(answers: dict[str, tuple[int, bytes] | None], seen: list[str]):  # type: ignore[no-untyped-def]
    async def fetch(url: str) -> tuple[int, bytes] | None:
        seen.append(url)
        return answers.get(url)

    return fetch


async def test_robots_4xx_allows_5xx_and_unreachable_disallow() -> None:
    seen: list[str] = []
    rules = RobotsRules(
        fetcher(
            {
                "https://a.example/robots.txt": (404, b""),
                "https://b.example/robots.txt": (503, b""),
            },
            seen,
        )
    )
    assert await rules.allows("https://a.example/anything")
    assert not await rules.allows("https://b.example/anything")
    assert not await rules.allows("https://c.example/anything")


async def test_robots_matches_grenslan_group_before_star() -> None:
    rules = RobotsRules(fetcher({"https://a.example/robots.txt": (200, ROBOTS)}, []))
    assert await rules.allows("https://a.example/public/page")
    assert not await rules.allows("https://a.example/private/page")


async def test_robots_star_group_applies_without_a_grenslan_group() -> None:
    body = b"User-agent: *\nDisallow: /tmp/\n"
    rules = RobotsRules(fetcher({"https://a.example/robots.txt": (200, body)}, []))
    assert not await rules.allows("https://a.example/tmp/x")
    assert await rules.allows("https://a.example/ok")


async def test_robots_fetched_once_per_origin() -> None:
    seen: list[str] = []
    rules = RobotsRules(fetcher({"https://a.example/robots.txt": (200, ROBOTS)}, seen))
    for path in ("/x", "/y", "/private/z"):
        await rules.allows("https://a.example" + path)
    await rules.allows("http://a.example/x")
    assert seen == ["https://a.example/robots.txt", "http://a.example/robots.txt"]


async def test_longest_match_wins_and_allow_wins_a_tie() -> None:
    body = b"User-agent: *\nDisallow: /docs/\nAllow: /docs/public/\nDisallow: /*.cgi$\n"
    rules = RobotsRules(fetcher({"https://a.example/robots.txt": (200, body)}, []))
    assert await rules.allows("https://a.example/docs/public/page")
    assert not await rules.allows("https://a.example/docs/other")
    assert not await rules.allows("https://a.example/run.cgi")
    assert await rules.allows("https://a.example/run.cgi?x=1")


async def test_a_pathological_wildcard_rule_is_matched_in_linear_time() -> None:
    body = b"User-agent: *\nDisallow: /" + b"*a" * 12 + b"*b\nDisallow: /x*y*z$\n"
    rules = RobotsRules(fetcher({"https://site.example/robots.txt": (200, body)}, []))
    start = time.perf_counter()
    assert await rules.allows("https://site.example/" + "a" * 2000)
    assert not await rules.allows("https://site.example/" + "a" * 500 + "b")
    assert not await rules.allows("https://site.example/x" + "a" * 500 + "y" + "a" * 500 + "z")
    assert await rules.allows("https://site.example/x" + "a" * 500 + "y" + "a" * 500 + "za")
    assert time.perf_counter() - start < 0.5
