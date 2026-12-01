"""Runtime directory discovery for profiles and pipeline artifacts."""

from __future__ import annotations

import os
from pathlib import Path


CONFIG_DIRECTORY_ENV = "JOB_RADAR_CONFIG_DIR"
PROFILES_DIRECTORY_ENV = "JOB_RADAR_PROFILES_DIR"
DATA_DIRECTORY_ENV = "JOB_RADAR_DATA_DIR"


def _absolute_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def discover_config_directory(
    config_directory: str | Path | None = None,
) -> Path:
    """Resolve the config root without depending on an installed file layout.

    Explicit arguments and environment configuration win. Otherwise prefer a
    config directory in the current working directory, then a source-checkout
    config directory discoverable from this module. The final fallback is
    ``<cwd>/config`` so callers can report an actionable missing-file path.
    """

    if config_directory is not None:
        return _absolute_path(config_directory)

    configured = os.getenv(CONFIG_DIRECTORY_ENV)
    if configured:
        return _absolute_path(configured)

    working_directory_config = Path.cwd() / "config"
    if (working_directory_config / "profiles").is_dir():
        return working_directory_config.resolve()

    for parent in Path(__file__).resolve().parents:
        candidate = parent / "config"
        if (candidate / "profiles").is_dir():
            return candidate.resolve()

    return working_directory_config.resolve()


def resolve_profiles_directory(
    profiles_directory: str | Path | None = None,
) -> Path:
    """Resolve the directory containing named candidate-profile JSON files."""

    if profiles_directory is not None:
        return _absolute_path(profiles_directory)

    configured = os.getenv(PROFILES_DIRECTORY_ENV)
    if configured:
        return _absolute_path(configured)

    return discover_config_directory() / "profiles"


def resolve_data_directory(
    data_directory: str | Path | None = None,
) -> Path:
    """Resolve the base data directory used for pipeline artifacts."""

    if data_directory is not None:
        return _absolute_path(data_directory)

    configured = os.getenv(DATA_DIRECTORY_ENV)
    if configured:
        return _absolute_path(configured)

    return (Path.cwd() / "data").resolve()
