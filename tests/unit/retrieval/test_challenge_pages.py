"""The challenge markers against real vendor pages.

Each fixture in ``challenge_pages/`` is a real page captured on 2026-12-09
from a residential address and stripped by ``scripts/challenge_fixtures.py``
to the structure the detector reads; its sidecar records the capture and the
markers it must give. Pages served for a challenge must give their vendor's
markers, and ordinary pages carrying vendor widgets must give none.
RETRIEVAL-VALIDATION §26 records the captures.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from challenge_fixtures import READ_LIMIT, Sidecar, leaks

from grenslan.retrieval.challenges import body_may_hold_markers, detect_challenge

PAGES = Path(__file__).parent / "challenge_pages"
SIDECARS = sorted(PAGES.glob("*.json"))


def _load(path: Path) -> tuple[Sidecar, bytes]:
    return Sidecar.from_json(path.read_text(encoding="utf-8")), path.with_suffix(".html").read_bytes()


def _found(sidecar: Sidecar, body: bytes) -> tuple[str, ...]:
    shown = body if body_may_hold_markers(sidecar.content_type) else None
    return detect_challenge(dict(sidecar.signal_headers), shown, limit=READ_LIMIT)


@pytest.mark.gate("R-G03")
@pytest.mark.parametrize("path", SIDECARS, ids=[path.stem for path in SIDECARS])
def test_a_real_page_gives_its_recorded_markers(path: Path) -> None:
    sidecar, body = _load(path)
    assert _found(sidecar, body) == sidecar.expected_markers


@pytest.mark.parametrize("path", SIDECARS, ids=[path.stem for path in SIDECARS])
def test_a_real_page_holds_nothing_but_structure(path: Path) -> None:
    _, body = _load(path)
    assert leaks(body) == []


@pytest.mark.gate("R-G03")
def test_ordinary_pages_are_never_challenges() -> None:
    """Real vendor widget and demo pages carry no challenge marker; each challenge page gives its vendor's markers."""
    loaded = [_load(path) for path in SIDECARS]
    ordinary = [(sidecar, body) for sidecar, body in loaded if sidecar.kind == "ordinary"]
    assert len(ordinary) >= 3
    for sidecar, body in ordinary:
        assert sidecar.expected_markers == ()
        assert _found(sidecar, body) == ()
    challenges = {sidecar.route + ":" + sidecar.vendor: _found(sidecar, body) for sidecar, body in loaded}
    assert challenges["http:datadome"] == ("datadome.captcha",)
    assert challenges["browser-document:perimeterx"] == ("perimeterx.header",)
    assert challenges["browser-dom:perimeterx"] == ("perimeterx.captcha", "perimeterx.header")
