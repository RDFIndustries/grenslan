"""Response heads, streamed results and content decoding for ``OutboundClient.stream_to``.

A body is decoded as it arrives, in steps of at most ``STEP`` output bytes,
so a small compressed body can never expand in memory past the decoded-size
limit before that limit is checked. gzip and deflate are the only content
codings decoded, gzip with every member in turn (RFC 1952). Data after the end
of a deflate stream, or after a gzip member that is not a further member, is
refused. ``identity`` means no coding, and anything else, including a stacked
coding such as ``gzip, gzip`` given in one header line or in several, is
refused rather than passed on undecoded under a false description.
"""

from __future__ import annotations

import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Generic, TypeVar

from grenslan.network.errors import OutboundError

__all__ = ["RATIO_THRESHOLD_BYTES", "Decoder", "ResponseHead", "StreamedResponse", "content_coding"]

T = TypeVar("T")

RATIO_THRESHOLD_BYTES = 1024 * 1024
"""Decoded bytes below which the expansion ratio is not judged, so small, well-compressed bodies pass."""

STEP = 64 * 1024
"""The most decoded output produced from one decompression call."""

_GZIP_WBITS = 16 + zlib.MAX_WBITS
_ALIASES = {"gzip": "gzip", "x-gzip": "gzip", "deflate": "deflate"}


@dataclass(frozen=True, slots=True)
class ResponseHead:
    """The final response's status and headers, the URL that answered, and when its head arrived (UTC)."""

    status: int
    headers: tuple[tuple[str, str], ...]
    url: str
    redirects: tuple[str, ...]
    observed_at: str

    def header(self, name: str) -> str | None:
        name = name.lower()
        return next((value for key, value in self.headers if key.lower() == name), None)


@dataclass(frozen=True, slots=True)
class StreamedResponse(Generic[T]):  # noqa: UP046 - a frozen slotted dataclass keeps the explicit form
    """What a sink returned, with the transfer's coding and sizes.

    ``content_encoding`` is the coding the response used (``None`` for none),
    whether or not it was requested; ``encoded_bytes`` counts the bytes
    received and ``decoded_bytes`` the bytes handed to the sink.
    """

    head: ResponseHead
    value: T
    content_encoding: str | None
    encoding_requested: bool
    encoded_bytes: int
    decoded_bytes: int


def content_coding(value: str | None) -> str | None:
    """The single supported coding named by a ``Content-Encoding`` value, or ``None`` for no coding."""
    if value is None:
        return None
    codings = [part.strip().lower() for part in value.split(",")]
    codings = [coding for coding in codings if coding and coding != "identity"]
    if not codings:
        return None
    if len(codings) > 1:
        raise OutboundError("encoding", "the response uses more than one content coding")
    coding = _ALIASES.get(codings[0])
    if coding is None:
        raise OutboundError("encoding", "the response uses an unsupported content coding")
    return coding


class Decoder:
    """Decodes one body incrementally, enforcing the decoded-size and expansion-ratio limits."""

    def __init__(self, coding: str | None, *, max_decoded_bytes: int, max_ratio: float | None) -> None:
        self.coding = coding
        self.encoded = 0
        self.decoded = 0
        self._max_decoded = max_decoded_bytes
        self._max_ratio = max_ratio
        self._zlib: zlib._Decompress | None = zlib.decompressobj(_GZIP_WBITS) if coding == "gzip" else None
        self._prefix = b""

    def feed(self, chunk: bytes) -> Iterator[bytes]:
        self.encoded += len(chunk)
        if self.coding is None:
            yield self._count(chunk)
            return
        if self._zlib is None:
            # deflate is zlib-wrapped by definition, but raw deflate is common in practice. The two-byte
            # zlib header decides which, so a body whose first chunk is one byte waits for the next.
            chunk, self._prefix = self._prefix + chunk, b""
            if len(chunk) < 2:
                self._prefix = chunk
                return
            wrapped = (chunk[0] & 0x0F) == 8 and ((chunk[0] << 8) | chunk[1]) % 31 == 0
            self._zlib = zlib.decompressobj(zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS)
        data = chunk
        try:
            while data:
                if self._zlib.eof:
                    data = self._next_member(data)
                out = self._zlib.decompress(data, STEP)
                if out:
                    yield self._count(out)
                # At the end of a stream the remaining input is in unused_data, not unconsumed_tail.
                data = self._zlib.unused_data if self._zlib.eof else self._zlib.unconsumed_tail
        except zlib.error as error:
            raise OutboundError("encoding", f"the {self.coding} data is invalid") from error

    def _next_member(self, data: bytes) -> bytes:
        """Input after the end of a stream: the next gzip member, or an error for anything else."""
        if self.coding != "gzip":
            raise OutboundError("encoding", f"data follows the end of the {self.coding} stream")
        self._zlib = zlib.decompressobj(_GZIP_WBITS)
        return data

    def finish(self) -> Iterator[bytes]:
        """Output still buffered at the end of the body; an encoded stream that ends early is invalid.

        An empty body is accepted under any coding: there is nothing to decode.
        """
        if self.coding is None or self.encoded == 0:
            return
        if self._zlib is None:
            raise OutboundError("encoding", f"the {self.coding} data is invalid")
        try:
            out = self._zlib.flush()
        except zlib.error as error:
            raise OutboundError("encoding", f"the {self.coding} data is invalid") from error
        if out:
            yield self._count(out)
        if not self._zlib.eof:
            raise OutboundError("encoding", f"the {self.coding} data ends before the stream does")

    def _count(self, out: bytes) -> bytes:
        self.decoded += len(out)
        if self.decoded > self._max_decoded:
            raise OutboundError("expansion", f"the decoded body exceeds {self._max_decoded} bytes")
        if (
            self._max_ratio is not None
            and self.decoded > RATIO_THRESHOLD_BYTES
            and self.decoded > self._max_ratio * self.encoded
        ):
            raise OutboundError("expansion", f"the body expands more than {self._max_ratio:g} times")
        return out
