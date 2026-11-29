"""A synthetic government-records search adapter, installed as an operator extension.

It stands in for an adapter an operator would add for a government records
service, and is registered only through the launcher pattern in
docs/implementation/EXTENSIONS.md. It contacts nothing: every record it
returns is synthetic, titled "Synthetic record", with an address under the
reserved ``.example`` domain.
"""

from __future__ import annotations

from government_extension.provider import (
    IMPLEMENTATION_ID,
    MANIFEST,
    NOTICE,
    SETTINGS_SCHEMA,
    GovernmentRecordsProvider,
    implementation,
)

__all__ = ["IMPLEMENTATION_ID", "MANIFEST", "NOTICE", "SETTINGS_SCHEMA", "GovernmentRecordsProvider", "implementation"]
