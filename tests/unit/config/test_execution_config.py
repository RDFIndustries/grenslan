"""The service configuration's ``execution`` section (EXECUTION-DESIGN.md E8)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from grenslan.config.provider_config import ConfigValidationError
from grenslan.config.service_config import ExecutionSettings, execution_problems, validate_service_config
from grenslan.contracts.registry import ToolRegistry

from config_fixtures import LIMITS
from service_fixtures import EXECUTION, service_data

pytestmark = pytest.mark.gate("F-G18")

TOOLS = frozenset(ToolRegistry.load().tool_names)


def problems(data: dict[str, Any]) -> dict[str, str]:
    with pytest.raises(ConfigValidationError) as excinfo:
        validate_service_config(data, tool_names=TOOLS)
    return {problem.location: problem.message for problem in excinfo.value.problems}


def with_execution(**values: Any) -> dict[str, Any]:
    execution = copy.deepcopy(EXECUTION)
    execution.update(values)
    return service_data(execution=execution)


def test_execution_section_required() -> None:
    assert any(
        location in ("", "/") or "execution" in message
        for location, message in problems(service_data(execution=None)).items()
    )


def test_unknown_execution_key_rejected() -> None:
    assert any(location.startswith("/execution") for location in problems(with_execution(max_concurrent=4)))


@pytest.mark.parametrize("name", sorted(EXECUTION))
def test_non_positive_value_rejected(name: str) -> None:
    assert f"/execution/{name}" in problems(with_execution(**{name: 0}))


def test_per_application_operations_not_above_total() -> None:
    found = problems(with_execution(max_operations=32, max_operations_per_application=64))
    assert "/execution/max_operations_per_application" in found


def test_settings_from_config() -> None:
    settings = ExecutionSettings.from_config(validate_service_config(service_data(), tool_names=TOOLS))
    assert settings.max_operations == EXECUTION["max_operations"]
    assert settings.operation_lifetime_ms == EXECUTION["operation_lifetime_ms"]


def test_per_application_concurrency_checked_against_provider_limit() -> None:
    settings = ExecutionSettings(**{**EXECUTION, "max_concurrent_per_application": 9})
    found = execution_problems(settings, provider_limits=LIMITS)
    assert [problem.location for problem in found] == ["/execution/max_concurrent_per_application"]
    assert "limits.max_concurrency" in found[0].message
    assert execution_problems(ExecutionSettings(**EXECUTION), provider_limits=LIMITS) == []


@pytest.mark.parametrize(
    ("values", "location", "names"),
    [
        ({"max_retained_bytes": 1_000_000}, "/execution/max_retained_bytes", "limits.max_output_bytes"),
        ({"operation_lifetime_ms": 30_000}, "/execution/operation_lifetime_ms", "limits.timeout_ms"),
    ],
)
def test_store_settings_are_checked_against_provider_limits(values: dict[str, int], location: str, names: str) -> None:
    found = execution_problems(ExecutionSettings(**{**EXECUTION, **values}), provider_limits=LIMITS)
    assert [problem.location for problem in found] == [location]
    assert names in found[0].message


def test_shutdown_grace_not_below_cancel_grace() -> None:
    found = problems(with_execution(cancel_grace_ms=5000, shutdown_grace_ms=2000))
    assert "/execution/shutdown_grace_ms" in found


def test_reserved_light_defaults_to_a_quarter_of_the_running_cap() -> None:
    settings = ExecutionSettings(**EXECUTION)
    assert settings.reserved_light is None
    assert settings.light_reserve(16) == 4
    assert settings.light_reserve(2) == 1
    assert settings.light_reserve(1) == 0  # a single slot cannot be reserved
    assert ExecutionSettings(**{**EXECUTION, "reserved_light": 0}).light_reserve(16) == 0


def test_reserved_light_must_leave_a_slot_for_heavy_work() -> None:
    limit = int(LIMITS["max_concurrency"])
    found = execution_problems(ExecutionSettings(**{**EXECUTION, "reserved_light": limit}), provider_limits=LIMITS)
    assert [problem.location for problem in found] == ["/execution/reserved_light"]
    assert problems(with_execution(reserved_light=-1)) != {}
