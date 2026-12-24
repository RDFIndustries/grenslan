"""The browser downloads' bytes are read through Playwright's private download stream, which the pinned port has.

The Python port of Playwright has no public read stream for a download, and a
remote client cannot use ``Download.path()``. The controller reads the bytes with
the private ``Download._artifact.create_read_stream()``. These checks fail when a
Playwright upgrade moves, renames or reshapes it.
"""

from __future__ import annotations

import inspect

import pytest

pytest.importorskip("playwright")

CHANGED = (
    "the pinned Playwright changed its private download stream "
    "(Download._artifact.create_read_stream); grenslan.browser.downloads reads download bytes through it"
)


def test_private_stream_api_is_present() -> None:
    from playwright._impl.artifact import Artifact
    from playwright._impl.download import Download as DownloadImpl
    from playwright._impl.stream import ReadableStreamImpl
    from playwright.async_api import Download

    implementation = inspect.signature(DownloadImpl.__init__).parameters
    assert "artifact" in implementation, CHANGED
    assert "self._artifact = artifact" in inspect.getsource(DownloadImpl.__init__), CHANGED
    assert "_impl_obj" in Download.__annotations__, CHANGED
    reader = getattr(Artifact, "create_read_stream", None)
    assert reader is not None, CHANGED
    assert inspect.iscoroutinefunction(reader), CHANGED
    assert list(inspect.signature(reader).parameters) == ["self"], CHANGED
    assert hasattr(ReadableStreamImpl, "__aiter__"), CHANGED
    assert hasattr(ReadableStreamImpl, "__anext__"), CHANGED
    assert callable(getattr(ReadableStreamImpl, "destroy", None)), CHANGED


def test_the_context_announces_every_page_s_downloads() -> None:
    from playwright._impl import page
    from playwright._impl.events import Events

    assert Events.BrowserContext.Download == "download", CHANGED
    assert "self._browser_context.emit(Events.BrowserContext.Download, download)" in inspect.getsource(page), CHANGED
