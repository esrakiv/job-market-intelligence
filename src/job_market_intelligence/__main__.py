import argparse
import logging
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path

from job_market_intelligence.configuration import discover_config_directory, resolve_profiles_directory
from job_market_intelligence.job_api_client import (
    ingest_job,
    transform_jobs,
    save_run_metadata,
)
from job_market_intelligence.matching import (
    load_skill_taxonomy,
    validate_profile_skills,
)
from job_market_intelligence.profiles import load_profile
from job_market_intelligence.profiles.cv import write_cv_profile
from job_market_intelligence.profiles.runtime import build_profile_runtime
from job_market_intelligence.matching.skills import merge_esco_skills
from job_market_intelligence.search import build_search_plan, load_role_taxonomy
from job_market_intelligence.snapshots import read_snapshots
from job_market_intelligence.sources import FetchPolicy

logger = logging.getLogger(__name__)


def build_parser():
    environment_profile = os.getenv("JOB_RADAR_PROFILE") or None
    parser = argparse.ArgumentParser(
        description="Collect and evaluate jobs for a candidate profile",
    )
    parser.add_argument(
        "--profile",
        default=environment_profile,
        required=environment_profile is None,
        help=(
            "Profile name or JSON path. Required unless "
            "JOB_RADAR_PROFILE is set"
        ),
    )
    parser.add_argument(
        "--config-dir",
        default=None,
        help="Directory containing profiles and shared taxonomies",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Base directory for raw, evaluation, report, and metadata outputs",
    )
    parser.add_argument(
        "--snapshot",
        action="append",
        type=Path,
        metavar="PATH",
        help="Replay a normalized JSON jobs snapshot without source requests; repeat for multiple snapshots",
    )
    parser.add_argument("--cv", type=Path, metavar="FILE", help="Create a private profile from a local CV")
    parser.add_argument("--cv-template", type=Path, metavar="FILE", help="JSON profile whose search preferences are copied into the new profile")
    parser.add_argument(
        "--esco-skills", action="append", type=Path, metavar="CSV",
        help="Import an official ESCO skills CSV. Repeat for additional languages.",
    )
    parser.add_argument(
        "--fetch-mode",
        choices=("cache-first", "offline", "refresh"),
        default="cache-first",
        help=(
            "Turkey-source network policy: reuse a fresh cache, require an "
            "existing cache, or force a live refresh"
        ),
    )
    parser.add_argument(
        "--cache-ttl-hours",
        type=float,
        default=24.0,
        help="Fresh-cache lifetime for Turkey sources (default: 24 hours)",
    )
    parser.add_argument(
        "--careerjet-request-budget",
        type=int,
        default=5,
        help="Maximum live CareerJet API calls in one run (default: 5)",
    )
    parser.add_argument(
        "--careerjet-daily-request-budget",
        type=int,
        default=5,
        help=(
            "Local cross-run CareerJet safety ceiling per UTC day "
            "(default: 5)"
        ),
    )
    parser.add_argument(
        "--kariyernet-request-budget",
        type=int,
        default=40,
        help="Maximum live Kariyer.net requests in one run (default: 40)",
    )
    parser.add_argument(
        "--source",
        action="append",
        default=None,
        help=(
            "Run only this profile-enabled source; repeat to select more "
            "than one"
        ),
    )
    parser.add_argument(
        "--careerjet-smoke-test",
        action="store_true",
        help=(
            "Make exactly one CareerJet query with page_size=5; implies "
            "--source careerjet and --fetch-mode refresh"
        ),
    )
    return parser


def collect_live_jobs(args, parser, profile, config_directory, output_root):
    search_plan = build_search_plan(
        profile,
        role_taxonomy_path=config_directory / "role_taxonomy.json",
        source_catalog_path=config_directory / "source_catalog.json",
    )
    selected_sources = tuple(args.source or ())
    if args.careerjet_smoke_test:
        if selected_sources and selected_sources != ("careerjet",):
            parser.error(
                "--careerjet-smoke-test cannot be combined with another "
                "--source"
            )
        selected_sources = ("careerjet",)
    if selected_sources:
        unknown_sources = set(selected_sources) - set(
            search_plan.enabled_sources
        )
        if unknown_sources:
            parser.error(
                "Selected source is not enabled by this profile: "
                + ", ".join(sorted(unknown_sources))
            )
        search_plan = replace(
            search_plan,
            sources=tuple(
                source
                for source in search_plan.sources
                if source.source in selected_sources
            ),
        )
    if args.fetch_mode == "offline" and not args.careerjet_smoke_test:
        unsupported = set(search_plan.enabled_sources) - {"careerjet", "kariyernet"}
        if unsupported:
            parser.error(
                "--fetch-mode offline has no cache adapter for "
                + ", ".join(sorted(unsupported))
                + "; use --snapshot for a network-free evaluation"
            )
    fetch_policy = FetchPolicy(
        mode="refresh" if args.careerjet_smoke_test else args.fetch_mode,
        cache_ttl_hours=args.cache_ttl_hours,
        careerjet_request_budget=(
            1
            if args.careerjet_smoke_test
            else args.careerjet_request_budget
        ),
        careerjet_daily_request_budget=(
            args.careerjet_daily_request_budget
        ),
        careerjet_query_limit=1 if args.careerjet_smoke_test else None,
        careerjet_page_size=5 if args.careerjet_smoke_test else None,
        kariyernet_request_budget=args.kariyernet_request_budget,
    )
    logger.info("Enabled sources: %s", ", ".join(search_plan.enabled_sources))
    raw_files, total_fetched = ingest_job(search_plan, output_root, fetch_policy=fetch_policy)
    observed_sources = () if args.careerjet_smoke_test else search_plan.enabled_sources
    return raw_files, total_fetched, observed_sources


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cv_template and not args.cv:
        parser.error("--cv-template requires --cv")
    if args.cv and (args.source or args.careerjet_smoke_test or args.fetch_mode == "refresh"):
        parser.error("--cv can import a profile and replay snapshots without running live sources")
    if args.snapshot and (
        args.source or args.careerjet_smoke_test or args.fetch_mode == "refresh"
    ):
        parser.error(
            "--snapshot cannot be combined with --source, "
            "--careerjet-smoke-test, or --fetch-mode refresh"
        )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )

    config_directory = discover_config_directory(args.config_dir)
    skill_taxonomy = load_skill_taxonomy(config_directory / "skill_taxonomy.json")
    esco_paths = args.esco_skills or [
        Path(value) for value in os.getenv("JOB_RADAR_ESCO_SKILLS", "").split(os.pathsep) if value
    ]
    if esco_paths:
        try:
            skill_taxonomy = merge_esco_skills(skill_taxonomy, esco_paths)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    if args.cv:
        try:
            path, count, review_count, language_count = write_cv_profile(
                args.profile,
                args.cv,
                args.cv_template or config_directory / "profiles" / "demo.json",
                resolve_profiles_directory(config_directory / "profiles" if args.config_dir else None),
                skill_taxonomy,
            )
        except (OSError, ValueError, KeyError) as error:
            parser.error(str(error))
        print(f"Profile saved: {path}")
        print(f"Skills mentioned in the CV: {count}")
        if review_count or language_count:
            print(f"Review only: {review_count} ESCO matches and {language_count} language mentions")
        if not args.snapshot:
            print(f"Run with --profile {args.profile}. Review its search preferences before a live run.")
            return
    profile = load_profile(
        args.profile,
        profiles_directory=(
            config_directory / "profiles"
            if args.config_dir is not None
            else None
        ),
    )
    runtime = build_profile_runtime(
        profile,
        data_directory=args.data_dir,
        output_policy_path=config_directory / "runtime.json",
        profile_reference=args.profile,
    )
    role_taxonomy = load_role_taxonomy(config_directory / "role_taxonomy.json")
    validate_profile_skills(profile, skill_taxonomy)
    run_id = os.getenv("JOB_RADAR_RUN_ID", "manual")

    logger.info("Starting Job Radar pipeline")
    logger.info("Run ID: %s", run_id)
    logger.info("Candidate profile: %s", profile.profile_id)

    if args.snapshot:
        try:
            raw_files = read_snapshots(args.snapshot)
        except ValueError as error:
            parser.error(str(error))
        total_fetched = sum(len(batch["jobs"]) for batch in raw_files)
        input_mode = "snapshot"
        observed_sources = None
    else:
        raw_files, total_fetched, observed_sources = collect_live_jobs(
            args, parser, profile, config_directory, runtime.output_root
        )
        input_mode = "live"

    logger.info("Received %s jobs before deduplication (%s)", total_fetched, input_mode)

    # 2. TRANSFORM + EVALUATE
    evaluation_stats = {}
    (
        all_jobs,
        evaluated_jobs,
        decision_buckets,
    ) = transform_jobs(
        raw_files,
        profile,
        runtime.output_root,
        role_taxonomy,
        skill_taxonomy,
        input_mode=input_mode,
        evaluation_stats=evaluation_stats,
        observed_sources=observed_sources,
    )

    unique_jobs = len(all_jobs)
    source_counts = dict(
        Counter(job.get("source", "unknown") for job in all_jobs)
    )

    apply_jobs = decision_buckets["APPLY"]
    review_jobs = decision_buckets["REVIEW"]
    skip_jobs = decision_buckets["SKIP"]
    direct_target_jobs = [
        job
        for job in evaluated_jobs
        if job["evaluation"]["role"]["role_fit"] == "HIGH"
    ]

    # 3. METADATA
    save_run_metadata(
        total_fetched=total_fetched,
        unique_jobs=unique_jobs,
        apply_jobs=len(apply_jobs),
        review_jobs=len(review_jobs),
        skip_jobs=len(skip_jobs),
        run_id=run_id,
        source_counts=source_counts,
        profile_metadata=runtime.metadata,
        output_root=runtime.output_root,
        input_mode=input_mode,
        evaluation_stats=evaluation_stats,
    )

    logger.info(
        "Pipeline completed | fetched=%s unique=%s direct_targets=%s "
        "apply=%s review=%s skip=%s",
        total_fetched,
        unique_jobs,
        len(direct_target_jobs),
        len(apply_jobs),
        len(review_jobs),
        len(skip_jobs),
    )

    print("\n=== JOB RADAR SUMMARY ===")
    print(f"Profile: {profile.profile_id}")
    print(f"Input mode: {input_mode}")
    print(f"Jobs read: {total_fetched}")
    print(f"Unique:  {unique_jobs}")
    print(
        f"Evaluations: {evaluation_stats.get('new', 0)} new, "
        f"{evaluation_stats.get('changed', 0)} refreshed, "
        f"{evaluation_stats.get('unchanged', 0)} reused"
    )
    print(f"Cross-source duplicates: {evaluation_stats.get('cross_source_duplicates', 0)}")
    print(f"Newly inactive: {evaluation_stats.get('deactivated', 0)}")
    print(f"Direct target roles: {len(direct_target_jobs)}")
    print(f"APPLY:   {len(apply_jobs)}")
    print(f"REVIEW:  {len(review_jobs)}")
    print(f"SKIP:    {len(skip_jobs)}")
    print(f"Shortlist reports: {runtime.output_root / 'reports'}")
    print(f"Evaluation details: {runtime.output_root / 'processed'}")

    if apply_jobs:
        print("\n=== APPLY ===")

        for job in apply_jobs:
            print(
                f"- {job['jobTitle']} | "
                f"{job['companyName']} | "
                f"{job.get('jobGeo', 'Unknown')}"
            )



    if review_jobs:
        print("\n=== REVIEW ===")

        for job in review_jobs:
            reasons = "; ".join(job.get("decision_reasons", []))
            print(
                f"- {job['jobTitle']} | "
                f"{job['companyName']} | "
                f"{job.get('jobGeo', 'Unknown')} | "
                f"{reasons}"
            )

if __name__ == "__main__":
    main()
