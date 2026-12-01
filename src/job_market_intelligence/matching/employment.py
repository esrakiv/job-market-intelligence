"""Normalize employment type and compare it with profile preferences."""

from __future__ import annotations
import re

from bs4 import BeautifulSoup
from job_market_intelligence.profiles.schema import CandidateProfile
from job_market_intelligence.matching.text import normalize_matching_text


EMPLOYMENT_ALIASES = {
    "full_time": (
        "full time",
        "full-time",
        "permanent",
        "tam zamanlı",
        "tam zamanli",
        "belirsiz süreli",
        "belirsiz sureli",
    ),
    "part_time": (
        "part time",
        "part-time",
        "yarı zamanlı",
        "yari zamanli",
        "kısmi süreli",
        "kismi sureli",
    ),
    "contract": (
        "contract",
        "contractor",
        "freelance",
        "sözleşmeli",
        "sozlesmeli",
        "serbest çalışma",
        "serbest calisma",
    ),
    "temporary": (
        "temporary",
        "fixed term",
        "fixed-term",
        "geçici",
        "gecici",
        "belirli süreli",
        "belirli sureli",
    ),
    "internship": ("internship", "intern", "staj", "stajyer"),
}
DESCRIPTION_EMPLOYMENT_PATTERNS = {
    "full_time": r"\b(?:full[\s-]+time|fuldtid|tam zamanli)\b",
    "part_time": r"\b(?:part[\s-]+time|deltid|yari zamanli)\b",
    "temporary": r"\b(?:fixed[\s-]+term|maternity cover|barselsvikariat)\b",
    "contract": r"\b(?:independent contractor|freelance position)\b",
    "internship": r"\b(?:internship position|paid internship|praktikstilling)\b",
}

def extract_employment_types(job: dict) -> tuple[str, ...]:
    raw_types = job.get("jobType") or []
    if isinstance(raw_types, str):
        values = [raw_types]
    elif isinstance(raw_types, list):
        values = [str(value) for value in raw_types]
    else:
        values = [str(raw_types)]

    normalized = normalize_matching_text(" ".join(values)).replace("_", " ")
    matches = {
        employment_type
        for employment_type, aliases in EMPLOYMENT_ALIASES.items()
        if any(
            normalize_matching_text(alias) in normalized
            for alias in aliases
        )
    }
    if normalized:
        return tuple(sorted(matches))

    description_html = job.get("jobDescription") or ""
    description = BeautifulSoup(description_html, "html.parser").get_text(" ", strip=True)
    description = normalize_matching_text(description)

    return tuple(sorted(
        employment_type
        for employment_type, pattern in DESCRIPTION_EMPLOYMENT_PATTERNS.items()
        if re.search(pattern, description)
    ))


def match_employment_to_profile(
    employment_types: tuple[str, ...],
    profile: CandidateProfile,
) -> dict[str, str]:
    accepted = set(profile.preferences.employment_types)
    actual = set(employment_types)
    if not actual:
        policy = profile.preferences.employment_unknown_policy
        if policy == "reject":
            fit = "SKIP"
        elif policy == "review":
            fit = "REVIEW"
        else:
            fit = "UNKNOWN"
        return {
            "employment_fit": fit,
            "reason": "Employment type is not specified",
        }
    if actual & accepted:
        return {
            "employment_fit": "APPLY",
            "reason": "Employment type matches the profile",
        }
    if actual.intersection(profile.preferences.employment_review_types):
        return {
            "employment_fit": "REVIEW",
            "reason": "Confirm whether the advertised employment type is acceptable",
        }
    return {
        "employment_fit": "SKIP",
        "reason": "Employment type is outside the profile preferences",
    }
