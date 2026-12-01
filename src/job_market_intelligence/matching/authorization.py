"""Separate authorization evidence in a posting from candidate eligibility."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape

from bs4 import BeautifulSoup

from job_market_intelligence.profiles.schema import CandidateProfile


NO_SPONSORSHIP_PATTERNS = (
    "no visa sponsorship",
    "visa sponsorship is not available",
    "unable to sponsor",
    "cannot sponsor",
    "we do not sponsor",
    "without sponsorship",
    "not able to sponsor visas",
    "we are not able to sponsor visas for this position",
)
EXISTING_AUTHORIZATION_PATTERNS = (
    "must have the right to work",
    "must already have the right to work",
    "must be authorized to work",
    "must already be authorized to work",
    "existing work authorization",
)
EU_CITIZENSHIP_PATTERNS = (
    "eu citizens only", "eea citizens only", "only eu citizens",
    "eu citizenship required", "eu citizenship is required",
    "must be an eu citizen", "must be a citizen of the eu",
)
SPONSORSHIP_AVAILABLE_PATTERNS = (
    "visa sponsorship available",
    "visa sponsorship is available",
    "we sponsor visas",
    "we can sponsor visas",
    "work permit sponsorship",
    "sponsorship provided",
    "visa support available",
)
AUTHORIZED_STATUSES = {"authorized", "citizen", "permanent"}


@dataclass(frozen=True)
class AuthorizationFacts:
    signal: str
    phrase: str | None


def _plain_text(value: str) -> str:
    decoded = unescape(value or "")
    return BeautifulSoup(decoded, "html.parser").get_text(" ", strip=True).casefold()


def extract_authorization_facts(text: str) -> AuthorizationFacts:
    normalized = _plain_text(text)
    for phrase in EU_CITIZENSHIP_PATTERNS:
        for match in re.finditer(re.escape(phrase), normalized):
            prefix = normalized[max(0, match.start() - 18):match.start()]
            if not re.search(r"\b(?:no|not|no need for)\s+$", prefix):
                return AuthorizationFacts("EU_CITIZENSHIP_REQUIRED", phrase)
    for phrase in NO_SPONSORSHIP_PATTERNS:
        if phrase in normalized:
            return AuthorizationFacts("NO_SPONSORSHIP", phrase)
    for phrase in EXISTING_AUTHORIZATION_PATTERNS:
        if phrase in normalized:
            return AuthorizationFacts("EXISTING_AUTH_REQUIRED", phrase)
    for phrase in SPONSORSHIP_AVAILABLE_PATTERNS:
        if phrase in normalized:
            return AuthorizationFacts("SPONSORSHIP_AVAILABLE", phrase)
    return AuthorizationFacts("UNKNOWN", None)


def match_authorization_to_profile(
    facts: AuthorizationFacts,
    profile: CandidateProfile,
    *,
    job_countries: tuple[str, ...] = (),
) -> dict[str, str]:
    if facts.signal == "EU_CITIZENSHIP_REQUIRED":
        outside_local_scope = not set(job_countries).intersection(profile.preferences.location.onsite_countries)
        excluded = profile.preferences.exclude_eu_citizenship_requirements and outside_local_scope
        return {
            "work_authorization_fit": "FAIL" if excluded else "REVIEW",
            "authorization_signal": facts.signal,
            "reason": f"Posting explicitly requires EU or EEA citizenship: '{facts.phrase}'",
        }
    if facts.signal == "SPONSORSHIP_AVAILABLE":
        return {
            "work_authorization_fit": "PASS",
            "authorization_signal": facts.signal,
            "reason": f"Employer indicates sponsorship support: '{facts.phrase}'",
        }

    authorized_countries = {
        authorization.country
        for authorization in profile.evidence.work_authorizations
        if authorization.status in AUTHORIZED_STATUSES
    }
    is_authorized = bool(authorized_countries & set(job_countries))

    if facts.signal in {"NO_SPONSORSHIP", "EXISTING_AUTH_REQUIRED"}:
        if is_authorized:
            return {
                "work_authorization_fit": "PASS",
                "authorization_signal": facts.signal,
                "reason": "Candidate already has authorization for the job country",
            }
        if facts.signal == "NO_SPONSORSHIP":
            reason = f"Employer states no sponsorship: '{facts.phrase}'"
        else:
            reason = f"Existing work authorization required: '{facts.phrase}'"
        sponsorship_required_countries = {
            item.country for item in profile.evidence.work_authorizations
            if item.status == "requires_sponsorship"
        }
        job_country_set = set(job_countries)
        needs_sponsorship_in_job = bool(job_country_set) and (
            job_country_set <= sponsorship_required_countries
        )
        fit = "FAIL" if needs_sponsorship_in_job else "REVIEW"
        # Build country-aware reason
        if needs_sponsorship_in_job:
            missing_countries = [c for c in job_countries if c in sponsorship_required_countries]
            country_s = 's' if len(missing_countries) > 1 else ''
            reason = f"{reason} Sponsorship required for country{country_s}: {', '.join(missing_countries)}"
        else:
            reason = reason
        return {
            "work_authorization_fit": fit,
            "authorization_signal": facts.signal,
            "reason": reason,
        }

    return {
        "work_authorization_fit": "UNKNOWN",
        "authorization_signal": "UNKNOWN",
        "reason": "No explicit work authorization or sponsorship information found",
    }
