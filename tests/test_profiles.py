import copy
import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from job_market_intelligence.profiles import (
    ProfileLoadError,
    load_profile,
)
from job_market_intelligence.profiles.schema import (
    CandidateProfile,
    ProfileValidationError,
)


class ProfileLoaderTests(unittest.TestCase):
    def test_profile_selection_is_explicit(self):
        with self.assertRaises(TypeError):
            load_profile()

    def test_esra_profile_preserves_current_skill_groups(self):
        profile = load_profile("esra")

        self.assertEqual(profile.profile_id, "esra")
        self.assertEqual(
            profile.evidence.verified_skills,
            {
                "sql",
                "dbt",
                "snowflake",
                "airflow",
                "python",
                "data_modeling",
                "data_quality",
                "azure_data_factory",
                "cicd",
                "etl_elt",
            },
        )
        self.assertEqual(
            profile.evidence.growth_skills,
            {"databricks", "spark", "terraform", "kubernetes"},
        )

    def test_unknown_profile_fails_loudly(self):
        with self.assertRaises(ProfileLoadError):
            load_profile("does_not_exist")

    def test_named_profile_id_must_match_filename(self):
        raw_profile = asdict(load_profile("esra"))
        raw_profile["profile_id"] = "different"

        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "expected.json"
            path.write_text(json.dumps(raw_profile), encoding="utf-8")

            with self.assertRaises(ProfileLoadError):
                load_profile(
                    "expected",
                    profiles_directory=temporary_directory,
                )


class ProfileSchemaTests(unittest.TestCase):
    def setUp(self):
        profile = load_profile("esra")
        self.raw_profile = {
            "schema_version": profile.schema_version,
            "profile_id": "test_profile",
            "evidence": {
                "skills": [
                    {
                        "name": "sql",
                        "status": "verified",
                        "provenance": ["user_confirmed"],
                    }
                ],
                "languages": [],
                "work_authorizations": [],
                "experience_years": 2,
            },
            "preferences": {
                "role_families": [
                    {"id": "BUSINESS_ANALYSIS", "priority": "high"}
                ],
                "include_titles": [],
                "exclude_titles": [],
                "seniority": {
                    "accepted": ["entry", "junior"],
                    "review": ["mid"],
                    "rejected": ["senior", "lead", "principal"],
                    "experience": {
                        "accepted": ["entry", "junior"],
                        "review": ["mid"],
                        "rejected": ["senior", "lead", "principal"],
                    },
                    "unknown_policy": "review",
                },
                "location": {
                    "search_countries": ["TR"],
                    "onsite_countries": ["TR"],
                    "onsite_cities": ["istanbul"],
                    "relocation_countries": [],
                    "remote_from": ["TR"],
                    "accepted_remote_scopes": ["worldwide", "country:tr"],
                    "review_remote_scopes": [],
                    "excluded_terms": ["avcilar"],
                },
                "posting_languages": {
                    "accepted": ["tr", "en"],
                    "review": [],
                    "rejected": ["other"],
                },
                "technical": {
                    "minimum_core_coverage": 0.6,
                    "growth_skill_weight": 0.5,
                    "missing_secondary_policy": "review",
                },
                "employment_types": ["full_time"],
                "employment_unknown_policy": "review",
                "max_age_days": 30,
            },
            "sources": {
                "mode": "auto",
                "include": [],
                "exclude": [],
            },
            "output": {"mode": "profile"},
        }

    def test_profile_is_immutable(self):
        profile = CandidateProfile.from_dict(self.raw_profile)

        with self.assertRaises(AttributeError):
            profile.profile_id = "changed"

    def test_seniority_groups_must_not_overlap(self):
        invalid = copy.deepcopy(self.raw_profile)
        invalid["preferences"]["seniority"]["review"].append("junior")

        with self.assertRaises(ProfileValidationError):
            CandidateProfile.from_dict(invalid)

    def test_skill_requires_provenance(self):
        invalid = copy.deepcopy(self.raw_profile)
        invalid["evidence"]["skills"][0]["provenance"] = []

        with self.assertRaises(ProfileValidationError):
            CandidateProfile.from_dict(invalid)

    def test_technical_coverage_must_be_a_ratio(self):
        invalid = copy.deepcopy(self.raw_profile)
        invalid["preferences"]["technical"][
            "minimum_core_coverage"
        ] = 1.1

        with self.assertRaises(ProfileValidationError):
            CandidateProfile.from_dict(invalid)


if __name__ == "__main__":
    unittest.main()
