import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from job_market_intelligence.profiles.schema import SkillEvidence
import job_market_intelligence.__main__ as cli
from job_market_intelligence.job_api_client import (
    evaluate_job,
    evaluate_technical_fit,
    ingest_job,
    save_run_metadata,
    transform_jobs,
)
from job_market_intelligence.profiles import ProfileLoadError, load_profile
from job_market_intelligence.profiles.runtime import build_profile_runtime
from job_market_intelligence.matching import SkillTaxonomyError
from job_market_intelligence.search import SearchPlan, build_search_plan


class EvaluatorProfileIntegrationTests(unittest.TestCase):
    @patch(
        "job_market_intelligence.job_api_client.detect_posting_language",
        return_value={"posting_language": "ENGLISH", "language_confidence": 0.99},
    )
    def test_candidate_skills_come_from_the_passed_profile(self, _mock_detect):
        esra = load_profile("esra")
        no_skills = replace(
            esra,
            profile_id="no_skills",
            evidence=replace(esra.evidence, skills=()),
        )
        job = {
            "id": "fixture:external-profile",
            "source": "jobindex",
            "jobTitle": "Senior Data Engineer",
            "jobLevel": "Senior",
            "jobGeo": "Copenhagen, Denmark",
            "jobDescription": (
                "<h3>Requirements</h3>"
                "<ul><li>Strong SQL and dbt experience.</li></ul>"
            ),
        }

        esra_result = evaluate_job(job, esra)
        no_skills_result = evaluate_job(job, no_skills)

        self.assertEqual(esra_result["decision"], "APPLY")
        self.assertEqual(no_skills_result["decision"], "SKIP")
        self.assertEqual(
            no_skills_result["candidate_profile"]["profile_id"],
            "no_skills",
        )

    def test_technical_threshold_comes_from_the_profile(self):
        esra = load_profile("esra")
        sql_only = replace(
            esra,
            evidence=replace(
                esra.evidence,
                skills=tuple(
                    skill
                    for skill in esra.evidence.skills
                    if skill.name == "sql"
                ),
            ),
        )
        lenient = replace(
            sql_only,
            preferences=replace(
                sql_only.preferences,
                technical=replace(
                    sql_only.preferences.technical,
                    minimum_core_coverage=0.3,
                ),
            ),
        )
        job = {
            "jobDescription": (
                "<h3>Requirements</h3>"
                "<ul><li>SQL, dbt, and Kafka experience.</li></ul>"
            )
        }

        self.assertEqual(
            evaluate_technical_fit(job, sql_only)["technical_fit"],
            "LOW",
        )
        self.assertEqual(
            evaluate_technical_fit(job, lenient)["technical_fit"],
            "MEDIUM",
        )
    def test_apply_and_review_core_coverage_boundaries(self):
        profile = load_profile("esra")
        profile = replace(
            profile,
            preferences=replace(
                profile.preferences,
                technical=replace(
                    profile.preferences.technical,
                    minimum_core_coverage=0.4,
                    apply_core_coverage=0.6,
                ),
            ),
        )
        skills = (
            "sql", "python", "dbt", "airflow", "snowflake",
            "azure", "kafka", "kubernetes", "databricks", "gcp",
        )
        requirements = "".join(f"<li>{skill}</li>" for skill in skills)
        job = {
            "id": "fixture:coverage-boundaries",
            "source": "jobindex",
            "jobTitle": "Senior Data Engineer",
            "jobLevel": "Senior",
            "jobGeo": "Copenhagen, Denmark",
            "jobType": ["FULL_TIME"],
            "jobDescription": f"<h3>Requirements</h3><ul>{requirements}</ul>",
        }

        for count, expected in ((3, "SKIP"), (4, "REVIEW"), (5, "REVIEW"), (6, "APPLY")):
            with self.subTest(matches=count):
                evidence = tuple(
                    SkillEvidence(name=skill, status="verified", provenance=("test",))
                    for skill in skills[:count]
                )
                candidate = replace(
                    profile, evidence=replace(profile.evidence, skills=evidence)
                )
                result = evaluate_job(job, candidate)
                self.assertEqual(
                    result["evaluation"]["technical"]["core_coverage"], count / 10
                )
                self.assertEqual(result["decision"], expected)

    def test_unknown_profile_skill_fails_instead_of_being_ignored(self):
        esra = load_profile("esra")
        unknown_skill = replace(
            esra.evidence.skills[0],
            name="not_in_shared_taxonomy",
        )
        invalid = replace(
            esra,
            evidence=replace(
                esra.evidence,
                skills=(unknown_skill, *esra.evidence.skills[1:]),
            ),
        )

        with self.assertRaises(SkillTaxonomyError):
            evaluate_technical_fit(
                {"jobDescription": "<h3>Requirements</h3><p>SQL</p>"},
                invalid,
            )


class IngestionProfileIntegrationTests(unittest.TestCase):
    def test_ingest_dispatches_only_sources_in_the_external_search_plan(self):
        full_plan = build_search_plan(load_profile("esra"))
        jobicy_only = SearchPlan(
            profile_id="esra",
            sources=(full_plan.source("jobicy"),),
        )

        with tempfile.TemporaryDirectory() as temporary_directory:
            output_root = Path(temporary_directory)
            with (
                patch(
                    "job_market_intelligence.job_api_client.ingest_jobicy_jobs",
                    return_value=([], 4),
                ) as mock_jobicy,
                patch(
                    "job_market_intelligence.job_api_client.ingest_arbeitnow_jobs"
                ) as mock_arbeitnow,
                patch(
                    "job_market_intelligence.job_api_client.ingest_jobindex_jobs"
                ) as mock_jobindex,
            ):
                raw_files, count = ingest_job(jobicy_only, output_root)

        self.assertEqual(raw_files, [])
        self.assertEqual(count, 4)
        mock_jobicy.assert_called_once_with(jobicy_only.sources[0], output_root)
        mock_arbeitnow.assert_not_called()
        mock_jobindex.assert_not_called()


class PersistenceProfileIntegrationTests(unittest.TestCase):
    @patch(
        "job_market_intelligence.job_api_client.detect_posting_language",
        return_value={"posting_language": "ENGLISH", "language_confidence": 0.99},
    )
    def test_transform_writes_to_the_selected_profile_root(self, _mock_detect):
        esra = load_profile("esra")
        other = replace(esra, profile_id="other")

        with tempfile.TemporaryDirectory() as temporary_directory:
            temporary_path = Path(temporary_directory)
            raw_path = temporary_path / "raw.json"
            raw_path.write_text(
                json.dumps(
                    {
                        "jobs": [
                            {
                                "id": "fixture:persistence",
                                "source": "jobindex",
                                "jobTitle": "Senior Data Engineer",
                                "jobLevel": "Senior",
                                "jobGeo": "Copenhagen, Denmark",
                                "jobDescription": (
                                    "<h3>Requirements</h3>"
                                    "<ul><li>SQL and dbt experience.</li></ul>"
                                ),
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            output_root = temporary_path / "profiles" / "other"
            _, evaluated, _ = transform_jobs(
                [
                    {
                        "title": "data engineer",
                        "industry": "test",
                        "path": str(raw_path),
                    }
                ],
                other,
                output_root,
            )

            written = list((output_root / "processed").glob("*.json"))

        self.assertEqual(len(written), 1)
        self.assertEqual(
            evaluated[0]["candidate_profile"]["profile_id"],
            "other",
        )

    def test_metadata_records_profile_identity_without_profile_contents(self):
        esra = load_profile("esra")
        profile = replace(
            esra,
            profile_id="other",
            output=replace(esra.output, mode="profile"),
        )

        with tempfile.TemporaryDirectory() as temporary_directory:
            runtime = build_profile_runtime(
                profile,
                data_directory=temporary_directory,
            )
            path = save_run_metadata(
                total_fetched=1,
                unique_jobs=1,
                apply_jobs=1,
                review_jobs=0,
                skip_jobs=0,
                run_id="test",
                source_counts={"fixture": 1},
                profile_metadata=runtime.metadata,
                output_root=runtime.output_root,
            )
            metadata = json.loads(Path(path).read_text(encoding="utf-8"))

        self.assertEqual(metadata["profile_id"], "other")
        self.assertEqual(metadata["profile_schema_version"], 1)
        self.assertEqual(len(metadata["profile_fingerprint"]), 64)
        self.assertNotIn("skills", metadata)


class CliProfileIntegrationTests(unittest.TestCase):
    def test_explicit_esra_cli_propagates_profile_without_network(self):
        empty_buckets = {"APPLY": [], "REVIEW": [], "SKIP": []}

        with tempfile.TemporaryDirectory() as temporary_directory:
            with (
                patch.object(cli, "ingest_job", return_value=([], 0)) as ingest,
                patch.object(
                    cli,
                    "transform_jobs",
                    return_value=([], [], empty_buckets),
                ) as transform,
                patch.object(cli, "save_run_metadata") as save_metadata,
            ):
                cli.main(
                    [
                        "--profile",
                        "esra",
                        "--data-dir",
                        temporary_directory,
                    ]
                )

        search_plan, output_root = ingest.call_args.args
        self.assertEqual(search_plan.profile_id, "esra")
        self.assertEqual(output_root, Path(temporary_directory).resolve())
        self.assertEqual(transform.call_args.args[1].profile_id, "esra")
        self.assertEqual(
            save_metadata.call_args.kwargs["profile_metadata"]["profile_id"],
            "esra",
        )

    def test_missing_profile_fails_before_any_source_call(self):
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(cli, "ingest_job") as ingest,
            self.assertRaises(SystemExit),
        ):
            cli.main([])

        ingest.assert_not_called()

    def test_environment_profile_is_propagated(self):
        empty_buckets = {"APPLY": [], "REVIEW": [], "SKIP": []}

        with tempfile.TemporaryDirectory() as temporary_directory:
            with (
                patch.dict(
                    "os.environ",
                    {"JOB_RADAR_PROFILE": "esra"},
                    clear=True,
                ),
                patch.object(cli, "ingest_job", return_value=([], 0)) as ingest,
                patch.object(
                    cli,
                    "transform_jobs",
                    return_value=([], [], empty_buckets),
                ),
                patch.object(cli, "save_run_metadata"),
            ):
                cli.main(["--data-dir", temporary_directory])

        self.assertEqual(ingest.call_args.args[0].profile_id, "esra")

    def test_invalid_profile_fails_before_any_source_call(self):
        with patch.object(cli, "ingest_job") as ingest:
            with self.assertRaises(ProfileLoadError):
                cli.main(["--profile", "does_not_exist"])

        ingest.assert_not_called()

    def test_unknown_skill_fails_before_any_source_call(self):
        esra = load_profile("esra")
        invalid = replace(
            esra,
            evidence=replace(
                esra.evidence,
                skills=(
                    replace(
                        esra.evidence.skills[0],
                        name="not_in_shared_taxonomy",
                    ),
                    *esra.evidence.skills[1:],
                ),
            ),
        )

        with (
            patch.object(cli, "load_profile", return_value=invalid),
            patch.object(cli, "ingest_job") as ingest,
            self.assertRaises(SkillTaxonomyError),
        ):
            cli.main(["--profile", "invalid"])

        ingest.assert_not_called()


class DeploymentProfileIntegrationTests(unittest.TestCase):
    def test_scheduled_and_container_runs_include_profile_configuration(self):
        root = Path(__file__).resolve().parents[1]
        dag = (root / "dags" / "job_radar_dag.py").read_text(encoding="utf-8")
        dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn('--profile "${JOB_RADAR_PROFILE:-esra}"', dag)
        self.assertIn("COPY config ./config", dockerfile)
        self.assertIn("config/profiles/*.local.json", (root / ".dockerignore").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
