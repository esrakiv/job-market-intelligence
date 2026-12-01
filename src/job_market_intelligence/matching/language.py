"""Extract explicit language evidence and compare it with a profile."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape
from typing import Mapping

from bs4 import BeautifulSoup

from job_market_intelligence.profiles.schema import CandidateProfile
from job_market_intelligence.matching.text import normalize_matching_text


DEFAULT_LANGUAGE_ALIASES = {
    "en": ("english", "ingilizce"),
    "tr": ("turkish", "türkçe", "turkce"),
    "da": ("danish", "dansk", "danca"),
    "nl": ("dutch", "flemish", "nederlands", "flemenkçe", "hollandaca"),
    "de": ("german", "deutsch", "almanca"),
    "fr": ("french", "français", "francais", "fransızca", "fransizca"),
    "pl": ("polish", "język polski"),
    "es": ("spanish", "español"),
    "pt": ("portuguese", "português"),
    "it": ("italian", "italiano"),
    "sv": ("swedish", "svenska"),
    "no": ("norwegian", "norsk"),
}
LANGUAGE_NAMES = {
    "en": "english",
    "tr": "turkish",
    "da": "danish",
    "nl": "dutch",
    "de": "german",
    "fr": "french",
    "pl": "polish",
    "es": "spanish",
    "pt": "portuguese",
    "it": "italian",
    "sv": "swedish",
    "no": "norwegian",
    "other": "other",
}
POSTING_LANGUAGE_CODES = {
    "english": "en",
    "turkish": "tr",
    "danish": "da",
    "dutch": "nl",
    "flemish": "nl",
    "german": "de",
    "french": "fr",
    "unknown": "unknown",
    "other": "other",
}
JOB_READY_LANGUAGE_LEVELS = {
    "b2",
    "c1",
    "c2",
    "upper_intermediate",
    "professional",
    "fluent",
    "native",
}


@dataclass(frozen=True)
class LanguageFacts:
    posting_language: str
    required: tuple[str, ...]
    preferred: tuple[str, ...]
    not_required: tuple[str, ...]


def _plain_text(value: str) -> str:
    decoded = unescape(value or "")
    plain_text = BeautifulSoup(decoded, "html.parser").get_text(" ", strip=True)
    return normalize_matching_text(plain_text)


def normalize_posting_language(value: str | None) -> str:
    normalized = str(value or "unknown").casefold()
    return POSTING_LANGUAGE_CODES.get(normalized, normalized if len(normalized) == 2 else "other")


def extract_language_facts(
    text: str,
    *,
    posting_language: str | None = None,
    aliases: Mapping[str, tuple[str, ...]] = DEFAULT_LANGUAGE_ALIASES,
) -> LanguageFacts:
    normalized_text = _plain_text(text)
    required = set()
    preferred = set()
    not_required = set()

    for code, language_aliases in aliases.items():
        for language in language_aliases:
            escaped = re.escape(normalize_matching_text(language))
            english_alternative_patterns = [
                rf"\b{escaped}\b\s+or\s+english\b",
                rf"\benglish\b\s+or\s+{escaped}\b",
                rf"\b{escaped}\b\s+(?:veya|ya da)\s+(?:ingilizce|english)\b",
                rf"\b(?:ingilizce|english)\b\s+(?:veya|ya da)\s+{escaped}\b",
            ]
            not_required_patterns = [
                rf"\b{escaped}\b.{{0,30}}(?:is\s+not|isn't|isn’t|not)\s+"
                rf"(?:required|mandatory|essential|needed|necessary|a\s+requirement)\b",
                rf"\b(?:no|without)\s+{escaped}\b.{{0,20}}"
                rf"\b(?:required|requirement|needed|necessary)\b",
                rf"\b(?:do\s+not|don't|don’t)\s+(?:need|require)\s+"
                rf"(?:to\s+(?:speak|know|understand)\s+)?{escaped}\b",
                rf"\b{escaped}\b.{{0,30}}(?:zorunlu\s+değildir|zorunlu\s+degildir|"
                rf"şart\s+değil|sart\s+degil|gerekmiyor|aranmıyor|aranmiyor)\b",
            ]
            required_patterns = [
                rf"\b{escaped}\b.{{0,40}}\b(required|mandatory|essential)\b",
                rf"\b(required|mandatory|essential)\b.{{0,40}}\b{escaped}\b",
                rf"\b(fluent|fluency|native)\b.{{0,30}}\b{escaped}\b",
                rf"\bmust\b.{{0,30}}\b(speak|know|understand)\b.{{0,30}}\b{escaped}\b",
                rf"\b{escaped}\b.{{0,30}}(?:zorunlu|şarttır|sarttir|şart|sart)\b",
                rf"\b(?:akıcı|akici|iyi\s+derecede)\b.{{0,30}}\b{escaped}\b",
            ]
            preferred_patterns = [
                rf"\b{escaped}\b.{{0,40}}\b(preferred|advantage|plus|beneficial)\b",
                rf"\b(preferred|advantage|plus|beneficial)\b.{{0,40}}\b{escaped}\b",
                rf"\bnice to have\b.{{0,40}}\b{escaped}\b",
                rf"\b{escaped}\b.{{0,40}}(?:tercih\s+sebebidir|tercih\s+nedenidir|"
                rf"avantajdır|avantajdir)\b",
                rf"\btercihen\b.{{0,30}}\b{escaped}\b",
            ]
            explicit_preference = (
                rf"\b{escaped}\b\s+(?:is\s+)?(?:a\s+plus|preferred|an\s+advantage)\b"
            )
            requirement_text = re.sub(explicit_preference, " ", normalized_text)
            if code == "da":
                required_patterns.extend((
                    rf"\bdet er et krav,?\s+at du (?:taler|skriver)\s+(?:flydende\s+)?{escaped}\b",
                    rf"\b(?:skriver og taler|taler og skriver)\s+flydende\s+{escaped}\b",
                ))
                danish_preference = (
                    rf"\b{escaped}\b\s+er\s+(?:en fordel|et plus)\b"
                    rf"|\b(?:en fordel|et plus),?\s+hvis du\s+"
                    rf"(?:(?:skriver|taler) og )?(?:skriver|taler)\s+"
                    rf"(?:flydende\s+)?{escaped}\b"
                )
                preferred_patterns.append(danish_preference)
                requirement_text = re.sub(danish_preference, " ", requirement_text)
                english_alternative_patterns.extend((
                    rf"\b{escaped}\b\s+eller\s+engelsk\b",
                    rf"\bengelsk\b\s+eller\s+{escaped}\b",
                ))
            has_english_alternative = any(
                re.search(pattern, normalized_text)
                for pattern in english_alternative_patterns
            )
            is_not_required = any(
                re.search(pattern, normalized_text)
                for pattern in not_required_patterns
            )
            if is_not_required:
                not_required.add(code)
            if (
                not has_english_alternative
                and not is_not_required
                and any(
                    re.search(pattern, requirement_text)
                    for pattern in required_patterns
                )
            ):
                required.add(code)
            elif any(
                re.search(pattern, normalized_text)
                for pattern in preferred_patterns
            ):
                preferred.add(code)
    german_english_minimum = (
        r"\bdeutsch\s*[-‐‑–]\s*und\s+englischkenntnisse"
        r"\s*\(\s*(?:jeweils\s+)?(?:mind\.?|mindestens)\s*[abc][12]\s*\)"
    )
    if re.search(german_english_minimum, normalized_text):
        required.update(("de", "en"))
    return LanguageFacts(
        posting_language=normalize_posting_language(posting_language),
        required=tuple(sorted(required)),
        preferred=tuple(sorted(preferred)),
        not_required=tuple(sorted(not_required)),
    )


def _language_names(codes: set[str] | tuple[str, ...]) -> str:
    return ", ".join(LANGUAGE_NAMES.get(code, code) for code in sorted(codes))


def match_language_to_profile(
    facts: LanguageFacts,
    profile: CandidateProfile,
) -> dict:
    policy = profile.preferences.posting_languages
    candidate_languages = {
        language.code
        for language in profile.evidence.languages
        if language.level in JOB_READY_LANGUAGE_LEVELS
    }
    missing_required = set(facts.required) - candidate_languages
    result = {
        "posting_lang": facts.posting_language,
        "required_languages": list(facts.required),
        "preferred_languages": list(facts.preferred),
        "not_required_languages": list(facts.not_required),
    }

    if allowed := set(policy.allowed_required_languages):
        if disallowed := set(facts.required) - allowed:
            return {
                **result,
                "language_fit": "FAIL",
                "reason": f"Required language outside the profile: {_language_names(disallowed)}",
            }
        if facts.required:
            return {
                **result,
                "language_fit": "PASS",
                "reason": f"Required language fits the search preference: {_language_names(facts.required)}",
            }

    if missing_required:
        return {
            **result,
            "language_fit": "FAIL",
            "reason": f"Required local language: {_language_names(missing_required)}",
        }
    if facts.required:
        return {
            **result,
            "language_fit": "PASS",
            "reason": f"Candidate matches required languages: {_language_names(facts.required)}",
        }
    if facts.preferred:
        return {
            **result,
            "language_fit": "PASS",
            "reason": f"Languages are preferred but not required: {_language_names(facts.preferred)}",
        }
    if facts.not_required:
        return {
            **result,
            "language_fit": "PASS",
            "reason": f"Languages are explicitly not required: {_language_names(facts.not_required)}",
        }

    posting_language = facts.posting_language
    if posting_language in policy.review:
        # Provide clearer reason for Danish postings without explicit work language
        if posting_language == "da" and not facts.required and not facts.preferred:
            reason = f"Danish posting: work language not explicitly specified, requires review"
        else:
            reason = f"Posting language requires review: {_language_names({posting_language})}"
        return {
            **result,
            "language_fit": "REVIEW",
            "reason": reason,
        }
    if posting_language in policy.rejected or (
        posting_language not in {"unknown", *policy.accepted, *policy.review}
        and "other" in policy.rejected
    ):
        return {
            **result,
            "language_fit": "FAIL",
            "reason": f"Posting language is outside the candidate profile: {_language_names({posting_language})}",
        }
    return {
        **result,
        "language_fit": "UNKNOWN",
        "reason": "No explicit language requirement found",
    }
