"""Validated, immutable candidate-profile contract.

The profile deliberately separates evidence about a candidate from search
preferences. CV extraction may propose evidence, but it must not silently
decide what roles or locations the candidate wants.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


PROFILE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
SKILL_STATUSES = {"verified", "growth"}
ROLE_PRIORITIES = {"high", "medium", "low"}
LANGUAGE_LEVELS = {
    "a1",
    "a2",
    "b1",
    "b2",
    "c1",
    "c2",
    "beginner",
    "elementary",
    "limited",
    "intermediate",
    "conversational",
    "upper_intermediate",
    "professional",
    "fluent",
    "native",
}
SENIORITY_LEVELS = {
    "intern",
    "entry",
    "junior",
    "mid",
    "senior",
    "lead",
    "principal",
}
SOURCE_MODES = {"auto", "include_only"}
OUTPUT_MODES = {"base", "profile"}
UNKNOWN_POLICIES = {"allow", "review", "reject"}
MISSING_SECONDARY_POLICIES = {"ignore", "review", "reject"}
WORK_AUTHORIZATION_STATUSES = {
    "authorized",
    "citizen",
    "permanent",
    "requires_sponsorship",
    "unknown",
}


class ProfileValidationError(ValueError):
    """Raised when a candidate profile violates the profile contract."""


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProfileValidationError(f"{path} must be an object")
    return value


def _required_mapping(data: dict[str, Any], key: str, path: str) -> dict[str, Any]:
    if key not in data:
        raise ProfileValidationError(f"{path}.{key} is required")
    return _mapping(data[key], f"{path}.{key}")


def _string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProfileValidationError(f"{path} must be a non-empty string")
    return value.strip()


def _string_tuple(
    value: Any,
    path: str,
    *,
    normalize: str | None = None,
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ProfileValidationError(f"{path} must be a list")

    result = []
    for index, item in enumerate(value):
        item = _string(item, f"{path}[{index}]")
        if normalize == "lower":
            item = item.lower()
        elif normalize == "upper":
            item = item.upper()
        result.append(item)

    if len(result) != len(set(result)):
        raise ProfileValidationError(f"{path} contains duplicate values")

    return tuple(result)


@dataclass(frozen=True)
class SkillEvidence:
    name: str
    status: str
    provenance: tuple[str, ...]


@dataclass(frozen=True)
class LanguageEvidence:
    code: str
    level: str
    provenance: tuple[str, ...]


@dataclass(frozen=True)
class WorkAuthorization:
    country: str
    status: str


@dataclass(frozen=True)
class CandidateEvidence:
    skills: tuple[SkillEvidence, ...]
    languages: tuple[LanguageEvidence, ...]
    work_authorizations: tuple[WorkAuthorization, ...]
    experience_years: float | None

    @property
    def verified_skills(self) -> frozenset[str]:
        return frozenset(
            skill.name for skill in self.skills if skill.status == "verified"
        )

    @property
    def growth_skills(self) -> frozenset[str]:
        return frozenset(
            skill.name for skill in self.skills if skill.status == "growth"
        )


@dataclass(frozen=True)
class RolePreference:
    id: str
    priority: str


@dataclass(frozen=True)
class SeniorityLevelPreferences:
    accepted: tuple[str, ...]
    review: tuple[str, ...]
    rejected: tuple[str, ...]


@dataclass(frozen=True)
class SeniorityPreferences(SeniorityLevelPreferences):
    experience: SeniorityLevelPreferences
    unknown_policy: str


@dataclass(frozen=True)
class LocationPreferences:
    search_countries: tuple[str, ...]
    onsite_countries: tuple[str, ...]
    onsite_cities: tuple[str, ...]
    relocation_countries: tuple[str, ...]
    remote_from: tuple[str, ...]
    accepted_remote_scopes: tuple[str, ...]
    review_remote_scopes: tuple[str, ...]
    excluded_terms: tuple[str, ...]


@dataclass(frozen=True)
class PostingLanguagePreferences:
    accepted: tuple[str, ...]
    review: tuple[str, ...]
    rejected: tuple[str, ...]
    allowed_required_languages: tuple[str, ...] = ()


@dataclass(frozen=True)
class TechnicalPreferences:
    minimum_core_coverage: float
    growth_skill_weight: float
    missing_secondary_policy: str
    cv_mentions_count_as_match: bool = False
    apply_core_coverage: float | None = None

@dataclass(frozen=True)
class SearchPreferences:
    role_families: tuple[RolePreference, ...]
    include_titles: tuple[str, ...]
    exclude_titles: tuple[str, ...]
    seniority: SeniorityPreferences
    location: LocationPreferences
    posting_languages: PostingLanguagePreferences
    technical: TechnicalPreferences
    employment_types: tuple[str, ...]
    employment_unknown_policy: str
    max_age_days: int
    employment_review_types: tuple[str, ...] = ()
    exclude_eu_citizenship_requirements: bool = False


@dataclass(frozen=True)
class SourcePreferences:
    mode: str
    include: tuple[str, ...]
    exclude: tuple[str, ...]


@dataclass(frozen=True)
class OutputPreferences:
    mode: str


@dataclass(frozen=True)
class CandidateProfile:
    schema_version: int
    profile_id: str
    evidence: CandidateEvidence
    preferences: SearchPreferences
    sources: SourcePreferences
    output: OutputPreferences

    @classmethod
    def from_dict(cls, value: Any) -> CandidateProfile:
        root = _mapping(value, "profile")

        schema_version = root.get("schema_version")
        if schema_version != 1:
            raise ProfileValidationError(
                "profile.schema_version must be the supported version 1"
            )

        profile_id = _string(root.get("profile_id"), "profile.profile_id").lower()
        if not PROFILE_ID_PATTERN.fullmatch(profile_id):
            raise ProfileValidationError(
                "profile.profile_id may contain lowercase letters, numbers, "
                "underscores, and hyphens only"
            )

        evidence_data = _required_mapping(root, "evidence", "profile")
        preferences_data = _required_mapping(root, "preferences", "profile")
        sources_data = _required_mapping(root, "sources", "profile")
        output_data = _required_mapping(root, "output", "profile")

        evidence = _parse_evidence(evidence_data)
        preferences = _parse_preferences(preferences_data)
        sources = _parse_sources(sources_data)
        output = _parse_output(output_data)

        return cls(
            schema_version=schema_version,
            profile_id=profile_id,
            evidence=evidence,
            preferences=preferences,
            sources=sources,
            output=output,
        )


def _parse_evidence(data: dict[str, Any]) -> CandidateEvidence:
    raw_skills = data.get("skills", [])
    if not isinstance(raw_skills, list):
        raise ProfileValidationError("profile.evidence.skills must be a list")

    skills = []
    for index, raw_skill in enumerate(raw_skills):
        path = f"profile.evidence.skills[{index}]"
        skill = _mapping(raw_skill, path)
        name = _string(skill.get("name"), f"{path}.name").lower()
        status = _string(skill.get("status"), f"{path}.status").lower()
        if status not in SKILL_STATUSES:
            raise ProfileValidationError(
                f"{path}.status must be one of {sorted(SKILL_STATUSES)}"
            )
        provenance = _string_tuple(
            skill.get("provenance", []),
            f"{path}.provenance",
            normalize="lower",
        )
        if not provenance:
            raise ProfileValidationError(f"{path}.provenance must not be empty")
        skills.append(
            SkillEvidence(name=name, status=status, provenance=provenance)
        )

    skill_names = [skill.name for skill in skills]
    if len(skill_names) != len(set(skill_names)):
        raise ProfileValidationError(
            "profile.evidence.skills contains duplicate skill names"
        )

    raw_languages = data.get("languages", [])
    if not isinstance(raw_languages, list):
        raise ProfileValidationError("profile.evidence.languages must be a list")

    languages = []
    for index, raw_language in enumerate(raw_languages):
        path = f"profile.evidence.languages[{index}]"
        language = _mapping(raw_language, path)
        provenance = _string_tuple(
            language.get("provenance", []),
            f"{path}.provenance",
            normalize="lower",
        )
        if not provenance:
            raise ProfileValidationError(f"{path}.provenance must not be empty")
        level = _string(language.get("level"), f"{path}.level").lower()
        if level not in LANGUAGE_LEVELS:
            raise ProfileValidationError(
                f"{path}.level must be one of {sorted(LANGUAGE_LEVELS)}"
            )
        languages.append(
            LanguageEvidence(
                code=_string(language.get("code"), f"{path}.code").lower(),
                level=level,
                provenance=provenance,
            )
        )

    raw_authorizations = data.get("work_authorizations", [])
    if not isinstance(raw_authorizations, list):
        raise ProfileValidationError(
            "profile.evidence.work_authorizations must be a list"
        )

    authorizations = []
    for index, raw_authorization in enumerate(raw_authorizations):
        path = f"profile.evidence.work_authorizations[{index}]"
        authorization = _mapping(raw_authorization, path)
        status = _string(
            authorization.get("status"), f"{path}.status"
        ).lower()
        if status not in WORK_AUTHORIZATION_STATUSES:
            raise ProfileValidationError(
                f"{path}.status must be one of "
                f"{sorted(WORK_AUTHORIZATION_STATUSES)}"
            )
        authorizations.append(
            WorkAuthorization(
                country=_string(
                    authorization.get("country"), f"{path}.country"
                ).upper(),
                status=status,
            )
        )

    experience_years = data.get("experience_years")
    if experience_years is not None:
        if (
            isinstance(experience_years, bool)
            or not isinstance(experience_years, (int, float))
            or experience_years < 0
        ):
            raise ProfileValidationError(
                "profile.evidence.experience_years must be a non-negative number or null"
            )
        experience_years = float(experience_years)

    return CandidateEvidence(
        skills=tuple(skills),
        languages=tuple(languages),
        work_authorizations=tuple(authorizations),
        experience_years=experience_years,
    )


def _parse_seniority_levels(
    data: dict[str, Any],
    path: str,
) -> SeniorityLevelPreferences:
    levels = SeniorityLevelPreferences(
        accepted=_string_tuple(
            data.get("accepted", []),
            f"{path}.accepted",
            normalize="lower",
        ),
        review=_string_tuple(
            data.get("review", []),
            f"{path}.review",
            normalize="lower",
        ),
        rejected=_string_tuple(
            data.get("rejected", []),
            f"{path}.rejected",
            normalize="lower",
        ),
    )
    level_sets = (
        set(levels.accepted),
        set(levels.review),
        set(levels.rejected),
    )
    unknown_levels = set.union(*level_sets) - SENIORITY_LEVELS
    if unknown_levels:
        raise ProfileValidationError(
            f"{path} contains unsupported levels: "
            + ", ".join(sorted(unknown_levels))
        )
    if any(
        left & right
        for index, left in enumerate(level_sets)
        for right in level_sets[index + 1 :]
    ):
        raise ProfileValidationError(
            f"{path} accepted/review/rejected values must not overlap"
        )
    return levels


def _parse_preferences(data: dict[str, Any]) -> SearchPreferences:
    raw_roles = data.get("role_families", [])
    if not isinstance(raw_roles, list) or not raw_roles:
        raise ProfileValidationError(
            "profile.preferences.role_families must be a non-empty list"
        )

    roles = []
    for index, raw_role in enumerate(raw_roles):
        path = f"profile.preferences.role_families[{index}]"
        role = _mapping(raw_role, path)
        priority = _string(role.get("priority"), f"{path}.priority").lower()
        if priority not in ROLE_PRIORITIES:
            raise ProfileValidationError(
                f"{path}.priority must be one of {sorted(ROLE_PRIORITIES)}"
            )
        roles.append(
            RolePreference(
                id=_string(role.get("id"), f"{path}.id").upper(),
                priority=priority,
            )
        )

    role_ids = [role.id for role in roles]
    if len(role_ids) != len(set(role_ids)):
        raise ProfileValidationError(
            "profile.preferences.role_families contains duplicate ids"
        )

    seniority_path = "profile.preferences.seniority"
    seniority_data = _required_mapping(data, "seniority", "profile.preferences")
    title_levels = _parse_seniority_levels(seniority_data, seniority_path)
    experience_data = _required_mapping(
        seniority_data,
        "experience",
        seniority_path,
    )
    experience_levels = _parse_seniority_levels(
        experience_data,
        f"{seniority_path}.experience",
    )
    seniority = SeniorityPreferences(
        accepted=title_levels.accepted,
        review=title_levels.review,
        rejected=title_levels.rejected,
        experience=experience_levels,
        unknown_policy=_unknown_policy(
            seniority_data.get("unknown_policy"),
            f"{seniority_path}.unknown_policy",
        ),
    )

    location_data = _required_mapping(data, "location", "profile.preferences")
    location = LocationPreferences(
        search_countries=_string_tuple(
            location_data.get("search_countries", []),
            "profile.preferences.location.search_countries",
            normalize="upper",
        ),
        onsite_countries=_string_tuple(
            location_data.get("onsite_countries", []),
            "profile.preferences.location.onsite_countries",
            normalize="upper",
        ),
        onsite_cities=_string_tuple(
            location_data.get("onsite_cities", []),
            "profile.preferences.location.onsite_cities",
            normalize="lower",
        ),
        relocation_countries=_string_tuple(
            location_data.get("relocation_countries", []),
            "profile.preferences.location.relocation_countries",
            normalize="upper",
        ),
        remote_from=_string_tuple(
            location_data.get("remote_from", []),
            "profile.preferences.location.remote_from",
            normalize="upper",
        ),
        accepted_remote_scopes=_string_tuple(
            location_data.get("accepted_remote_scopes", []),
            "profile.preferences.location.accepted_remote_scopes",
            normalize="lower",
        ),
        review_remote_scopes=_string_tuple(
            location_data.get("review_remote_scopes", []),
            "profile.preferences.location.review_remote_scopes",
            normalize="lower",
        ),
        excluded_terms=_string_tuple(
            location_data.get("excluded_terms", []),
            "profile.preferences.location.excluded_terms",
            normalize="lower",
        ),
    )

    max_age_days = data.get("max_age_days")
    if isinstance(max_age_days, bool) or not isinstance(max_age_days, int):
        raise ProfileValidationError(
            "profile.preferences.max_age_days must be a positive integer"
        )
    if max_age_days <= 0:
        raise ProfileValidationError(
            "profile.preferences.max_age_days must be a positive integer"
        )

    posting_language_path = "profile.preferences.posting_languages"
    posting_language_data = _required_mapping(
        data,
        "posting_languages",
        "profile.preferences",
    )
    posting_languages = PostingLanguagePreferences(
        accepted=_string_tuple(
            posting_language_data.get("accepted", []),
            f"{posting_language_path}.accepted",
            normalize="lower",
        ),
        review=_string_tuple(
            posting_language_data.get("review", []),
            f"{posting_language_path}.review",
            normalize="lower",
        ),
        rejected=_string_tuple(
            posting_language_data.get("rejected", []),
            f"{posting_language_path}.rejected",
            normalize="lower",
        ),
        allowed_required_languages=_string_tuple(
            posting_language_data.get("allowed_required_languages", []),
            f"{posting_language_path}.allowed_required_languages",
            normalize="lower",
        ),
    )
    posting_language_sets = (
        set(posting_languages.accepted),
        set(posting_languages.review),
        set(posting_languages.rejected),
    )
    if any(
        left & right
        for index, left in enumerate(posting_language_sets)
        for right in posting_language_sets[index + 1 :]
    ):
        raise ProfileValidationError(
            f"{posting_language_path} accepted/review/rejected values must not overlap"
        )

    technical_path = "profile.preferences.technical"
    technical_data = _required_mapping(
        data,
        "technical",
        "profile.preferences",
    )

    def ratio(key: str) -> float:
        value = technical_data.get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not 0 <= value <= 1
        ):
            raise ProfileValidationError(
                f"{technical_path}.{key} must be a number between 0 and 1"
            )
        return float(value)

    missing_secondary_policy = _string(
        technical_data.get("missing_secondary_policy"),
        f"{technical_path}.missing_secondary_policy",
    ).lower()
    if missing_secondary_policy not in MISSING_SECONDARY_POLICIES:
        raise ProfileValidationError(
            f"{technical_path}.missing_secondary_policy must be one of "
            f"{sorted(MISSING_SECONDARY_POLICIES)}"
        )
    cv_mentions_count_as_match = technical_data.get("cv_mentions_count_as_match", False)
    if not isinstance(cv_mentions_count_as_match, bool):
        raise ProfileValidationError(f"{technical_path}.cv_mentions_count_as_match must be a boolean")
    minimum_core_coverage = ratio("minimum_core_coverage")
    apply_core_coverage = (
        ratio("apply_core_coverage")
        if technical_data.get("apply_core_coverage") is not None
        else None
    )
    if apply_core_coverage is not None and apply_core_coverage < minimum_core_coverage:
        raise ProfileValidationError(
            f"{technical_path}.apply_core_coverage must be at least minimum_core_coverage"
        )
    technical = TechnicalPreferences(
        minimum_core_coverage=minimum_core_coverage,
        apply_core_coverage=apply_core_coverage,
        growth_skill_weight=ratio("growth_skill_weight"),
        missing_secondary_policy=missing_secondary_policy,
        cv_mentions_count_as_match=cv_mentions_count_as_match,
    )

    employment_unknown_policy = _unknown_policy(
        data.get("employment_unknown_policy"),
        "profile.preferences.employment_unknown_policy",
    )

    exclude_eu_citizenship = data.get("exclude_eu_citizenship_requirements", False)
    if not isinstance(exclude_eu_citizenship, bool):
        raise ProfileValidationError("profile.preferences.exclude_eu_citizenship_requirements must be a boolean")

    return SearchPreferences(
        role_families=tuple(roles),
        include_titles=_string_tuple(
            data.get("include_titles", []),
            "profile.preferences.include_titles",
            normalize="lower",
        ),
        exclude_titles=_string_tuple(
            data.get("exclude_titles", []),
            "profile.preferences.exclude_titles",
            normalize="lower",
        ),
        seniority=seniority,
        location=location,
        posting_languages=posting_languages,
        technical=technical,
        employment_types=_string_tuple(
            data.get("employment_types", []),
            "profile.preferences.employment_types",
            normalize="lower",
        ),
        employment_unknown_policy=employment_unknown_policy,
        max_age_days=max_age_days,
        employment_review_types=_string_tuple(
            data.get("employment_review_types", []),
            "profile.preferences.employment_review_types",
            normalize="lower",
        ),
        exclude_eu_citizenship_requirements=exclude_eu_citizenship,
    )


def _parse_sources(data: dict[str, Any]) -> SourcePreferences:
    mode = _string(data.get("mode"), "profile.sources.mode").lower()
    if mode not in SOURCE_MODES:
        raise ProfileValidationError(
            f"profile.sources.mode must be one of {sorted(SOURCE_MODES)}"
        )

    include = _string_tuple(
        data.get("include", []),
        "profile.sources.include",
        normalize="lower",
    )
    exclude = _string_tuple(
        data.get("exclude", []),
        "profile.sources.exclude",
        normalize="lower",
    )
    overlap = set(include) & set(exclude)
    if overlap:
        raise ProfileValidationError(
            "profile.sources.include and exclude overlap: "
            + ", ".join(sorted(overlap))
        )
    if mode == "include_only" and not include:
        raise ProfileValidationError(
            "profile.sources.include must not be empty when mode is include_only"
        )

    return SourcePreferences(mode=mode, include=include, exclude=exclude)


def _parse_output(data: dict[str, Any]) -> OutputPreferences:
    mode = _string(data.get("mode"), "profile.output.mode").lower()
    if mode not in OUTPUT_MODES:
        raise ProfileValidationError(
            f"profile.output.mode must be one of {sorted(OUTPUT_MODES)}"
        )
    return OutputPreferences(mode=mode)


def _unknown_policy(value: Any, path: str) -> str:
    policy = _string(value, path).lower()
    if policy not in UNKNOWN_POLICIES:
        raise ProfileValidationError(
            f"{path} must be one of {sorted(UNKNOWN_POLICIES)}"
        )
    return policy
