# Job Market Intelligence Pipeline

[![Tests](https://github.com/esrakiv/job-market-intelligence/actions/workflows/tests.yml/badge.svg)](https://github.com/esrakiv/job-market-intelligence/actions/workflows/tests.yml)

A multi-source data pipeline that collects, normalizes, deduplicates, and
evaluates vacancies against an external candidate profile.

It was built as a personal decision-support tool, using deterministic and
inspectable rules to assign `APPLY`, `REVIEW`, or `SKIP` decisions. Candidate
evidence and preferences are loaded from JSON instead of being embedded in the
Python evaluator.

## Quick start

Use Python 3.12 and [uv](https://docs.astral.sh/uv/). The first command installs dependencies. The second evaluates synthetic jobs locally, with no job-board requests, Airflow server, or credentials.

```bash
uv sync --frozen
uv run job-market-intelligence --profile demo --snapshot examples/sample_jobs.json
```

The four input rows produce three unique vacancies and one decision each. Two
sources list the same opening under different IDs and title word order.

| Decision | Example | Why it was assigned |
| --- | --- | --- |
| `APPLY` | Senior Data Engineer | The posted requirements match the demo profile. |
| `REVIEW` | Senior Data Engineer | The posting lacks enough technical detail to judge fit. |
| `SKIP` | Retail Sales Associate | The role is outside the target role family. |

Open `data/profiles/demo/reports/shortlist_*.json` for the recommended jobs, one row per vacancy. The demo shortlist contains one job. Inspect all decisions and supporting evidence under `data/profiles/demo/processed/`. The counts and input mode are in `data/profiles/demo/run_metadata/`. Run the automated checks with `uv run python -m unittest discover -s tests`.

Run the demo again with the same output directory. It reports three reused
evaluations and retains both source records behind the merged vacancy.

To replay a previous run, pass a normalized snapshot from its `raw/` directory using `--snapshot PATH`. Repeat the flag to combine snapshots. Replay reuses the same deduplication and evaluation rules as a live run. It evaluates the captured data, including listings that may have expired since capture. `APPLY` is a shortlist recommendation for human review.

## Sources

- Jobicy remote-job API
- Arbeitnow job-board API
- Jobindex search and detail pages
- Kariyer.net public search and detail pages
- CareerJet official publisher API

Jobicy and Arbeitnow are auxiliary sources. Jobindex is the main Denmark source.
The pipeline deliberately fails when Jobindex search is unavailable instead of
silently reporting an incomplete run as successful.

Kariyer.net and CareerJet are enabled only by profiles that explicitly select
them. Kariyer.net is fetched slowly from its public pages. CareerJet uses the
official API, never a detail-page scraper.

## Pipeline

```mermaid
flowchart LR
    A[Jobicy API] --> D[Source ingestion]
    B[Arbeitnow API] --> D
    C[Jobindex search and detail pages] --> D
    T[Kariyer.net public pages] --> D
    U[CareerJet official API] --> D

    S[Airflow schedule] -. triggers .-> D

    D --> E[Raw JSON snapshots]
    E --> F[Schema normalization]
    F --> G[Vacancy matching and SQLite state]
    G --> H[Requirement extraction for new or changed vacancies]
    H --> I[Rule-based evaluators]

    I --> J{Decision}
    J --> K[APPLY]
    J --> L[REVIEW]
    J --> M[SKIP]

    I --> N[Evaluated JSON]
    N --> O[Run metadata]
```
## Engineering decisions

- Source failures are not treated as successful empty results.
- Missing evidence is kept separate from explicit incompatibility.
- Raw and evaluated snapshots are persisted for traceability.
- Requirement extraction is deterministic and explainable.
- External API calls are excluded from the regression test suite.

Outputs are written under `data/` and are intentionally excluded from Git.

## Candidate profiles

### Create and use a profile from a CV

Provide a local CV file and a profile name. TXT and DOCX work directly.
Text-based PDFs require Poppler's `pdftotext` on PATH. Scanned PDFs need OCR
before import.

```bash
uv run job-market-intelligence --profile my_profile --cv ~/Downloads/cv.docx \
  --snapshot examples/sample_jobs.json
```

The CLI reads the CV locally, writes `config/profiles/my_profile.local.json`
and uses it for the supplied snapshot. Omit `--snapshot` if you only want to
create the profile. Existing local profiles are protected from overwrite.

CV mentions are usable as unverified evidence. If confirming those mentions
would meet the technical threshold, the technical check requests review.
Work authorization, language proficiency, and years of experience remain
empty. The profile starts with the demo search preferences unless you pass
`--cv-template PATH`. Review those preferences before searching live sources.

```bash
uv run job-market-intelligence --profile my_profile
```

### Use a shared skills catalogue

Download a versioned [ESCO classification CSV](https://esco.ec.europa.eu/en/use-esco/download)
and pass its skills CSV with `--esco-skills PATH` when importing CVs and evaluating
jobs. Repeat the option for multiple languages. Retain the export version with
your deployment configuration. The scheduled runner can take the same files
through `JOB_RADAR_ESCO_SKILLS` as an OS path-separated list.

```bash
uv run job-market-intelligence --profile my_profile --cv ~/Downloads/cv.docx \
  --esco-skills /path/to/skills_en.csv
uv run job-market-intelligence --profile my_profile \
  --snapshot examples/sample_jobs.json --esco-skills /path/to/skills_en.csv
```

ESCO concept URIs are stable keys across the languages in one export.
The importer indexes preferred and alternative labels and drops ambiguous
aliases. The existing vocabulary preserves established technical matches
such as dbt. Use the same catalogue on subsequent runs so the approved
profile's skill IDs can be resolved.

An ESCO phrase found in prose is retained as a skill mention. It enters
requirement scoring only when an explicit requirement line names the skill.
For example, `5 years of data engineering experience` is experience evidence,
while a standalone `Data engineering` entry under Requirements is a skill.

CV import stores the ESCO preferred label and the matched terms. It accepts
an ESCO match from an explicit skills list or a sufficiently specific preferred
label in work text. Prose-only aliases and education entries can still be
inspected in `cv_review.esco_mentions`. Language names appear under
`cv_review.language_mentions` and do not fill in a proficiency level.

### Select and run a profile

The profile must be selected explicitly. This prevents a run for one candidate
from silently using another candidate's evidence:

```bash
uv run python -m job_market_intelligence --profile esra
```

Another named profile or a direct path to a JSON profile can be supplied in the
same way:

```bash
uv run python -m job_market_intelligence --profile esra
uv run python -m job_market_intelligence --profile my_profile
uv run python -m job_market_intelligence --profile /path/to/profile.json
```

Named profiles are resolved from `config/profiles/`. A
`<profile>.local.json` file overrides the tracked `<profile>.json` file and is
ignored by Git. Candidate skills, role priorities, seniority, location,
language, authorization, employment type, source selection, and freshness
rules come from the selected profile. Shared role and skill aliases plus source
capabilities remain in `config/role_taxonomy.json`,
`config/skill_taxonomy.json`, and `config/source_catalog.json`.

Esra continues to write to `data/{raw,processed,run_metadata}`. New profiles
must use `output.mode: "profile"` and are then isolated under
`data/profiles/<profile_id>/{raw,processed,run_metadata}`. The runtime rejects
a different profile that tries to use Esra's base output tree.

Runtime locations can be changed explicitly:

```bash
uv run python -m job_market_intelligence \
  --profile my_profile \
  --config-dir /path/to/config \
  --data-dir /path/to/data
```

`JOB_RADAR_PROFILE` may be used instead of `--profile`. The other equivalent
environment variables are `JOB_RADAR_CONFIG_DIR` and `JOB_RADAR_DATA_DIR`. A
custom config directory must contain `profiles/`, `role_taxonomy.json`,
`skill_taxonomy.json`, `source_catalog.json`, and `runtime.json`.

### Yağmur: Turkey sources and quota-safe testing

The local `yagmur` profile enables only Kariyer.net and CareerJet and writes to
`data/profiles/yagmur/`. Candidate-specific evidence stays in the ignored
`config/profiles/yagmur.local.json` file.

The first intentional live fetch is:

```bash
uv run python -m job_market_intelligence \
  --profile yagmur \
  --fetch-mode refresh
```

Normal reruns use a fresh 24-hour cache and therefore do not repeat CareerJet
queries:

```bash
uv run python -m job_market_intelligence --profile yagmur
```

Parser, scoring, and decision experiments can be repeated with zero network
calls, even if the cache is older than 24 hours:

```bash
uv run python -m job_market_intelligence \
  --profile yagmur \
  --fetch-mode offline
```

`offline` fails if a required cached response is missing or a selected source
does not support cached replay. Use `--snapshot` to replay saved data from those
sources. `refresh`
forces live requests. `cache-first` is the default and fetches only a missing
or expired response. CareerJet is limited to five live requests per run, and
Kariyer.net to forty, unless an explicit CLI budget changes the limit.

CareerJet live access requires a Publisher API key and the real request context
required by its official v4 API:

```bash
export CAREERJET_API_KEY="..."
export CAREERJET_USER_IP="..."
export CAREERJET_USER_AGENT="..."
export CAREERJET_REFERER="https://your-approved-publisher-page.example/jobs"
```

Do not invent these values. CareerJet requires a separate key for each
publisher website. The standard regression suite uses synthetic fixtures and
mocked HTTP, so it consumes zero CareerJet requests.

## Local setup

Python 3.12 and [uv](https://docs.astral.sh/uv/) are required.

```bash
uv sync --frozen
uv run python -m job_market_intelligence --profile esra
```

The installed command is equivalent:

```bash
uv run job-market-intelligence --profile esra
```

Run the regression suite without external API calls:

```bash
uv run python -m unittest discover -s tests -v
```

## Airflow and Docker

The DAG runs at 09:00 Europe/Copenhagen time on weekdays. Build and start the
standalone Airflow image with:

```bash
docker build -t job-radar .
docker run --rm -p 8080:8080 \
  -v "$PWD/data:/app/data" \
  job-radar
```

The data volume persists raw files, evaluated results, and run metadata. The DAG
uses the profile selected by `JOB_RADAR_PROFILE` and defaults to `esra` for existing
setups. To use a private profile, create `config/profiles/my_profile.local.json`
with `profile_id` set to `my_profile` and mount it read-only when you start the
container.

```bash
docker run --rm -p 127.0.0.1:8080:8080 \
  -e JOB_RADAR_PROFILE=my_profile \
  -v "$PWD/data:/app/data" \
  -v "$PWD/config/profiles/my_profile.local.json:/app/config/profiles/my_profile.local.json:ro" \
  job-radar
```

Local profile overrides and `.env` files are excluded from the Docker build context.

## Vacancy identity and incremental evaluation

- SQLite stores each source listing under `(source, source_job_id)` and
  links it to a canonical vacancy. The database retains `first_seen_at`,
  `last_seen_at`, the listing's content hash, its status, and the last evaluation.
- Cross-source matching compares normalized company and location, then checks
  normalized title words, word order and close spelling. A new source listing
  can link to a vacancy seen in the last 30 days. Multiple possible matches
  remain separate. The report preserves all merged source IDs.
- A new vacancy or a changed representative triggers evaluation. Changes to
  the candidate profile or the configured taxonomy also refresh evaluations.
  Unchanged vacancies reuse saved evaluations. The CLI prints the counts and
  run metadata stores them under `evaluation_stats`.
- After a successful run, missing listings become `inactive` for the sources
  included in the run. A vacancy remains active while at least one linked
  listing is active. A replay uses its supplied snapshots as the current batch.
  A listing that returns becomes `active` again and can reuse its last decision.
- The shortlist contains `APPLY` decisions for vacancies seen in that run.
  It includes both fresh and reused evaluations. Full decision details remain
  available in the per-run evaluation JSON and the SQLite state.
- Live ingestion can still fetch current listings to detect changes.
  `vacancies-live.sqlite3` and `vacancies-snapshot.sqlite3` keep live and replay
  history separate in the chosen profile output directory.

## Known limitations

- CareerJet's public API documentation gives pagination limits but does not
  publish a universal hourly or daily request quota. The account-specific
  allowance must be checked in the Publisher account or with CareerJet.
- CareerJet API results contain excerpts rather than guaranteed full posting
  descriptions. Insufficient detail remains `REVIEW`, not a fabricated fit.
- Kariyer.net HTML is an external contract and can change. Selector failures,
  403, 429, and block pages terminate the source run rather than becoming a
  false zero-job result.
- Cross-source matching is conservative. Different company aliases, translated
  locations, or distinct openings with the same title and location may require
  manual review.
- External Jobindex application pages can block scraping, leaving a short or
  empty description that must remain `REVIEW`.
- Requirement extraction is deterministic and conservative, not a general NLP
  model. New ATS heading variants need regression fixtures before parser changes.
- An `inactive` listing was absent from the latest applicable search batch.
  Search windows and source limits can hide a vacancy that is still open.


## Example output

A compact projection of the three decisions produced by the quick start is
available in [`examples/sample_evaluated_jobs.json`](examples/sample_evaluated_jobs.json).

The example contains no real employer, vacancy, applicant, or job-description
data. Runtime data under `data/` is excluded from Git.
