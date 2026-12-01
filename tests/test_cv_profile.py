import csv
import json
import os
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from job_market_intelligence import __main__ as cli
from job_market_intelligence.job_api_client import evaluate_technical_fit, extract_job_requirements
from job_market_intelligence.matching.skills import (
    SkillVocabulary,
    extract_skills,
    load_skill_taxonomy,
    merge_esco_skills,
)
from job_market_intelligence.profiles import load_profile
from job_market_intelligence.profiles.cv import cv_skill_evidence, extract_cv_text
from job_market_intelligence.profiles.schema import SkillEvidence


ROOT = Path(__file__).resolve().parents[1]


class CvProfileTests(unittest.TestCase):
    def test_comma_separated_warehouse_python_and_bi_requirements(self):
        job = {
            "jobTitle": "Analytics Engineer",
            "jobDescription": "Requirements:\n- Experience with BigQuery or an equivalent data warehouse, Python, and BI tools like Looker.",
        }
        requirements = extract_job_requirements(job, load_skill_taxonomy())
        self.assertEqual(requirements["required_skills"], ["python"])
        self.assertEqual(
            [set(group) for group in requirements["required_skill_groups"]],
            [{"bigquery", "snowflake", "redshift"}, {"looker", "power_bi", "tableau", "microstrategy"}],
        )

    def test_opt_in_cv_evidence_counts_for_an_explicit_bi_tool_alternative(self):
        job = {
            "jobTitle": "Analytics Engineer",
            "jobDescription": "Requirements:\n- Experience with BI tools such as Looker.",
        }
        demo = load_profile("demo")
        profile = replace(demo, evidence=replace(demo.evidence, skills=(
            SkillEvidence("microstrategy", "growth", ("cv_mention_pending_review",)),
        )))
        self.assertEqual(evaluate_technical_fit(job, profile)["technical_fit"], "MEDIUM")
        technical = replace(profile.preferences.technical, cv_mentions_count_as_match=True)
        profile = replace(profile, preferences=replace(profile.preferences, technical=technical))
        result = evaluate_technical_fit(job, profile)
        self.assertEqual(result["technical_fit"], "HIGH")
        self.assertEqual(result["cv_matched_required_groups"][0]["matched_by"], ["microstrategy"])
        self.assertEqual(profile.evidence.skills[0].status, "growth")
        job["jobDescription"] = "Requirements:\n- Looker is required."
        self.assertEqual(evaluate_technical_fit(job, profile)["technical_fit"], "LOW")

    def test_cv_uses_preferred_labels_and_keeps_ambiguous_aliases_and_languages_out_of_scoring(self):
        concept = "http://data.europa.eu/esco/skill/"
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "skills.csv"
            with catalog.open("w", encoding="utf-8", newline="") as file:
                csv.writer(file).writerows([
                    ("conceptUri", "preferredLabel", "altLabels", "inScheme", "reuseLevel"),
                    (concept + "config", "configuration management tools", "Bcfg2\ngit", "", "sector-specific"),
                    (concept + "warehouse", "perform warehousing operations", "warehouse", "", "cross-sector"),
                    (concept + "computer", "computer science", "", "", "cross-sector"),
                    (concept + "danish", "Danish", "", "http://data.europa.eu/esco/concept-scheme/skill-language-groups", "transversal"),
                ])
            vocab = merge_esco_skills(load_skill_taxonomy(), [catalog])
            skills, review = cv_skill_evidence(
                "Built a data warehouse.\nTechnical skills: Python, Git\n"
                "Education & Languages\nComputer Science\nDanish: beginner",
                vocab,
            )
        self.assertEqual({item["name"] for item in skills}, {"python", concept + "config"})
        config = next(item for item in skills if item["name"] == concept + "config")
        self.assertEqual(config["label"], "configuration management tools")
        self.assertEqual(config["matched_terms"], ["git"])
        self.assertEqual({item["name"] for item in review["esco_mentions"]}, {concept + "warehouse", concept + "computer"})
        self.assertEqual([item["label"] for item in review["language_mentions"]], ["Danish"])

    def test_esco_context_is_distinct_from_an_explicit_skill_requirement(self):
        concept = "http://data.europa.eu/esco/skill/example-data-engineering"
        taxonomy = SkillVocabulary({**load_skill_taxonomy(), concept: ("data engineering",)})
        job = {
            "jobTitle": "Senior Data Engineer",
            "jobDescription": "Requirements:\n- 5 years of data engineering experience\n- SQL",
        }
        requirements = extract_job_requirements(job, taxonomy)
        self.assertEqual(requirements["required_skills"], ["sql"])
        self.assertIn(concept, requirements["mentioned_skills"])
        job["jobDescription"] = "<h2>Requirements</h2><ul><li>Data engineering</li><li>SQL</li></ul>"
        self.assertEqual(set(extract_job_requirements(job, taxonomy)["required_skills"]), {"sql", concept})

    def test_import_and_replay_uses_cv_evidence_without_renaming(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cv = root / "cv.txt"
            cv.write_text("Built data pipelines with SQL, Python and dbt.", encoding="utf-8")
            with patch.dict(os.environ, {"JOB_RADAR_PROFILES_DIR": str(root / "profiles")}):
                cli.main([
                    "--profile", "candidate", "--cv", str(cv),
                    "--snapshot", str(ROOT / "examples" / "sample_jobs.json"),
                    "--data-dir", str(root / "output"),
                ])
            self.assertTrue((root / "profiles" / "candidate.local.json").is_file())
            reports = root / "output" / "profiles" / "candidate" / "processed"
            report, = reports.glob("*.json")
            jobs = json.loads(report.read_text(encoding="utf-8"))
            matched = next(job for job in jobs if job["id"] == "demo:engineering-complete")
            self.assertEqual(matched["decision"], "REVIEW")
            self.assertIn("still need verification", matched["evaluation"]["technical"]["reason"])

    def test_import_uses_esco_and_saves_a_loadable_private_profile(self):
        uri = "http://data.europa.eu/esco/skill/demo-fixture"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config"
            profiles = config / "profiles"
            profiles.mkdir(parents=True)
            for source in ("skill_taxonomy.json", "profiles/demo.json"):
                (config / source).write_bytes((ROOT / "config" / source).read_bytes())
            cv = root / "cv.txt"
            cv.write_text("Built pipelines in Python.\nSkills: validated lakehouse contracts", encoding="utf-8")
            esco = root / "skills.csv"
            with esco.open("w", encoding="utf-8", newline="") as file:
                writer = csv.writer(file)
                writer.writerows([
                    ("conceptUri", "preferredLabel", "altLabels"),
                    (uri, "validate lakehouse contracts", "validated lakehouse contracts\ncommon label"),
                    (f"{uri}-other", "other concept", "common label"),
                ])
            args = ["--profile", "candidate", "--cv", str(cv), "--config-dir", str(config),
                    "--esco-skills", str(esco)]
            cli.main(args)
            saved = profiles / "candidate.local.json"
            compiled = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual({skill["name"] for skill in compiled["evidence"]["skills"]}, {"python", uri})
            self.assertTrue(all(skill["status"] == "growth" for skill in compiled["evidence"]["skills"]))
            self.assertEqual(compiled["evidence"]["work_authorizations"], [])
            with self.assertRaises(SystemExit):
                cli.main(args)
            self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), compiled)
            self.assertEqual(load_profile("candidate", profiles_directory=profiles).profile_id, "candidate")

            vocab = merge_esco_skills(load_skill_taxonomy(), [esco])
            self.assertEqual(extract_skills("common label", vocab), [])
            self.assertIn(uri, extract_skills("validated lakehouse contracts", vocab))

    def test_extracts_docx_paragraphs(self):
        with tempfile.TemporaryDirectory() as directory:
            cv = Path(directory) / "cv.docx"
            document = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                        '<w:body><w:p><w:r><w:t>Python and SQL</w:t></w:r></w:p></w:body></w:document>')
            with zipfile.ZipFile(cv, "w") as archive:
                archive.writestr("word/document.xml", document)
            self.assertEqual(extract_cv_text(cv), "Python and SQL")
