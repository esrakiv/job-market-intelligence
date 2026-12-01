import unittest
from dataclasses import replace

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
)
from job_market_intelligence.profiles import load_profile
from job_market_intelligence.profiles.schema import (
    LanguageEvidence,
    PostingLanguagePreferences,
    SeniorityLevelPreferences,
    SeniorityPreferences,
    WorkAuthorization,
)


ROLE_TAXONOMY = {
    "ANALYTICS_ENGINEERING": ("analytics engineer",),
    "DATA_ENGINEERING": ("data engineer", "data warehouse engineer"),
    "DATA_ARCHITECTURE": ("data architect",),
    "BUSINESS_ANALYSIS": ("business analyst", "iş analisti"),
}


def yagmur_profile():
    profile = load_profile("esra")
    junior_levels = SeniorityLevelPreferences(
        accepted=("entry", "junior"),
        review=("mid",),
        rejected=("senior", "lead", "principal"),
    )
    seniority = SeniorityPreferences(
        accepted=junior_levels.accepted,
        review=junior_levels.review,
        rejected=junior_levels.rejected,
        experience=junior_levels,
        unknown_policy="review",
    )
    location = replace(
        profile.preferences.location,
        search_countries=("TR",),
        onsite_countries=(),
        onsite_cities=("istanbul", "pendik", "maslak"),
        relocation_countries=(),
        remote_from=("TR",),
        accepted_remote_scopes=("worldwide", "country:tr"),
        excluded_terms=("avcilar",),
    )
    preferences = replace(
        profile.preferences,
        seniority=seniority,
        location=location,
        posting_languages=PostingLanguagePreferences(
            accepted=("tr", "en"),
            review=(),
            rejected=("other",),
        ),
        employment_unknown_policy="review",
    )
    evidence = replace(
        profile.evidence,
        languages=(
            LanguageEvidence("tr", "native", ("user_confirmed",)),
            LanguageEvidence("en", "professional", ("user_confirmed",)),
        ),
    )
    return replace(profile, profile_id="yagmur", evidence=evidence, preferences=preferences)


class RoleMatchingTests(unittest.TestCase):
    def test_role_taxonomy_is_independent_from_profile_priority(self):
        profile = load_profile("esra")
        facts = classify_role("Senior Data Architect", ROLE_TAXONOMY)

        result = match_role_to_profile("Senior Data Architect", facts, profile)

        self.assertEqual(facts.role_family, "DATA_ARCHITECTURE")
        self.assertEqual(result["role_fit"], "MEDIUM")

    def test_unconfigured_family_is_low(self):
        profile = load_profile("esra")
        facts = classify_role("Business Analyst", ROLE_TAXONOMY)

        result = match_role_to_profile("Business Analyst", facts, profile)

        self.assertEqual(result["role_fit"], "LOW")

    def test_uppercase_turkish_title_is_normalized(self):
        facts = classify_role("İŞ ANALİSTİ", ROLE_TAXONOMY)

        self.assertEqual(facts.role_family, "BUSINESS_ANALYSIS")


class SeniorityMatchingTests(unittest.TestCase):
    def test_same_junior_job_differs_by_profile(self):
        facts = extract_seniority_facts(
            {"jobTitle": "Junior Data Engineer", "jobDescription": ""}
        )

        self.assertEqual(match_seniority_to_profile(facts, load_profile("esra")), "LOW")
        self.assertEqual(match_seniority_to_profile(facts, yagmur_profile()), "HIGH")

    def test_explicit_mid_title_preserves_esra_acceptance(self):
        facts = extract_seniority_facts(
            {"jobTitle": "Mid-level Data Engineer", "jobDescription": ""}
        )

        self.assertEqual(match_seniority_to_profile(facts, load_profile("esra")), "HIGH")

    def test_three_year_requirement_is_review_for_esra(self):
        facts = extract_seniority_facts(
            {
                "jobTitle": "Data Engineer",
                "jobDescription": "3 years of relevant experience with SQL.",
            }
        )

        self.assertEqual(facts.level, "mid")
        self.assertEqual(match_seniority_to_profile(facts, load_profile("esra")), "MEDIUM")

    def test_one_to_three_year_range_is_low_for_esra(self):
        facts = extract_seniority_facts(
            {
                "jobTitle": "Data Engineer",
                "jobDescription": "1-3 years of professional experience with SQL.",
            }
        )

        self.assertEqual(facts.level, "junior")
        self.assertEqual(match_seniority_to_profile(facts, load_profile("esra")), "LOW")

    def test_senior_title_with_junior_years_is_review(self):
        facts = extract_seniority_facts(
            {
                "jobTitle": "Senior Data Engineer",
                "jobDescription": "1-3 years of professional experience with SQL.",
            }
        )

        self.assertTrue(facts.conflict)
        self.assertEqual(match_seniority_to_profile(facts, load_profile("esra")), "MEDIUM")

    def test_principal_is_stretch_for_esra(self):
        facts = extract_seniority_facts(
            {"jobTitle": "Principal Data Engineer", "jobDescription": ""}
        )

        self.assertEqual(match_seniority_to_profile(facts, load_profile("esra")), "STRETCH")

    def test_below_target_title_terms_take_precedence(self):
        facts = extract_seniority_facts(
            {"jobTitle": "Junior/Senior Data Engineer", "jobDescription": ""}
        )

        self.assertEqual(facts.level, "junior")
        self.assertEqual(match_seniority_to_profile(facts, load_profile("esra")), "LOW")

    def test_turkish_experience_requirement_is_extracted(self):
        facts = extract_seniority_facts(
            {
                "jobTitle": "İş Analisti",
                "jobDescription": "En az 5 yıl ilgili deneyim beklenmektedir.",
            }
        )

        self.assertEqual(facts.level, "senior")
        self.assertEqual(facts.minimum_years, 5)
        self.assertEqual(
            match_seniority_to_profile(facts, yagmur_profile()),
            "LOW",
        )

    def test_unknown_seniority_uses_profile_policy(self):
        facts = extract_seniority_facts(
            {"jobTitle": "İş Analisti", "jobDescription": ""}
        )

        self.assertEqual(facts.level, "unknown")
        self.assertEqual(
            match_seniority_to_profile(facts, yagmur_profile()),
            "MEDIUM",
        )

    def test_uppercase_turkish_entry_title_is_normalized(self):
        facts = extract_seniority_facts(
            {"jobTitle": "YENİ MEZUN İŞ ANALİSTİ", "jobDescription": ""}
        )

        self.assertEqual(facts.level, "entry")


class LocationMatchingTests(unittest.TestCase):
    def test_archived_remote_metadata_separates_region_and_country(self):
        europe = extract_location_facts({
            "jobGeo": "Europe",
            "jobDescription": "This role is remote-first and can be done from anywhere in Europe.",
        })
        poland = extract_location_facts({
            "jobGeo": "Europe, Poland",
            "jobDescription": "Location - Remote Poland. Our company is remote-first.",
        })
        unspecified = extract_location_facts({"jobGeo": "Europe"})
        self.assertEqual(europe.remote_scopes, ("europe",))
        self.assertEqual(poland.remote_scopes, ("country:pl",))
        self.assertEqual(unspecified.work_model, "UNKNOWN")
        self.assertEqual(unspecified.remote_scopes, ())

    def test_denmark_and_relocation_countries_preserve_esra_policy(self):
        profile = load_profile("esra")

        self.assertEqual(
            match_location_to_profile(
                extract_location_facts({"source": "jobindex", "jobGeo": "Birkerød"}),
                profile,
            ),
            "APPLY",
        )
        self.assertEqual(
            match_location_to_profile(
                extract_location_facts({"source": "arbeitnow", "jobGeo": "Berlin"}),
                profile,
            ),
            "REVIEW",
        )

    def test_remote_europe_is_accepted_for_esra(self):
        facts = extract_location_facts({"jobGeo": "Remote Europe", "remote": True})

        self.assertEqual(match_location_to_profile(facts, load_profile("esra")), "APPLY")

    def test_country_restricted_remote_does_not_inherit_worldwide_acceptance(self):
        profile = load_profile("esra")
        germany = extract_location_facts(
            {"jobGeo": "Remote Germany", "remote": True}
        )
        turkey = extract_location_facts(
            {"jobGeo": "Remote Turkey", "remote": True}
        )

        self.assertEqual(match_location_to_profile(germany, profile), "REVIEW")
        self.assertEqual(match_location_to_profile(turkey, profile), "SKIP")

    def test_profile_city_does_not_need_a_hard_coded_city_mapping(self):
        profile = yagmur_profile()
        profile = replace(
            profile,
            preferences=replace(
                profile.preferences,
                location=replace(
                    profile.preferences.location,
                    onsite_countries=(),
                    onsite_cities=("maslak",),
                ),
            ),
        )
        facts = extract_location_facts({"jobGeo": "Maslak"})

        self.assertEqual(match_location_to_profile(facts, profile), "APPLY")

    def test_yagmur_remote_turkey_and_excluded_district(self):
        profile = yagmur_profile()
        remote = extract_location_facts({"jobGeo": "Remote Turkey", "remote": True})
        excluded = extract_location_facts({"jobGeo": "Avcılar, İstanbul"})

        self.assertEqual(match_location_to_profile(remote, profile), "APPLY")
        self.assertEqual(match_location_to_profile(excluded, profile), "SKIP")

    def test_istanbul_only_profile_does_not_accept_ankara(self):
        profile = yagmur_profile()
        istanbul = extract_location_facts({"jobGeo": "Maslak, İstanbul"})
        ankara = extract_location_facts({"jobGeo": "Ankara, Turkey"})

        self.assertEqual(match_location_to_profile(istanbul, profile), "APPLY")
        self.assertEqual(match_location_to_profile(ankara, profile), "SKIP")


class LanguageMatchingTests(unittest.TestCase):
    def test_profile_can_allow_only_english_as_a_mandatory_language(self):
        profile = load_profile("demo")
        policy = replace(profile.preferences.posting_languages, allowed_required_languages=("en",))
        profile = replace(profile, preferences=replace(profile.preferences, posting_languages=policy))
        english = extract_language_facts("Fluent English is required.")
        polish = extract_language_facts("Fluent Polish is required.")
        self.assertEqual(match_language_to_profile(english, profile)["language_fit"], "PASS")
        self.assertEqual(match_language_to_profile(polish, profile)["language_fit"], "FAIL")

    def test_required_language_uses_candidate_evidence(self):
        danish = extract_language_facts(
            "Fluent Danish is required.",
            posting_language="ENGLISH",
        )
        english = extract_language_facts(
            "Fluent English is required.",
            posting_language="ENGLISH",
        )

        self.assertEqual(
            match_language_to_profile(danish, load_profile("esra"))["language_fit"],
            "FAIL",
        )
        self.assertEqual(
            match_language_to_profile(english, load_profile("esra"))["language_fit"],
            "PASS",
        )

    def test_posting_language_policy_preserves_esra_review_and_fail(self):
        danish = extract_language_facts("Neutral text", posting_language="DANISH")
        german = extract_language_facts("Neutral text", posting_language="GERMAN")

        self.assertEqual(
            match_language_to_profile(danish, load_profile("esra"))["language_fit"],
            "REVIEW",
        )
        self.assertEqual(
            match_language_to_profile(german, load_profile("esra"))["language_fit"],
            "FAIL",
        )

    def test_beginner_language_does_not_satisfy_fluent_requirement(self):
        profile = load_profile("esra")
        profile = replace(
            profile,
            evidence=replace(
                profile.evidence,
                languages=(
                    *profile.evidence.languages,
                    LanguageEvidence("de", "beginner", ("user_confirmed",)),
                ),
            ),
        )
        german = extract_language_facts(
            "Fluent German is required.",
            posting_language="ENGLISH",
        )

        self.assertEqual(
            match_language_to_profile(german, profile)["language_fit"],
            "FAIL",
        )

    def test_turkish_language_requirement_phrases_are_extracted(self):
        required_german = extract_language_facts(
            "Akıcı Almanca zorunludur.",
            posting_language="TURKISH",
        )
        alternative = extract_language_facts(
            "Türkçe veya İngilizce iletişim kurabilmelisiniz.",
            posting_language="TURKISH",
        )

        self.assertIn("de", required_german.required)
        self.assertNotIn("tr", alternative.required)


class AuthorizationMatchingTests(unittest.TestCase):
    def test_posting_silence_citizenship_and_sponsorship_are_distinct(self):
        profile = load_profile("demo")
        profile = replace(profile, preferences=replace(
            profile.preferences, exclude_eu_citizenship_requirements=True,
        ))
        for text, signal, fit in (
            ("Apply if you like data engineering.", "UNKNOWN", "UNKNOWN"),
            ("No EU citizenship required.", "UNKNOWN", "UNKNOWN"),
            ("EU citizens only.", "EU_CITIZENSHIP_REQUIRED", "FAIL"),
            ("We can sponsor visas.", "SPONSORSHIP_AVAILABLE", "PASS"),
        ):
            with self.subTest(text=text):
                result = match_authorization_to_profile(
                    extract_authorization_facts(text), profile, job_countries=("PL",),
                )
                self.assertEqual(result["authorization_signal"], signal)
                self.assertEqual(result["work_authorization_fit"], fit)

    def test_existing_authorization_signal_depends_on_candidate_country(self):
        facts = extract_authorization_facts("You must have the right to work here.")
        esra = load_profile("esra")
        authorized_esra = replace(
            esra,
            evidence=replace(
                esra.evidence,
                work_authorizations=(WorkAuthorization("DK", "authorized"),),
            ),
        )

        self.assertEqual(
            match_authorization_to_profile(facts, esra, job_countries=("DK",))[
                "work_authorization_fit"
            ],
            "REVIEW",
        )
        self.assertEqual(
            match_authorization_to_profile(
                facts,
                authorized_esra,
                job_countries=("DK",),
            )["work_authorization_fit"],
            "PASS",
        )
        needs_sponsorship = replace(
            esra, evidence=replace(
                esra.evidence,
                work_authorizations=(WorkAuthorization("DK", "requires_sponsorship"),),
            ),
        )
        self.assertEqual(
            match_authorization_to_profile(facts, needs_sponsorship, job_countries=("DK",))[
                "work_authorization_fit"
            ],
            "FAIL",
        )


class EmploymentMatchingTests(unittest.TestCase):
    def test_full_time_filter_is_profile_driven(self):
        profile = load_profile("esra")
        full_time = extract_employment_types({"jobType": ["Full-time"]})
        part_time = extract_employment_types({"jobType": ["Part-time"]})

        self.assertEqual(
            match_employment_to_profile(full_time, profile)["employment_fit"],
            "APPLY",
        )
        self.assertEqual(
            match_employment_to_profile(part_time, profile)["employment_fit"],
            "SKIP",
        )

    def test_turkish_employment_terms_and_unknown_policy(self):
        profile = yagmur_profile()
        full_time = extract_employment_types({"jobType": "Tam zamanlı"})
        part_time = extract_employment_types({"jobType": "Yarı zamanlı"})
        unknown = extract_employment_types({})

        self.assertEqual(
            match_employment_to_profile(full_time, profile)["employment_fit"],
            "APPLY",
        )
        self.assertEqual(
            match_employment_to_profile(part_time, profile)["employment_fit"],
            "SKIP",
        )
        self.assertEqual(
            match_employment_to_profile(unknown, profile)["employment_fit"],
            "REVIEW",
        )


if __name__ == "__main__":
    unittest.main()
