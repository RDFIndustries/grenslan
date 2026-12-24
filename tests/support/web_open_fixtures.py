"""Pages and responses for the ``web_open`` gate tests (TC-062, TC-063).

Each page is served by the lab's HTTPS fixture server (``outbound_fixtures``)
at a fixed path; ``install`` adds them all to a server's routes. The bodies
are sanitized fixtures written for these tests, not copies of any vendor's
pages: a challenge page carries only the structural marker Grenslan's
detection reads (an element ``cf-challenge-running`` or ``px-captcha``, or
the response header ``cf-mitigated: challenge``), so detection is exercised
without reproducing a real interstitial.

- ``/static``: a server-rendered article, no script.
- ``/scripted``: a script-only page whose element ``made`` and its text are
  assembled by script, so neither occurs in the served HTML.
- ``/widget``: an ordinary article with a vendor's widget script and no
  challenge structure; it is not a challenge.
- ``/self-clearing``: a 200 challenge page that removes its marker after a
  short delay and then shows the page.
- ``/never-clearing``: a 200 challenge page whose marker stays.
- ``/marked-403``: a 403 with ``cf-mitigated: challenge`` whose page, after a
  short delay, loads ``/cleared`` (a 200 article), as a challenge service
  does once its check passes; its body carries the element marker too.
- ``/challenge-header-plain``: a 503 marked only by ``cf-mitigated: challenge``,
  whose page is plain HTML with no structural marker, so the challenge can be
  seen only in the document response's headers.
- ``/body-challenge-403``: a 403 marked only in its body, by a PerimeterX
  element ``px-captcha``, with no challenge header, whose page loads
  ``/cleared`` after a short delay as ``/marked-403`` does; the direct route
  sees the marker only in the refused body's inspection prefix.
- ``/plain-403``, ``/plain-503``, ``/unauthorized`` (401), ``/rate-limited``
  (429 with ``Retry-After: 7``): refusals and outages with no challenge marker.
- ``/rate-limited-short``, ``/rate-limited-mid`` and ``/rate-limited-long``:
  a 429 with ``Retry-After: 1``, which fits a call's deadline, with
  ``Retry-After: 4``, which fits a long one, and with ``Retry-After: 3600``,
  which does not.
- ``/flaky-503``: a 503 the first time each full path, query included, is
  requested, and the static article after that, so a URL with its own query
  starts flaky in any test.
- ``/always-502``: a 502 on every request.
- ``/missing``: a 404 with an error page.
- ``/empty``: a 200 with an empty body, a genuine empty result.
- ``/slow``: answers only after ``SLOW_SECONDS``.
- ``/large-a``, ``/large-b``: ``LARGE_BYTES`` each, for the shared allowance.
- ``/changing``: an article whose body names how many times it was requested, so each observation differs.
- ``/etag``: the static article with the validator ``ETag: "v1"``, answered ``304`` with no body when a
  request carries ``If-None-Match: "v1"``.
- ``/private``: the static article marked ``Cache-Control: private``; ``/no-store``: marked ``no-store``.
- ``/held``, ``/held-again``: the static article after ``HELD_SECONDS``, long enough for identical requests
  to overlap.
"""

from __future__ import annotations

from collections.abc import Callable

from outbound_fixtures import Generated, Routes

HTML = [("Content-Type", "text/html; charset=utf-8")]
SLOW_SECONDS = 30.0
LARGE_BYTES = 48 * 1024
HELD_SECONDS = 1.0
ETAG = '"v1"'

STATIC = (
    b"<!doctype html><html><head><title>Static article</title></head><body><h1>Static article</h1><p>"
    + b"A server-rendered article with plenty of visible text. " * 12
    + b"</p></body></html>"
)

# The text and the element's ID are assembled by the script, so neither occurs in the served HTML.
SCRIPTED = b"""<!doctype html><title>scripted</title><body><script>
const made = document.createElement('p');
made.id = 'ma' + 'de';
made.textContent = 'Made ' + 'by script';
document.body.appendChild(made);
</script></body>"""

# A contact form with a widget script; widgets sit on ordinary forms and are never markers on their own.
WIDGET = (
    b"<!doctype html><html><head><title>Contact</title>"
    b'<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>'
    b"</head><body><h1>Contact us</h1><p>"
    + b"Write to us with any question about the article and we will answer. " * 8
    + b'</p><form><div class="cf-turnstile" data-sitekey="test"></div></form></body></html>'
)

# A challenge page that removes its own marker after a short delay and then shows the page.
SELF_CLEARING = b"""<!doctype html><title>Just a moment...</title><body>
<div id="cf-challenge-running">Checking your browser</div>
<script>
setTimeout(() => {
  document.getElementById('cf-' + 'challenge-running').remove();
  const page = document.createElement('p');
  page.id = 'ma' + 'de';
  page.textContent = 'Welcome ' + 'through';
  document.body.appendChild(page);
}, 1500);
</script></body>"""

# A challenge page that, once its check passes, loads the page it was protecting, as challenge services do.
RELOADING = b"""<!doctype html><title>Just a moment...</title><body>
<div id="cf-challenge-running">Checking your browser</div>
<script>
setTimeout(() => { location.replace('/cleared'); }, 1500);
</script></body>"""

CLEARED = b"<!doctype html><title>Article</title><body><p id='made'>Welcome through</p></body>"

# A challenge page whose marker never goes away.
NEVER_CLEARING = b"""<!doctype html><title>Just a moment...</title><body>
<div id="cf-challenge-running">Checking your browser</div>
<script>setInterval(() => {}, 1000);</script></body>"""

# A 403 challenge page marked only by its structure, no header, that loads the protected page once its check passes.
BODY_MARKED = b"""<!doctype html><title>Access check</title><body>
<div id="px-captcha">Checking your browser</div>
<script>
setTimeout(() => { location.replace('/cleared'); }, 1500);
</script></body>"""

# A page with no structural marker, served under a challenge header; nothing on it can be seen to clear.
HEADER_ONLY = b"<!doctype html><title>One moment</title><body><p>Your request is being checked.</p></body>"

PLAIN_REFUSAL = b"<!doctype html><title>Forbidden</title><body><p>Access to this page is not allowed.</p></body>"
OUTAGE = b"<!doctype html><title>Unavailable</title><body><p>The service is down for maintenance.</p></body>"
BAD_GATEWAY = b"<!doctype html><title>Bad gateway</title><body><p>The upstream server did not answer.</p></body>"
NOT_FOUND = b"<!doctype html><title>Not found</title><body><p>There is no page at this address.</p></body>"

MARKED = [*HTML, ("cf-mitigated", "challenge")]

PAGES: dict[str, tuple[int, list[tuple[str, str]], bytes]] = {
    "/static": (200, HTML, STATIC),
    "/scripted": (200, HTML, SCRIPTED),
    "/widget": (200, HTML, WIDGET),
    "/self-clearing": (200, HTML, SELF_CLEARING),
    "/never-clearing": (200, HTML, NEVER_CLEARING),
    "/marked-403": (403, MARKED, RELOADING),
    "/cleared": (200, HTML, CLEARED),
    "/plain-403": (403, HTML, PLAIN_REFUSAL),
    "/plain-503": (503, HTML, OUTAGE),
    "/unauthorized": (401, [*HTML, ("WWW-Authenticate", 'Basic realm="fixture"')], PLAIN_REFUSAL),
    "/rate-limited": (429, [*HTML, ("Retry-After", "7")], PLAIN_REFUSAL),
    "/rate-limited-short": (429, [*HTML, ("Retry-After", "1")], PLAIN_REFUSAL),
    "/rate-limited-mid": (429, [*HTML, ("Retry-After", "4")], PLAIN_REFUSAL),
    "/rate-limited-long": (429, [*HTML, ("Retry-After", "3600")], PLAIN_REFUSAL),
    "/body-challenge-403": (403, HTML, BODY_MARKED),
    "/challenge-header-plain": (503, MARKED, HEADER_ONLY),
    "/marked-503": (503, MARKED, RELOADING),
    "/marked-401": (401, [*MARKED, ("WWW-Authenticate", 'Basic realm="fixture"')], RELOADING),
    "/marked-407": (407, [*MARKED, ("Proxy-Authenticate", 'Basic realm="fixture"')], RELOADING),
    "/marked-429": (429, MARKED, RELOADING),
    "/proxy-auth": (407, [*HTML, ("Proxy-Authenticate", 'Basic realm="fixture"')], PLAIN_REFUSAL),
    "/always-502": (502, HTML, BAD_GATEWAY),
    "/missing": (404, HTML, NOT_FOUND),
    "/empty": (200, [("Content-Type", "text/plain")], b""),
    "/slow": (200, HTML, STATIC),
    "/large-a": (200, [("Content-Type", "application/octet-stream")], b"a" * LARGE_BYTES),
    "/large-b": (200, [("Content-Type", "application/octet-stream")], b"b" * LARGE_BYTES),
    "/private": (200, [*HTML, ("Cache-Control", "private")], STATIC),
    "/no-store": (200, [*HTML, ("Cache-Control", "no-store")], STATIC),
    "/held": (200, HTML, STATIC),
    "/held-again": (200, HTML, STATIC),
}


def _flaky(routes: Routes) -> Callable[[str], Generated]:
    """``/flaky-503``: a 503 on the first request of each full path, then the static article."""

    def answer(path: str) -> Generated:
        # The server records each request before answering it, so the first request of a path counts one.
        first = sum(1 for seen in routes.seen if seen.path == path) == 1
        status, body = (503, OUTAGE) if first else (200, STATIC)
        return status, HTML, len(body), [body]

    return answer


def changing_body(count: int) -> bytes:
    """The body ``/changing`` answers its ``count``-th request with."""
    return (
        b"<!doctype html><html><body><h1>Changing</h1><p>Observation %d of a changing page.</p></body></html>" % count
    )


def _changing(routes: Routes) -> Callable[[str], Generated]:
    def answer(path: str) -> Generated:
        body = changing_body(sum(1 for seen in routes.seen if seen.path == path))
        return 200, HTML, len(body), [body]

    return answer


def _validated(routes: Routes) -> Callable[[str], Generated]:
    def answer(path: str) -> Generated:
        # The server records each request before answering it, so the last one seen is this one.
        request = [seen for seen in routes.seen if seen.path == path][-1]
        if request.headers.get("if-none-match") == ETAG:
            return 304, [("ETag", ETAG)], 0, []
        return 200, [*HTML, ("ETag", ETAG)], len(STATIC), [STATIC]

    return answer


def install(routes: Routes) -> None:
    """Serve every page of this module from ``routes``."""
    routes.responses.update(PAGES)
    routes.slow["/slow"] = (SLOW_SECONDS, 0.0)
    routes.generated["/flaky-503"] = _flaky(routes)
    routes.generated["/changing"] = _changing(routes)
    routes.generated["/etag"] = _validated(routes)
    routes.slow["/held"] = (HELD_SECONDS, 0.0)
    routes.slow["/held-again"] = (HELD_SECONDS, 0.0)
