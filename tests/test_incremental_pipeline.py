import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from job_market_intelligence.job_api_client import evaluate_job, save_evaluated_jobs, transform_jobs
from job_market_intelligence.profiles import load_profile


def listing(source, job_id, title, description, *, company="Example ApS", location="Copenhagen, Denmark"):
    return {
        "id": f"{source}:{job_id}", "sourceJobId": job_id, "source": source,
        "jobTitle": title, "companyName": company, "jobGeo": location,
        "jobDescription": description, "jobType": ["full-time"],
    }


class IncrementalPipelineTests(unittest.TestCase):
    def test_artifact_names_are_unique_even_at_the_same_timestamp(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "job_market_intelligence.job_api_client.datetime"
        ) as clock:
            clock.now.return_value = datetime(2026, 1, 1, tzinfo=timezone.utc)
            first = save_evaluated_jobs([{"id": "a"}], directory)
            second = save_evaluated_jobs([{"id": "b"}], directory)
            self.assertNotEqual(first, second)
            self.assertIn('"a"', Path(first).read_text(encoding="utf-8"))

    def test_source_identity_does_not_merge_different_locations(self):
        rows = [
            listing("board_a", "1", "Senior Data Engineer", "SQL.", location="Copenhagen"),
            listing("board_b", "1", "Senior Data Engineer", "SQL.", location="Aarhus"),
        ]
        for job in rows:
            job["id"] = "1"
        with tempfile.TemporaryDirectory() as directory:
            _, evaluated, _ = transform_jobs(
                [{"title": "data engineer", "industry": "test", "jobs": rows}],
                load_profile("demo"), Path(directory),
            )
        self.assertEqual(len(evaluated), 2)

    def test_merge_reuse_update_and_isolate_replay(self):
        first = listing("board_a", "1", "Senior Streaming Data Engineer",
                        "Requirements: SQL and Python for data engineering.")
        alias = listing("board_b", "2", "Data Engineer Senior Streamig", "SQL.", company="EXAMPLE")
        different_role = listing("board_b", "4", "Junior Streaming Data Engineer", "Requirements: Excel.")
        other_city = listing("board_b", "5", first["jobTitle"], "SQL.", location="Aarhus, Denmark")
        jobs = [first, alias, different_role, other_city]
        with tempfile.TemporaryDirectory() as directory, patch(
            "job_market_intelligence.job_api_client.evaluate_job", wraps=evaluate_job
        ) as evaluate:
            root = Path(directory)
            profile = load_profile("demo")

            def run(rows, mode="snapshot"):
                stats = {}
                _, evaluated, _ = transform_jobs(
                    [{"title": "data engineer", "industry": "test", "jobs": rows}],
                    profile, root, input_mode=mode, evaluation_stats=stats,
                )
                return evaluated, stats

            evaluated, stats = run(jobs)
            self.assertEqual(len(evaluated), 3)
            self.assertEqual(len(evaluated[0]["source_listings"]), 2)
            self.assertEqual(stats["new"], 3)
            self.assertEqual(stats["cross_source_duplicates"], 1)
            self.assertEqual(evaluate.call_count, 3)
            with sqlite3.connect(root / "vacancies-snapshot.sqlite3") as db:
                before = db.execute(
                    "SELECT first_seen_at, last_seen_at, content_hash FROM listings WHERE source='board_a'"
                ).fetchone()

            evaluated, stats = run(jobs)
            self.assertEqual(stats["unchanged"], 3)
            self.assertEqual(evaluate.call_count, 3)
            with sqlite3.connect(root / "vacancies-snapshot.sqlite3") as db:
                again = db.execute(
                    "SELECT first_seen_at, last_seen_at, content_hash FROM listings WHERE source='board_a'"
                ).fetchone()
                self.assertEqual(db.execute("SELECT count(*) FROM listings").fetchone(), (4,))
            self.assertEqual(before[0], again[0])
            self.assertGreater(again[1], before[1])
            self.assertEqual(before[2], again[2])

            _, stats = run([{**first, "jobDescription": "Requirements: Python and dbt."}, *jobs[1:]])
            self.assertEqual(stats["changed"], 1)
            self.assertEqual(stats["unchanged"], 2)
            self.assertEqual(evaluate.call_count, 4)
            self.assertEqual(len(list((root / "processed").glob("*.json"))), 3)

            _, stats = run(jobs, "live")
            self.assertEqual(stats["new"], 3)
            self.assertTrue((root / "vacancies-live.sqlite3").exists())

    def test_profile_change_invalidates_cached_evaluations(self):
        from dataclasses import replace

        row = listing("board_a", "1", "Senior Data Engineer", "Requirements: SQL.")
        with tempfile.TemporaryDirectory() as directory:
            profile = load_profile("demo")
            args = [{"title": "demo", "industry": "test", "jobs": [row]}]
            transform_jobs(args, profile, Path(directory))
            stats = {}
            changed_profile = replace(profile, evidence=replace(profile.evidence, experience_years=2))
            transform_jobs(args, changed_profile, Path(directory), evaluation_stats=stats)
        self.assertEqual(stats["changed"], 1)

    def test_absence_changes_status_without_evaluating_and_return_reuses_decision(self):
        job = listing("board_a", "1", "Senior Data Engineer", "Requirements: SQL.")
        alias = listing("board_b", "2", job["jobTitle"], job["jobDescription"])
        with tempfile.TemporaryDirectory() as directory, patch(
            "job_market_intelligence.job_api_client.evaluate_job", wraps=evaluate_job
        ) as evaluate:
            root = Path(directory)
            profile = load_profile("demo")

            def run(rows, sources):
                stats = {}
                _, evaluated, _ = transform_jobs(
                    [{"title": "data engineer", "industry": "test", "jobs": rows}],
                    profile, root, observed_sources=sources, evaluation_stats=stats,
                )
                return evaluated, stats

            evaluated, _ = run([job, alias], ("board_a", "board_b"))
            self.assertEqual(len(evaluated), 1)
            db_path = root / "vacancies-live.sqlite3"
            with sqlite3.connect(db_path) as db:
                original_seen, = db.execute("SELECT last_seen_at FROM vacancies").fetchone()

            evaluated, stats = run([], ("board_a",))
            self.assertEqual(evaluated, [])
            self.assertEqual(stats["deactivated"], 0)
            with sqlite3.connect(db_path) as db:
                self.assertEqual(
                    db.execute("SELECT source, status FROM listings ORDER BY source").fetchall(),
                    [("board_a", "inactive"), ("board_b", "active")],
                )

            evaluated, stats = run([], ("board_b",))
            self.assertEqual(evaluated, [])
            self.assertEqual(stats["deactivated"], 1)
            self.assertEqual(evaluate.call_count, 1)
            with sqlite3.connect(db_path) as db:
                self.assertEqual(
                    db.execute("SELECT status, last_seen_at FROM vacancies").fetchall(),
                    [("inactive", original_seen)],
                )

            evaluated, stats = run([job], ("board_a",))
            self.assertEqual(len(evaluated), 1)
            self.assertEqual(stats["unchanged"], 1)
            self.assertEqual(evaluate.call_count, 1)
            with sqlite3.connect(db_path) as db:
                self.assertEqual(db.execute("SELECT status FROM vacancies").fetchall(), [("active",)])
