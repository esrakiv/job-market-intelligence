"""CareerJet v4 API adapter with zero-call tests and a hard live budget."""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from job_market_intelligence.matching.text import normalize_matching_text
from job_market_intelligence.sources.cache import (
    DailyRequestBudget,
    FetchPolicy,
    RequestBudget,
    SourceCache,
    prune_source_snapshots,
    save_source_snapshot,
)


logger = logging.getLogger(__name__)

CAREERJET_API_URL = "https://search.api.careerjet.net/v4/query"
CAREERJET_TIMEOUT_SECONDS = 30
CAREERJET_CACHE_RETENTION_HOURS = 24.0


class CareerjetConfigurationError(RuntimeError):
    """Raised when a live CareerJet call lacks official API inputs."""


def _title_matches_source_plan(title: str, source_plan) -> bool:
    normalized_title = normalize_matching_text(title or "")
    if any(
        normalize_matching_text(term) in normalized_title
        for term in source_plan.title_exclude_terms
    ):
        return False
    if not source_plan.title_post_filter_terms:
        return True
    return any(
        normalize_matching_text(term) in normalized_title
        for term in source_plan.title_post_filter_terms
    )


def _live_credentials() -> dict[str, str]:
    mapping = {
        "api_key": "CAREERJET_API_KEY",
        "user_ip": "CAREERJET_USER_IP",
        "user_agent": "CAREERJET_USER_AGENT",
        "referer": "CAREERJET_REFERER",
    }
    values = {name: os.getenv(variable, "").strip() for name, variable in mapping.items()}
    missing = [mapping[name] for name, value in values.items() if not value]
    if missing:
        raise CareerjetConfigurationError(
            "Live CareerJet access requires official publisher inputs: "
            + ", ".join(missing)
        )
    return values


def _publisher_namespace(output_root: str | Path) -> str:
    """Bind cached tracking results to one publisher key/referer pair."""

    cache_directory = Path(output_root) / "cache" / "careerjet"
    marker_path = cache_directory / "publisher_namespace.txt"
    api_key = os.getenv("CAREERJET_API_KEY", "").strip()
    referer = os.getenv("CAREERJET_REFERER", "").strip()
    if api_key and referer:
        referer_host = urlparse(referer).netloc.casefold()
        namespace = hashlib.sha256(
            f"{api_key}|{referer_host}".encode("utf-8")
        ).hexdigest()[:20]
        cache_directory.mkdir(parents=True, exist_ok=True)
        marker_path.write_text(namespace, encoding="utf-8")
        return namespace
    try:
        namespace = marker_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "unconfigured"
    return namespace or "unconfigured"


def _validate_response(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise RuntimeError("CareerJet API response must be an object")
    response_type = data.get("type")
    if response_type != "JOBS":
        message = data.get("message") or "unexpected response type"
        raise RuntimeError(
            f"CareerJet did not return job results: {response_type} - {message}"
        )
    if not isinstance(data.get("jobs"), list):
        raise RuntimeError("CareerJet API response is missing the jobs list")
    return data


def _request_params(request, policy: FetchPolicy) -> dict[str, Any]:
    params = request.params_dict()
    if policy.careerjet_page_size is not None:
        params["page_size"] = policy.careerjet_page_size
    return params


def _fetch_response(
    request,
    policy: FetchPolicy,
    budget: RequestBudget,
    daily_budget: DailyRequestBudget,
) -> dict[str, Any]:
    credentials = _live_credentials()
    params = _request_params(request, policy)
    params.update(
        {
            "user_ip": credentials["user_ip"],
            "user_agent": credentials["user_agent"],
        }
    )
    budget.consume(request.label)
    daily_budget.consume(request.label)
    response = requests.get(
        CAREERJET_API_URL,
        params=params,
        auth=(credentials["api_key"], ""),
        headers={
            "Accept": "application/json",
            "Referer": credentials["referer"],
            "User-Agent": credentials["user_agent"],
        },
        timeout=CAREERJET_TIMEOUT_SECONDS,
    )
    if response.status_code in {403, 429}:
        retry_after = response.headers.get("Retry-After")
        suffix = f"; Retry-After={retry_after}" if retry_after else ""
        raise RuntimeError(
            f"CareerJet API returned HTTP {response.status_code}{suffix}; "
            "the adapter will not retry and spend more quota"
        )
    response.raise_for_status()
    return _validate_response(response.json())


def _publication_date(value: Any) -> str | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(str(value))
    except (TypeError, ValueError, OverflowError):
        return str(value)
    return parsed.isoformat()


def _is_recent(publication_date: str | None, max_age_days: int) -> bool:
    if not publication_date:
        return True
    try:
        published = datetime.fromisoformat(
            publication_date.replace("Z", "+00:00")
        ).date()
    except ValueError:
        try:
            published = date.fromisoformat(publication_date)
        except ValueError:
            return True
    return published >= date.today() - timedelta(days=max_age_days)


def normalize_careerjet_job(job: dict[str, Any]) -> dict[str, Any] | None:
    title = str(job.get("title") or "").strip()
    url = str(job.get("url") or "").strip()
    company = str(job.get("company") or "").strip()
    location = job.get("locations") or job.get("location") or "Unknown"
    if isinstance(location, list):
        location = ", ".join(str(item) for item in location if item)
    location = str(location)
    description = str(job.get("description") or "").strip()
    if not title or not url:
        return None

    source_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    remote = any(
        term in normalize_matching_text(" ".join([title, location, description]))
        for term in ("remote", "uzaktan")
    )
    return {
        "id": f"careerjet:{source_id}",
        "source": "careerjet",
        "sourceJobId": source_id,
        "url": url,
        "jobTitle": title,
        "companyName": company,
        "companyLogo": None,
        "jobIndustry": [],
        "jobType": ["Full time"],
        "jobGeo": location,
        "jobCountry": "Turkey",
        "jobLevel": "",
        "jobExcerpt": description,
        "jobDescription": description,
        "pubDate": _publication_date(job.get("date")),
        "remote": remote,
        "descriptionCompleteness": "excerpt_only",
    }


def _request_key(
    request,
    policy: FetchPolicy,
    publisher_namespace: str,
) -> dict[str, Any]:
    return {
        "adapter_version": 2,
        "publisher_namespace": publisher_namespace,
        "query": request.query,
        "params": _request_params(request, policy),
    }


def ingest_careerjet_jobs(
    source_plan,
    output_root: str | Path,
    fetch_policy: FetchPolicy | None = None,
):
    policy = fetch_policy or FetchPolicy()
    cache = SourceCache(output_root, "careerjet", policy)
    cache.prune("query", CAREERJET_CACHE_RETENTION_HOURS)
    prune_source_snapshots(
        output_root,
        "careerjet",
        CAREERJET_CACHE_RETENTION_HOURS,
    )
    budget = RequestBudget("CareerJet", policy.careerjet_request_budget)
    daily_budget = DailyRequestBudget(
        "CareerJet",
        policy.careerjet_daily_request_budget,
        cache.root,
    )
    publisher_namespace = _publisher_namespace(output_root)
    requests_to_run = source_plan.requests
    if policy.careerjet_query_limit is not None:
        requests_to_run = requests_to_run[: policy.careerjet_query_limit]

    responses: list[tuple[Any, dict[str, Any] | None]] = []
    missing_requests = []
    for request in requests_to_run:
        request_key = _request_key(
            request,
            policy,
            publisher_namespace,
        )
        cached = cache.load("query", request_key)
        responses.append((request, cached))
        if cached is None:
            missing_requests.append(request)

    budget.ensure_capacity(len(missing_requests))
    daily_budget.ensure_capacity(len(missing_requests))

    jobs_by_id: dict[str, dict[str, Any]] = {}
    for request, data in responses:
        if data is None:
            data = _fetch_response(
                request,
                policy,
                budget,
                daily_budget,
            )
            cache.store(
                "query",
                _request_key(request, policy, publisher_namespace),
                data,
            )
        else:
            data = _validate_response(data)

        for raw_job in data.get("jobs", []):
            normalized = normalize_careerjet_job(raw_job)
            if normalized is None:
                continue
            if not _is_recent(
                normalized.get("pubDate"),
                source_plan.max_age_days,
            ):
                continue
            if not _title_matches_source_plan(normalized["jobTitle"], source_plan):
                continue
            existing = jobs_by_id.setdefault(normalized["id"], normalized)
            matched = existing.setdefault("matchedSourceQueries", [])
            if request.query not in matched:
                matched.append(request.query)

    jobs = list(jobs_by_id.values())
    snapshot = {
        "source": "careerjet",
        "cacheMode": policy.mode,
        "plannedQueries": len(requests_to_run),
        "liveRequests": budget.used,
        "requestBudget": budget.limit,
        "dailyRequestBudget": daily_budget.limit,
        "jobCount": len(jobs),
        "jobs": jobs,
    }
    path = save_source_snapshot(snapshot, "careerjet", output_root)
    return {
        "title": "profile queries",
        "industry": "careerjet",
        "path": path,
    }, len(jobs)
