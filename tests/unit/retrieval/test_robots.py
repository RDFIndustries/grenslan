"""robots.txt for discovered links under retrieval.robots: respect (TC-018 robots.txt, RFC 9309)."""

from __future__ import annotations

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
