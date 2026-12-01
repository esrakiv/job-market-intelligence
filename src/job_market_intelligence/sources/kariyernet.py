"""Low-rate Kariyer.net public search/detail adapter with local caching."""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from job_market_intelligence.matching.text import normalize_matching_text
from job_market_intelligence.sources.cache import (
    FetchPolicy,
    RequestBudget,
    SourceCache,
    save_source_snapshot,
)


logger = logging.getLogger(__name__)

KARIYER_BASE_URL = "https://www.kariyer.net"
KARIYER_TIMEOUT_SECONDS = 30
KARIYER_REQUEST_DELAY_SECONDS = 1.0
KARIYER_DEFAULT_USER_AGENT = (
    "JobRadar/1.0 (personal job search; no application automation)"
)
BLOCK_MARKERS = (
    "access denied",
    "security check",
    "captcha",
    "cf-chl-captcha",
)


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


def _page_url(base_url: str, page_number: int) -> str:
    if page_number <= 1:
        return base_url
    return f"{base_url.rstrip('/')}-{page_number}"


def _validate_html(html: str, *, kind: str, url: str):
    normalized = normalize_matching_text(html[:20000])
    if any(marker in normalized for marker in BLOCK_MARKERS):
        raise RuntimeError(f"Kariyer.net returned a block page for {url}")
    soup = BeautifulSoup(html, "html.parser")
    if soup.title is None:
        raise RuntimeError(f"Kariyer.net returned malformed {kind} HTML for {url}")
    if kind == "detail" and soup.select_one('[data-test="job-title"]') is None:
        raise RuntimeError(
            f"Kariyer.net detail contract changed or the job expired: {url}"
        )


def _fetch_html(
    url: str,
    *,
    kind: str,
    cache: SourceCache,
    budget: RequestBudget,
) -> str:
    request_key = {"adapter_version": 1, "url": url}
    cached = cache.load(kind, request_key)
    if cached is not None:
        html = str(cached.get("html") or "")
        _validate_html(html, kind=kind, url=url)
        return html

    budget.consume(url)
    response = requests.get(
        url,
        headers={
            "User-Agent": os.getenv(
                "KARIYERNET_USER_AGENT",
                KARIYER_DEFAULT_USER_AGENT,
            ),
            "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.7",
        },
        timeout=KARIYER_TIMEOUT_SECONDS,
    )
    if response.status_code in {403, 429}:
        raise RuntimeError(
            f"Kariyer.net returned HTTP {response.status_code}; "
            "the adapter will not bypass or retry the block"
        )
    response.raise_for_status()
    html = response.text
    _validate_html(html, kind=kind, url=url)
    cache.store(kind, request_key, {"html": html})
    time.sleep(KARIYER_REQUEST_DELAY_SECONDS)
    return html


def parse_kariyernet_search(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    cards = []
    for container in soup.select('[data-test="ad-card"]'):
        link = container.select_one('a[data-test="ad-card-item"][href]')
        title = container.select_one('[data-test="ad-card-title"]')
        if link is None or title is None:
            continue
        href = str(link.get("href") or "")
        id_match = re.search(r"-(\d+)(?:[/?#]|$)", href)
        if not id_match:
            continue
        company = container.select_one('[data-test="subtitle"]')
        location = container.select_one('[data-test="location"]')
        work_model = container.select_one('[data-test="work-model"]')
        work_type = container.get("worktypetext") or container.get("worktype")
        date = container.select_one('[data-test="ad-date-item-date-other"]')
        cards.append(
            {
                "source_id": id_match.group(1),
                "url": urljoin(KARIYER_BASE_URL, href),
                "title": title.get_text(" ", strip=True),
                "company": (
                    company.get_text(" ", strip=True) if company else ""
                ),
                "location": (
                    location.get_text(" ", strip=True) if location else ""
                ),
                "work_model": (
                    work_model.get_text(" ", strip=True)
                    if work_model
                    else ""
                ),
                "work_type": str(work_type or ""),
                "relative_date": (
                    date.get_text(" ", strip=True) if date else ""
                ),
                "industry": str(container.get("sectorname") or ""),
            }
        )
    return cards


def _parse_turkish_date(value: str) -> str | None:
    try:
        return datetime.strptime(value, "%d.%m.%Y").date().isoformat()
    except ValueError:
        return None


def _detail_dates(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    publication_node = soup.select_one("[lastpublishdate]")
    publication_date = None
    if publication_node is not None:
        publication_date = _parse_turkish_date(
            str(publication_node.get("lastpublishdate") or "")
        )

    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    match = re.search(r"\b(\d{2}\.\d{2}\.\d{4})\b", title)
    if not match:
        return publication_date, None
    return publication_date, _parse_turkish_date(match.group(1))


def _is_recent(publication_date: str | None, max_age_days: int) -> bool:
    if not publication_date:
        return True
    try:
        published = date.fromisoformat(publication_date)
    except ValueError:
        return True
    return published >= date.today() - timedelta(days=max_age_days)


def _is_remote_card(card: dict[str, Any]) -> bool:
    text = normalize_matching_text(
        " ".join(
            [
                str(card.get("work_model") or ""),
                str(card.get("location") or ""),
                str(card.get("title") or ""),
            ]
        )
    )
    return "remote" in text or "uzaktan" in text


def normalize_kariyernet_detail(
    html: str,
    search_card: dict[str, Any],
) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    title_node = soup.select_one('[data-test="job-title"]')
    company_node = soup.select_one('[data-test="company-name"]')
    location_node = soup.select_one('[data-test="company-location"]')
    description_node = soup.select_one(
        '[data-test="qualifications-and-job-description"]'
    )
    if title_node is None or description_node is None:
        raise RuntimeError(
            f"Kariyer.net detail is missing title or description: "
            f"{search_card['url']}"
        )

    description_html = description_node.decode_contents().strip()
    criteria = soup.select_one(".aligment-container")
    if criteria is not None:
        criteria_text = criteria.get_text(" ", strip=True)
        if criteria_text:
            description_html += (
                "<h3>Aday Kriterleri</h3><p>" + criteria_text + "</p>"
            )
    description_text = BeautifulSoup(
        description_html,
        "html.parser",
    ).get_text(" ", strip=True)

    title = title_node.get_text(" ", strip=True)
    company = (
        company_node.get_text(" ", strip=True)
        if company_node
        else search_card.get("company", "")
    )
    location = (
        location_node.get_text(" ", strip=True)
        if location_node
        else search_card.get("location", "")
    )
    work_model = str(search_card.get("work_model") or "")
    work_type = str(search_card.get("work_type") or "")
    remote = any(
        term in normalize_matching_text(" ".join([work_model, location]))
        for term in ("remote", "uzaktan")
    )
    publication_date, updated_date = _detail_dates(soup)

    return {
        "id": f"kariyernet:{search_card['source_id']}",
        "source": "kariyernet",
        "sourceJobId": search_card["source_id"],
        "url": search_card["url"],
        "jobTitle": title,
        "companyName": company,
        "companyLogo": None,
        "jobIndustry": [search_card.get("industry", "")],
        "jobType": [work_type] if work_type else [],
        "jobGeo": location,
        "jobCountry": "Turkey",
        "jobLevel": "",
        "jobExcerpt": " ".join(description_text.split()[:70]),
        "jobDescription": description_html,
        "pubDate": publication_date or updated_date,
        "updatedDate": updated_date,
        "remote": remote,
        "workModel": work_model,
    }


def ingest_kariyernet_jobs(
    source_plan,
    output_root: str | Path,
    fetch_policy: FetchPolicy | None = None,
):
    policy = fetch_policy or FetchPolicy()
    cache = SourceCache(output_root, "kariyernet", policy)
    budget = RequestBudget("Kariyer.net", policy.kariyernet_request_budget)
    jobs_by_id: dict[str, dict[str, Any]] = {}
    seen_search_ids: set[str] = set()

    for request in source_plan.requests:
        params = request.params_dict()
        base_url = str(params["url"])
        max_pages = int(params.get("max_pages", 1))
        remote_only = bool(params.get("remote_only", False))
        query_cards: list[dict[str, Any]] = []

        for page_number in range(1, max_pages + 1):
            url = _page_url(base_url, page_number)
            html = _fetch_html(
                url,
                kind="search",
                cache=cache,
                budget=budget,
            )
            page_cards = parse_kariyernet_search(html)
            new_cards = [
                card
                for card in page_cards
                if card["source_id"] not in seen_search_ids
            ]
            if not page_cards:
                break
            for card in new_cards:
                seen_search_ids.add(card["source_id"])
                if (
                    _title_matches_source_plan(card["title"], source_plan)
                    and (not remote_only or _is_remote_card(card))
                ):
                    query_cards.append(card)
            if not new_cards:
                break

        for card in query_cards:
            detail_html = _fetch_html(
                card["url"],
                kind="detail",
                cache=cache,
                budget=budget,
            )
            job = normalize_kariyernet_detail(detail_html, card)
            if not _is_recent(job.get("pubDate"), source_plan.max_age_days):
                continue
            existing = jobs_by_id.setdefault(job["id"], job)
            matched = existing.setdefault("matchedSourceQueries", [])
            if request.query not in matched:
                matched.append(request.query)

    jobs = list(jobs_by_id.values())
    snapshot = {
        "source": "kariyernet",
        "cacheMode": policy.mode,
        "liveRequests": budget.used,
        "requestBudget": budget.limit,
        "jobCount": len(jobs),
        "jobs": jobs,
    }
    path = save_source_snapshot(snapshot, "kariyernet", output_root)
    return {
        "title": "profile queries",
        "industry": "kariyernet",
        "path": path,
    }, len(jobs)
