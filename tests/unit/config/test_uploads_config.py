"""The service configuration's optional ``uploads`` section."""

from __future__ import annotations

from typing import Any

import pytest

from grenslan.config.provider_config import ConfigValidationError
from grenslan.config.service_config import validate_service_config
from grenslan.contracts.registry import ToolRegistry
from grenslan.service.uploads import UploadSettings

from service_fixtures import service_data

pytestmark = pytest.mark.gate("D-G06")

TOOLS = frozenset(ToolRegistry.load().tool_names)


def test_the_uploads_section_is_optional() -> None:
    config = validate_service_config(service_data(), tool_names=TOOLS)
    assert UploadSettings.from_service(config.data) == UploadSettings()


def test_the_uploads_section_sets_each_bound() -> None:
    uploads = {
        "max_bytes": 1024,
        "stall_ms": 500,
        "detect_memory_bytes": 1 << 27,
        "detect_timeout_ms": 2000,
        "max_concurrent_detections": 1,
    }
    config = validate_service_config(service_data(uploads=uploads), tool_names=TOOLS)
    assert UploadSettings.from_service(config.data) == UploadSettings(**uploads)


@pytest.mark.parametrize(
    "uploads",
    [
        {"max_bytes": 0},
        {"stall_ms": -1},
        {"detect_memory_bytes": 1024},
        {"max_concurrent_detections": 0},
        {"unknown": 1},
    ],
)
def test_bad_upload_settings_are_refused(uploads: dict[str, Any]) -> None:
    with pytest.raises(ConfigValidationError):
        validate_service_config(service_data(uploads=uploads), tool_names=TOOLS)
