"""The extraction sources hold no character that can make displayed code differ from what runs."""

from __future__ import annotations

import re
from pathlib import Path

import grenslan.extraction

HIDDEN = re.compile("[‪-‮⁦-⁩​-‏\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def test_no_bidirectional_or_control_characters_in_the_extraction_sources() -> None:
    package = Path(grenslan.extraction.__file__).parent
    offenders = [path.name for path in sorted(package.glob("*.py")) if HIDDEN.search(path.read_text())]
    assert offenders == []
