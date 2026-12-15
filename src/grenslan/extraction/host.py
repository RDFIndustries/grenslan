"""The parser worker's entry point: one request on standard input, one reply on standard output, then exit.

Run as ``python -m grenslan.extraction.host`` inside ``grenslan.workers.confine``
with no network, a private read-only root and CPU and memory limits
(``grenslan.extraction.worker``). It opens no file or socket of its own. A
parser exception is answered as ``malformed`` with the exception's type only:
no traceback, and no part of the content, reaches the service.
"""

from __future__ import annotations

import json
import logging
import sys
import warnings

from grenslan.extraction.document import DocumentBuilder, LimitExceeded, Malformed, Unsupported
from grenslan.extraction.protocol import (
    PROTOCOL_VERSION,
    FailureCode,
    ProtocolViolation,
    decode_request,
    unsupported,
)

MAX_HEADER_BYTES = 4096
# The largest body the host reads; the service sends at most the provider's max_input_bytes.
MAX_BODY_BYTES = 1 << 30


def _failure(code: FailureCode, message: str) -> dict[str, object]:
    return {"protocol": PROTOCOL_VERSION, "status": "error", "code": code, "message": message}


def _bounded_int(header: dict[str, object], name: str, default: int) -> int:
    value = header.get(name, default)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else default


def handle(header: dict[str, object], body: bytes) -> dict[str, object]:
    """Parse one request's body by its format and return the reply."""
    max_items = _bounded_int(header, "max_items", 1000)
    max_output = _bounded_int(header, "max_output", 1 << 20)
    if header.get("format") not in ("html", "xhtml"):
        return unsupported("the format is not supported by this worker")
    from grenslan.extraction.html import extract_html

    builder = DocumentBuilder(str(header["format"]), output_bytes=max_output, max_items=max_items)
    try:
        extract_html(body, builder)
    except Malformed as error:
        return _failure("malformed", str(error))
    except Unsupported as error:
        return _failure("unsupported", str(error))
    except LimitExceeded as error:
        return _failure("limit", str(error))
    except RecursionError:
        return _failure("limit", "the content nests deeper than the parser can follow")
    except MemoryError:
        return _failure("limit", "the content needs more memory than the limit")
    except Exception as error:  # noqa: BLE001 - every parser failure is reported, never raised
        return _failure("malformed", f"the parser failed: {type(error).__name__}")
    return builder.reply()


def main(max_body: int = MAX_BODY_BYTES) -> int:
    warnings.simplefilter("ignore")
    logging.disable(logging.CRITICAL)
    try:
        header, body = decode_request(sys.stdin.buffer, MAX_HEADER_BYTES, max_body)
    except ProtocolViolation as error:
        reply = _failure("malformed", f"the request is invalid: {error}")
    else:
        reply = handle(header, body)
    sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode())
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
