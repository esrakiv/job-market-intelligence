import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from job_market_intelligence.configuration import (
    CONFIG_DIRECTORY_ENV,
    DATA_DIRECTORY_ENV,
    PROFILES_DIRECTORY_ENV,
    discover_config_directory,
    resolve_data_directory,
    resolve_profiles_directory,
)
from job_market_intelligence.profiles.loader import load_profile
from job_market_intelligence.profiles.schema import OutputPreferences
from job_market_intelligence.profiles.runtime import (
    ProfileRuntimeError,
    build_profile_runtime,
    output_root_for_profile,
    profile_fingerprint,
)


class ConfigurationDiscoveryTests(unittest.TestCase):
    def test_checkout_config_directory_is_discovered(self):
        directory = discover_config_directory()

        self.assertTrue((directory / "profiles" / "esra.json").is_file())

    def test_explicit_profiles_directory_has_priority(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            expected = Path(temporary_directory).resolve()

            self.assertEqual(
                resolve_profiles_directory(temporary_directory),
                expected,
            )

    def test_profiles_directory_environment_override_is_supported(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with patch.dict(
                os.environ,
                {PROFILES_DIRECTORY_ENV: temporary_directory},
            ):
                self.assertEqual(
                    resolve_profiles_directory(),
                    Path(temporary_directory).resolve(),
                )

    def test_config_directory_environment_override_is_supported(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with patch.dict(
                os.environ,
                {CONFIG_DIRECTORY_ENV: temporary_directory},
            ):
                self.assertEqual(
                    discover_config_directory(),
                    Path(temporary_directory).resolve(),
                )

    def test_data_directory_environment_override_is_supported(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with patch.dict(
                os.environ,
                {DATA_DIRECTORY_ENV: temporary_directory},
            ):
                self.assertEqual(
                    resolve_data_directory(),
                    Path(temporary_directory).resolve(),
                )


class ProfileRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.esra = load_profile("esra")
        self.yagmur = replace(
            self.esra,
            profile_id="yagmur",
            output=OutputPreferences(mode="profile"),
        )

    def test_default_esra_keeps_legacy_data_root(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            data_directory = Path(temporary_directory)

            self.assertEqual(
                output_root_for_profile(
                    self.esra,
                    data_directory=data_directory,
                ),
                data_directory.resolve(),
            )

    def test_non_default_profile_uses_isolated_data_root(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            data_directory = Path(temporary_directory)

            self.assertEqual(
                output_root_for_profile(
                    self.yagmur,
                    data_directory=data_directory,
                ),
                data_directory.resolve() / "profiles" / "yagmur",
            )

    def test_non_owner_profile_cannot_use_base_output(self):
        unsafe = replace(
            self.yagmur,
            output=OutputPreferences(mode="base"),
        )

        with self.assertRaises(ProfileRuntimeError):
            output_root_for_profile(unsafe)

    def test_direct_path_profile_cannot_use_base_output(self):
        with self.assertRaises(ProfileRuntimeError):
            output_root_for_profile(
                self.esra,
                profile_reference="/tmp/esra.json",
            )

    def test_profile_fingerprint_is_stable_and_content_sensitive(self):
        self.assertEqual(
            profile_fingerprint(self.esra),
            profile_fingerprint(self.esra),
        )
        self.assertNotEqual(
            profile_fingerprint(self.esra),
            profile_fingerprint(self.yagmur),
        )

    def test_runtime_exposes_safe_profile_metadata(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            runtime = build_profile_runtime(
                self.yagmur,
                data_directory=temporary_directory,
            )

        self.assertEqual(runtime.metadata["profile_id"], "yagmur")
        self.assertEqual(runtime.metadata["profile_schema_version"], 1)
        self.assertEqual(len(runtime.metadata["profile_fingerprint"]), 64)
        self.assertNotIn("skills", runtime.metadata)


if __name__ == "__main__":
    unittest.main()
