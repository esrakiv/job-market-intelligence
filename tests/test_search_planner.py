import unittest
from dataclasses import replace

from job_market_intelligence.profiles import load_profile
from job_market_intelligence.profiles.schema import (
    LocationPreferences,
    RolePreference,
    SourcePreferences,
)
from job_market_intelligence.search import (
    SearchPlanError,
    build_search_plan,
)
from job_market_intelligence.search.planner import _source_is_compatible


class EsraSearchPlanTests(unittest.TestCase):
    def setUp(self):
        self.profile = load_profile("esra")
        self.plan = build_search_plan(self.profile)

    def test_enabled_sources_preserve_current_order(self):
        self.assertEqual(
            self.plan.enabled_sources,
            ("jobicy", "arbeitnow", "jobindex"),
        )

    def test_jobicy_requests_preserve_current_cross_product(self):
        requests = self.plan.source("jobicy").requests

        self.assertEqual(
            [request.params_dict() for request in requests],
            [
                {
                    "count": 200,
                    "geo": "europe",
                    "tag": "data engineer",
                    "industry": "engineering",
                },
                {
                    "count": 200,
                    "geo": "europe",
                    "tag": "data engineer",
                    "industry": "data-science",
                },
                {
                    "count": 200,
                    "geo": "europe",
                    "tag": "analytics engineer",
                    "industry": "engineering",
                },
                {
                    "count": 200,
                    "geo": "europe",
                    "tag": "analytics engineer",
                    "industry": "data-science",
                },
            ],
        )

    def test_arbeitnow_title_filter_preserves_current_terms(self):
        self.assertEqual(
            self.plan.source("arbeitnow").title_post_filter_terms,
            (
                "data engineer",
                "analytics engineer",
                "data platform",
                "data infrastructure",
                "data architect",
                "data warehouse engineer",
                "business intelligence engineer",
                "bi engineer",
                "etl developer",
            ),
        )

    def test_jobindex_queries_and_age_preserve_current_behavior(self):
        requests = self.plan.source("jobindex").requests

        self.assertEqual(
            [request.query for request in requests],
            [
                '"data engineer"',
                '"senior data engineer"',
                '"analytics engineer"',
                '"data architect"',
                '"data platform engineer"',
                '"data warehouse engineer"',
            ],
        )
        self.assertTrue(
            all(request.params_dict()["jobage"] == 30 for request in requests)
        )


class SearchPlannerValidationTests(unittest.TestCase):
    def setUp(self):
        self.profile = load_profile("esra")

    def _location_profile(self, source_preferences, *, remote_from):
        location = LocationPreferences(
            search_countries=("TR",),
            onsite_countries=("TR",),
            onsite_cities=("istanbul",),
            relocation_countries=(),
            remote_from=remote_from,
            excluded_terms=(),
            accepted_remote_scopes=("turkey",),
            review_remote_scopes=(),
        )
        preferences = replace(self.profile.preferences, location=location)
        return replace(
            self.profile,
            profile_id="turkey_profile",
            preferences=preferences,
            sources=source_preferences,
        )

    def test_city_only_profile_can_use_country_wide_source(self):
        profile = self._location_profile(
            SourcePreferences(mode="auto", include=(), exclude=()),
            remote_from=("TR",),
        )
        profile = replace(
            profile,
            preferences=replace(
                profile.preferences,
                location=replace(
                    profile.preferences.location,
                    onsite_countries=(),
                    onsite_cities=("istanbul", "pendik"),
                ),
            ),
        )
        source = {
            "coverage": {
                "countries": ["TR"],
                "remote_geo_by_country": {},
            }
        }

        self.assertTrue(_source_is_compatible(profile, source))

    def test_auto_mode_excludes_incompatible_jobindex(self):
        profile = self._location_profile(
            SourcePreferences(mode="auto", include=(), exclude=()),
            remote_from=("DK",),
        )

        plan = build_search_plan(profile)

        self.assertEqual(plan.enabled_sources, ("jobicy", "arbeitnow"))

    def test_include_only_rejects_incompatible_source(self):
        profile = self._location_profile(
            SourcePreferences(
                mode="include_only",
                include=("jobindex",),
                exclude=(),
            ),
            remote_from=("TR",),
        )

        with self.assertRaises(SearchPlanError):
            build_search_plan(profile)

    def test_auto_mode_does_not_assume_unverified_turkey_coverage(self):
        profile = self._location_profile(
            SourcePreferences(mode="auto", include=(), exclude=()),
            remote_from=("TR",),
        )

        with self.assertRaises(SearchPlanError):
            build_search_plan(profile)

    def test_unknown_role_family_fails_loudly(self):
        preferences = replace(
            self.profile.preferences,
            role_families=(RolePreference("UNKNOWN_FAMILY", "high"),),
        )
        profile = replace(self.profile, preferences=preferences)

        with self.assertRaises(SearchPlanError):
            build_search_plan(profile)

    def test_include_title_is_deduplicated_and_excludes_are_carried(self):
        preferences = replace(
            self.profile.preferences,
            include_titles=("data engineer", "custom data role"),
            exclude_titles=("manager",),
        )
        profile = replace(self.profile, preferences=preferences)

        plan = build_search_plan(profile)
        jobindex = plan.source("jobindex")

        self.assertEqual(
            [request.query for request in jobindex.requests].count(
                '"data engineer"'
            ),
            1,
        )
        self.assertIn('"custom data role"', [r.query for r in jobindex.requests])
        self.assertEqual(jobindex.title_exclude_terms, ("manager",))

    def test_max_age_days_reaches_jobindex_requests(self):
        preferences = replace(self.profile.preferences, max_age_days=7)
        profile = replace(self.profile, preferences=preferences)

        plan = build_search_plan(profile)

        self.assertTrue(
            all(
                request.params_dict()["jobage"] == 7
                for request in plan.source("jobindex").requests
            )
        )


if __name__ == "__main__":
    unittest.main()
