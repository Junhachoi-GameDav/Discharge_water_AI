import sys
import unittest
from datetime import date
from pathlib import Path


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import wrms_gui


class WrmsGuiTests(unittest.TestCase):
    def test_default_range_starts_at_first_biryong_month(self):
        self.assertEqual(wrms_gui.WRMS_EARLIEST_MONTH, "2019-01")
        self.assertEqual(
            wrms_gui.completed_month_count("2019-01", today=date(2026, 9, 9)),
            92,
        )

    def test_default_range_never_returns_less_than_one_month(self):
        self.assertEqual(
            wrms_gui.completed_month_count("2019-01", today=date(2019, 1, 1)),
            1,
        )

    def test_auto_month_count_includes_current_month(self):
        self.assertEqual(
            wrms_gui.month_count_through_current(
                "2025-01", today=date(2026, 9, 11)
            ),
            21,
        )

    def test_auto_month_count_rejects_future_start(self):
        with self.assertRaisesRegex(ValueError, "현재 월보다 이후"):
            wrms_gui.month_count_through_current(
                "2026-10", today=date(2026, 9, 11)
            )

    def make_settings(self, **changes):
        values = {
            "start": "2025-01",
            "months": 12,
            "output": Path("output"),
            "use_wrms": True,
            "use_geumriver": False,
            "use_weather_warning": False,
            "use_typhoon_forecast": False,
            "use_short_term_forecast": False,
            "use_radar_observation": False,
            "use_processed_training": False,
            "wrms_username": "dev114",
            "wrms_password": "wrms-secret",
            "kma_username": "user@example.com",
            "kma_password": "kma-secret",
            "data_service_key": "data-key",
        }
        values.update(changes)
        return wrms_gui.DownloadSettings(**values)

    def test_wrms_uses_explicit_sources_and_no_passwords_in_command(self):
        settings = self.make_settings()
        command = wrms_gui.build_command(settings)
        self.assertIn("--sources", command)
        self.assertIn("wrms", command)
        self.assertNotIn("kma-rain", command)
        self.assertIn("dev114", command)
        self.assertNotIn("user@example.com", command)
        self.assertNotIn("wrms-secret", command)
        self.assertNotIn("kma-secret", command)

    def test_wrms_only_command(self):
        settings = self.make_settings(kma_username="", kma_password="")
        command = wrms_gui.build_command(settings)
        self.assertIn("wrms", command)
        self.assertNotIn("kma-rain", command)
        self.assertNotIn("--kma-username", command)

    def test_geumriver_only_command(self):
        settings = self.make_settings(
            use_wrms=False,
            use_geumriver=True,
            wrms_password="",
            kma_username="",
            kma_password="",
        )
        command = wrms_gui.build_command(settings)
        self.assertIn("geumriver", command)
        self.assertNotIn("wrms", command)

    def test_all_sources_command(self):
        command = wrms_gui.build_command(
            self.make_settings(
                use_geumriver=True,
                use_weather_warning=True,
                use_typhoon_forecast=True,
                use_short_term_forecast=True,
                use_radar_observation=True,
                use_processed_training=True,
            )
        )
        for source in (
            "wrms",
            "geumriver",
            "weather-warning",
            "typhoon-forecast",
            "short-term-forecast",
            "radar-observation",
            "processed-training",
        ):
            self.assertIn(source, command)

    def test_passwords_are_passed_through_environment(self):
        environment = wrms_gui.build_environment(self.make_settings())
        self.assertEqual(environment["WRMS_PASSWORD"], "wrms-secret")
        self.assertNotIn("KMA_PASSWORD", environment)
        self.assertNotIn("KMA_API_KEY", environment)

    def test_validation_requires_selected_credentials(self):
        with self.assertRaisesRegex(ValueError, "하나 이상"):
            wrms_gui.validate_settings(
                self.make_settings(
                    use_wrms=False,
                    use_geumriver=False,
                    use_weather_warning=False,
                    use_typhoon_forecast=False,
                    use_short_term_forecast=False,
                    use_radar_observation=False,
                    use_processed_training=False,
                    wrms_password="",
                    kma_username="",
                    kma_password="",
                )
            )

    def test_web_sources_require_kma_portal_credentials(self):
        with self.assertRaisesRegex(ValueError, "기상청"):
            wrms_gui.validate_settings(
                self.make_settings(
                    use_wrms=False,
                    use_weather_warning=True,
                    wrms_password="",
                    kma_username="",
                    kma_password="",
                )
            )

    def test_historical_forecast_uses_kma_portal_credentials(self):
        settings = self.make_settings(
            use_wrms=False,
            use_short_term_forecast=True,
            wrms_password="",
        )
        wrms_gui.validate_settings(settings)
        command = wrms_gui.build_command(settings)
        environment = wrms_gui.build_environment(settings)
        self.assertIn("short-term-forecast", command)
        self.assertIn("--kma-username", command)
        self.assertEqual(environment["KMA_PASSWORD"], "kma-secret")

    def test_processed_training_needs_no_credentials(self):
        settings = self.make_settings(
            use_wrms=False,
            use_processed_training=True,
            wrms_password="",
            kma_username="",
            kma_password="",
        )
        wrms_gui.validate_settings(settings)
        command = wrms_gui.build_command(settings)
        environment = wrms_gui.build_environment(settings)
        self.assertIn("processed-training", command)
        self.assertNotIn("--kma-username", command)
        self.assertNotIn("KMA_API_KEY", environment)

    def test_radar_source_uses_environment_key(self):
        settings = self.make_settings(
            use_wrms=False,
            use_radar_observation=True,
            wrms_password="",
            kma_username="",
            kma_password="",
        )
        wrms_gui.validate_settings(settings)
        command = wrms_gui.build_command(settings)
        environment = wrms_gui.build_environment(settings)
        self.assertIn("radar-observation", command)
        self.assertNotIn("data-key", command)
        self.assertEqual(environment["DATA_GO_KR_SERVICE_KEY"], "data-key")

    def test_radar_source_requires_public_data_key(self):
        with self.assertRaisesRegex(ValueError, "공공데이터포털"):
            wrms_gui.validate_settings(
                self.make_settings(
                    use_wrms=False,
                    use_radar_observation=True,
                    wrms_password="",
                    data_service_key="",
                )
            )

    def test_web_source_password_is_passed_separately(self):
        environment = wrms_gui.build_environment(
            self.make_settings(use_wrms=False, use_weather_warning=True, wrms_password="")
        )
        self.assertEqual(environment["KMA_PASSWORD"], "kma-secret")


if __name__ == "__main__":
    unittest.main()
