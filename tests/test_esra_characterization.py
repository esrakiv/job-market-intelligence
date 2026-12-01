import json
import unittest
from pathlib import Path
from unittest.mock import patch

from job_market_intelligence.job_api_client import evaluate_job
from job_market_intelligence.profiles import load_profile


FIXTURE_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "esra_characterization_jobs.json"
)


def compact_projection(evaluated_job):
    evaluation = evaluated_job["evaluation"]
    return {
        "decision": evaluated_job["decision"],
        "decision_reasons": evaluated_job["decision_reasons"],
        "role_family": evaluation["role"]["role_family"],
        "role_fit": evaluation["role"]["role_fit"],
        "seniority_fit": evaluation["seniority_fit"],
        "location_fit": evaluation["location_fit"],
        "language_fit": evaluation["language"]["language_fit"],
        "authorization_fit": evaluation["work_authorization"][
            "work_authorization_fit"
        ],
        "technical_fit": evaluation["technical"]["technical_fit"],
        "technical_evidence_status": evaluation["technical"][
            "technical_evidence_status"
        ],
    }


class EsraCharacterizationTests(unittest.TestCase):
    @patch(
        "job_market_intelligence.job_api_client.detect_posting_language",
        return_value={"posting_language": "ENGLISH", "language_confidence": 0.99},
    )
    def test_current_decisions_remain_stable(self, _mock_detect):
        cases = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        profile = load_profile("esra")

        for case in cases:
            with self.subTest(case=case["case"]):
                explicit = compact_projection(
                    evaluate_job(case["job"], profile)
                )
                self.assertEqual(explicit, case["expected"])


if __name__ == "__main__":
    unittest.main()
