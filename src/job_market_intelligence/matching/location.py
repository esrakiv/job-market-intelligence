"""Normalize job-location facts and compare them with a candidate profile."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Mapping
from bs4 import BeautifulSoup

from job_market_intelligence.profiles.schema import CandidateProfile


DEFAULT_COUNTRY_ALIASES = {
    "DK": ("denmark", "danmark"),
    "DE": ("germany", "deutschland"),
    "NL": ("netherlands", "holland"),
    "BE": ("belgium",),
    "TR": ("turkey", "türkiye", "turkiye"),
    "FR": ("france",),
    "SE": ("sweden",),
    "NO": ("norway",),
    "FI": ("finland",),
    "CH": ("switzerland",),
    "GB": ("united kingdom", "uk", "england"),
    "PL": ("poland", "polska"),
    "PT": ("portugal",),
    "ES": ("spain", "españa"),
}

DEFAULT_CITY_COUNTRIES = {
    "copenhagen": "DK",
    "københavn": "DK",
    "kobenhavn": "DK",
    "aarhus": "DK",
    "odense": "DK",
    "aalborg": "DK",
    "birkerød": "DK",
    "birkerod": "DK",
    "berlin": "DE",
    "hamburg": "DE",
    "munich": "DE",
    "münchen": "DE",
    "cologne": "DE",
    "köln": "DE",
    "frankfurt": "DE",
    "stuttgart": "DE",
    "düsseldorf": "DE",
    "amsterdam": "NL",
    "rotterdam": "NL",
    "utrecht": "NL",
    "eindhoven": "NL",
    "the hague": "NL",
    "den haag": "NL",
    "brussels": "BE",
    "bruxelles": "BE",
    "antwerp": "BE",
    "antwerpen": "BE",
    "ghent": "BE",
    "gent": "BE",
    "leuven": "BE",
    "istanbul": "TR",
    "pendik": "TR",
    "avcılar": "TR",
    "avcilar": "TR",
}

DEFAULT_SOURCE_COUNTRIES = {"jobindex": "DK"}


@dataclass(frozen=True)
class LocationFacts:
    normalized_text: str
    countries: tuple[str, ...]
    cities: tuple[str, ...]
    remote_scopes: tuple[str, ...]
    unknown: bool
    work_model: str = "UNKNOWN"


def normalize_location_text(value: str) -> str:
    repaired = unicodedata.normalize("NFKD", value or "")
    repaired = "".join(character for character in repaired if not unicodedata.combining(character))
    repaired = repaired.casefold().replace("ı", "i")
    repaired = re.sub(r"\s*[-–—]\s*", " ", repaired)
    return re.sub(r"\s+", " ", repaired).strip()


def _contains_term(text: str, term: str) -> bool:
    normalized_term = normalize_location_text(term)
    if not normalized_term:
        return False
    return bool(
        re.search(rf"(?<!\w){re.escape(normalized_term)}(?!\w)", text)
    )


def extract_location_facts(
    job: dict,
    *,
    country_aliases: Mapping[str, tuple[str, ...]] = DEFAULT_COUNTRY_ALIASES,
    city_countries: Mapping[str, str] = DEFAULT_CITY_COUNTRIES,
    source_countries: Mapping[str, str] = DEFAULT_SOURCE_COUNTRIES,
) -> LocationFacts:
    geo = normalize_location_text(job.get("jobGeo") or "")
    country_text = normalize_location_text(job.get("jobCountry") or "")
    combined = " ".join(part for part in (geo, country_text) if part)

    countries = set()
    for country_code, aliases in country_aliases.items():
        if any(_contains_term(combined, alias) for alias in aliases):
            countries.add(country_code.upper())
        if country_text and _contains_term(country_text, country_code):
            countries.add(country_code.upper())

    cities = set()
    for city, country_code in city_countries.items():
        if _contains_term(combined, city):
            cities.add(normalize_location_text(city))
            countries.add(country_code.upper())

    remote_scopes = set()
    body = normalize_location_text(BeautifulSoup(job.get("jobDescription") or "", "html.parser").get_text(" ", strip=True))
    remote_claim = re.search(
        r"#li remote\b|\bremote first\b|\bremote work environment\b|"
        r"\b(?:this (?:role|position) is (?:fully )?remote|work remotely from|distributed working within)\b",
        body,
    )
    is_remote = bool(job.get("remote")) or _contains_term(combined, "remote") or bool(remote_claim)
    if any(_contains_term(combined, term) for term in ("worldwide", "global", "anywhere")):
        remote_scopes.add("worldwide")
        is_remote = True
    if _contains_term(combined, "emea"):
        is_remote = True
    explicit_remote_countries = {
        code for code, aliases in country_aliases.items()
        if any(re.search(
            rf"\b(?:location remote|work remotely from|distributed working within|must be based in)\s+{re.escape(normalize_location_text(alias))}\b",
            body,
        ) for alias in aliases)
    }
    if is_remote:
        if _contains_term(combined, "europe"):
            remote_scopes.add("europe")
        if _contains_term(combined, "european union") or _contains_term(combined, "eu"):
            remote_scopes.add("eu")
        if _contains_term(combined, "eea"):
            remote_scopes.add("eea")
        if _contains_term(combined, "emea"):
            remote_scopes.add("emea")
        for country_code, aliases in country_aliases.items():
            if any(_contains_term(combined, alias) for alias in aliases):
                remote_scopes.add(f"country:{country_code.casefold()}")
        if not remote_scopes:
            remote_scopes.add("remote")
        if explicit_remote_countries:
            remote_scopes = {f"country:{code.casefold()}" for code in explicit_remote_countries}

    source = str(job.get("source") or "").casefold()
    if not countries and source in source_countries:
        countries.add(source_countries[source].upper())

    unknown = not combined or combined in {"unknown", "remote", "homeoffice"}
    work_model = "REMOTE" if is_remote else "UNKNOWN"
    if not is_remote and re.search(r"\b(?:hybrid working|hybrid work model|this (?:role|position) is hybrid)\b", body):
        work_model = "HYBRID"
    elif not is_remote and re.search(r"\bthis (?:role|position) is (?:on site|office based)\b", body):
        work_model = "ONSITE"
    return LocationFacts(
        normalized_text=combined,
        countries=tuple(sorted(countries)),
        cities=tuple(sorted(cities)),
        remote_scopes=tuple(sorted(remote_scopes)),
        unknown=unknown,
        work_model=work_model,
    )


def match_location_to_profile(
    facts: LocationFacts,
    profile: CandidateProfile,
) -> str:
    preferences = profile.preferences.location

    if any(
        _contains_term(facts.normalized_text, term)
        for term in preferences.excluded_terms
    ):
        return "SKIP"

    if facts.unknown:
        return "REVIEW"

    accepted_remote = set(preferences.accepted_remote_scopes)
    review_remote = set(preferences.review_remote_scopes)
    job_remote = set(facts.remote_scopes)
    if job_remote:
        if "remote" in job_remote:
            return "REVIEW"
        if job_remote & accepted_remote:
            return "APPLY"
        if job_remote & review_remote:
            return "REVIEW"

    accepted_cities = {
        normalize_location_text(city) for city in preferences.onsite_cities
    }
    if set(facts.cities) & accepted_cities or any(
        _contains_term(facts.normalized_text, city)
        for city in accepted_cities
    ):
        return "APPLY"

    countries = set(facts.countries)
    if countries & set(preferences.onsite_countries):
        return "APPLY"
    if countries & set(preferences.relocation_countries):
        return "REVIEW"
    if not countries and any(_contains_term(facts.normalized_text, region) for region in ("europe", "eu", "eea")):
        return "REVIEW"
    return "SKIP"
