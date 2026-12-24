"""Independent consumers for docker/consumers-test.sh, run with the image's Python in a probe container.

Usage: python -I consumers_client.py CHECK

Reads GRENSLAN_URL (https://host:port), CA, and QOR_TOKEN, MNEMOSYNE_TOKEN and ZYGOS_TOKEN: three applications'
credentials, each allowed to name its user, agent and instance. Every context uses agent ``researcher`` and
instance ``1``; the users are ``alice`` and ``bob`` in each application.

equivalence  One context calls tools of every milestone over MCP (the official MCP SDK), plain REST, the Grenslan
             SDK and the ``grenslan`` CLI, and the four envelopes agree once what differs per call (request and
             operation IDs, times, cursors, artifact IDs) is set aside; an uploaded file comes back byte for byte
             through each interface's download path.
isolation    The six contexts research at the same time, with no inference configured: each searches, opens a
             result, finds text in it, downloads its original, uploads a document and reads it asynchronously.
             Each then tries every other context's operations and artifacts and gets exactly what it gets for an
             unknown one, and cannot release them; its own stay readable until it releases them.

It imports nothing from Grenslan's service; the Grenslan SDK and CLI are the published clients. Each check prints
one line per assertion and exits nonzero at the first failure.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import sys
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import BlobResourceContents

from grenslan.client import AsyncClient, Profile

MCP_PROTOCOL_VERSION = "2026-07-28"
APPLICATIONS = ("qor", "mnemosyne", "zygos")
USERS = ("alice", "bob")
PAGE = "https://docs.internal.example/report"
ARTIFACT = re.compile(r"grenslan://artifacts/[A-Za-z0-9_-]+")
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")
VOLATILE_KEYS = {"request_id", "operation_id", "continuation", "artifact_id"}


def check(condition: bool, message: str, detail: object = "") -> None:
    if not condition:
        raise SystemExit(f"failed: {message}: {json.dumps(detail, default=str)[:1500] if detail != '' else ''}")
    print(f"ok: {message}", flush=True)


def normalized(value: Any, key: str = "") -> Any:
    """``value`` without what legitimately differs from one call to the next."""
    if isinstance(value, dict):
        return {name: normalized(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [normalized(item) for item in value]
    if key in VOLATILE_KEYS or key.endswith("_at"):
        return f"<{key}>"
    if isinstance(value, str):
        return TIME.sub("<time>", ARTIFACT.sub("<artifact>", value))
    return value


def differences(left: Any, right: Any, path: str = "") -> list[str]:
    if isinstance(left, dict) and isinstance(right, dict):
        found = []
        for name in sorted(set(left) | set(right)):
            found += differences(left.get(name, "<absent>"), right.get(name, "<absent>"), f"{path}/{name}")
        return found
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return [
            entry
            for index, pair in enumerate(zip(left, right, strict=True))
            for entry in differences(*pair, f"{path}/{index}")
        ]
    return [] if left == right else [f"{path}: {json.dumps(left)[:200]} != {json.dumps(right)[:200]}"]


def documents(label: str) -> tuple[bytes, bytes]:
    """A two-page PDF naming ``label``, and a PNG of its first page."""
    import pymupdf

    document = pymupdf.open()
    for number in (1, 2):
        page = document.new_page()
        page.insert_text((72, 72), f"{label} page {number}: the readings were within range.", fontsize=14)
    return document.tobytes(), document[0].get_pixmap(dpi=150).tobytes("png")


@dataclass
class Consumer:
    """One application's context: a user and the shared agent and instance names."""

    application: str
    user: str
    work: Path
    owned: dict[str, Any] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return f"{self.application}/{self.user}"

    @property
    def token(self) -> str:
        return os.environ[f"{self.application.upper()}_TOKEN"]

    @property
    def identity(self) -> dict[str, str]:
        return {"Grenslan-User-Id": self.user, "Grenslan-Agent-Id": "researcher", "Grenslan-Instance-Id": "1"}

    def http(self) -> httpx2.AsyncClient:
        import ssl

        context = ssl.create_default_context(cafile=os.environ["CA"])
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        return httpx2.AsyncClient(
            verify=context,
            trust_env=False,
            timeout=600,
            headers={"Authorization": f"Bearer {self.token}", **self.identity},
        )

    async def rest(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        async with self.http() as http:
            response = await http.post(f"{os.environ['GRENSLAN_URL']}/api/v1/tools/{tool}", json=arguments)
        envelope: dict[str, Any] = response.json()
        return envelope

    @contextlib.asynccontextmanager
    async def mcp(self) -> AsyncIterator[Client]:
        async with self.http() as http:
            transport = streamable_http_client(
                f"{os.environ['GRENSLAN_URL']}/mcp", http_client=http, terminate_on_close=False
            )
            async with Client(transport, mode=MCP_PROTOCOL_VERSION) as client:
                yield client

    async def over_mcp(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        async with self.mcp() as client:
            result = await client.call_tool(tool, arguments)
        return dict(result.structured_content or {})

    async def read_resource(self, uri: str) -> bytes | tuple[int, str]:
        async with self.mcp() as client:
            try:
                (contents,) = (await client.read_resource(uri)).contents
            except MCPError as error:
                return (error.code, error.message)
        return base64.b64decode(contents.blob) if isinstance(contents, BlobResourceContents) else contents.text.encode()

    def sdk(self) -> AsyncClient:
        return AsyncClient(
            Profile.load(
                url=os.environ["GRENSLAN_URL"],
                token=self.token,
                ca_file=os.environ["CA"],
                user_id=self.user,
                agent_id="researcher",
                instance_id="1",
                environ={},
                config_file=self.work / "absent.toml",
            )
        )

    async def over_sdk(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        async with self.sdk() as client:
            return dict((await client.call(tool, arguments)).raw)

    async def cli(self, *arguments: str) -> tuple[int, bytes]:
        profile = self.work / f"{self.application}-{self.user}.toml"
        profile.write_text(
            "[profiles.default]\n"
            f'url = "{os.environ["GRENSLAN_URL"]}"\nca_file = "{os.environ["CA"]}"\n'
            f'token_env = "{self.application.upper()}_TOKEN"\n'
            f'user_id = "{self.user}"\nagent_id = "researcher"\ninstance_id = "1"\n',
            encoding="utf-8",
        )
        process = await asyncio.create_subprocess_exec(
            "grenslan",
            *arguments,
            env={**os.environ, "GRENSLAN_CLIENT_CONFIG": str(profile)},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate()
        if process.returncode not in (0, 1):
            raise SystemExit(f"grenslan {' '.join(arguments)} exited {process.returncode}: {err.decode()[-500:]}")
        return int(process.returncode or 0), out

    async def over_cli(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        _, out = await self.cli("call", tool, json.dumps(arguments))
        envelope: dict[str, Any] = json.loads(out)
        return envelope

    async def upload(self, content: bytes, name: str) -> str:
        async with self.sdk() as client:
            outcome = await client.upload(content, file_name=name)
        check(outcome.artifact is not None, f"{self.name} uploads {name}", outcome.raw)
        return str((outcome.artifact or {})["uri"])

    async def download(self, uri: str) -> tuple[int, Any]:
        """The artifact's bytes through the HTTPS route, or how that was refused."""
        envelope = await self.rest("artifact_get", {"artifact_uri": uri, "delivery": "download"})
        if envelope.get("status") != "completed":
            return 0, sorted(issue["code"] for issue in envelope.get("issues", []))
        async with self.http() as http:
            fetched = await http.get(envelope["result"]["download_url"])
        return fetched.status_code, fetched.content


def consumers(work: Path) -> list[Consumer]:
    return [Consumer(application, user, work) for application in APPLICATIONS for user in USERS]


def original_of(envelope: dict[str, Any]) -> dict[str, str]:
    """The representations of the first retrieved item, by name: ``original``, ``text`` and so on."""
    items = (envelope.get("result") or {}).get("items") or [{}]
    artifacts = (items[0].get("retrieval") or {}).get("artifacts") or []
    return {artifact["representation"]: artifact["uri"] for artifact in artifacts}


async def equivalence(work: Path) -> None:
    consumer = Consumer("qor", "alice", work)
    pdf, png = documents("Equivalence")
    pdf_uri = await consumer.upload(pdf, "equivalence.pdf")
    png_uri = await consumer.upload(png, "equivalence.png")
    opened = await consumer.rest("web_open", {"url": PAGE, "representation": "text"})
    check(opened.get("status") == "completed", "web_open completes over REST", opened.get("issues"))
    text_uri = original_of(opened).get("text") or ""
    check(bool(text_uri), "the page has a text representation", original_of(opened))
    calls: list[tuple[str, dict[str, Any]]] = [
        ("capabilities_get", {}),
        ("web_search", {"query": "quarterly report"}),
        ("web_open", {"url": PAGE, "representation": "text"}),
        ("web_find", {"resource_uri": text_uri, "query": "within range"}),
        ("document_read", {"artifact_uri": pdf_uri, "max_items": 20}),
        ("document_find", {"artifact_uri": pdf_uri, "query": "readings"}),
        ("image_inspect", {"artifact_uri": png_uri}),
        ("image_ocr", {"artifact_uri": png_uri}),
        ("artifact_get", {"artifact_uri": pdf_uri}),
    ]
    mismatches: dict[str, list[str]] = {}
    for tool, arguments in calls:
        answers = {
            "REST": await consumer.rest(tool, arguments),
            "MCP": await consumer.over_mcp(tool, arguments),
            "SDK": await consumer.over_sdk(tool, arguments),
            "CLI": await consumer.over_cli(tool, arguments),
        }
        check(
            answers["REST"].get("status") in ("completed", "partial"),
            f"{tool} completes over REST",
            answers["REST"].get("issues"),
        )
        reference = normalized(answers["REST"])
        for interface in ("MCP", "SDK", "CLI"):
            found = differences(reference, normalized(answers[interface]))
            if found:
                mismatches[f"{tool} over {interface}"] = found[:6]
            else:
                print(f"ok: {tool} over {interface} matches REST", flush=True)
    check(not mismatches, "every interface matches REST", mismatches)

    status, fetched = await consumer.download(pdf_uri)
    check((status, fetched) == (200, pdf), "the HTTPS artifact route returns the uploaded bytes")
    check(await consumer.read_resource(pdf_uri) == pdf, "MCP resources/read returns them")
    async with consumer.sdk() as client:
        await client.download(pdf_uri, work / "sdk.pdf")
    check((work / "sdk.pdf").read_bytes() == pdf, "the SDK downloads them, verified")
    code, _ = await consumer.cli("artifact", "get", pdf_uri, "--output", str(work / "cli.pdf"))
    check(code == 0 and (work / "cli.pdf").read_bytes() == pdf, "the CLI downloads them, verified")


async def research(consumer: Consumer) -> None:
    """Ordinary research in one context, with what it owns recorded for the others to try."""
    found = await consumer.rest("web_search", {"query": "quarterly report"})
    urls = [item.get("url") for item in (found.get("result") or {}).get("results", [])]
    check(PAGE in urls, f"{consumer.name} searches", found.get("issues"))
    opened = await consumer.rest("web_open", {"url": PAGE, "representation": "text", "freshness": "fresh_independent"})
    representations = original_of(opened)
    check(opened.get("status") == "completed" and "original" in representations, f"{consumer.name} opens the result")
    matches = await consumer.over_mcp("web_find", {"resource_uri": representations["text"], "query": "within range"})
    check(
        bool((matches.get("result") or {}).get("matches")), f"{consumer.name} finds text in it", matches.get("issues")
    )
    status, page = await consumer.download(representations["original"])
    check(status == 200 and b"Internal quarterly report" in page, f"{consumer.name} downloads its original")
    pdf, _ = documents(f"Report of {consumer.name}")
    uri = await consumer.upload(pdf, "own.pdf")
    started = await consumer.rest(
        "document_read", {"artifact_uri": uri, "max_items": 20, "execution": {"mode": "async"}}
    )
    operation = (started.get("operation") or (started.get("result") or {}).get("operation") or {}).get("operation_id")
    check(bool(operation), f"{consumer.name} starts an asynchronous read", started)
    consumer.owned = {
        "upload": uri,
        "pdf": pdf,
        "original": representations["original"],
        "page": page,
        "operation": operation,
    }


def unknown_like(identifier: str) -> str:
    """An operation ID or artifact URI of the same shape that names nothing."""
    return identifier[:-4] + ("zzzz" if not identifier.endswith("zzzz") else "yyyy")


async def trespass(consumer: Consumer, other: Consumer) -> None:
    """``consumer`` tries everything ``other`` owns, and gets what it gets for an unknown operation or artifact."""
    label = f"{consumer.name} -> {other.name}"
    operation = other.owned["operation"]
    for tool in ("operation_status", "operation_results", "operation_cancel"):
        theirs = await consumer.rest(tool, {"operation_id": operation})
        unknown = await consumer.rest(tool, {"operation_id": unknown_like(operation)})
        check(
            normalized(theirs) == normalized(unknown) and theirs.get("status") == "failed",
            f"{label}: {tool} of its operation answers as for an unknown one",
            [theirs, unknown],
        )
    for key in ("upload", "original"):
        uri = other.owned[key]
        theirs, unknown = await consumer.download(uri), await consumer.download(unknown_like(uri))
        check(
            theirs == unknown and theirs[0] != 200,
            f"{label}: its {key} is refused as an unknown one is",
            [theirs, unknown],
        )
        read, unread = await consumer.read_resource(uri), await consumer.read_resource(unknown_like(uri))
        check(read == unread and not isinstance(read, bytes), f"{label}: resources/read of its {key} as an unknown one")
        released = await consumer.rest("artifact_release", {"artifact_uri": uri})
        check(released.get("status") == "failed", f"{label}: it cannot release its {key}", released)


async def conclude(consumer: Consumer) -> None:
    """The context's own work is intact after the others' attempts, and goes when it releases it."""
    async with consumer.sdk() as client:
        results = await client.wait(consumer.owned["operation"], timeout=300)
    text = json.dumps(results.result)
    check(
        results.status in ("completed", "partial") and f"Report of {consumer.name}" in text,
        f"{consumer.name} gets its own read's results",
        results.raw.get("issues"),
    )
    for key, content in (("upload", consumer.owned["pdf"]), ("original", consumer.owned["page"])):
        check(await consumer.download(consumer.owned[key]) == (200, content), f"{consumer.name} still reads its {key}")
        released = await consumer.rest("artifact_release", {"artifact_uri": consumer.owned[key]})
        check(released.get("status") == "completed", f"{consumer.name} releases its {key}", released.get("issues"))
        check((await consumer.download(consumer.owned[key]))[0] != 200, f"{consumer.name}'s released {key} is gone")


async def isolation(work: Path) -> None:
    everyone = consumers(work)
    capabilities = (await everyone[0].rest("capabilities_get", {}))["result"]["capabilities"]
    inference = [
        item["name"] for item in capabilities if "intelligence" in item["name"] and item["status"] == "enabled"
    ]
    check(not inference, "no optional inference is enabled", inference)
    await asyncio.gather(*(research(consumer) for consumer in everyone))
    await asyncio.gather(
        *(trespass(consumer, other) for consumer in everyone for other in everyone if other is not consumer)
    )
    await asyncio.gather(*(conclude(consumer) for consumer in everyone))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check_name = sys.argv[1]
        asyncio.run({"equivalence": equivalence, "isolation": isolation}[check_name](Path(directory)))
