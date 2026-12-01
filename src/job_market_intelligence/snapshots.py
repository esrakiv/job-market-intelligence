"""Load saved job snapshots for replay without calling job sources."""

import json
from pathlib import Path
from urllib.parse import urlsplit

from job_market_intelligence.job_api_client import normalize_jobicy_job


def read_snapshots(paths: list[Path]) -> list[dict]:
    batches = []
    for path in paths:
        path = path.expanduser()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"Could not read snapshot {path}: {error}") from error
        jobs = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(jobs, list):
            raise ValueError(f"Snapshot {path} must contain a jobs array")
        documentation = payload.get("documentationUrl")
        legacy_jobicy = (
            isinstance(documentation, str)
            and urlsplit(documentation).hostname in {"jobi.cy", "jobicy.com", "www.jobicy.com"}
            and bool(payload.get("apiVersion"))
        )
        normalized_jobs = []
        for index, job in enumerate(jobs, start=1):
            if (
                legacy_jobicy and isinstance(job, dict) and not job.get("source")
                and (type(job.get("id")) is int or (
                    isinstance(job.get("id"), str) and job["id"].strip()
                ))
            ):
                job = normalize_jobicy_job(job)
            if not isinstance(job, dict) or any(
                not isinstance(job.get(field), str) or not job[field].strip()
                for field in ("id", "source", "jobTitle", "companyName")
            ):
                raise ValueError(
                    f"Snapshot {path}, job {index}: expected non-empty "
                    "id, source, jobTitle, and companyName"
                )
            normalized_jobs.append(job)
        batches.append({
            "path": str(path),
            "title": payload.get("searchTitle") or "snapshot",
            "industry": payload.get("searchIndustry") or "snapshot",
            "jobs": normalized_jobs,
        })
    return batches
