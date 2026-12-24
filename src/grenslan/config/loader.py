"""Read operator configuration files and validate the provider configuration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from grenslan.config.provider_config import (
    ConfigValidationError,
    ImplementationSpec,
    ProviderConfig,
    validate_provider_config,
)
from grenslan.config.yaml_loader import ConfigSyntaxError, load_config_text

DEFAULT_MAX_CONFIG_BYTES = 1024 * 1024
SUPPORTED_CONFIG_VERSIONS = frozenset({"1.0"})
"""The ``config_version`` values of the service and provider files that this release reads."""


@dataclass(frozen=True, slots=True)
class LoadProblem:
    """A problem located by source line or by JSON pointer into the parsed configuration."""

    location: str
    message: str

    def __str__(self) -> str:
        return f"{self.location}: {self.message}"


class ConfigLoadError(ValueError):
    def __init__(self, problems: list[LoadProblem]) -> None:
        super().__init__("; ".join(str(problem) for problem in problems))
        self.problems = problems


def _fail(message: str) -> ConfigLoadError:
    return ConfigLoadError([LoadProblem("file", message)])


def read_config_data(path: Path, *, max_bytes: int = DEFAULT_MAX_CONFIG_BYTES) -> dict[str, Any]:
    """Read and parse ``path`` as restricted YAML; every failure is a :class:`ConfigLoadError`."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError:
        raise _fail("configuration file cannot be read") from None
    if len(raw) > max_bytes:
        raise _fail("configuration exceeds the size limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _fail("configuration is not valid utf-8") from None
    try:
        return load_config_text(text, max_bytes=max_bytes)
    except ConfigSyntaxError as exc:
        raise ConfigLoadError([LoadProblem(f"line {exc.line}", exc.reason)]) from None


def load_provider_config_file(
    path: Path,
    implementations: Mapping[str, ImplementationSpec],
    *,
    max_bytes: int = DEFAULT_MAX_CONFIG_BYTES,
) -> ProviderConfig:
    """Read, parse and validate ``path``; every failure is a :class:`ConfigLoadError`."""
    data = read_config_data(path, max_bytes=max_bytes)
    try:
        return validate_provider_config(data, implementations)
    except ConfigValidationError as exc:
        raise ConfigLoadError([LoadProblem(p.location, p.message) for p in exc.problems]) from None


def version_problem(path: Path) -> LoadProblem | None:
    """A problem naming ``path``'s ``config_version`` when this release does not read it.

    A file that does not parse, or has no version, is left to the full validation, which reports it.
    """
    try:
        version = read_config_data(path).get("config_version")
    except ConfigLoadError:
        return None
    if not isinstance(version, str) or version in SUPPORTED_CONFIG_VERSIONS:
        return None
    supported = ", ".join(sorted(SUPPORTED_CONFIG_VERSIONS))
    return LoadProblem(
        f"{path}: /config_version",
        f"version {version} is not one this release reads ({supported}); "
        "upgrade the file as the release notes describe",
    )
