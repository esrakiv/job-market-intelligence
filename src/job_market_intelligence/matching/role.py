"""Role-family classification separated from candidate preference matching."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from job_market_intelligence.profiles.schema import CandidateProfile
from job_market_intelligence.matching.text import normalize_matching_text


@dataclass(frozen=True)
class RoleFacts:
    role_family: str
    matched_alias: str | None


def _normalized(value: str) -> str:
    return normalize_matching_text(value)


def classify_role(
    job_title: str,
    taxonomy: Mapping[str, Iterable[str]],
) -> RoleFacts:
    """Classify a title using an injected shared role taxonomy."""
    normalized_title = _normalized(job_title)
    candidates = []

    for family, aliases in taxonomy.items():
        for alias in aliases:
            normalized_alias = _normalized(alias)
            if normalized_alias and normalized_alias in normalized_title:
                candidates.append(
                    (len(normalized_alias), family.upper(), normalized_alias)
                )

    if not candidates:
        return RoleFacts(role_family="OTHER", matched_alias=None)

    _, family, alias = max(candidates, key=lambda candidate: candidate[0])
    return RoleFacts(role_family=family, matched_alias=alias)


def match_role_to_profile(
    job_title: str,
    role_facts: RoleFacts,
    profile: CandidateProfile,
) -> dict[str, str]:
    """Map objective role facts to a candidate-specific role fit."""
    normalized_title = _normalized(job_title)

    if any(
        _normalized(term) in normalized_title
        for term in profile.preferences.exclude_titles
    ):
        return {
            "role_family": role_facts.role_family,
            "role_fit": "LOW",
            "reason": "Job title matches an excluded title",
        }

    if any(
        _normalized(term) in normalized_title
        for term in profile.preferences.include_titles
    ):
        return {
            "role_family": role_facts.role_family,
            "role_fit": "HIGH",
            "reason": "Job title matches an explicitly included title",
        }

    priorities = {
        preference.id: preference.priority
        for preference in profile.preferences.role_families
    }
    priority = priorities.get(role_facts.role_family, "low")
    fit_by_priority = {
        "high": "HIGH",
        "medium": "MEDIUM",
        "low": "LOW",
    }

    if role_facts.role_family == "OTHER":
        reason = "No target role family matched"
    else:
        reason = f"Matched role family: {role_facts.role_family}"

    return {
        "role_family": role_facts.role_family,
        "role_fit": fit_by_priority[priority],
        "reason": reason,
    }
