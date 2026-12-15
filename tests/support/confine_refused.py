"""A stand-in for the confinement launcher on a host that refuses namespaces: it exits with status 70."""

from __future__ import annotations

import sys

from grenslan.workers.confine import NAMESPACE_UNAVAILABLE

if __name__ == "__main__":
    print("confinement failed: user namespaces are not available", file=sys.stderr)
    sys.exit(NAMESPACE_UNAVAILABLE)
