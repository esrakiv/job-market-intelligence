import json
import logging
import re
import time
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from langdetect import DetectorFactory, detect_langs
from langdetect.lang_detect_exception import LangDetectException

from job_market_intelligence.matching import (
    classify_role,
    extract_authorization_facts,
    extract_employment_types,
    extract_language_facts,
    extract_location_facts,
    extract_seniority_facts,
    match_authorization_to_profile,
    match_employment_to_profile,
    match_language_to_profile,
    match_location_to_profile,
    match_role_to_profile,
    match_seniority_to_profile,
    load_contextual_skills,
    load_skill_taxonomy,
    validate_profile_skills,
)
from job_market_intelligence.job_state import digest, sync_jobs
from job_market_intelligence.matching.skills import (
    extract_requirement_skills,
    extract_skills,
    is_esco_skill,
    skill_label,
)
from job_market_intelligence.profiles.runtime import output_root_for_profile, profile_fingerprint
from job_market_intelligence.search import load_role_taxonomy
from job_market_intelligence.matching.text import normalize_matching_text
from job_market_intelligence.sources import (
    FetchPolicy,
    ingest_careerjet_jobs,
    ingest_kariyernet_jobs,
)


DetectorFactory.seed = 0
logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
JOBICY_JOBS_URL = "https://jobicy.com/api/v2/remote-jobs"
ARBEITNOW_JOBS_URL = "https://www.arbeitnow.com/api/job-board-api"
ARBEITNOW_MAX_PAGES = 10
ARBEITNOW_PAGE_DELAY_SECONDS = 1
JOBINDEX_SEARCH_URL = "https://www.jobindex.dk/jobsoegning"
JOBINDEX_DETAIL_URL = "https://www.jobindex.dk/jobannonce"

JOBINDEX_MAX_PAGES = 5
JOBINDEX_REQUEST_DELAY_SECONDS = 0.5
JOBINDEX_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/140.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,da;q=0.8",
}
MIN_REQUIREMENT_DESCRIPTION_LENGTH = 500

REQUIRED_HEADINGS = {
    "requirements",
    "qualifications",
    "what we are looking for",
    "what we're looking for",
    "what we look for",
    "must have",
    "what you bring",
    "important to have",
    "the ideal candidate",

    # Arbeitnow / common job-posting variants
    "your profile",
    "your qualifications",
    "about you",
    "who you are",
    "what you'll bring",
    "what you’ll bring",
    "skills and qualifications",
    "experience and qualifications",
    "who we're looking for",
    "who we are looking for",
    "we are looking for",
    "you have hands-on experience with these, or something similar",

    # Common Danish headings on Jobindex and employer career pages.
    "kvalifikationer",
    "dine kvalifikationer",
    "faglige kvalifikationer",
    "vi forestiller os, at du",
    "vi søger dig, der",
    "om dig",
    "fagligt",
    "er det dig, vi leder efter",
    "mere konkret ser vi gerne, at du",
    # Common Turkish headings.
    "aranan nitelikler",
    "genel nitelikler",
    "nitelikler",
    "gereksinimler",
    "aranan özellikler",
    "aranan ozellikler",
    "senden beklediklerimiz",
    "bu rol için gerekenler",
    "bu rol icin gerekenler",
}
PREFERRED_HEADINGS = {
    "nice to have",
    "nice-to-have",
    "and it will be nice if you also",
    "preferred",
    "bonus",
    "additional skills",
    "you will be preferred if",
    "advantage",
    "plus",
    "tercih sebebidir",
    "tercihen",
    "artı puan",
    "arti puan",
    "avantajdır",
    "avantajdir",
}
SECONDARY_MARKERS = {
    "basic understanding",
    "familiarity",
    "exposure to",
    "working knowledge",
    "temel düzeyde",
    "temel duzeyde",
    "aşinalık",
    "asinalik",
}
STOP_HEADINGS = {
    "what you'll do",
    "what you’ll do",
    "responsibilities",
    "your role",
    "what we offer",
    "what's in it for you",
    "total rewards",
    "benefits",
    "location",
    "remote-first",
    "job description",
    "working environment",
    "application",
    "application & security clearance",
    "what matters most to us",

    "om rollen",
    "dine hovedopgaver",
    "vi tilbyder",
    "om os",
    "iş tanımı",
    "is tanimi",
    "sorumluluklar",
    "sunduğumuz imkanlar",
    "sundugumuz imkanlar",
    "yan haklar",
    "hakkımızda",
    "hakkimizda",
    "dit nye team",
    "our values",
    "what we have to offer",
}
REQUIRED_HEADINGS.update({
    "what you'll need",                       # Insify
    "what you would bring",                   # Mews
    "what really gets us excited about you",  # Contentstack
    "we imagine you're someone who",          # OOONO
    "your technical toolbox",                 # Daka
    "what will make you successful",          # Arla
    "what will help you succeed",             # Schneider Electric
    "hvem er du",                             # Middelfart
})

PREFERRED_HEADINGS.update({
    "even better if you've worked with",      # OOONO
})

STOP_HEADINGS.update({
    "what do we offer",
    "our stack",
    "the practical stuff",
    "personal competences",
    "diversity & inclusion",
    "keep your personal data safe",
    "iş tanımı",
    "is tanimi",
    "sorumluluklar",
    "sunduğumuz imkanlar",
    "sundugumuz imkanlar",
    "yan haklar",
    "hakkımızda",
    "hakkimizda",
})

STOP_HEADING_PREFIXES = {
    "why join",
    "how is it working at",
    "pay transparency",
    "hvorfor",
}

INLINE_SECTION_HEADINGS = (
    "what we are looking for",
    "what we're looking for",
    "what you'll need",
    "what you would bring",
    "what really gets us excited about you",
    "we imagine you're someone who",
    "your technical toolbox",
    "what will make you successful",
    "hvem er du",
    "even better if you've worked with",
    "nice to have",
    "and it will be nice if you also",
    "aranan nitelikler",
    "genel nitelikler",
    "nitelikler",
    "gereksinimler",
    "aranan özellikler",
    "aranan ozellikler",
    "senden beklediklerimiz",
    "tercih sebebidir",
    "tercihen",
    "personal competences",
    "what we offer",
    "what's in it for you",
    "what do we offer",
    "diversity & inclusion",
    "keep your personal data safe",
)

PREFERRED_LINE_MARKERS = (
    "nice to have",
    "nice-to-have",
    "would be a plus",
    "is a plus",
    "an advantage",
    "preferred but not required",
    "tercih sebebidir",
    "tercih nedenidir",
    "avantajdır",
    "avantajdir",
    "artı puan",
    "arti puan",
    "is a strong plus",
)


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------


def validate_response_schema(data):
    if not isinstance(data, dict):
        raise ValueError("API response must be a dictionary")
    if "jobs" not in data:
        raise ValueError("API response is missing 'jobs' key")
    if not isinstance(data["jobs"], list):
        raise ValueError("'jobs' must be a list")
    return True


def fetch_jobs(url, params=None):
    for attempt in range(3):
        try:
            response = requests.get(url, params=params, timeout=10)
            response.raise_for_status()
            data = response.json()
            validate_response_schema(data)
            return data
        except requests.HTTPError as error:
            status_code = error.response.status_code
            if status_code not in RETRYABLE_STATUS_CODES:
                raise
            logger.warning(
                "Attempt %s failed with status %s",
                attempt + 1,
                status_code,
            )
        except (requests.Timeout, requests.ConnectionError) as error:
            logger.warning(
                "Attempt %s failed due to network error: %s",
                attempt + 1,
                error,
            )

        if attempt < 2:
            time.sleep(2)

    raise RuntimeError("Job API request failed after three attempts")


def fetch_all_job_pages(params):
    all_jobs = []
    first_page = None
    cursor = None
    seen_cursors = set()
    pages_fetched = 0

    while True:
        page_params = dict(params)
        if cursor:
            page_params["cursor"] = cursor

        page = fetch_jobs(JOBICY_JOBS_URL, params=page_params)
        if first_page is None:
            first_page = dict(page)

        page_jobs = page.get("jobs", [])
        all_jobs.extend(page_jobs)
        pages_fetched += 1

        logger.info(
            "Fetched Jobicy page %s | tag=%s industry=%s jobs=%s has_more=%s",
            pages_fetched,
            params["tag"],
            params["industry"],
            len(page_jobs),
            page.get("hasMore", False),
        )

        next_cursor = page.get("nextCursor")
        if not next_cursor:
            break
        if next_cursor in seen_cursors:
            raise RuntimeError("Jobicy returned a repeated pagination cursor")

        seen_cursors.add(next_cursor)
        cursor = next_cursor

    combined_response = first_page or {"jobs": []}
    combined_response.update(
        {
            "jobs": all_jobs,
            "jobCount": len(all_jobs),
            "nextCursor": None,
            "hasMore": False,
            "pagesFetched": pages_fetched,
        }
    )
    return combined_response


def write_json_artifact(directory, prefix, data):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S-%f")
    with NamedTemporaryFile(
        dir=directory, prefix=f"{prefix}_{timestamp}_", suffix=".tmp",
        mode="w", encoding="utf-8", delete=False,
    ) as file:
        temporary_path = Path(file.name)
        try:
            json.dump(data, file, indent=4, ensure_ascii=False)
            file.close()
            destination = temporary_path.with_suffix(".json")
            temporary_path.replace(destination)
        finally:
            temporary_path.unlink(missing_ok=True)
    return str(destination)


def save_raw_jobs(data, title, industry, output_root=Path("data")):
    label = re.sub(r"[^\w.-]+", "_", f"{title}_{industry}")[:100]
    return write_json_artifact(Path(output_root) / "raw", f"raw_jobs_{label}", data)


def normalize_jobicy_job(job):
    source_id = job.get("id")

    if source_id is None:
        return None

    return {
        **job,
        "id": f"jobicy:{source_id}",
        "source": "jobicy",
        "sourceJobId": source_id,
    }


def _source_plan_metadata(source_plan):
    return {
        "source": source_plan.source,
        "requests": [
            {
                "label": request.label,
                "query": request.query,
                "params": request.params_dict(),
            }
            for request in source_plan.requests
        ],
        "titlePostFilterTerms": list(source_plan.title_post_filter_terms),
        "titleExcludeTerms": list(source_plan.title_exclude_terms),
        "employmentTypes": list(source_plan.employment_types),
        "maxAgeDays": source_plan.max_age_days,
    }


def _title_matches_source_plan(title, source_plan):
    normalized_title = normalize_matching_text(title or "")
    if any(
        normalize_matching_text(excluded) in normalized_title
        for excluded in source_plan.title_exclude_terms
    ):
        return False
    return any(
        normalize_matching_text(term) in normalized_title
        for term in source_plan.title_post_filter_terms
    )


def ingest_jobicy_jobs(source_plan, output_root=Path("data")):
    raw_files = []
    total_fetched = 0

    for request in source_plan.requests:
        params = request.params_dict()
        title = params["tag"]
        industry = params["industry"]
        data = fetch_all_job_pages(params)
        normalized_jobs = [
            normalized_job
            for job in data.get("jobs", [])
            if (normalized_job := normalize_jobicy_job(job)) is not None
        ]
        data = {
            **data,
            "source": "jobicy",
            "searchPlan": _source_plan_metadata(source_plan),
            "jobs": normalized_jobs,
            "jobCount": len(normalized_jobs),
        }
        raw_file_path = save_raw_jobs(
            data,
            title,
            industry,
            output_root,
        )
        total_fetched += len(normalized_jobs)
        raw_files.append(
            {
                "title": title,
                "industry": industry,
                "path": raw_file_path,
            }
        )

    return raw_files, total_fetched

def fetch_arbeitnow_page(page_number):
    for attempt in range(3):
        try:
            response = requests.get(
                ARBEITNOW_JOBS_URL,
                params={"page": page_number},
                timeout=20,
            )
            response.raise_for_status()

            data = response.json()

            if not isinstance(data, dict):
                raise ValueError("Arbeitnow response must be a dictionary")

            if not isinstance(data.get("data"), list):
                raise ValueError("Arbeitnow response is missing data list")

            return data

        except requests.HTTPError as error:
            status_code = error.response.status_code

            if status_code not in RETRYABLE_STATUS_CODES:
                raise

            logger.warning(
                "Arbeitnow page %s attempt %s failed with status %s",
                page_number,
                attempt + 1,
                status_code,
            )

        except (requests.Timeout, requests.ConnectionError) as error:
            logger.warning(
                "Arbeitnow page %s attempt %s failed: %s",
                page_number,
                attempt + 1,
                error,
            )

        if attempt < 2:
            time.sleep(2)

    raise RuntimeError(
        f"Arbeitnow page {page_number} failed after three attempts"
    )


def fetch_all_arbeitnow_pages():
    jobs_by_slug = {}

    for page_number in range(1, ARBEITNOW_MAX_PAGES + 1):
        page = fetch_arbeitnow_page(page_number)
        page_jobs = page.get("data", [])

        for job in page_jobs:
            source_id = job.get("slug") or job.get("url")

            if source_id:
                jobs_by_slug[source_id] = job

        has_more = bool(page.get("links", {}).get("next"))

        logger.info(
            "Fetched Arbeitnow page %s | jobs=%s has_more=%s",
            page_number,
            len(page_jobs),
            has_more,
        )

        if not has_more:
            break

        if page_number < ARBEITNOW_MAX_PAGES:
            time.sleep(ARBEITNOW_PAGE_DELAY_SECONDS)

    return list(jobs_by_slug.values())


def infer_arbeitnow_job_level(title):
    title_lower = title.lower()

    if "principal" in title_lower:
        return "Principal"

    if "staff" in title_lower:
        return "Staff"

    if "senior" in title_lower:
        return "Senior"

    if any(
        level in title_lower
        for level in ["junior", "entry", "intern"]
    ):
        return "Junior"

    return ""


def normalize_arbeitnow_job(job):
    description = job.get("description", "") or ""

    description_text = BeautifulSoup(
        description,
        "html.parser",
    ).get_text(" ", strip=True)

    excerpt = " ".join(description_text.split()[:55])

    source_id = job.get("slug") or job.get("url")
    created_at = job.get("created_at")
    publication_date = None

    if isinstance(created_at, (int, float)):
        publication_date = datetime.fromtimestamp(
            created_at,
            tz=timezone.utc,
        ).isoformat()

    location = job.get("location") or (
        "Remote" if job.get("remote") else "Unknown"
    )

    return {
        "id": f"arbeitnow:{source_id}",
        "source": "arbeitnow",
        "sourceJobId": source_id,
        "url": job.get("url", ""),
        "jobTitle": job.get("title", ""),
        "companyName": job.get("company_name", ""),
        "companyLogo": None,
        "jobIndustry": job.get("tags") or [],
        "jobType": job.get("job_types") or [],
        "jobGeo": location,
        "jobLevel": infer_arbeitnow_job_level(
            job.get("title", "")
        ),
        "jobExcerpt": excerpt,
        "jobDescription": description,
        "pubDate": publication_date,
        "remote": bool(job.get("remote")),
    }


def ingest_arbeitnow_jobs(source_plan, output_root=Path("data")):
    downloaded_jobs = fetch_all_arbeitnow_pages()
    normalized_jobs = []

    for job in downloaded_jobs:
        if not _title_matches_source_plan(job.get("title", ""), source_plan):
            continue

        normalized_jobs.append(
            normalize_arbeitnow_job(job)
        )

    logger.info(
        "Arbeitnow downloaded=%s target_roles=%s",
        len(downloaded_jobs),
        len(normalized_jobs),
    )

    data = {
        "source": "arbeitnow",
        "searchPlan": _source_plan_metadata(source_plan),
        "downloadedJobCount": len(downloaded_jobs),
        "jobCount": len(normalized_jobs),
        "jobs": normalized_jobs,
    }

    raw_file_path = save_raw_jobs(
        data,
        "target roles",
        "arbeitnow",
        output_root,
    )

    raw_file = {
        "title": "target roles",
        "industry": "arbeitnow",
        "path": raw_file_path,
    }

    return raw_file, len(normalized_jobs)

def ingest_job(search_plan, output_root=None, fetch_policy=None):
    output_root = Path(output_root or "data")
    fetch_policy = fetch_policy or FetchPolicy()

    raw_files = []
    total_fetched = 0

    for source_plan in search_plan.sources:
        if source_plan.source == "jobicy":
            source_raw_files, source_count = ingest_jobicy_jobs(
                source_plan,
                output_root,
            )
            raw_files.extend(source_raw_files)
        elif source_plan.source == "arbeitnow":
            source_raw_file, source_count = ingest_arbeitnow_jobs(
                source_plan,
                output_root,
            )
            raw_files.append(source_raw_file)
        elif source_plan.source == "jobindex":
            source_raw_file, source_count = ingest_jobindex_jobs(
                source_plan,
                output_root,
            )
            raw_files.append(source_raw_file)
        elif source_plan.source == "kariyernet":
            source_raw_file, source_count = ingest_kariyernet_jobs(
                source_plan,
                output_root,
                fetch_policy,
            )
            raw_files.append(source_raw_file)
        elif source_plan.source == "careerjet":
            source_raw_file, source_count = ingest_careerjet_jobs(
                source_plan,
                output_root,
                fetch_policy,
            )
            raw_files.append(source_raw_file)
        else:
            raise ValueError(
                f"No source adapter is implemented for {source_plan.source}"
            )
        total_fetched += source_count

    return raw_files, total_fetched

# ---------------------------------------------------------------------------
# Deduplication and requirement extraction
# ---------------------------------------------------------------------------


def process_jobs(raw_batches):
    jobs_by_id = {}

    for batch in raw_batches:
        title = batch["title"]
        industry = batch["industry"]

        for job in batch["jobs"]:
            job_id = (
                str(job.get("source") or "unknown"),
                str(job.get("sourceJobId") or job["id"]),
            )

            if job_id not in jobs_by_id:
                jobs_by_id[job_id] = {
                    **job,
                    "matched_query_titles": [title],
                    "matched_query_industries": [industry],
                }
                continue

            stored_job = jobs_by_id[job_id]
            if title not in stored_job["matched_query_titles"]:
                stored_job["matched_query_titles"].append(title)
            if industry not in stored_job["matched_query_industries"]:
                stored_job["matched_query_industries"].append(industry)

    return list(jobs_by_id.values())


def clean_job_text(job):
    text = " ".join(
        [
            job.get("jobTitle", ""),
            job.get("jobExcerpt", ""),
            job.get("jobDescription", ""),
        ]
    )
    text = unescape(text).lower()
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def repair_mojibake(value):
    """Repair the common UTF-8-as-Latin-1/Windows-1252 corruption."""
    if not isinstance(value, str) or not value:
        return value

    repaired = value
    markers = ("Ã", "Â", "â", "ð", "�")

    for _ in range(2):
        if not any(marker in repaired for marker in markers):
            break

        candidates = []

        for encoding in ("latin-1", "cp1252"):
            try:
                candidate = repaired.encode(encoding).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue

            candidates.append(candidate)

        if not candidates:
            break

        best = min(
            candidates,
            key=lambda text: sum(text.count(marker) for marker in markers),
        )

        old_score = sum(repaired.count(marker) for marker in markers)
        new_score = sum(best.count(marker) for marker in markers)

        if new_score >= old_score:
            break

        repaired = best

    return repaired


def extract_skills_from_text(text, skill_aliases=None):
    return extract_skills(text, skill_aliases or load_skill_taxonomy())


def extract_jobindex_stash(html):
    marker = "var Stash = "
    marker_position = html.find(marker)

    if marker_position == -1:
        raise ValueError("Jobindex Stash data not found")

    start = html.find("{", marker_position + len(marker))

    if start == -1:
        raise ValueError("Jobindex Stash JSON start not found")

    depth = 0
    in_string = False
    escaped = False

    for index in range(start, len(html)):
        char = html[index]

        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1

            if depth == 0:
                return json.loads(html[start:index + 1])

    raise ValueError("Jobindex Stash JSON is incomplete")


def fetch_jobindex_search_page(query, page_number, max_age_days):
    params = {
        "q": query,
        "jobage": max_age_days,
        "sort": "score",
        "page": page_number,
    }

    last_error = None

    for attempt in range(3):
        try:
            response = requests.get(
                JOBINDEX_SEARCH_URL,
                params=params,
                headers=JOBINDEX_HEADERS,
                timeout=(10, 45),
                allow_redirects=True,
            )
            logger.info(
                "Jobindex HTTP | query=%s page=%s status=%s url=%s",
                query,
                page_number,
                response.status_code,
                response.url,
            )
            if response.status_code == 404:
                return []
            response.raise_for_status()
            response.encoding = "utf-8"
            stash = extract_jobindex_stash(response.text)
            search_response = (
                stash
                .get("jobsearch/result_app/list", {})
                .get("storeData", {})
                .get("searchResponse", {})
            )

            results = search_response.get("results", [])

            logger.info(
                "Jobindex raw search | query=%s page=%s results=%s first_ids=%s",
                query,
                page_number,
                len(results),
                [
                    {
                        "tid": job.get("tid"),
                        "headline": job.get("headline"),
                    }
                    for job in results[:5]
                ],
            )

            return results

        except (
            requests.Timeout,
            requests.ConnectionError,
        ) as error:
            last_error = error
            logger.warning(
                "Jobindex search failed | "
                "query=%s page=%s attempt=%s error=%s",
                query,
                page_number,
                attempt + 1,
                error,
            )

        except requests.HTTPError as error:
            last_error = error
            logger.warning(
                "Jobindex HTTP error | "
                "query=%s page=%s attempt=%s status=%s",
                query,
                page_number,
                attempt + 1,
                error.response.status_code,
            )

        if attempt < 2:
            time.sleep(2 * (attempt + 1))

    raise RuntimeError(
        "Jobindex search unavailable after retries "
        f"for query={query!r} page={page_number}"
    ) from last_error


def _extract_jobposting_jsonld(soup):
    """Return structured JobPosting data embedded by external career pages."""

    def iter_nodes(value):
        if isinstance(value, list):
            for item in value:
                yield from iter_nodes(item)
            return

        if not isinstance(value, dict):
            return

        node_type = value.get("@type")
        node_types = node_type if isinstance(node_type, list) else [node_type]

        if "JobPosting" in node_types:
            yield value

        yield from iter_nodes(value.get("@graph"))
    fallback_posting = {}

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_json = script.string or script.get_text()

        if not raw_json.strip():
            continue

        try:
            payload = json.loads(raw_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue

        for node in iter_nodes(payload):
            description = node.get("description")

            if isinstance(description, str) and description.strip():
                return node
            if not fallback_posting and node.get("employmentType"):
                fallback_posting = node

    return fallback_posting


def fetch_jobindex_detail(job_id):
    url = f"{JOBINDEX_DETAIL_URL}/{job_id}"

    response = requests.get(
        url,
        headers=JOBINDEX_HEADERS,
        timeout=(10, 45),
        allow_redirects=False,
    )

    is_external = False

    if response.status_code in {301, 302, 303, 307, 308}:
        redirect_location = response.headers.get("Location")

        if not redirect_location:
            return {
                "description": "",
                "location": None,
                "url": url,
                "external": False,
            }

        external_url = urljoin(response.url, redirect_location)
        is_external = True

        logger.info(
            "Jobindex external job | id=%s url=%s",
            job_id,
            external_url,
        )

        try:
            external_response = requests.get(
                external_url,
                headers=JOBINDEX_HEADERS,
                timeout=(10, 45),
                allow_redirects=True,
            )
            external_response.raise_for_status()
            response = external_response
        except requests.RequestException as error:
            logger.info(
                "External detail unavailable; keeping redirect URL | "
                "id=%s url=%s error=%s",
                job_id,
                external_url,
                error,
            )
            return {
                "description": "",
                "location": None,
                "url": external_url,
                "external": True,
            }

    response.raise_for_status()
    response.encoding = response.encoding or "utf-8"

    soup = BeautifulSoup(response.text, "html.parser")
    job_posting = _extract_jobposting_jsonld(soup)
    employment_types = job_posting.get("employmentType")
    if isinstance(employment_types, str):
        employment_types = [employment_types]
    elif not isinstance(employment_types, list):
        employment_types = []

    job_types = [
        value.strip()
        for value in employment_types
        if isinstance(value, str) and value.strip()
    ]
    description_element = (
        soup.select_one(".jd-description")
        or soup.select_one("#AdvertisementInnerContent")
        or soup.select_one('[itemprop="description"]')
        or soup.select_one(".job-description")
        or soup.select_one(".jobtext-jobad__main")
        or soup.select_one(".jobtext-jobad")
        or soup.select_one(".job-content.col-lg-8 .job-content")
        or soup.select_one(".white-bg > .job-content")
        or soup.select_one("article")
        or soup.select_one("main")
    )

    if description_element is not None and description_element.name != "meta":
        # Keep the headings and lists used by requirement extraction.
        description = str(description_element)
    else:
        description = job_posting.get("description")

        if not isinstance(description, str) or not description.strip():
            meta_description = description_element or soup.find(
                "meta",
                attrs={"name": "description"},
            )
            description = (
                meta_description.get("content", "")
                if meta_description is not None
                else ""
            )

    location_element = (
        soup.select_one(".jd-location p")
        or soup.select_one(".job-city")
    )

    location = (
        location_element.get_text(" ", strip=True)
        if location_element
        else None
    )

    return {
        "description": repair_mojibake(description),
        "location": repair_mojibake(location),
        "url": response.url,
        "external": is_external,
        "jobType": job_types,
    }


def extract_jobindex_search_excerpt(job):
    html = job.get("html") or ""

    if not html:
        return ""

    soup = BeautifulSoup(html, "html.parser")
    paragraphs = soup.select(
        ".jix_robotjob-inner p, .PaidJob-inner p, .jobsearch-result p"
    )
    excerpt = " ".join(
        paragraph.get_text(" ", strip=True)
        for paragraph in paragraphs
        if paragraph.get_text(" ", strip=True)
    )
    return repair_mojibake(excerpt)


def normalize_jobindex_job(job):
    source_id = job.get("tid")

    if not source_id:
        return None

    detail = fetch_jobindex_detail(source_id)

    company_data = job.get("company")

    if isinstance(company_data, dict):
        company_name = company_data.get("name", "")
    else:
        company_name = job.get("companytext") or ""

    location = repair_mojibake(
        detail.get("location")
        or job.get("area")
    )

    if not location:
        geojson = job.get("geojson") or {}
        features = geojson.get("features") or []

        if features:
            location = repair_mojibake(
                features[0]
                .get("properties", {})
                .get("title")
            )

    description = (
        detail.get("description")
        or extract_jobindex_search_excerpt(job)
    )

    return {
        "id": f"jobindex:{source_id}",
        "source": "jobindex",
        "sourceJobId": source_id,
        "url": detail.get("url") or f"{JOBINDEX_DETAIL_URL}/{source_id}",
        "jobTitle": repair_mojibake(job.get("headline", "")),
        "companyName": repair_mojibake(company_name),
        "companyLogo": None,
        "jobIndustry": [],
        "jobType": detail.get("jobType", []),
        "jobGeo": location or "Denmark",
        "jobCountry": "Denmark",
        "jobLevel": "",
        "jobExcerpt": "",
        "jobDescription": repair_mojibake(description),
        "pubDate": job.get("firstdate"),
        "remote": False,
        "external": detail.get("external", False),
    }


def ingest_jobindex_jobs(source_plan, output_root=Path("data")):
    jobs_by_id = {}

    for request in source_plan.requests:
        query = request.query

        for page_number in range(
            1,
            JOBINDEX_MAX_PAGES + 1,
        ):
            results = fetch_jobindex_search_page(
                query,
                page_number,
                source_plan.max_age_days,
            )

            if not results:
                break

            logger.info(
                "Fetched Jobindex page %s | query=%s jobs=%s",
                page_number,
                query,
                len(results),
            )

            for job in results:
                source_id = job.get("tid")

                if not source_id:
                    continue

                if source_id in jobs_by_id:
                    continue

                if not _title_matches_source_plan(
                    job.get("headline") or "",
                    source_plan,
                ):
                    continue

                try:
                    normalized_job = normalize_jobindex_job(job)

                except requests.RequestException as error:
                    logger.warning(
                        "Jobindex detail failed | id=%s error=%s",
                        source_id,
                        error,
                    )
                    continue

                if normalized_job:
                    jobs_by_id[source_id] = normalized_job

                time.sleep(
                    JOBINDEX_REQUEST_DELAY_SECONDS
                )

    normalized_jobs = list(jobs_by_id.values())

    logger.info(
        "Jobindex target_roles=%s",
        len(normalized_jobs),
    )

    data = {
        "source": "jobindex",
        "searchPlan": _source_plan_metadata(source_plan),
        "jobCount": len(normalized_jobs),
        "jobs": normalized_jobs,
    }

    raw_file_path = save_raw_jobs(
        data,
        "target roles",
        "jobindex",
        output_root,
    )

    return (
        {
            "title": "target roles",
            "industry": "jobindex",
            "path": raw_file_path,
        },
        len(normalized_jobs),
    )

def extract_job_skills(job, skill_aliases=None):
    return extract_skills_from_text(clean_job_text(job), skill_aliases)


def _normalized_heading(text):
    normalized = unescape(text).lower()
    normalized = (
        normalized
        .replace("i̇", "i")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("\xa0", " ")
    )
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return re.sub(r"[\s:;,.!?–—-]+$", "", normalized)


def _heading_section(text, allow_contains=False):
    normalized = _normalized_heading(text)

    def matches(headings):
        if normalized in headings:
            return True

        if not allow_contains:
            return False

        # "plus", "bonus", "preferred" gibi tek kelimelerin normal
        # cümlelerde yanlış başlık sayılmasını engeller.
        return any(
            len(heading.split()) >= 2
            and heading in normalized
            for heading in headings
        )

    if matches(REQUIRED_HEADINGS):
        return "required"

    if matches(PREFERRED_HEADINGS):
        return "preferred"

    return None


def _is_stop_heading(text):
    normalized = _normalized_heading(text)

    if normalized in STOP_HEADINGS:
        return True

    return any(
        normalized == prefix
        or normalized.startswith(f"{prefix} ")
        for prefix in STOP_HEADING_PREFIXES
    )


def _decode_description_markup(value):
    decoded = repair_mojibake(value or "")

    # &lt;h4&gt; veya &amp;lt;h4&amp;gt; biçimlerini çözer.
    for _ in range(3):
        candidate = unescape(decoded)

        if candidate == decoded:
            break

        decoded = candidate

    return decoded


def _split_inline_section_headings(text):
    text = (
        text
        .replace("’", "'")
        .replace("‘", "'")
        .replace("\xa0", " ")
    )

    marker_pattern = "|".join(
        re.escape(marker)
        for marker in sorted(
            INLINE_SECTION_HEADINGS,
            key=len,
            reverse=True,
        )
    )

    text = re.sub(
        rf"(?<!\w)({marker_pattern})(?!\w)",
        lambda match: f"\n{match.group(0)}\n",
        text,
        flags=re.IGNORECASE,
    )

    # Restore boundaries lost by ATS pages that flatten headings, bullets and
    # short requirement lines into one continuous string.
    text = re.sub(r"\s*[•·▪]\s*", "\n", text)
    text = re.sub(
        r"(?<!e\.g\.)(?<!i\.e\.)(?<!etc\.)(?<=[.!?])\s+(?=[A-ZÆØÅ])",
        "\n",
        text,
    )
    text = re.sub(
        r"\s+(?=(?:Experience|Strong|Solid|Understanding|Knowledge|"
        r"Proficiency|Familiarity|Hands-on|Demonstrated|Ability to)\b)",
        "\n",
        text,
    )
    return text


def _append_requirement_line(
    line,
    section,
    required_text,
    secondary_required_text,
    preferred_text,
    required_skill_groups,
    skill_aliases,
):
    line_lower = line.lower()

    if (
        section == "preferred"
        or any(
            marker in line_lower
            for marker in PREFERRED_LINE_MARKERS
        )
    ):
        preferred_text.append(line)
        return

    if any(marker in line_lower for marker in SECONDARY_MARKERS):
        secondary_required_text.append(line)
        return

    if section == "required":
        for alternative_group in extract_alternative_skill_groups(line, skill_aliases):
            if alternative_group not in required_skill_groups:
                required_skill_groups.append(alternative_group)

    required_text.append(line)

def extract_alternative_skill_groups(text, taxonomy):
    text_lower = normalize_matching_text(text)
    families = getattr(taxonomy, "tool_families", {})
    groups = []
    similar_tools = re.fullmatch(
        r"([\w .+\-]+(?:,\s*[\w .+\-]+)+)\s+or\s+similar[.!?]?",
        text_lower,
    )
    if similar_tools:
        platforms = set(families.get("cloud_data_platforms", ()))
        listed_platforms = [
            skill
            for skill in extract_requirement_skills(similar_tools.group(1), taxonomy)
            if skill in platforms
        ]
        if len(listed_platforms) >= 2:
            groups.append(listed_platforms)
    warehouse = families.get("cloud_data_warehouses", [])
    similar_warehouse = re.search(
        r"([^,;()]+?)\s+or\s+(?:(?:a|an)\s+)?(?:similar|equivalent)\s+"
        r"(?:(?:cloud|data)\s+)*warehouse\b",
        text_lower,
    )
    if similar_warehouse and set(extract_requirement_skills(
        similar_warehouse.group(1), taxonomy
    )).intersection(warehouse):
        groups.append(list(warehouse))

    bi_tools = families.get("bi_tools", [])
    bi_examples = re.search(
        r"\b(?:bi|business intelligence)\s+tools?\s+(?:such as|like)\s+([^,;()]+)",
        text_lower,
    )
    if bi_examples and set(extract_requirement_skills(
        bi_examples.group(1), taxonomy
    )).intersection(bi_tools):
        groups.append(list(bi_tools))

    if groups:
        return groups
    group = extract_alternative_skill_group(text, taxonomy)
    return [group] if group else []


def extract_alternative_skill_group(text, skill_aliases=None):
    text_lower = normalize_matching_text(text)
    taxonomy = skill_aliases or load_skill_taxonomy()

    # Only inspect the actual example part inside parentheses.
    example_patterns = [
        r"\((?:e\.g\.,?|for example|such as)\s*([^)]+)\)",
    ]

    for pattern in example_patterns:
        match = re.search(pattern, text_lower)

        if not match:
            continue

        example_text = match.group(1)
        skills = extract_requirement_skills(example_text, taxonomy)

        # It is only an alternative group if we recognize
        # multiple alternatives.
        if len(skills) >= 2:
            return skills
    example_list = re.search(
        r"\b(?:such as|for example|e\.g\.)\s+([^;()]+)", text_lower
    )
    if example_list and re.search(r"\bor\b", example_list.group(1)):
        parts = re.split(r",\s*(?:or\s+)?|\s+or\s+", example_list.group(1))
        alternatives = [extract_requirement_skills(part, taxonomy) for part in parts]
        if len(alternatives) >= 3 and all(len(skills) == 1 for skills in alternatives):
            group = list(dict.fromkeys(skills[0] for skills in alternatives))
            if len(group) >= 3:
                return group
    skills = extract_requirement_skills(text_lower, taxonomy)
    has_explicit_alternative = re.search(
        r"\b(?:or|and/or|veya|ya da)\b",
        text_lower,
    )

    # Common ATS wording puts alternatives directly in the sentence rather
    # than inside an example block, e.g. "Fabric or a similar Azure platform"
    # or "one or more technologies like ...". Do not turn every sentence
    # containing "or" into a loose alternative group.
    if len(skills) >= 2 and (
        "one or more" in text_lower
        or "one of" in text_lower
        or "any of" in text_lower
        or " or similar " in text_lower
        or (has_explicit_alternative and len(skills) == 2)
    ):
        return skills

    return []

def extract_job_requirements(job, skill_aliases=None):
    skill_aliases = skill_aliases or load_skill_taxonomy()
    required_skill_groups = []
    description_html = _decode_description_markup(
        job.get("jobDescription", "")
    )
    soup = BeautifulSoup(description_html, "html.parser")
    required_text = []
    secondary_required_text = []
    preferred_text = []
    current_section = None
    heading_tags = {
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "strong",
        "b",
    }

    for element in soup.find_all([*heading_tags, "p", "li"]):
        text = element.get_text(" ", strip=True)
        if not text:
            continue

        section = _heading_section(
            text,
            allow_contains=(
                element.name in heading_tags
                and len(text) <= 160
            ),
        )
        if section:
            current_section = section
            continue

        if _is_stop_heading(text):
            current_section = None
            continue

        if current_section:
            _append_requirement_line(
                text,
                current_section,
                required_text,
                secondary_required_text,
                preferred_text,
                required_skill_groups,
                skill_aliases,
            )

    if not required_text and not secondary_required_text:
        plain_text = _split_inline_section_headings(
            soup.get_text("\n", strip=True)
        )
        lines = [
            re.sub(r"\s+", " ", line).strip()
            for line in plain_text.splitlines()
            if line.strip()
        ]
        current_section = None

        for line in lines:
            section = _heading_section(line)
            if section:
                current_section = section
                continue

            if _is_stop_heading(line):
                current_section = None
                continue

            if current_section:
                _append_requirement_line(
                    line,
                    current_section,
                    required_text,
                    secondary_required_text,
                    preferred_text,
                    required_skill_groups,
                    skill_aliases,
                )

    required_skills = []

    for line in required_text:
        line_skills = extract_requirement_skills(line, skill_aliases)
        alternative_skills = {
            skill for group in extract_alternative_skill_groups(line, skill_aliases)
            for skill in group
        }

        for skill in line_skills:
            if (
                skill not in alternative_skills
                and skill not in required_skills
            ):
                required_skills.append(skill)

    description_text = soup.get_text(" ", strip=True)

    return {
        "required_skills": required_skills,
        "required_skill_groups": required_skill_groups,
        "secondary_required_skills": list(dict.fromkeys(
            skill for line in secondary_required_text
            for skill in extract_requirement_skills(line, skill_aliases)
        )),
        "preferred_skills": list(dict.fromkeys(
            skill for line in preferred_text
            for skill in extract_requirement_skills(line, skill_aliases)
        )),
        "mentioned_skills": extract_job_skills(job, skill_aliases),
        "structured_requirement_count": (
            len(required_text)
            + len(secondary_required_text)
            + len(preferred_text)
        ),
        "description_text_length": len(description_text),
    }


# ---------------------------------------------------------------------------
# Evaluators
# ---------------------------------------------------------------------------


def evaluate_role_fit(job_title, profile, role_taxonomy=None):
    taxonomy = role_taxonomy or load_role_taxonomy()
    facts = classify_role(job_title, taxonomy)
    return match_role_to_profile(job_title, facts, profile)

def evaluate_seniority_fit(job, profile):
    facts = extract_seniority_facts(
        job,
        description_text=clean_job_text(job),
    )
    return match_seniority_to_profile(facts, profile)


def evaluate_location_fit(job, profile):
    facts = extract_location_facts(job)
    return match_location_to_profile(facts, profile)


def detect_posting_language(job):
    text = clean_job_text(job)
    if len(text) < 100:
        return {
            "posting_language": "UNKNOWN",
            "language_confidence": None,
        }

    try:
        detected = detect_langs(text)[0]
    except LangDetectException:
        return {
            "posting_language": "UNKNOWN",
            "language_confidence": None,
        }

    language_map = {
        "en": "ENGLISH",
        "da": "DANISH",
        "nl": "DUTCH",
        "de": "GERMAN",
        "fr": "FRENCH",
        "tr": "TURKISH",
    }
    return {
        "posting_language": language_map.get(detected.lang, "OTHER"),
        "language_confidence": round(detected.prob, 2),
    }


def evaluate_language_fit(job, profile):
    posting_language = detect_posting_language(job)
    facts = extract_language_facts(
        clean_job_text(job),
        posting_language=posting_language["posting_language"],
    )
    result = match_language_to_profile(facts, profile)
    return {
        **result,
        "posting_lang": posting_language["posting_language"],
        "language_confidence": posting_language["language_confidence"],
    }


def evaluate_work_authorization(job, profile, location_facts=None):
    location_facts = location_facts or extract_location_facts(job)
    facts = extract_authorization_facts(clean_job_text(job))
    return match_authorization_to_profile(
        facts,
        profile,
        job_countries=location_facts.countries,
    )


def evaluate_employment_type_fit(job, profile):
    employment_types = extract_employment_types(job)
    return match_employment_to_profile(employment_types, profile)


def evaluate_technical_fit(job, profile, skill_taxonomy=None):
    technical_policy = profile.preferences.technical
    cv_declared = {
        skill.name for skill in profile.evidence.skills
        if skill.status == "growth" and "cv_mention_pending_review" in skill.provenance
    }
    cv_credit = cv_declared if technical_policy.cv_mentions_count_as_match else set()
    candidate_skills = profile.evidence.verified_skills | cv_credit
    candidate_growth_skills = profile.evidence.growth_skills - cv_credit
    skill_taxonomy = skill_taxonomy or load_skill_taxonomy()
    def display_name(skill):
        return skill_label(skill, skill_taxonomy) if is_esco_skill(skill) else skill

    validate_profile_skills(profile, skill_taxonomy)
    requirements = extract_job_requirements(job, skill_taxonomy)

    contextual_skills = load_contextual_skills()
    contextual_required_skills = [
        skill
        for skill in requirements["required_skills"]
        if skill in contextual_skills
    ]
    required_skills = [
        skill
        for skill in requirements["required_skills"]
        if skill not in contextual_skills
    ]
    required_skill_groups = requirements["required_skill_groups"]
    secondary_required_skills = requirements["secondary_required_skills"]
    preferred_skills = requirements["preferred_skills"]

    matched_required = [
        skill
        for skill in required_skills
        if skill in candidate_skills
    ]

    growth_required = [
        skill
        for skill in required_skills
        if skill in candidate_growth_skills
    ]

    missing_required = [
        skill
        for skill in required_skills
        if skill not in candidate_skills
        and skill not in candidate_growth_skills
    ]

    matched_required_groups = []
    growth_required_groups = []
    missing_required_groups = []

    for group in required_skill_groups:
        matched = [
            skill
            for skill in group
            if skill in candidate_skills
        ]

        growth = [
            skill
            for skill in group
            if skill in candidate_growth_skills
        ]

        if matched:
            matched_required_groups.append(
                {
                    "alternatives": group,
                    "matched_by": matched,
                }
            )

        elif growth:
            growth_required_groups.append(
                {
                    "alternatives": group,
                    "matched_by": growth,
                }
            )

        else:
            missing_required_groups.append(group)

    matched_secondary = [
        skill
        for skill in secondary_required_skills
        if skill in candidate_skills
    ]

    growth_secondary = [
        skill
        for skill in secondary_required_skills
        if skill in candidate_growth_skills
    ]

    missing_secondary = [
        skill
        for skill in secondary_required_skills
        if skill not in candidate_skills
        and skill not in candidate_growth_skills
    ]

    matched_preferred = [
        skill
        for skill in preferred_skills
        if skill in candidate_skills
    ]

    growth_preferred = [
        skill
        for skill in preferred_skills
        if skill in candidate_growth_skills
    ]

    missing_preferred = [
        skill
        for skill in preferred_skills
        if skill not in candidate_skills
        and skill not in candidate_growth_skills
    ]

    mentioned_skills = requirements["mentioned_skills"]
    structured_requirement_count = requirements[
        "structured_requirement_count"
    ]
    description_text_length = requirements[
        "description_text_length"
    ]

    total_core_requirements = (
        len(required_skills)
        + len(required_skill_groups)
    )

    matched_core = (
        len(matched_required)
        + len(matched_required_groups)
    )

    growth_core = (
        len(growth_required)
        + len(growth_required_groups)
    )
    cv_mentions = cv_declared - cv_credit
    pending_required = sorted(cv_mentions.intersection(growth_required))
    pending_groups = [
        sorted(cv_mentions.intersection(group["matched_by"]))
        for group in growth_required_groups
        if cv_mentions.intersection(group["matched_by"])
    ]
    pending_core = len(pending_required) + len(pending_groups)

    if total_core_requirements:
        core_coverage = (
            matched_core
            + technical_policy.growth_skill_weight * growth_core
        ) / total_core_requirements
    else:
        core_coverage = None

    if total_core_requirements:
        technical_evidence_status = "PARSED"
    elif preferred_skills:
        technical_evidence_status = "PREFERRED_ONLY"
    elif secondary_required_skills:
        technical_evidence_status = "SECONDARY_ONLY"
    elif description_text_length < MIN_REQUIREMENT_DESCRIPTION_LENGTH:
        technical_evidence_status = "INSUFFICIENT_DESCRIPTION"
    elif structured_requirement_count:
        technical_evidence_status = "NO_TRACKED_CORE_SKILLS"
    elif mentioned_skills:
        technical_evidence_status = "REQUIREMENTS_PARSE_FAILED"
    else:
        technical_evidence_status = "NO_EXPLICIT_TECH_REQUIREMENTS"
    apply_threshold = technical_policy.apply_core_coverage
    has_core_gaps = bool(
        missing_required or growth_required or missing_required_groups or growth_required_groups
    )
    meets_apply_threshold = (
        not has_core_gaps if apply_threshold is None
        else core_coverage is not None and core_coverage >= apply_threshold
    )
    if core_coverage is None:
        fit = "UNKNOWN"

        reason_by_status = {
            "PREFERRED_ONLY": (
                "Only preferred technical skills were found; no mandatory "
                "technical baseline was stated"
            ),
            "SECONDARY_ONLY": (
                "Only secondary technical requirements were found; no core "
                "technical baseline was stated"
            ),
            "INSUFFICIENT_DESCRIPTION": (
                "The stored job description is too short to evaluate "
                "technical requirements reliably"
            ),
            "NO_TRACKED_CORE_SKILLS": (
                "A requirement section was found, but it contains no tracked "
                "core technical skills"
            ),
            "REQUIREMENTS_PARSE_FAILED": (
                "Technical skills occur in the description, but no recognized "
                "requirement section was extracted"
            ),
            "NO_EXPLICIT_TECH_REQUIREMENTS": (
                "No explicit technical requirements were found"
            ),
        }
        reason = reason_by_status[technical_evidence_status]
    elif (
        pending_core
        and (apply_threshold is None or not meets_apply_threshold)
        and (
            matched_core + pending_core
            + technical_policy.growth_skill_weight * (growth_core - pending_core)
        ) / total_core_requirements >= technical_policy.minimum_core_coverage
    ):
        fit = "MEDIUM"
        pending_labels = [display_name(skill) for skill in pending_required] + [
            " / ".join(display_name(skill) for skill in group) for group in pending_groups
        ]
        reason = "Core skills mentioned in the CV still need verification: " + ", ".join(pending_labels)

    elif core_coverage < technical_policy.minimum_core_coverage:
        fit = "LOW"

        gaps = [display_name(skill) for skill in missing_required + growth_required]

        for group in missing_required_groups:
            gaps.append(" / ".join(display_name(skill) for skill in group))

        for group in growth_required_groups:
            gaps.append(
                " / ".join(display_name(skill) for skill in group["alternatives"])
            )

        reason = (
            "Major gaps in core required skills: "
            + ", ".join(gaps)
        )

    elif not meets_apply_threshold:
        fit = "MEDIUM"
        reason = (
            "Core role is partially matched, but some required skills "
            "are missing or still growth areas"
        )

    elif missing_secondary:
        if technical_policy.missing_secondary_policy == "reject":
            fit = "LOW"
        elif technical_policy.missing_secondary_policy == "review":
            fit = "MEDIUM"
        else:
            fit = "HIGH"
        reason = (
            "Core required skills are matched, but some secondary "
            "requirements are missing"
        )

    else:
        fit = "HIGH"
        if has_core_gaps:
            reason = f"Core technical coverage {core_coverage:.0%} meets the apply threshold"

        elif cv_credit.intersection(matched_required) or any(
            cv_credit.intersection(group["matched_by"]) for group in matched_required_groups
        ):
            reason = "Core technical requirements match verified or CV-documented skills"
        else:
            reason = "Core technical requirements are strongly matched"

    return {
        "technical_fit": fit,
        "technical_evidence_status": technical_evidence_status,
        "description_text_length": description_text_length,
        "structured_requirement_count": structured_requirement_count,
        "mentioned_skills": mentioned_skills,

        "required_skills": required_skills,
        "contextual_required_skills": contextual_required_skills,
        "matched_required_skills": matched_required,
        "cv_matched_required_skills": [skill for skill in matched_required if skill in cv_credit],
        "growth_required_skills": growth_required,
        "missing_required_skills": missing_required,

        "required_skill_groups": required_skill_groups,
        "matched_required_groups": matched_required_groups,
        "cv_matched_required_groups": [
            {**group, "matched_by": [skill for skill in group["matched_by"] if skill in cv_credit]}
            for group in matched_required_groups if cv_credit.intersection(group["matched_by"])
        ],
        "growth_required_groups": growth_required_groups,
        "missing_required_groups": missing_required_groups,

        "secondary_required_skills": secondary_required_skills,
        "matched_secondary_skills": matched_secondary,
        "growth_secondary_skills": growth_secondary,
        "missing_secondary_skills": missing_secondary,

        "preferred_skills": preferred_skills,
        "matched_preferred_skills": matched_preferred,
        "growth_preferred_skills": growth_preferred,
        "missing_preferred_skills": missing_preferred,

        "core_coverage": (
            round(core_coverage, 2)
            if core_coverage is not None
            else None
        ),

        "reason": reason,
    }


# ---------------------------------------------------------------------------
# Decision and pipeline orchestration
# ---------------------------------------------------------------------------


def make_decision(
    role,
    seniority,
    location,
    language,
    authorization,
    technical,
    employment=None,
):
    employment = employment or {
        "employment_fit": "UNKNOWN",
        "reason": "Employment type was not evaluated",
    }
    skip_reasons = []

    if role["role_fit"] == "LOW":
        skip_reasons.append(role["reason"])
    if seniority == "LOW":
        skip_reasons.append("Seniority is below the target level")
    if location == "SKIP":
        skip_reasons.append("Location is outside the target scope")
    if language["language_fit"] == "FAIL":
        skip_reasons.append(language["reason"])
    if authorization["work_authorization_fit"] == "FAIL":
        skip_reasons.append(authorization["reason"])
    if technical["technical_fit"] == "LOW":
        skip_reasons.append(technical["reason"])
    if employment["employment_fit"] == "SKIP":
        skip_reasons.append(employment["reason"])

    if skip_reasons:
        return {"decision": "SKIP", "reasons": skip_reasons}

    review_reasons = []

    if role["role_fit"] == "MEDIUM":
        review_reasons.append(role["reason"])
    if seniority in {"MEDIUM", "STRETCH"}:
        review_reasons.append(f"Seniority fit requires review: {seniority}")
    if location == "REVIEW":
        review_reasons.append("Regional location requires review")
    if language["language_fit"] == "REVIEW":
        review_reasons.append(language["reason"])
    if authorization["work_authorization_fit"] == "REVIEW":
        review_reasons.append(authorization["reason"])
    if technical["technical_fit"] in {"UNKNOWN", "MEDIUM"}:
        review_reasons.append(technical["reason"])
    if employment["employment_fit"] == "REVIEW":
        review_reasons.append(employment["reason"])

    if review_reasons:
        return {"decision": "REVIEW", "reasons": review_reasons}

    return {
        "decision": "APPLY",
        "reasons": ["No blocking or unresolved fit signals found"],
    }


def evaluate_job(
    job,
    profile,
    role_taxonomy=None,
    skill_taxonomy=None,
):
    location_facts = extract_location_facts(job)
    role = evaluate_role_fit(
        job.get("jobTitle", ""),
        profile,
        role_taxonomy,
    )
    seniority = evaluate_seniority_fit(job, profile)
    location = match_location_to_profile(location_facts, profile)
    language = evaluate_language_fit(job, profile)
    authorization = evaluate_work_authorization(
        job,
        profile,
        location_facts,
    )
    technical = evaluate_technical_fit(job, profile, skill_taxonomy)
    employment = evaluate_employment_type_fit(job, profile)
    decision = make_decision(
        role,
        seniority,
        location,
        language,
        authorization,
        technical,
        employment,
    )

    return {
        **job,
        "evaluation": {
            "role": role,
            "seniority_fit": seniority,
            "location_fit": location,
            "work_model": location_facts.work_model,
            "remote_scopes": list(location_facts.remote_scopes),
            "language": language,
            "work_authorization": authorization,
            "technical": technical,
            "employment": employment,
        },
        "candidate_profile": {
            "profile_id": profile.profile_id,
            "schema_version": profile.schema_version,
        },
        "decision": decision["decision"],
        "decision_reasons": decision["reasons"],
    }


def save_evaluated_jobs(evaluated_jobs, output_root=Path("data")):
    return write_json_artifact(Path(output_root) / "processed", "evaluated_jobs", evaluated_jobs)


def save_run_metadata(
    total_fetched,
    unique_jobs,
    apply_jobs,
    review_jobs,
    skip_jobs,
    run_id,
    source_counts,
    profile_metadata=None,
    output_root=Path("data"),
    input_mode="live",
    evaluation_stats=None,
):
    timestamp = datetime.now(timezone.utc).isoformat()
    metadata = {
        "run_timestamp": timestamp,
        "total_fetched": total_fetched,
        "unique_jobs": unique_jobs,
        "apply_jobs": apply_jobs,
        "review_jobs": review_jobs,
        "skip_jobs": skip_jobs,
        "source_counts": source_counts,
        "input_mode": input_mode,
        "evaluation_stats": evaluation_stats or {},
        "airflow_run_id": run_id,
        **(profile_metadata or {}),
    }
    return write_json_artifact(Path(output_root) / "run_metadata", "run", metadata)


def transform_jobs(
    raw_files,
    profile,
    output_root=None,
    role_taxonomy=None,
    skill_taxonomy=None,
    *,
    input_mode="live",
    evaluation_stats=None,
    observed_sources=None,
):
    output_root = Path(output_root or output_root_for_profile(profile))
    raw_batches = []

    for raw_file in raw_files:
        jobs = raw_file.get("jobs")
        if jobs is None:
            with Path(raw_file["path"]).open(encoding="utf-8") as file:
                jobs = json.load(file).get("jobs", [])

        raw_batches.append(
            {
                "title": raw_file["title"],
                "industry": raw_file["industry"],
                "jobs": jobs,
            }
        )

    output_root.mkdir(parents=True, exist_ok=True)
    key = digest([
        profile_fingerprint(profile), role_taxonomy, skill_taxonomy,
        getattr(skill_taxonomy, "tool_families", {}),
    ])
    all_jobs, evaluated_jobs, stats = sync_jobs(
        output_root / f"vacancies-{input_mode}.sqlite3",
        process_jobs(raw_batches),
        lambda job: evaluate_job(job, profile, role_taxonomy, skill_taxonomy),
        key,
        observed_sources=observed_sources,
    )
    if evaluation_stats is not None:
        evaluation_stats.update(stats)
    decision_buckets = {"APPLY": [], "REVIEW": [], "SKIP": []}

    for job in evaluated_jobs:
        decision_buckets[job["decision"]].append(job)

    save_evaluated_jobs(evaluated_jobs, output_root)
    write_json_artifact(output_root / "reports", "shortlist", decision_buckets["APPLY"])

    return all_jobs, evaluated_jobs, decision_buckets
