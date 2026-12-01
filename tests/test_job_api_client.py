import unittest
from unittest.mock import Mock, patch

import requests

from job_market_intelligence.job_api_client import (
    evaluate_language_fit,
    evaluate_location_fit,
    extract_job_requirements,
    fetch_jobindex_search_page,
    normalize_jobicy_job,
    process_jobs,
    repair_mojibake,
)
from job_market_intelligence.profiles import load_profile


class NormalizationTests(unittest.TestCase):
    def test_jobicy_job_gets_namespaced_identity_and_source(self):
        normalized = normalize_jobicy_job({"id": 123, "jobTitle": "Data Engineer"})

        self.assertEqual(normalized["id"], "jobicy:123")
        self.assertEqual(normalized["source"], "jobicy")
        self.assertEqual(normalized["sourceJobId"], 123)

    def test_mojibake_is_repaired(self):
        self.assertEqual(repair_mojibake("KÃ¸benhavn"), "København")

    def test_duplicate_queries_are_merged(self):
        batches = [
            {"title": "data engineer", "industry": "engineering", "jobs": [{"id": "x"}]},
            {"title": "analytics engineer", "industry": "engineering", "jobs": [{"id": "x"}]},
        ]

        jobs = process_jobs(batches)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(
            jobs[0]["matched_query_titles"],
            ["data engineer", "analytics engineer"],
        )


class EvaluatorRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = load_profile("esra")

    def test_non_city_danish_location_is_accepted_for_jobindex(self):
        self.assertEqual(
            evaluate_location_fit(
                {"source": "jobindex", "jobGeo": "Birkerød"},
                self.profile,
            ),
            "APPLY",
        )

    def test_foreign_jobindex_location_requires_review(self):
        self.assertEqual(
            evaluate_location_fit(
                {"source": "jobindex", "jobGeo": "Berlin"},
                self.profile,
            ),
            "REVIEW",
        )

    def test_explicit_danish_requirement_fails(self):
        job = {"jobDescription": "You must speak fluent Danish. " * 10}
        self.assertEqual(
            evaluate_language_fit(job, self.profile)["language_fit"],
            "FAIL",
        )

    def test_english_alternative_does_not_fail(self):
        job = {"jobDescription": "You may work in Danish or English. " * 10}
        self.assertNotEqual(
            evaluate_language_fit(job, self.profile)["language_fit"],
            "FAIL",
        )

    @patch(
        "job_market_intelligence.job_api_client.detect_posting_language",
        return_value={"posting_language": "DANISH", "language_confidence": 0.99},
    )
    def test_danish_posting_without_language_evidence_requires_review(
        self,
        _mock_detect,
    ):
        job = {"jobDescription": "A sufficiently long neutral description. " * 10}
        self.assertEqual(
            evaluate_language_fit(job, self.profile)["language_fit"],
            "REVIEW",
        )

    def test_encoded_requirement_markup_is_extracted(self):
        job = {
            "jobDescription": (
                "&lt;h3&gt;What we are looking for&lt;/h3&gt;"
                "&lt;ul&gt;&lt;li&gt;Strong SQL and dbt experience&lt;/li&gt;&lt;/ul&gt;"
            )
        }

        requirements = extract_job_requirements(job)

        self.assertEqual(requirements["required_skills"], ["sql", "dbt"])
        self.assertEqual(requirements["structured_requirement_count"], 1)

    def test_optional_section_does_not_add_core_requirements(self):
        job = {
            "jobDescription": (
                "<h3>You will work with</h3><p>Snowflake</p>"
                "<h3>About you</h3><ul><li>Experience with dbt and data modeling.</li></ul>"
                "<h3>And it will be nice if you also</h3>"
                "<ul><li>Familiarity with BigQuery, Looker, GCP, and Airflow.</li>"
                "<li>Knowledge of Python.</li></ul>"
                "<h3>What’s in it for you</h3><p>Exposure to Azure.</p>"
            )
        }

        requirements = extract_job_requirements(job)

        self.assertEqual(requirements["required_skills"], ["dbt", "data_modeling"])
        self.assertEqual(requirements["secondary_required_skills"], [])
        self.assertCountEqual(
            requirements["preferred_skills"], ["bigquery", "looker", "gcp", "airflow", "python"]
        )

    def test_shared_taxonomy_extracts_business_analysis_skills(self):
        job = {
            "jobDescription": (
                "<h3>Requirements</h3>"
                "<ul><li>Excel, Jira, requirements gathering, and UAT.</li></ul>"
            )
        }

        requirements = extract_job_requirements(job)

        self.assertEqual(
            requirements["required_skills"],
            ["excel", "jira", "requirements_gathering", "uat"],
        )

    def test_turkish_requirement_heading_is_extracted(self):
        job = {
            "jobDescription": (
                "<h3>Aranan Nitelikler</h3>"
                "<ul><li>Excel, Jira ve gereksinim analizi.</li></ul>"
            )
        }

        requirements = extract_job_requirements(job)

        self.assertEqual(
            requirements["required_skills"],
            ["excel", "jira", "requirements_gathering"],
        )

    def test_uppercase_turkish_skill_alias_is_normalized(self):
        job = {
            "jobDescription": (
                "<h3>ARANAN NİTELİKLER</h3>"
                "<p>İHTİYAÇ ANALİZİ ve SÜREÇ ANALİZİ.</p>"
            )
        }

        requirements = extract_job_requirements(job)

        self.assertEqual(
            requirements["required_skills"],
            ["requirements_gathering", "process_mapping"],
        )


class SourceFailureTests(unittest.TestCase):
    @patch("job_market_intelligence.job_api_client.time.sleep")
    @patch("job_market_intelligence.job_api_client.requests.get")
    def test_jobindex_failure_is_not_reported_as_empty_success(
        self,
        mock_get,
        _mock_sleep,
    ):
        response = Mock(status_code=503, url="https://example.invalid")
        response.raise_for_status.side_effect = requests.HTTPError(response=response)
        mock_get.return_value = response

        with self.assertRaises(RuntimeError):
            fetch_jobindex_search_page('"data engineer"', 1, 30)

        self.assertEqual(mock_get.call_count, 3)


if __name__ == "__main__":
    unittest.main()
