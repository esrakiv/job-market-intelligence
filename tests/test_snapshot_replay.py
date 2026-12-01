import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_market_intelligence import __main__ as cli
from job_market_intelligence.snapshots import read_snapshots


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "examples" / "sample_jobs.json"


class SnapshotReplayTests(unittest.TestCase):
    def test_replays_legacy_jobicy_rows_with_numeric_ids(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "jobicy.json"
            path.write_text(json.dumps({
                "apiVersion": "2.2.19",
                "documentationUrl": "https://jobi.cy/api",
                "jobs": [{"id": 123, "jobTitle": "Data Engineer", "companyName": "Example"}],
            }), encoding="utf-8")
            batch, = read_snapshots([path])
        job, = batch["jobs"]
        self.assertEqual((job["id"], job["source"], job["sourceJobId"]), ("jobicy:123", "jobicy", 123))
    def test_replay_deduplicates_and_explains_three_decisions_without_sources(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with patch.object(cli, "ingest_job") as ingest:
                cli.main([
                    "--profile", "demo",
                    "--snapshot", str(SNAPSHOT),
                    "--data-dir", temporary_directory,
                ])
            ingest.assert_not_called()

            result_root = Path(temporary_directory) / "profiles" / "demo"
            evaluations, = (result_root / "processed").glob("*.json")
            jobs = json.loads(evaluations.read_text(encoding="utf-8"))
            shortlist_path, = (result_root / "reports").glob("shortlist_*.json")
            shortlist = json.loads(shortlist_path.read_text(encoding="utf-8"))
            run, = (result_root / "run_metadata").glob("*.json")
            metadata = json.loads(run.read_text(encoding="utf-8"))

        self.assertEqual(
            {job["id"]: job["decision"] for job in jobs},
            {
                "demo:engineering-complete": "APPLY",
                "demo:engineering-incomplete": "REVIEW",
                "demo:sales": "SKIP",
            },
        )
        self.assertTrue(all(job["decision_reasons"] for job in jobs))
        shortlisted, = shortlist
        self.assertEqual(shortlisted["decision"], "APPLY")
        self.assertEqual(len(shortlisted["source_listings"]), 2)
        self.assertEqual(metadata["input_mode"], "snapshot")
        self.assertEqual(metadata["total_fetched"], 4)
        self.assertEqual(metadata["unique_jobs"], 3)
        self.assertEqual(metadata["evaluation_stats"]["cross_source_duplicates"], 1)

    def test_invalid_snapshot_fails_without_using_live_sources(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            invalid = Path(temporary_directory) / "invalid.json"
            invalid.write_text('{"jobs": [{"jobTitle": "Missing identity"}]}', encoding="utf-8")
            with patch.object(cli, "ingest_job") as ingest, self.assertRaises(SystemExit):
                cli.main(["--profile", "demo", "--snapshot", str(invalid)])
            ingest.assert_not_called()

    def test_offline_mode_rejects_a_source_without_cache_support(self):
        with patch.object(cli, "ingest_job") as ingest, self.assertRaises(SystemExit):
            cli.main(["--profile", "demo", "--fetch-mode", "offline"])
        ingest.assert_not_called()
