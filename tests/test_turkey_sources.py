import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch
from datetime import date
from job_market_intelligence.profiles import load_profile
from job_market_intelligence.profiles.schema import (
    RolePreference,
    SourcePreferences,
)
from job_market_intelligence.search import (
    SearchPlan,
    SearchRequest,
    SourceSearchPlan,
    build_search_plan,
)
from job_market_intelligence.sources import (
    FetchPolicy,
    OfflineCacheMissError,
    RequestBudgetExceeded,
)
from job_market_intelligence.sources.careerjet import (
    CareerjetConfigurationError,
    ingest_careerjet_jobs,
    normalize_careerjet_job,
)
from job_market_intelligence.sources.kariyernet import (
    ingest_kariyernet_jobs,
    normalize_kariyernet_detail,
    parse_kariyernet_search,
)


FIXTURES = Path(__file__).parent / "fixtures"


def _turkey_profile():
    esra = load_profile("esra")
    preferences = replace(
        esra.preferences,
        role_families=(
            RolePreference("BUSINESS_ANALYSIS", "high"),
            RolePreference("PRODUCT_MANAGEMENT", "high"),
            RolePreference("REPORTING_ANALYTICS", "medium"),
            RolePreference("ANALYTICS", "medium"),
        ),
        include_titles=(),
        exclude_titles=("senior", "kıdemli"),
        location=replace(
            esra.preferences.location,
            search_countries=("TR",),
            onsite_countries=(),
            onsite_cities=("istanbul", "pendik"),
            relocation_countries=(),
            remote_from=("TR",),
            accepted_remote_scopes=("country:tr", "worldwide"),
            review_remote_scopes=("remote",),
            excluded_terms=("avcılar",),
        ),
    )
    return replace(
        esra,
        profile_id="turkey_fixture",
        preferences=preferences,
        sources=SourcePreferences(
            mode="include_only",
            include=("kariyernet", "careerjet"),
            exclude=(),
        ),
        output=replace(esra.output, mode="profile"),
    )


def _source_plan(source, request, title_terms):
    return SourceSearchPlan(
        source=source,
        requests=(request,),
        title_post_filter_terms=tuple(title_terms),
        title_exclude_terms=("senior", "kıdemli"),
        employment_types=("full_time",),
        max_age_days=30,
    )


def _response(*, text="", json_data=None, status=200, headers=None):
    response = Mock()
    response.text = text
    response.status_code = status
    response.headers = headers or {}
    response.json.return_value = json_data
    if status >= 400:
        response.raise_for_status.side_effect = RuntimeError(
            f"HTTP {status}"
        )
    else:
        response.raise_for_status.return_value = None
    return response


class TurkeySearchPlanTests(unittest.TestCase):
    def test_profile_enables_only_selected_turkey_sources(self):
        plan = build_search_plan(_turkey_profile())

        self.assertEqual(plan.enabled_sources, ("kariyernet", "careerjet"))
        self.assertEqual(len(plan.source("kariyernet").requests), 7)
        self.assertEqual(len(plan.source("careerjet").requests), 5)

    def test_careerjet_requests_are_hard_bounded_and_use_official_filters(self):
        plan = build_search_plan(_turkey_profile())
        requests = plan.source("careerjet").requests

        self.assertLessEqual(len(requests), 5)
        self.assertTrue(
            all(
                request.params_dict()["locale_code"] == "tr_TR"
                and request.params_dict()["location"] == "Türkiye"
                and request.params_dict()["work_hours"] == "f"
                and request.params_dict()["page_size"] == 100
                for request in requests
            )
        )

    def test_kariyernet_uses_verified_istanbul_routes(self):
        plan = build_search_plan(_turkey_profile())
        urls = [
            request.params_dict()["url"]
            for request in plan.source("kariyernet").requests
        ]

        self.assertIn(
            "https://www.kariyer.net/is-ilanlari/istanbul-is+analisti",
            urls,
        )
        self.assertIn(
            "https://www.kariyer.net/is-ilanlari/istanbul-urun+analisti",
            urls,
        )
        remote_request = next(
            request
            for request in plan.source("kariyernet").requests
            if request.label == "iş analisti | remote Turkey"
        )
        self.assertEqual(
            remote_request.params_dict()["url"],
            "https://www.kariyer.net/is-ilanlari/is+analisti",
        )
        self.assertTrue(remote_request.params_dict()["remote_only"])


class KariyernetAdapterTests(unittest.TestCase):
    def setUp(self):
        self.search_html = (FIXTURES / "kariyernet_search.html").read_text(
            encoding="utf-8"
        )
        self.detail_html = (FIXTURES / "kariyernet_detail.html").read_text(
            encoding="utf-8"
        )
        request = SearchRequest(
            source="kariyernet",
            label="iş analisti | istanbul",
            query="iş analisti",
            params=(
                (
                    "url",
                    "https://www.kariyer.net/is-ilanlari/istanbul-is+analisti",
                ),
                ("max_pages", 1),
            ),
        )
        self.plan = _source_plan(
            "kariyernet",
            request,
            ("iş analisti", "business analyst"),
        )

    @patch("job_market_intelligence.sources.kariyernet.time.sleep")
    @patch("job_market_intelligence.sources.kariyernet.requests.get")
    def test_refresh_parses_detail_and_cache_first_reuses_it(
        self,
        get,
        _sleep,
    ):
        get.side_effect = [
            _response(text=self.search_html),
            _response(text=self.detail_html),
        ]

        with (
         tempfile.TemporaryDirectory() as directory,
         patch("job_market_intelligence.sources.kariyernet.date", wraps=date) as source_date,):
            source_date.today.return_value = date(2026, 11, 5)
            raw_file, count = ingest_kariyernet_jobs(
                self.plan,
                directory,
                FetchPolicy(mode="refresh", kariyernet_request_budget=4),
            )
            get.reset_mock()
            cached_file, cached_count = ingest_kariyernet_jobs(
                self.plan,
                directory,
                FetchPolicy(mode="cache-first", kariyernet_request_budget=4),
            )
            cached_payload = json.loads(
                Path(cached_file["path"]).read_text(encoding="utf-8")
            )
            raw_snapshot_exists = Path(raw_file["path"]).is_file()

        self.assertEqual(count, 1)
        self.assertEqual(cached_count, 1)
        self.assertEqual(cached_payload["liveRequests"], 0)
        self.assertEqual(cached_payload["jobs"][0]["source"], "kariyernet")
        self.assertEqual(
            cached_payload["jobs"][0]["jobTitle"],
            "Junior İş Analisti",
        )
        self.assertIn("0-2 yıl", cached_payload["jobs"][0]["jobDescription"])
        get.assert_not_called()
        self.assertTrue(raw_snapshot_exists)

    @patch("job_market_intelligence.sources.kariyernet.requests.get")
    def test_offline_cache_miss_never_calls_network(self, get):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(OfflineCacheMissError):
                ingest_kariyernet_jobs(
                    self.plan,
                    directory,
                    FetchPolicy(mode="offline"),
                )

        get.assert_not_called()

    @patch("job_market_intelligence.sources.kariyernet.requests.get")
    def test_block_response_fails_instead_of_returning_zero(self, get):
        get.return_value = _response(status=429)

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "will not bypass"):
                ingest_kariyernet_jobs(
                    self.plan,
                    directory,
                    FetchPolicy(mode="refresh"),
                )


class CareerjetAdapterTests(unittest.TestCase):
    def setUp(self):
        self.response_data = json.loads(
            (FIXTURES / "careerjet_search.json").read_text(encoding="utf-8")
        )
        request = SearchRequest(
            source="careerjet",
            label="operasyon analisti | İstanbul",
            query="operasyon analisti",
            params=(
                ("locale_code", "tr_TR"),
                ("keywords", "operasyon analisti"),
                ("location", "İstanbul"),
                ("work_hours", "f"),
                ("sort", "date"),
                ("page", 1),
                ("page_size", 100),
            ),
        )
        self.plan = _source_plan(
            "careerjet",
            request,
            ("operations analyst", "operasyon analisti"),
        )
        self.environment = {
            "CAREERJET_API_KEY": "synthetic-key",
            "CAREERJET_USER_IP": "192.0.2.1",
            "CAREERJET_USER_AGENT": "SyntheticTest/1.0",
            "CAREERJET_REFERER": "https://example.test/jobs",
        }

    @patch("job_market_intelligence.sources.careerjet.requests.get")
    def test_refresh_uses_one_call_and_cache_first_uses_zero(self, get):
        get.return_value = _response(json_data=self.response_data)

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict("os.environ", self.environment, clear=False):
                raw_file, count = ingest_careerjet_jobs(
                    self.plan,
                    directory,
                    FetchPolicy(mode="refresh", careerjet_request_budget=1),
                )
            live_call = get.call_args
            get.reset_mock()
            cached_file, cached_count = ingest_careerjet_jobs(
                self.plan,
                directory,
                FetchPolicy(
                    mode="cache-first",
                    careerjet_request_budget=1,
                ),
            )
            payload = json.loads(
                Path(cached_file["path"]).read_text(encoding="utf-8")
            )
            raw_snapshot_exists = Path(raw_file["path"]).is_file()

        self.assertEqual(count, 1)
        self.assertEqual(cached_count, 1)
        self.assertEqual(payload["liveRequests"], 0)
        self.assertEqual(payload["jobs"][0]["source"], "careerjet")
        self.assertEqual(
            payload["jobs"][0]["jobTitle"],
            "Junior Operations Analyst",
        )
        get.assert_not_called()
        self.assertTrue(raw_snapshot_exists)
        self.assertEqual(
            live_call.args[0],
            "https://search.api.careerjet.net/v4/query",
        )
        self.assertEqual(
            live_call.kwargs["auth"],
            ("synthetic-key", ""),
        )
        self.assertEqual(
            live_call.kwargs["headers"]["Referer"],
            "https://example.test/jobs",
        )
        self.assertEqual(
            live_call.kwargs["params"]["user_ip"],
            "192.0.2.1",
        )
        self.assertEqual(
            live_call.kwargs["params"]["user_agent"],
            "SyntheticTest/1.0",
        )

    @patch("job_market_intelligence.sources.careerjet.requests.get")
    def test_smoke_policy_uses_one_query_and_five_results(self, get):
        get.return_value = _response(json_data=self.response_data)
        second = replace(
            self.plan.requests[0],
            label="iş analisti | Türkiye",
            query="iş analisti",
        )
        plan = replace(self.plan, requests=(self.plan.requests[0], second))

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict("os.environ", self.environment, clear=False):
                _, count = ingest_careerjet_jobs(
                    plan,
                    directory,
                    FetchPolicy(
                        mode="refresh",
                        careerjet_request_budget=1,
                        careerjet_daily_request_budget=1,
                        careerjet_query_limit=1,
                        careerjet_page_size=5,
                    ),
                )

        self.assertEqual(count, 1)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.kwargs["params"]["page_size"], 5)

    @patch("job_market_intelligence.sources.careerjet.requests.get")
    def test_daily_budget_persists_across_refresh_runs(self, get):
        get.return_value = _response(json_data=self.response_data)
        policy = FetchPolicy(
            mode="refresh",
            careerjet_request_budget=1,
            careerjet_daily_request_budget=1,
            careerjet_query_limit=1,
        )

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict("os.environ", self.environment, clear=False):
                ingest_careerjet_jobs(self.plan, directory, policy)
                get.reset_mock()
                with self.assertRaises(RequestBudgetExceeded):
                    ingest_careerjet_jobs(self.plan, directory, policy)

        get.assert_not_called()

    @patch("job_market_intelligence.sources.careerjet.requests.get")
    def test_missing_live_credentials_fail_before_http(self, get):
        environment = {
            "CAREERJET_API_KEY": "",
            "CAREERJET_USER_IP": "",
            "CAREERJET_USER_AGENT": "",
            "CAREERJET_REFERER": "",
        }
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict("os.environ", environment, clear=False):
                with self.assertRaises(CareerjetConfigurationError):
                    ingest_careerjet_jobs(
                        self.plan,
                        directory,
                        FetchPolicy(mode="refresh"),
                    )

        get.assert_not_called()

    @patch("job_market_intelligence.sources.careerjet.requests.get")
    def test_429_is_not_retried(self, get):
        get.return_value = _response(status=429, headers={"Retry-After": "60"})
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict("os.environ", self.environment, clear=False):
                with self.assertRaisesRegex(RuntimeError, "will not retry"):
                    ingest_careerjet_jobs(
                        self.plan,
                        directory,
                        FetchPolicy(mode="refresh"),
                    )

        self.assertEqual(get.call_count, 1)

    @patch("job_market_intelligence.sources.careerjet.requests.get")
    def test_budget_fails_before_any_live_call(self, get):
        second = replace(
            self.plan.requests[0],
            label="iş analisti | İstanbul",
            query="iş analisti",
        )
        plan = replace(
            self.plan,
            requests=(self.plan.requests[0], second),
        )

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RequestBudgetExceeded):
                ingest_careerjet_jobs(
                    plan,
                    directory,
                    FetchPolicy(mode="refresh", careerjet_request_budget=1),
                )

        get.assert_not_called()

    def test_careerjet_identity_is_stable_when_date_changes(self):
        first = normalize_careerjet_job(self.response_data["jobs"][0])
        changed = dict(self.response_data["jobs"][0], date="Fri, 06 Nov 2026")
        second = normalize_careerjet_job(changed)

        self.assertEqual(first["id"], second["id"])


class KariyernetDateTests(unittest.TestCase):
    def test_original_publication_and_update_dates_are_separate(self):
        search_html = (FIXTURES / "kariyernet_search.html").read_text(
            encoding="utf-8"
        )
        detail_html = (FIXTURES / "kariyernet_detail.html").read_text(
            encoding="utf-8"
        )
        card = parse_kariyernet_search(search_html)[0]
        job = normalize_kariyernet_detail(detail_html, card)

        self.assertEqual(job["pubDate"], "2026-10-30")
        self.assertEqual(job["updatedDate"], "2026-11-05")


if __name__ == "__main__":
    unittest.main()
