"""Translate candidate preferences into deterministic source requests."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from job_market_intelligence.configuration import discover_config_directory
from job_market_intelligence.profiles.schema import CandidateProfile
from job_market_intelligence.search.models import (
    SearchPlan,
    SearchRequest,
    SourceSearchPlan,
)


SUPPORTED_QUERY_MODES = {"server_query", "download_then_filter"}


class SearchPlanError(ValueError):
    """Raised when a profile cannot be translated into a safe search plan."""


def _load_json(path: str | Path, label: str) -> dict[str, Any]:
    resolved_path = Path(path)
    try:
        with resolved_path.open(encoding="utf-8") as file:
            value = json.load(file)
    except FileNotFoundError as error:
        raise SearchPlanError(f"{label} not found: {resolved_path}") from error
    except json.JSONDecodeError as error:
        raise SearchPlanError(
            f"{label} contains invalid JSON at {resolved_path}: {error}"
        ) from error

    if not isinstance(value, dict):
        raise SearchPlanError(f"{label} must contain a JSON object")
    if value.get("schema_version") != 1:
        raise SearchPlanError(f"{label} must use schema_version 1")
    return value


def load_role_taxonomy(
    role_taxonomy_path: str | Path | None = None,
) -> dict[str, tuple[str, ...]]:
    path = (
        Path(role_taxonomy_path)
        if role_taxonomy_path is not None
        else discover_config_directory() / "role_taxonomy.json"
    )
    taxonomy = _load_json(path, "Role taxonomy")
    families = taxonomy.get("families")
    if not isinstance(families, dict) or not families:
        raise SearchPlanError("Role taxonomy must define non-empty families")

    result = {}
    for family, family_config in families.items():
        if not isinstance(family_config, dict):
            raise SearchPlanError(
                f"Role taxonomy family {family} must be an object"
            )
        aliases = family_config.get("title_aliases")
        if not isinstance(aliases, list) or not aliases:
            raise SearchPlanError(
                f"Role taxonomy family {family} must define title_aliases"
            )
        if not all(isinstance(alias, str) and alias.strip() for alias in aliases):
            raise SearchPlanError(
                f"Role taxonomy family {family} contains an invalid title alias"
            )
        result[str(family).upper()] = tuple(
            alias.strip().lower() for alias in aliases
        )
    return result


def _ordered_unique(values):
    result = []
    seen = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return tuple(result)


def _active_role_families(profile: CandidateProfile) -> frozenset[str]:
    return frozenset(
        role.id
        for role in profile.preferences.role_families
        if role.priority in {"high", "medium"}
    )


def _validate_role_families(
    profile: CandidateProfile,
    taxonomy: dict[str, Any],
) -> frozenset[str]:
    families = taxonomy.get("families")
    if not isinstance(families, dict) or not families:
        raise SearchPlanError("Role taxonomy must define non-empty families")

    profile_families = {role.id for role in profile.preferences.role_families}
    unknown = profile_families - set(families)
    if unknown:
        raise SearchPlanError(
            "Profile contains unknown role families: "
            + ", ".join(sorted(unknown))
        )

    active = _active_role_families(profile)
    if not active:
        raise SearchPlanError("Profile has no high- or medium-priority role families")
    return active


def _source_is_compatible(
    profile: CandidateProfile,
    source_config: dict[str, Any],
) -> bool:
    coverage = source_config.get("coverage", {})
    if not isinstance(coverage, dict):
        raise SearchPlanError("Source coverage must be an object")

    source_countries = {
        str(country).upper() for country in coverage.get("countries", [])
    }
    location = profile.preferences.location
    requested_countries = set(location.search_countries)
    if not requested_countries:
        requested_countries = set(location.onsite_countries) | set(
            location.relocation_countries
        )

    if source_countries & requested_countries:
        return True

    remote_map = coverage.get("remote_geo_by_country", {})
    if not isinstance(remote_map, dict):
        raise SearchPlanError("Source remote_geo_by_country must be an object")

    return any(country in remote_map for country in location.remote_from)


def _selected_source_names(
    profile: CandidateProfile,
    sources: dict[str, Any],
) -> tuple[str, ...]:
    known_sources = tuple(sources)
    requested = tuple(profile.sources.include)
    unknown = (set(requested) | set(profile.sources.exclude)) - set(known_sources)
    if unknown:
        raise SearchPlanError(
            "Profile references unknown sources: " + ", ".join(sorted(unknown))
        )

    if profile.sources.mode == "include_only":
        candidates = requested
    elif requested:
        candidates = requested
    else:
        candidates = known_sources

    excluded = set(profile.sources.exclude)
    return tuple(source for source in candidates if source not in excluded)


def _catalog_terms(
    raw_terms: Any,
    active_families: frozenset[str],
    *,
    field_name: str,
) -> tuple[str, ...]:
    if raw_terms is None:
        return ()
    if not isinstance(raw_terms, list):
        raise SearchPlanError(f"Source {field_name} must be a list")

    terms = []
    for index, item in enumerate(raw_terms):
        if not isinstance(item, dict):
            raise SearchPlanError(f"Source {field_name}[{index}] must be an object")
        family = item.get("family")
        term = item.get("term")
        if not isinstance(family, str) or not isinstance(term, str) or not term.strip():
            raise SearchPlanError(
                f"Source {field_name}[{index}] requires family and term strings"
            )
        if family in active_families:
            terms.append(term.strip().lower())
    return _ordered_unique(terms)


def _remote_geo(profile: CandidateProfile, source_config: dict[str, Any]) -> str | None:
    remote_map = source_config.get("coverage", {}).get(
        "remote_geo_by_country", {}
    )
    for country in profile.preferences.location.remote_from:
        geo = remote_map.get(country)
        if geo:
            return str(geo)
    return None


def _quote_query(term: str, source_config: dict[str, Any]) -> str:
    if source_config.get("quote_queries"):
        return f'"{term}"'
    return term


def _jobicy_requests(
    source_name: str,
    source_config: dict[str, Any],
    query_terms: tuple[str, ...],
    profile: CandidateProfile,
) -> tuple[SearchRequest, ...]:
    defaults = source_config.get("defaults", {})
    industries = defaults.get("industries", [])
    count = defaults.get("count")
    if not isinstance(industries, list) or not industries:
        raise SearchPlanError("Jobicy defaults.industries must be a non-empty list")
    if not isinstance(count, int) or count <= 0:
        raise SearchPlanError("Jobicy defaults.count must be a positive integer")

    geo = _remote_geo(profile, source_config)
    if geo is None:
        raise SearchPlanError(
            f"Source {source_name} has no remote geo for profile "
            f"{profile.profile_id}"
        )

    requests = []
    for term in query_terms:
        for industry in industries:
            if not isinstance(industry, str) or not industry.strip():
                raise SearchPlanError("Jobicy industries must be non-empty strings")
            params = (
                ("count", count),
                ("geo", geo),
                ("tag", term),
                ("industry", industry),
            )
            requests.append(
                SearchRequest(
                    source=source_name,
                    label=f"{term} | {industry}",
                    query=term,
                    params=params,
                )
            )
    return tuple(requests)


def _jobindex_requests(
    source_name: str,
    source_config: dict[str, Any],
    query_terms: tuple[str, ...],
    profile: CandidateProfile,
) -> tuple[SearchRequest, ...]:
    requests = []
    for term in query_terms:
        query = _quote_query(term, source_config)
        requests.append(
            SearchRequest(
                source=source_name,
                label=term,
                query=query,
                params=(
                    ("q", query),
                    ("jobage", profile.preferences.max_age_days),
                ),
            )
        )
    return tuple(requests)


def _turkish_route_slug(value: str) -> str:
    translation = str.maketrans(
        {
            "ç": "c",
            "ğ": "g",
            "ı": "i",
            "ö": "o",
            "ş": "s",
            "ü": "u",
        }
    )
    normalized = unicodedata.normalize("NFKC", value.casefold()).translate(
        translation
    )
    normalized = re.sub(r"[^a-z0-9]+", "+", normalized).strip("+")
    if not normalized:
        raise SearchPlanError("Kariyer.net query cannot produce an empty route")
    return normalized


def _kariyernet_requests(
    source_name: str,
    source_config: dict[str, Any],
    query_terms: tuple[str, ...],
    remote_query_terms: tuple[str, ...],
) -> tuple[SearchRequest, ...]:
    defaults = source_config.get("defaults", {})
    base_url = defaults.get(
        "base_url",
        "https://www.kariyer.net/is-ilanlari",
    )
    location_slug = defaults.get("location_slug", "istanbul")
    max_pages = defaults.get("max_pages", 1)
    if not isinstance(base_url, str) or not base_url.startswith("https://"):
        raise SearchPlanError("Kariyer.net defaults.base_url must be HTTPS")
    if not isinstance(location_slug, str) or not location_slug.strip():
        raise SearchPlanError(
            "Kariyer.net defaults.location_slug must be a non-empty string"
        )
    if not isinstance(max_pages, int) or max_pages <= 0:
        raise SearchPlanError(
            "Kariyer.net defaults.max_pages must be a positive integer"
        )

    requests = []
    for term in query_terms:
        term_slug = _turkish_route_slug(term)
        url = f"{base_url.rstrip('/')}/{location_slug}-{term_slug}"
        requests.append(
            SearchRequest(
                source=source_name,
                label=f"{term} | {location_slug}",
                query=term,
                params=(("url", url), ("max_pages", max_pages)),
            )
        )
    for term in remote_query_terms:
        term_slug = _turkish_route_slug(term)
        url = f"{base_url.rstrip('/')}/{term_slug}"
        requests.append(
            SearchRequest(
                source=source_name,
                label=f"{term} | remote Turkey",
                query=term,
                params=(
                    ("url", url),
                    ("max_pages", max_pages),
                    ("remote_only", True),
                ),
            )
        )
    return tuple(requests)


def _careerjet_requests(
    source_name: str,
    source_config: dict[str, Any],
    query_terms: tuple[str, ...],
) -> tuple[SearchRequest, ...]:
    defaults = source_config.get("defaults", {})
    locale_code = defaults.get("locale_code", "tr_TR")
    location = defaults.get("location", "İstanbul")
    work_hours = defaults.get("work_hours", "f")
    sort = defaults.get("sort", "date")
    page = defaults.get("page", 1)
    page_size = defaults.get("page_size", 100)
    request_limit = defaults.get("request_limit", 5)

    if not isinstance(locale_code, str) or not locale_code.strip():
        raise SearchPlanError(
            "CareerJet defaults.locale_code must be a non-empty string"
        )
    if not isinstance(location, str) or not location.strip():
        raise SearchPlanError(
            "CareerJet defaults.location must be a non-empty string"
        )
    if work_hours not in {"f", "p"}:
        raise SearchPlanError("CareerJet defaults.work_hours must be f or p")
    if sort not in {"relevance", "date", "salary"}:
        raise SearchPlanError(
            "CareerJet defaults.sort must be relevance, date, or salary"
        )
    if not isinstance(page, int) or not 1 <= page <= 10:
        raise SearchPlanError("CareerJet defaults.page must be between 1 and 10")
    if not isinstance(page_size, int) or not 1 <= page_size <= 100:
        raise SearchPlanError(
            "CareerJet defaults.page_size must be between 1 and 100"
        )
    if not isinstance(request_limit, int) or request_limit <= 0:
        raise SearchPlanError(
            "CareerJet defaults.request_limit must be a positive integer"
        )
    if len(query_terms) > request_limit:
        raise SearchPlanError(
            f"CareerJet query count {len(query_terms)} exceeds the configured "
            f"request limit {request_limit}"
        )

    return tuple(
        SearchRequest(
            source=source_name,
            label=f"{term} | {location}",
            query=term,
            params=(
                ("locale_code", locale_code),
                ("keywords", term),
                ("location", location),
                ("work_hours", work_hours),
                ("sort", sort),
                ("page", page),
                ("page_size", page_size),
            ),
        )
        for term in query_terms
    )


def _build_source_plan(
    source_name: str,
    source_config: dict[str, Any],
    profile: CandidateProfile,
    active_families: frozenset[str],
) -> SourceSearchPlan | None:
    query_mode = source_config.get("query_mode")
    if query_mode not in SUPPORTED_QUERY_MODES:
        raise SearchPlanError(
            f"Source {source_name} has unsupported query_mode: {query_mode}"
        )

    query_terms = list(
        _catalog_terms(
            source_config.get("queries"),
            active_families,
            field_name="queries",
        )
    )
    title_terms = list(
        _catalog_terms(
            source_config.get("title_terms"),
            active_families,
            field_name="title_terms",
        )
    )

    if source_config.get("supports_arbitrary_titles"):
        if query_mode == "server_query":
            query_terms.extend(profile.preferences.include_titles)
        else:
            title_terms.extend(profile.preferences.include_titles)

    query_terms = _ordered_unique(query_terms)
    title_terms = _ordered_unique(title_terms)

    if source_name == "jobicy":
        requests = _jobicy_requests(
            source_name,
            source_config,
            query_terms,
            profile,
        )
    elif source_name == "jobindex":
        requests = _jobindex_requests(
            source_name,
            source_config,
            query_terms,
            profile,
        )
    elif source_name == "kariyernet":
        remote_query_terms = _catalog_terms(
            source_config.get("remote_queries"),
            active_families,
            field_name="remote_queries",
        )
        requests = _kariyernet_requests(
            source_name,
            source_config,
            query_terms,
            remote_query_terms,
        )
    elif source_name == "careerjet":
        requests = _careerjet_requests(
            source_name,
            source_config,
            query_terms,
        )
    elif query_mode == "download_then_filter":
        requests = ()
    else:
        raise SearchPlanError(
            f"No request builder is implemented for source {source_name}"
        )

    if not requests and not title_terms:
        return None

    return SourceSearchPlan(
        source=source_name,
        requests=requests,
        title_post_filter_terms=title_terms,
        title_exclude_terms=profile.preferences.exclude_titles,
        employment_types=profile.preferences.employment_types,
        max_age_days=profile.preferences.max_age_days,
    )


def build_search_plan(
    profile: CandidateProfile,
    *,
    role_taxonomy_path: str | Path | None = None,
    source_catalog_path: str | Path | None = None,
) -> SearchPlan:
    config_directory = discover_config_directory()
    role_taxonomy_path = (
        Path(role_taxonomy_path)
        if role_taxonomy_path is not None
        else config_directory / "role_taxonomy.json"
    )
    source_catalog_path = (
        Path(source_catalog_path)
        if source_catalog_path is not None
        else config_directory / "source_catalog.json"
    )
    taxonomy = _load_json(role_taxonomy_path, "Role taxonomy")
    catalog = _load_json(source_catalog_path, "Source catalog")
    sources = catalog.get("sources")
    if not isinstance(sources, dict) or not sources:
        raise SearchPlanError("Source catalog must define non-empty sources")

    active_families = _validate_role_families(profile, taxonomy)
    selected_sources = _selected_source_names(profile, sources)
    source_plans = []

    for source_name in selected_sources:
        source_config = sources[source_name]
        if not isinstance(source_config, dict):
            raise SearchPlanError(f"Source {source_name} configuration must be an object")

        compatible = _source_is_compatible(profile, source_config)
        if not compatible:
            if profile.sources.mode == "include_only":
                raise SearchPlanError(
                    f"Source {source_name} is incompatible with profile "
                    f"{profile.profile_id} location preferences"
                )
            continue

        source_plan = _build_source_plan(
            source_name,
            source_config,
            profile,
            active_families,
        )
        if source_plan is None:
            if profile.sources.mode == "include_only":
                raise SearchPlanError(
                    f"Source {source_name} has no queries for profile "
                    f"{profile.profile_id} target roles"
                )
            continue
        source_plans.append(source_plan)

    if not source_plans:
        raise SearchPlanError(
            f"No compatible source plan could be built for {profile.profile_id}"
        )

    return SearchPlan(profile_id=profile.profile_id, sources=tuple(source_plans))
