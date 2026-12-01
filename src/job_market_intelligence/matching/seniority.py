"""Extract job seniority facts before comparing them with a profile."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape

from bs4 import BeautifulSoup

from job_market_intelligence.profiles.schema import (
    CandidateProfile,
    SeniorityLevelPreferences,
)
from job_market_intelligence.matching.text import normalize_matching_text


LEVEL_RANK = {
    "intern": 0,
    "entry": 1,
    "junior": 1,
    "mid": 2,
    "senior": 3,
    "lead": 4,
    "principal": 5,
}


@dataclass(frozen=True)
class SeniorityFacts:
    level: str
    minimum_years: int | None
    maximum_years: int | None
    evidence_source: str
    conflict: bool = False
    force_review: bool = False


@dataclass(frozen=True)
class _ExperienceFacts:
    level: str
    minimum_years: int | None
    maximum_years: int | None
    conflict: bool


def _plain_text(value: str) -> str:
    decoded = unescape(value or "")
    plain_text = BeautifulSoup(decoded, "html.parser").get_text(" ", strip=True)
    return normalize_matching_text(plain_text)


def _has_candidate_experience_context(text: str, match: re.Match[str]) -> bool:
    window = text[max(0, match.start() - 80) : match.end() + 100]
    if re.search(
        r"\b(?:founded|company has|we have been|operating for|in business for)\b",
        window,
    ):
        return False
    return bool(
        re.search(
            r"\b(?:experience|experienced|professional|commercial|hands-on|"
            r"working|worked|building|developing|engineering|deneyim|"
            r"deneyimli|tecrübe|tecrube|tecrübeli|tecrubeli)\b",
            window,
        )
    )


def _level_for_minimum_years(minimum_years: int) -> str:
    if minimum_years <= 2:
        return "junior"
    if minimum_years <= 4:
        return "mid"
    return "senior"


def _extract_experience_facts(text: str) -> _ExperienceFacts | None:
    signals: list[tuple[str, int, int | None]] = []

    range_pattern = re.compile(
        r"\b(\d{1,2})\s*(?:-|–|—|to|ila)\s*(\d{1,2})\s*"
        r"(?:years?|yrs?|yıl|yil)\b"
    )
    for match in range_pattern.finditer(text):
        if not _has_candidate_experience_context(text, match):
            continue
        minimum = int(match.group(1))
        maximum = int(match.group(2))
        if maximum < minimum:
            continue
        if maximum <= 3:
            level = "junior"
        elif minimum >= 5:
            level = "senior"
        else:
            level = "mid"
        signals.append((level, minimum, maximum))

    minimum_pattern = re.compile(
        r"\b(?:at least|minimum(?: of)?|more than|over|en az)\s*"
        r"(\d{1,2})\s*(?:\+\s*)?(?:years?|yrs?|yıl|yil)\b"
    )
    for match in minimum_pattern.finditer(text):
        if _has_candidate_experience_context(text, match):
            minimum = int(match.group(1))
            signals.append((_level_for_minimum_years(minimum), minimum, None))

    more_than_pattern = re.compile(
        r"\b(\d{1,2})\s*(?:yıl|yil)(?:dan|den)\s+fazla\b"
    )
    for match in more_than_pattern.finditer(text):
        if _has_candidate_experience_context(text, match):
            minimum = int(match.group(1))
            signals.append((_level_for_minimum_years(minimum), minimum, None))

    plus_pattern = re.compile(
        r"\b(\d{1,2})\s*\+\s*(?:years?|yrs?|yıl|yil)\b"
    )
    for match in plus_pattern.finditer(text):
        if _has_candidate_experience_context(text, match):
            minimum = int(match.group(1))
            signals.append((_level_for_minimum_years(minimum), minimum, None))

    exact_pattern = re.compile(
        r"(?<![\d-])(\d{1,2})\s*(?:years?|yrs?|yıl|yil|yıllık|yillik)\s+"
        r"(?:of\s+)?(?:relevant\s+|professional\s+|hands-on\s+|ilgili\s+)?"
        r"(?:experience|deneyim|tecrübe|tecrube)\b"
    )
    for match in exact_pattern.finditer(text):
        minimum = int(match.group(1))
        signals.append((_level_for_minimum_years(minimum), minimum, minimum))

    if not signals:
        return None

    levels = {signal[0] for signal in signals}
    minimum_years = max(signal[1] for signal in signals)
    finite_maximums = [signal[2] for signal in signals if signal[2] is not None]
    maximum_years = max(finite_maximums) if finite_maximums else None
    selected_level = max(levels, key=lambda level: LEVEL_RANK[level])
    return _ExperienceFacts(
        level=selected_level,
        minimum_years=minimum_years,
        maximum_years=maximum_years,
        conflict=len(levels) > 1,
    )


def _title_level(title: str) -> str | None:
    if "junior" in title or re.search(
        r"\b(?:uzman yardımcısı|uzman yardimcisi)\b",
        title,
    ):
        return "junior"
    if re.search(
        r"\b(?:intern|internship|working student|werkstudent|stajyer|staj)\b",
        title,
    ):
        return "intern"
    if re.search(
        r"\b(?:entry|graduate|trainee|yeni mezun|başlangıç|baslangic)\b",
        title,
    ):
        return "entry"
    if "principal" in title:
        return "principal"
    if "staff" in title or "lead" in title or "lider" in title:
        return "lead"
    if any(
        term in title
        for term in (
            "senior",
            "experienced",
            "kıdemli",
            "kidemli",
            "deneyimli",
            "tecrübeli",
            "tecrubeli",
        )
    ):
        return "senior"
    if re.search(
        r"\b(?:midweight|mid-level|mid level|orta seviye)\b",
        title,
    ):
        return "mid"
    return None


def extract_seniority_facts(
    job: dict,
    *,
    description_text: str | None = None,
) -> SeniorityFacts:
    title = _plain_text(job.get("jobTitle") or "")
    level_text = _plain_text(job.get("jobLevel") or "")
    description = _plain_text(
        description_text
        if description_text is not None
        else (job.get("jobDescription") or job.get("jobExcerpt") or "")
    )

    explicit_level = _title_level(title) or _title_level(level_text)
    experience = _extract_experience_facts(description)

    if explicit_level:
        conflict = bool(experience and experience.conflict)
        if experience:
            rank_gap = abs(LEVEL_RANK[explicit_level] - LEVEL_RANK[experience.level])
            conflict = conflict or rank_gap >= 2
        return SeniorityFacts(
            level=explicit_level,
            minimum_years=(experience.minimum_years if experience else None),
            maximum_years=(experience.maximum_years if experience else None),
            evidence_source="title",
            conflict=conflict,
        )

    if re.search(
        r"\b(?:step up|grow|progress)\s+(?:in)?to\s+(?:a\s+)?senior\b",
        description,
    ):
        return SeniorityFacts(
            level="mid",
            minimum_years=(experience.minimum_years if experience else None),
            maximum_years=(experience.maximum_years if experience else None),
            evidence_source="progression",
            conflict=bool(experience and experience.conflict),
            force_review=True,
        )

    experienced_role_patterns = [
        r"\b(?:looking|searching|seeking|hiring)\s+(?:for\s+)?"
        r"(?:an?\s+)?experienced\s+"
        r"(?:data|analytics|platform|business intelligence)\s+"
        r"(?:engineer|architect)\b",
        r"\b(?:you(?:'re| are)|as)\s+an?\s+experienced\s+"
        r"(?:data|analytics|platform|business intelligence)\s+"
        r"(?:engineer|architect)\b",
        r"\berfaren\s+(?:data|analytics|platform)\s+"
        r"(?:engineer|arkitekt)\b",
    ]
    if any(re.search(pattern, description) for pattern in experienced_role_patterns):
        return SeniorityFacts(
            level="senior",
            minimum_years=(experience.minimum_years if experience else None),
            maximum_years=(experience.maximum_years if experience else None),
            evidence_source="description",
            conflict=bool(experience and experience.conflict),
        )

    if experience:
        return SeniorityFacts(
            level=experience.level,
            minimum_years=experience.minimum_years,
            maximum_years=experience.maximum_years,
            evidence_source="experience",
            conflict=experience.conflict,
        )

    return SeniorityFacts(
        level="unknown",
        minimum_years=None,
        maximum_years=None,
        evidence_source="unknown",
    )


def _match_level(level: str, preferences: SeniorityLevelPreferences) -> str:
    if level in preferences.rejected:
        return "LOW"
    if level in preferences.accepted:
        return "HIGH"
    if level in preferences.review:
        return "STRETCH" if level == "principal" else "MEDIUM"
    return "UNKNOWN"


def match_seniority_to_profile(
    facts: SeniorityFacts,
    profile: CandidateProfile,
) -> str:
    if facts.conflict or facts.force_review:
        return "MEDIUM"
    if facts.level == "unknown":
        policy = profile.preferences.seniority.unknown_policy
        if policy == "reject":
            return "LOW"
        if policy == "review":
            return "MEDIUM"
        return "UNKNOWN"

    preferences = profile.preferences.seniority
    if facts.evidence_source == "experience":
        return _match_level(facts.level, preferences.experience)
    return _match_level(facts.level, preferences)
