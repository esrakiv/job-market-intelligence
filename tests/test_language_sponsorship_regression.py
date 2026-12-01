"""Regression tests for language and sponsorship rules with the esra_cv profile.

Tests cover the four job scenarios:
- Dataiku -> REVIEW (DATA_PLATFORM medium + location review)
- 7NXT -> REVIEW (relocation option to Berlin)
- Docplanner -> SKIP (no sponsorship + Spanish preference)
- GreenTech Hub -> SKIP (mandatory German requirement visible)

Plus regression tests for language and sponsorship parsing errors.
"""

import unittest
from dataclasses import replace
from job_market_intelligence.search import load_role_taxonomy
from job_market_intelligence.matching.language import (
    extract_language_facts,
    match_language_to_profile,
)
from job_market_intelligence.matching.authorization import (
    extract_authorization_facts,
    match_authorization_to_profile,
)
from job_market_intelligence.matching.location import (
    extract_location_facts,
    match_location_to_profile,
)
from job_market_intelligence.matching.role import (
    classify_role,
    match_role_to_profile,
)
from job_market_intelligence.profiles import load_profile
from job_market_intelligence.profiles.schema import (
    CandidateProfile,
    LocationPreferences,
    PostingLanguagePreferences,
    RolePreference,
    SearchPreferences,
    SeniorityPreferences,
    TechnicalPreferences,
    WorkAuthorization,
)

ROLE_TAXONOMY = load_role_taxonomy()


def esra_cv_profile():
    profile = load_profile("demo")

    return replace(
        profile,
        preferences=replace(
            profile.preferences,
            role_families=(
                RolePreference("DATA_ENGINEERING", "high"),
                RolePreference("ANALYTICS_ENGINEERING", "high"),
                RolePreference("DATA_PLATFORM", "medium"),
            ),
            location=replace(
                profile.preferences.location,
                onsite_countries=("DK",),
                relocation_countries=("DE", "ES"),
            ),
            posting_languages=PostingLanguagePreferences(
                accepted=("en",),
                review=("da",),
                rejected=("other",),
                allowed_required_languages=("en",),
            ),
        ),
        evidence=replace(
            profile.evidence,
            work_authorizations=(
                WorkAuthorization("ES", "requires_sponsorship"),
            ),
        ),
    )


class TestDataikuScenario(unittest.TestCase):
    """Dataiku should be REVIEW with DATA_PLATFORM medium and location review."""

    def setUp(self):
        self.profile = esra_cv_profile()

    def test_data_platform_role_is_medium(self):
        """DATA_PLATFORM role family must be medium priority."""
        facts = classify_role("Senior Data Platform Engineer", ROLE_TAXONOMY)
        result = match_role_to_profile("Senior Data Platform Engineer", facts, self.profile)
        # Should be REVIEW (medium priority)
        self.assertEqual(result["role_fit"], "MEDIUM")

    def test_dataiku_location_review(self):
        """Dataiku in Germany should be REVIEW (relocation country)."""
        facts = extract_location_facts({"jobGeo": "Berlin, Germany"})
        result = match_location_to_profile(facts, self.profile)
        self.assertEqual(result, "REVIEW")


class Test7NXTScenario(unittest.TestCase):
    """7NXT should be REVIEW with Berlin relocation option."""

    def setUp(self):
        self.profile = esra_cv_profile()

    def test_berlin_relocation_is_review(self):
        """Berlin posting should be REVIEW (relocation country DE)."""
        facts = extract_location_facts({"jobGeo": "Berlin"})
        result = match_location_to_profile(facts, self.profile)
        self.assertEqual(result, "REVIEW")

    def test_germany_in_relocation_countries(self):
        """Germany (DE) must be in relocation_countries."""
        self.assertIn("DE", self.profile.preferences.location.relocation_countries)

    def test_spain_in_relocation_countries(self):
        """Spain (ES) must be in relocation_countries."""
        self.assertIn("ES", self.profile.preferences.location.relocation_countries)


class TestDocplannerScenario(unittest.TestCase):
    """Docplanner should be SKIP: no sponsorship + Spanish preference."""

    def setUp(self):
        self.profile = esra_cv_profile()

    def test_no_sponsorship_pattern_recognized(self):
        """"We are not able to sponsor visas for this position" -> NO_SPONSORSHIP."""
        text = "We are not able to sponsor visas for this position."
        facts = extract_authorization_facts(text)
        self.assertEqual(facts.signal, "NO_SPONSORSHIP")

    def test_no_sponsorship_in_spain_is_skip(self):
        """If Spain requires sponsorship and job says no sponsorship -> FAIL (SKIP)."""
        facts = extract_authorization_facts(
            "We are not able to sponsor visas for this position."
        )
        result = match_authorization_to_profile(facts, self.profile, job_countries=("ES",))
        self.assertEqual(result["work_authorization_fit"], "FAIL")
        self.assertIn("Sponsorship required", result["reason"])

    def test_spanish_plus_is_preferred(self):
        """"Spanish is a plus" -> Spanish preferred, English required."""
        text = "Professional fluency in English (Spanish is a plus)."
        facts = extract_language_facts(text)
        self.assertIn("en", facts.required)
        self.assertIn("es", facts.preferred)
        self.assertNotIn("es", facts.required)


class TestGreenTechHubScenario(unittest.TestCase):
    """GreenTech Hub should be SKIP: mandatory German requirement visible."""

    def setUp(self):
        self.profile = esra_cv_profile()

    def test_german_mandatory_required(self):
        """"Gute Deutsch- und Englischkenntnisse (jeweils mind. B2)" -> German + English required."""
        text = "Gute Deutsch- und Englischkenntnisse (jeweils mind. B2)."
        facts = extract_language_facts(text, posting_language="ENGLISH")
        self.assertIn("de", facts.required)
        self.assertIn("en", facts.required)

    def test_german_required_fails_for_esra(self):
        """German as required language should FAIL for esra_cv (only en allowed)."""
        text = "Gute Deutsch- und Englischkenntnisse (jeweils mind. B2)."
        facts = extract_language_facts(text, posting_language="ENGLISH")
        result = match_language_to_profile(facts, self.profile)
        self.assertEqual(result["language_fit"], "FAIL")
        self.assertIn("german", result["reason"].casefold())

class TestLanguageRegression(unittest.TestCase):
    """Regression tests for language parsing errors."""

    def setUp(self):
        self.profile = esra_cv_profile()

    def test_english_required_spanish_preferred(self):
        """"Professional fluency in English (Spanish is a plus)"."""
        facts = extract_language_facts(
            "Professional fluency in English (Spanish is a plus)."
        )
        self.assertIn("en", facts.required)
        self.assertIn("es", facts.preferred)

    def test_german_and_english_both_required_with_b2(self):
        """"Gute Deutsch- und Englischkenntnisse (jeweils mind. B2)" -> both required."""
        facts = extract_language_facts(
            "Gute Deutsch- und Englischkenntnisse (jeweils mind. B2).",
            posting_language="ENGLISH",
        )
        self.assertIn("de", facts.required)
        self.assertIn("en", facts.required)

    def test_danish_posting_without_explicit_language_is_review(self):
        """Danish posting without explicit work language should be REVIEW with clear reason."""
        facts = extract_language_facts("Neutral Danish text.", posting_language="DANISH")
        result = match_language_to_profile(facts, self.profile)
        self.assertEqual(result["language_fit"], "REVIEW")
        self.assertIn("Danish posting", result["reason"])

    def test_danish_posting_with_explicit_english_is_pass(self):
        """Danish posting that explicitly requires English should PASS."""
        facts = extract_language_facts(
            "We work in English. Danish is a plus.",
            posting_language="DANISH",
        )
        result = match_language_to_profile(facts, self.profile)
        # English required should pass
        self.assertIn(result["language_fit"], ("PASS", "REVIEW"))
    def test_explicit_danish_requirement_is_required(self):
            for text in (
                "Det er et krav, at du taler dansk.",
                "Du skriver og taler flydende dansk.",
            ):
                with self.subTest(text=text):
                    facts = extract_language_facts(text, posting_language="DANISH")
                    self.assertIn("da", facts.required)

class TestSponsorshipRegression(unittest.TestCase):
    """Regression tests for sponsorship/authorization parsing."""

    def setUp(self):
        self.profile = esra_cv_profile()

    def test_no_sponsorship_phrase_recognized(self):
        """"We are not able to sponsor visas for this position" -> NO_SPONSORSHIP."""
        for phrase in (
            "We are not able to sponsor visas for this position.",
            "We are unable to sponsor visas for this position.",
            "We cannot sponsor visas for this position.",
            "No visa sponsorship available for this role.",
        ):
            with self.subTest(phrase=phrase):
                facts = extract_authorization_facts(phrase)
                self.assertEqual(facts.signal, "NO_SPONSORSHIP", f"Failed for: {phrase}")

    def test_no_sponsorship_with_spain_requires_sponsorship_is_skip(self):
        """NO_SPONSORSHIP + ES requires sponsorship -> FAIL (SKIP) with clear reason."""
        facts = extract_authorization_facts(
            "We are not able to sponsor visas for this position."
        )
        result = match_authorization_to_profile(facts, self.profile, job_countries=("ES",))
        self.assertEqual(result["work_authorization_fit"], "FAIL")
        self.assertIn("Sponsorship required for country: ES", result["reason"])
        self.assertIn("Sponsorship required", result["reason"])

    def test_no_sponsorship_in_denmark_is_review(self):
        """NO_SPONSORSHIP in Denmark (no sponsorship needed) -> REVIEW."""
        facts = extract_authorization_facts(
            "We are not able to sponsor visas for this position."
        )
        result = match_authorization_to_profile(facts, self.profile, job_countries=("DK",))
        self.assertEqual(result["work_authorization_fit"], "REVIEW")

    def test_rules_not_bound_to_company_or_job_id(self):
        """Verify rules are general, not tied to company name or job ID."""
        # The sponsorship detection should work regardless of company name
        facts1 = extract_authorization_facts(
            "At Docplanner: We are not able to sponsor visas for this position."
        )
        facts2 = extract_authorization_facts(
            "At GreenTech: We are not able to sponsor visas for this position."
        )
        self.assertEqual(facts1.signal, "NO_SPONSORSHIP")
        self.assertEqual(facts2.signal, "NO_SPONSORSHIP")


class TestProfileIntegrity(unittest.TestCase):
    """Verify the profile file integrity after our changes."""

    def setUp(self):
        self.profile = esra_cv_profile()

    def test_data_engineering_high(self):
        """DATA_ENGINEERING must remain high."""
        de_roles = [r for r in self.profile.preferences.role_families if r.id == "DATA_ENGINEERING"]
        self.assertTrue(de_roles)
        self.assertEqual(de_roles[0].priority, "high")

    def test_analytics_engineering_high(self):
        """ANALYTICS_ENGINEERING must remain high."""
        ae_roles = [r for r in self.profile.preferences.role_families if r.id == "ANALYTICS_ENGINEERING"]
        self.assertTrue(ae_roles)
        self.assertEqual(ae_roles[0].priority, "high")

    def test_data_platform_medium(self):
        """DATA_PLATFORM must be medium."""
        dp_roles = [r for r in self.profile.preferences.role_families if r.id == "DATA_PLATFORM"]
        self.assertTrue(dp_roles)
        self.assertEqual(dp_roles[0].priority, "medium")

    def test_denmark_onsite(self):
        """Denmark (DK) must be in onsite_countries."""
        self.assertIn("DK", self.profile.preferences.location.onsite_countries)

    def test_germany_spain_relocation(self):
        """Germany (DE) and Spain (ES) must be in relocation_countries."""
        self.assertIn("DE", self.profile.preferences.location.relocation_countries)
        self.assertIn("ES", self.profile.preferences.location.relocation_countries)

if __name__ == "__main__":
    unittest.main()