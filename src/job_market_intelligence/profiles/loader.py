"""Load candidate profiles from JSON without coupling them to the pipeline."""

from __future__ import annotations

import json
import re
from pathlib import Path

from job_market_intelligence.configuration import resolve_profiles_directory
from job_market_intelligence.profiles.schema import (
    CandidateProfile,
    ProfileValidationError,
)


PROFILE_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")


class ProfileLoadError(ValueError):
    """Raised when a profile cannot be located, decoded, or validated."""


def resolve_profile_path(
    profile: str | Path,
    *,
    profiles_directory: str | Path | None = None,
) -> Path:
    directory = resolve_profiles_directory(profiles_directory)

    candidate = Path(profile)
    is_explicit_path = candidate.suffix == ".json" or candidate.parent != Path(".")

    if is_explicit_path:
        return candidate.expanduser().resolve()

    profile_name = str(profile)
    if not PROFILE_NAME_PATTERN.fullmatch(profile_name):
        raise ProfileLoadError(
            "Profile name may contain letters, numbers, underscores, and hyphens only"
        )

    local_override = directory / f"{profile_name}.local.json"
    baseline = directory / f"{profile_name}.json"

    if local_override.is_file():
        return local_override.resolve()
    return baseline.resolve()


def load_profile(
    profile: str | Path,
    *,
    profiles_directory: str | Path | None = None,
) -> CandidateProfile:
    profile_reference = Path(profile)
    is_explicit_path = (
        profile_reference.suffix == ".json"
        or profile_reference.parent != Path(".")
    )
    path = resolve_profile_path(
        profile,
        profiles_directory=profiles_directory,
    )

    if not path.is_file():
        raise ProfileLoadError(f"Candidate profile not found: {path}")

    try:
        with path.open(encoding="utf-8") as file:
            raw_profile = json.load(file)
    except json.JSONDecodeError as error:
        raise ProfileLoadError(
            f"Candidate profile contains invalid JSON at {path}: {error}"
        ) from error
    except OSError as error:
        raise ProfileLoadError(
            f"Candidate profile could not be read at {path}: {error}"
        ) from error

    try:
        candidate_profile = CandidateProfile.from_dict(raw_profile)
    except ProfileValidationError as error:
        raise ProfileLoadError(
            f"Candidate profile is invalid at {path}: {error}"
        ) from error

    if (
        not is_explicit_path
        and candidate_profile.profile_id != str(profile).lower()
    ):
        raise ProfileLoadError(
            f"Named profile {profile!r} contains profile_id "
            f"{candidate_profile.profile_id!r}"
        )
    return candidate_profile
