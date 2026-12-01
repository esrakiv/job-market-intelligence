"""Persistent vacancy identity and evaluation state for one profile and input mode."""

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from job_market_intelligence.matching.location import DEFAULT_COUNTRY_ALIASES

# Bump this when evaluation rules change in a way that can change decisions.
EVALUATOR_VERSION = 15
MATCH_WINDOW_DAYS = 30
ROLE_TOKENS = {"junior", "senior", "lead", "staff", "principal", "manager",
               "intern", "engineer", "analyst", "architect", "developer",
               "product", "software", "data", "security", "platform", "remote"}
COMPANY_SUFFIXES = {"inc", "ltd", "limited", "llc", "gmbh", "aps", "as", "plc"}
COARSE_LOCATIONS = {"unknown", "remote", "worldwide", "europe", "eu", "eea", "emea"} | {
    value.casefold() for country, aliases in DEFAULT_COUNTRY_ALIASES.items()
    for value in (country, *aliases)
}
VOLATILE_FIELDS = {"id", "sourceJobId", "url", "pubDate", "updatedDate",
                   "matched_query_titles", "matched_query_industries"}


def digest(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize(value):
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(re.findall(r"[^\W_]+", value))


def identity_fields(job):
    raw_company = str(job.get("companyName") or "")
    raw_company = re.sub(r"\ba\s*/\s*s$", " as", raw_company, flags=re.IGNORECASE)
    company = normalize(raw_company).split()
    while len(company) > 1 and company[-1] in COMPANY_SUFFIXES:
        company.pop()
    return (
        normalize(job.get("jobTitle")),
        " ".join(company),
        normalize(job.get("jobGeo")),
    )


def title_similarity(left, right):
    # Sort tokens for title word-order variation while preserving meaningful words.
    return SequenceMatcher(None, " ".join(sorted(left.split())),
                           " ".join(sorted(right.split())), autojunk=False).ratio()


def titles_match(left, right):
    left_tokens, right_tokens = set(left.split()), set(right.split())
    if left_tokens == right_tokens:
        return True
    if (left_tokens & ROLE_TOKENS) != (right_tokens & ROLE_TOKENS):
        return False
    left_only, right_only = left_tokens - right_tokens, right_tokens - left_tokens
    if len(left_only) != 1 or len(right_only) != 1 or title_similarity(left, right) < 0.94:
        return False
    one, = left_only
    two, = right_only
    return min(len(one), len(two)) >= 5 and SequenceMatcher(None, one, two).ratio() >= 0.85


def find_entity(db, source, title, company, location, recent_since):
    if not all((title, company, location)) or location in COARSE_LOCATIONS:
        return None
    candidates = db.execute(
        """SELECT id, title FROM vacancies WHERE company = ? AND location = ? AND last_seen_at >= ?
           AND NOT EXISTS (
               SELECT 1 FROM listings WHERE vacancy_id = vacancies.id AND source = ?
           )""",
        (company, location, recent_since, source),
    )
    matches = []
    for vacancy_id, existing_title in candidates:
        # Different seniority and role tokens should not be merged on edit distance alone.
        if titles_match(title, existing_title):
            matches.append(vacancy_id)
    # Leave ambiguous candidates separate as there is no safe merge target.
    return matches[0] if len(matches) == 1 else None


def sync_jobs(path, jobs, evaluate, evaluation_key, *, observed_sources=None):
    touched = {}
    counts = Counter(new=0, changed=0, unchanged=0, deactivated=0, cross_source_duplicates=0)
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS vacancies (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL, company TEXT NOT NULL, location TEXT NOT NULL,
                first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                evaluation_hash TEXT, evaluation_json TEXT,
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive'))
            );
            CREATE INDEX IF NOT EXISTS vacancy_company_location
                ON vacancies (company, location);
            CREATE TABLE IF NOT EXISTS listings (
                source TEXT NOT NULL, source_job_id TEXT NOT NULL,
                vacancy_id INTEGER NOT NULL REFERENCES vacancies(id),
                first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                content_hash TEXT NOT NULL, payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive')),
                PRIMARY KEY (source, source_job_id)
            );
            CREATE INDEX IF NOT EXISTS listing_vacancy ON listings (vacancy_id);
        """)
        with db:
            db.execute("BEGIN IMMEDIATE")
            for table in ("vacancies", "listings"):
                columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                if "status" not in columns:
                    db.execute(
                        f"ALTER TABLE {table} ADD COLUMN status TEXT NOT NULL DEFAULT 'active' "
                        "CHECK (status IN ('active', 'inactive'))"
                    )

            observed_at = datetime.now(timezone.utc)
            now = observed_at.isoformat()
            recent_since = (observed_at - timedelta(days=MATCH_WINDOW_DAYS)).isoformat()
            db.execute(
                """CREATE TEMP TABLE seen_listings (
                       source TEXT NOT NULL, source_job_id TEXT NOT NULL,
                       PRIMARY KEY (source, source_job_id)
                   ) WITHOUT ROWID""",
            )
            for job in jobs:
                source = str(job.get("source") or "unknown")
                source_id = str(job.get("sourceJobId") or job["id"])
                title, company, location = identity_fields(job)
                saved = db.execute(
                    "SELECT vacancy_id FROM listings WHERE source = ? AND source_job_id = ?",
                    (source, source_id),
                ).fetchone()
                vacancy_id = saved[0] if saved else find_entity(
                    db, source, title, company, location, recent_since
                )
                if vacancy_id is None:
                    vacancy_id = db.execute(
                        """INSERT INTO vacancies (title, company, location, first_seen_at, last_seen_at)
                           VALUES (?, ?, ?, ?, ?)""",
                        (title, company, location, now, now),
                    ).lastrowid
                elif saved is None:
                    counts["cross_source_duplicates"] += 1
                content_hash = digest({
                    key: value for key, value in job.items() if key not in VOLATILE_FIELDS
                })
                db.execute(
                    """INSERT INTO listings (source, source_job_id, vacancy_id, first_seen_at,
                                             last_seen_at, content_hash, payload_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (source, source_job_id) DO UPDATE SET
                           first_seen_at = MIN(first_seen_at, excluded.first_seen_at),
                           last_seen_at = MAX(last_seen_at, excluded.last_seen_at),
                           content_hash = excluded.content_hash,
                           payload_json = excluded.payload_json,
                           status = 'active'""",
                    (source, source_id, vacancy_id, now, now, content_hash,
                     json.dumps(job, ensure_ascii=False)),
                )
                db.execute(
                    """UPDATE vacancies SET first_seen_at = MIN(first_seen_at, ?),
                       last_seen_at = MAX(last_seen_at, ?), status = 'active' WHERE id = ?""",
                    (now, now, vacancy_id),
                )
                touched.setdefault(vacancy_id, None)
                db.execute("INSERT OR IGNORE INTO seen_listings VALUES (?, ?)", (source, source_id))

            deactivate = """UPDATE listings SET status = 'inactive' WHERE status = 'active'
                            AND NOT EXISTS (SELECT 1 FROM seen_listings
                                            WHERE source = listings.source
                                              AND source_job_id = listings.source_job_id)"""
            if observed_sources is None:
                db.execute(deactivate)
            elif observed_sources:
                placeholders = ", ".join("?" for _ in observed_sources)
                db.execute(f"{deactivate} AND source IN ({placeholders})", tuple(observed_sources))

            counts["deactivated"] = db.execute(
                """UPDATE vacancies SET status = 'inactive' WHERE status = 'active'
                   AND NOT EXISTS (SELECT 1 FROM listings
                                   WHERE vacancy_id = vacancies.id AND status = 'active')""",
            ).rowcount

            current_jobs = []
            evaluations = []
            for vacancy_id in touched:
                records = db.execute(
                    """SELECT listings.source, listings.source_job_id, content_hash, payload_json,
                              seen_listings.source IS NOT NULL
                       FROM listings LEFT JOIN seen_listings USING (source, source_job_id)
                       WHERE vacancy_id = ? ORDER BY listings.source, listings.source_job_id""",
                    (vacancy_id,),
                ).fetchall()
                variants = [(source, source_id, content_hash, json.loads(payload))
                            for source, source_id, content_hash, payload, seen in records if seen]
                _, _, content_hash, job = max(
                    variants, key=lambda item: len(item[3].get("jobDescription") or "")
                )
                fingerprint = digest([EVALUATOR_VERSION, evaluation_key, content_hash])
                old_hash, old_result = db.execute(
                    "SELECT evaluation_hash, evaluation_json FROM vacancies WHERE id = ?",
                    (vacancy_id,),
                ).fetchone()
                if old_hash == fingerprint:
                    counts["unchanged"] += 1
                    evaluated = json.loads(old_result)
                else:
                    counts["new" if old_hash is None else "changed"] += 1
                    evaluated = evaluate(job)
                    db.execute(
                        "UPDATE vacancies SET evaluation_hash = ?, evaluation_json = ? WHERE id = ?",
                        (fingerprint, json.dumps(evaluated, ensure_ascii=False), vacancy_id),
                    )
                lineage = [{"source": row[0], "source_job_id": row[1]} for row in variants]
                current_jobs.append(job)
                evaluations.append({
                    **job,
                    "evaluation": evaluated["evaluation"],
                    "decision": evaluated["decision"],
                    "decision_reasons": evaluated["decision_reasons"],
                    "candidate_profile": evaluated["candidate_profile"],
                    "vacancy_id": vacancy_id,
                    "source_listings": lineage,
                })
    return current_jobs, evaluations, dict(counts)
