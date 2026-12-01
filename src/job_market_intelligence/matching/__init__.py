"""Candidate-independent fact extraction and profile-aware matching."""

from job_market_intelligence.matching.authorization import (
    AuthorizationFacts,
    extract_authorization_facts,
    match_authorization_to_profile,
)
from job_market_intelligence.matching.employment import (
    extract_employment_types,
    match_employment_to_profile,
)
from job_market_intelligence.matching.language import (
    LanguageFacts,
    extract_language_facts,
    match_language_to_profile,
)
from job_market_intelligence.matching.location import (
    LocationFacts,
    extract_location_facts,
    match_location_to_profile,
)
from job_market_intelligence.matching.role import (
    RoleFacts,
    classify_role,
    match_role_to_profile,
)
from job_market_intelligence.matching.seniority import (
    SeniorityFacts,
    extract_seniority_facts,
    match_seniority_to_profile,
)
from job_market_intelligence.matching.skills import (
    SkillTaxonomyError,
    load_contextual_skills,
    load_skill_taxonomy,
    validate_profile_skills,
)

__all__ = [
    "AuthorizationFacts",
    "LanguageFacts",
    "LocationFacts",
    "RoleFacts",
    "SeniorityFacts",
    "classify_role",
    "extract_authorization_facts",
    "extract_employment_types",
    "extract_language_facts",
    "extract_location_facts",
    "extract_seniority_facts",
    "match_authorization_to_profile",
    "match_employment_to_profile",
    "match_language_to_profile",
    "match_location_to_profile",
    "match_role_to_profile",
    "match_seniority_to_profile",
    "SkillTaxonomyError",
    "load_contextual_skills",
    "load_skill_taxonomy",
    "validate_profile_skills",
]
