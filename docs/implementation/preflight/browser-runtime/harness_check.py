"""Disposable check of the spike harness's own judgements.

Not Grenslan service code or conformance evidence. Exercises, with
constructed process records and target strings, the helpers that decide
whether a renderer is sandboxed and whether a proxy event belongs to a
fixture, and shows that a worker whose launch fails is still checked for
leftovers. Run under the shipped seccomp profile, where the browser cannot
start. Prints the failures and exits non-zero if there are any.

Usage (through run.sh): python harness_check.py
"""

from __future__ import annotations

import json
import sys
from typing import Any

import anyio

from egress_spike import is_fixture, with_worker
from worker import ProcessInfo, RendererWatch, assert_sandboxed, parse_process

USER_A, USER_B = "user:[1]", "user:[2]"


def process(pid: int, kind: str | None, filters: int, nspid: list[int], user: str = USER_A,
            argv0: str = "/opt/ms-playwright/chrome-headless-shell") -> ProcessInfo:
    cmdline = [argv0] + ([f"--type={kind}"] if kind else [])
    return ProcessInfo(pid, 1, cmdline, "2", filters, nspid, {"user": user, "pid": "pid:[1]", "net": "net:[1]"})


def judgements() -> list[str]:
    failures = []
    browser = process(10, None, 2, [10])
    sandboxed = process(11, "renderer", 3, [11, 4, 1], USER_B)

    watch = RendererWatch()
    watch.record([browser, process(11, "renderer", 2, [11, 4, 1], USER_B)])  # sampled before its filter applied
    watch.record([browser, sandboxed])
    if watch.unsandboxed():
        failures.append(f"a renderer sandboxed by its last sample is reported: {watch.unsandboxed()}")
    watch.record([browser, process(12, "renderer", 2, [12], USER_A)])  # gone before any later check
    if [p["pid"] for p in watch.unsandboxed()] != [12]:
        failures.append(f"a renderer that never had the sandbox and has exited is missed: {watch.unsandboxed()}")

    renamed = parse_process(13, ["renamed-renderer", "--type=renderer"], "Seccomp:\t2\nSeccomp_filters:\t2\nNSpid:\t13\n",
                            {"user": USER_A, "pid": "pid:[1]", "net": "net:[1]"})
    if renamed is None:
        failures.append("a process with --type= but another argv[0] is not considered")

    evidence = assert_sandboxed([browser, process(14, "renderer", 3, [14, 4, 1], "unreadable: Permission denied")])
    if evidence.get("user_namespace_unreadable") != [14]:
        failures.append(f"an unreadable user namespace is not reported: {evidence.get('user_namespace_unreadable')}")

    for target, expected in (("allowed.test:443", True), ("https://iframe.forbidden.test:9", True),
                             ("http://listed-http.test:80/x", True), ("127.0.0.1:47000", True),
                             ("allowed.test.example.com:443", False), ("evil-forbidden.test:1", False),
                             ("127.0.0.1.example:443", False), ("127.0.0.1:5000", False),
                             ("https://allowed.test:443 (byte cap)", True)):
        if is_fixture(target) != expected:
            failures.append(f"is_fixture({target!r}) is {not expected}")
    return failures


async def launch_failure() -> dict[str, Any]:
    async def body(browser: Any) -> dict[str, Any]:
        return {}
    return await with_worker(None, [], [], body)


def main() -> int:
    failures = judgements()
    result = anyio.run(launch_failure)
    if "launch" not in result:
        failures.append("the shipped profile was expected to stop the browser from launching")
    if "clean" not in result:
        failures.append(f"a failed launch is not checked for leftovers: {sorted(result)}")
    print(json.dumps({"failures": failures, "launch_failure_result": result}, indent=2, default=str))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
