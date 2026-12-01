"""Profile-specific runtime values shared by CLI and persistence layers."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from job_market_intelligence.configuration import discover_config_directory
from job_market_intelligence.configuration import resolve_data_directory
from job_market_intelligence.profiles.schema import CandidateProfile


class ProfileRuntimeError(ValueError):
    """Raised when a profile could write into an unsafe output location."""


@dataclass(frozen=True)
class OutputPolicy:
    base_output_profile_id: str


@lru_cache(maxsize=None)
def _load_output_policy_cached(path: str) -> OutputPolicy:
    resolved_path = Path(path)
    try:
        with resolved_path.open(encoding="utf-8") as file:
            raw = json.load(file)
    except FileNotFoundError as error:
        raise ProfileRuntimeError(
            f"Runtime configuration not found: {resolved_path}"
        ) from error
    except json.JSONDecodeError as error:
        raise ProfileRuntimeError(
            f"Runtime configuration contains invalid JSON at "
            f"{resolved_path}: {error}"
        ) from error

    base_profile_id = (
        raw.get("base_output_profile_id")
        if isinstance(raw, dict)
        else None
    )
    if (
        not isinstance(raw, dict)
        or raw.get("schema_version") != 1
        or not isinstance(base_profile_id, str)
    ):
        raise ProfileRuntimeError(
            "Runtime configuration must use schema_version 1 and define "
            "base_output_profile_id"
        )
    base_profile_id = base_profile_id.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", base_profile_id):
        raise ProfileRuntimeError(
            "Runtime base_output_profile_id is invalid"
        )
    return OutputPolicy(base_output_profile_id=base_profile_id)


def load_output_policy(path: str | Path | None = None) -> OutputPolicy:
    resolved_path = (
        Path(path).expanduser().resolve()
        if path is not None
        else discover_config_directory() / "runtime.json"
    )
    return _load_output_policy_cached(str(resolved_path))


def _is_explicit_profile_path(profile_reference: str | Path) -> bool:
    candidate = Path(profile_reference)
    return candidate.suffix == ".json" or candidate.parent != Path(".")


def profile_fingerprint(profile: CandidateProfile) -> str:
    """Return a stable fingerprint without exposing the profile contents."""

    canonical_profile = json.dumps(
        asdict(profile),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical_profile).hexdigest()


def output_root_for_profile(
    profile: CandidateProfile,
    *,
    data_directory: str | Path | None = None,
    output_policy_path: str | Path | None = None,
    profile_reference: str | Path | None = None,
) -> Path:
    """Resolve the output layout selected by the external profile."""

    base_directory = resolve_data_directory(data_directory)
    if profile.output.mode == "base":
        policy = load_output_policy(output_policy_path)
        if profile.profile_id != policy.base_output_profile_id:
            raise ProfileRuntimeError(
                f"Only profile {policy.base_output_profile_id!r} may use "
                "output.mode='base'"
            )
        if (
            profile_reference is not None
            and _is_explicit_profile_path(profile_reference)
        ):
            raise ProfileRuntimeError(
                "A direct-path profile may not use output.mode='base'; "
                "select the protected profile by name"
            )
        return base_directory
    return base_directory / "profiles" / profile.profile_id


@dataclass(frozen=True)
class ProfileRuntime:
    profile: CandidateProfile
    output_root: Path
    fingerprint: str

    @property
    def metadata(self) -> dict[str, str | int]:
        return {
            "profile_id": self.profile.profile_id,
            "profile_schema_version": self.profile.schema_version,
            "profile_fingerprint": self.fingerprint,
        }


def build_profile_runtime(
    profile: CandidateProfile,
    *,
    data_directory: str | Path | None = None,
    output_policy_path: str | Path | None = None,
    profile_reference: str | Path | None = None,
) -> ProfileRuntime:
    return ProfileRuntime(
        profile=profile,
        output_root=output_root_for_profile(
            profile,
            data_directory=data_directory,
            output_policy_path=output_policy_path,
            profile_reference=profile_reference,
        ),
        fingerprint=profile_fingerprint(profile),
    )
