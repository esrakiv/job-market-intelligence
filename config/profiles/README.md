# Candidate profiles

Profiles contain two different kinds of information:

- `evidence`: skills, languages, authorization, and experience supported by a
  CV or explicitly confirmed by the candidate.
- `preferences`: desired role families, seniority, location, remote policy,
  posting languages, employment type, freshness, and enabled sources.

The tracked `esra.json` file is a non-sensitive compatibility baseline for the
rules already present in the pipeline. It does not contain a CV, contact data,
or employment history.

Profiles are active runtime configuration, not documentation-only files. The
selected profile is passed to both source planning and all candidate-dependent
evaluators. Profile selection is mandatory so a run cannot silently fall back
to Esra. Use a named profile with:

```bash
uv run python -m job_market_intelligence --profile <profile_id>
```

The tracked Esra profile uses `output.mode: "base"` to preserve its legacy
`data/` tree. New profiles should use `output.mode: "profile"`; they then write
to `data/profiles/<profile_id>/`, keeping raw snapshots, evaluated jobs, and run
metadata separate. `config/runtime.json` names the only profile allowed to use
the base output tree, and a named profile's filename must match its internal
`profile_id`.

Use `<profile>.local.json` for personal overrides or CV-derived data. Local
profile files are ignored by Git and take precedence over the matching tracked
profile. CV import writes this file directly and retains extracted mentions as
unverified evidence. Review the profile's preferences before using live
sources and mark confirmed skills as `verified`.

Set `location.remote_from` and the accepted and review remote scopes for your
search. The report keeps the posting's work model separate from location fit.
For a search that accepts English as the only mandatory language, set
`posting_languages.allowed_required_languages` to `["en"]`. A different
mandatory language is a blocker, while a merely preferred language can still
fit. List employment types you want to consider case by case in
`employment_review_types`.

Set `exclude_eu_citizenship_requirements` to `true` to screen out postings
that explicitly require EU or EEA citizenship outside your onsite country
scope. An unstated citizenship or sponsorship policy remains unknown.
Explicit work-authorization requirements can trigger review when the profile
does not establish whether the candidate already has authorization.

To count CV-documented skills as matches during screening, enable
`technical.cv_mentions_count_as_match`. The report identifies which required
skills or alternatives use CV evidence, while the profile retains its
original verification statuses. This setting does not promote other growth
skills or the review-only ESCO candidates.

Adding a profile does not automatically add a compatible vacancy source. The
shared `config/source_catalog.json` includes verified Denmark/Europe sources
plus Kariyer.net and CareerJet for Turkey. Turkey profiles must still select
their sources explicitly. CareerJet live use additionally requires the
official Publisher API credentials and request context documented in the main
README.
