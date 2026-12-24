"""Consumer checks for docker/profiles-test.sh, run with the image's Python inside the test's containers.

Usage: python -I profile_client.py CHECK

CHECK is a profile (offline, connected, restricted, internal-only), or capabilities (prints what the consumer is
offered) or long-read (a long read that the test interrupts by stopping the service).

Reads GRENSLAN_URL (https://host:port), TOKEN and CA (the CA file to verify with). Each check prints one line
per assertion it makes and exits nonzero at the first failure. It uses only the standard library, so it is a
client of the public REST interface and nothing else.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import ssl
import sys
from typing import Any
from urllib.parse import urlsplit

TIMEOUT_SECONDS = 600


def _connection() -> http.client.HTTPSConnection:
    url = urlsplit(os.environ["GRENSLAN_URL"])
    context = ssl.create_default_context(cafile=os.environ["CA"])
    return http.client.HTTPSConnection(url.hostname or "", url.port or 443, context=context, timeout=TIMEOUT_SECONDS)


def _post(path: str, body: bytes, content_type: str) -> tuple[int, dict[str, Any]]:
    connection = _connection()
    connection.request(
        "POST",
        path,
        body=body,
        headers={"Authorization": "Bearer " + os.environ["TOKEN"], "Content-Type": content_type},
    )
    response = connection.getresponse()
    return response.status, json.loads(response.read() or b"{}")


def call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    status, envelope = _post(f"/api/v1/tools/{tool}", json.dumps(arguments).encode(), "application/json")
    if status != 200:
        raise SystemExit(f"{tool}: HTTP {status}: {json.dumps(envelope)[:500]}")
    return envelope


def upload(content: bytes) -> str:
    status, body = _post("/api/v1/uploads", content, "application/octet-stream")
    if status != 201:
        raise SystemExit(f"upload: HTTP {status}: {json.dumps(body)[:500]}")
    return str(body["artifact"]["uri"])


def check(condition: bool, message: str, detail: object = "") -> None:
    if not condition:
        raise SystemExit(f"failed: {message}: {json.dumps(detail)[:800] if detail != '' else ''}")
    print(f"ok: {message}")


def statuses() -> dict[str, str]:
    result = call("capabilities_get", {})["result"]
    return {item["name"]: item["status"] for item in result["capabilities"]}


def refused_by_scope(envelope: dict[str, Any]) -> bool:
    """Whether the call was refused because no network scope admits its destination."""
    return envelope["status"] == "failed" and any(
        issue["code"] == "invalid_request" and "not permitted by the network scope" in issue["message"]
        for issue in envelope.get("issues", [])
    )


def text_of(envelope: dict[str, Any]) -> str:
    return json.dumps(envelope.get("result"))


def offline() -> None:
    import fitz
    from PIL import Image, ImageDraw, ImageFont

    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 100), "Offline report: quarterly sensor readings", fontsize=18)
    page.insert_text((72, 140), "Supplied documents are processed with no network.", fontsize=12)
    pdf = document.tobytes()
    image = Image.new("RGB", (900, 200), "white")
    ImageDraw.Draw(image).text((30, 60), "OFFLINE SCAN 2026", fill="black", font=ImageFont.load_default(size=72))
    png = io.BytesIO()
    image.save(png, format="PNG")

    available = statuses()
    for tool in ("document_read", "document_find", "image_ocr", "image_inspect"):
        check(available.get(tool) == "enabled", f"{tool} is enabled", available.get(tool))
    for tool in ("web_search", "web_open"):
        check(available.get(tool) != "enabled", f"{tool} is not enabled offline", available.get(tool))

    read = call("document_read", {"artifact_uri": upload(pdf)})
    check(read["status"] == "completed", "a supplied PDF is read", read.get("issues"))
    check("quarterly sensor readings" in text_of(read), "its text is the PDF's text", read.get("result"))
    recognized = call("image_ocr", {"artifact_uri": upload(png.getvalue())})
    check(recognized["status"] in ("completed", "partial"), "a supplied image is recognized", recognized.get("issues"))
    check("OFFLINE SCAN" in text_of(recognized).upper(), "OCR reads the image's text", recognized.get("result"))
    search = call("web_search", {"query": "anything"})
    check(search["status"] != "completed", "web search does not run offline", search.get("issues"))


def connected() -> None:
    available = statuses()
    for tool in ("web_search", "web_open", "browser_session_create", "document_read", "image_ocr"):
        check(available.get(tool) == "enabled", f"{tool} is enabled", available.get(tool))


def restricted() -> None:
    available = statuses()
    for tool in ("web_search", "web_open", "browser_session_create", "document_read"):
        check(available.get(tool) == "enabled", f"{tool} is enabled", available.get(tool))
    refused = call("web_open", {"url": "https://docs.internal.example/report", "route": "http"})
    check(refused_by_scope(refused), "an unlisted destination is refused", refused)


def internal_only() -> None:
    available = statuses()
    for tool in ("web_search", "web_open", "document_read"):
        check(available.get(tool) == "enabled", f"{tool} is enabled", available.get(tool))
    found = call("web_search", {"query": "quarterly report"})
    urls = [item.get("url") for item in (found.get("result") or {}).get("results", [])]
    check("https://docs.internal.example/report" in urls, "the internal SearXNG answers the search", found)
    opened = call(
        "web_open", {"url": "https://docs.internal.example/report", "route": "http", "representation": "text"}
    )
    check(opened["status"] == "completed", "a listed internal site is retrieved", opened.get("issues"))
    check("Internal quarterly report" in text_of(opened), "its text is the page's", opened.get("result"))
    refused = call("web_open", {"url": "https://other.internal.example/", "route": "http"})
    check(refused_by_scope(refused), "an unlisted internal site is refused", refused)


def capabilities() -> None:
    """Prints what this consumer is offered, so two containers' answers can be compared."""
    print(json.dumps(statuses(), sort_keys=True))


def long_read() -> None:
    """Starts a long layout read and prints how it was answered; the test stops the service meanwhile."""
    import fitz

    document = fitz.open()
    for number in range(1, 61):
        page = document.new_page()
        for line in range(30):
            page.insert_text((72, 72 + line * 22), f"Page {number}, line {line}: readings within range.", fontsize=11)
    uri = upload(document.tobytes())
    print("started", flush=True)
    status, envelope = _post(
        "/api/v1/tools/document_read", json.dumps({"artifact_uri": uri, "max_items": 2000}).encode(), "application/json"
    )
    check(status == 200, "the read is answered", envelope)
    check(envelope["status"] == "interrupted", "it is answered interrupted", envelope.get("issues"))
    check("interrupted" in [issue["code"] for issue in envelope.get("issues", [])], "with an interrupted issue")


CHECKS = {
    "offline": offline,
    "connected": connected,
    "restricted": restricted,
    "internal-only": internal_only,
    "capabilities": capabilities,
    "long-read": long_read,
}

if __name__ == "__main__":
    CHECKS[sys.argv[1]]()
