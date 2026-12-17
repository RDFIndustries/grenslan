"""The worker's reply channel carries only its reply, whatever a parsing library prints."""

from __future__ import annotations

import subprocess
import sys
import textwrap

from grenslan.extraction.protocol import encode_request
from grenslan.extraction.replies import Document, parse_frame

# A worker whose handler prints to standard output, as PyMuPDF prints its layout advice, before it replies.
_NOISY_HOST = textwrap.dedent(
    """
    import sys
    from grenslan.extraction import host

    real = host.handle

    def noisy(header, body):
        print("Consider using another package for a greatly improved analysis.")
        sys.stdout.flush()
        return real(header, body)

    host.handle = noisy
    sys.exit(host.main())
    """
)


def test_text_a_library_prints_does_not_corrupt_the_reply() -> None:
    request = encode_request({"operation": "parse", "media_type": "text/plain", "max_items": 100}, b"hello")
    finished = subprocess.run(  # noqa: S603 - this interpreter, a fixed script
        [sys.executable, "-c", _NOISY_HOST], input=request, capture_output=True, check=False, timeout=60
    )
    assert finished.returncode == 0, finished.stderr
    reply = parse_frame(finished.stdout, max_items=100)
    assert isinstance(reply, Document)
    assert reply.blocks[0].text == "hello"
    assert b"Consider using" in finished.stderr
