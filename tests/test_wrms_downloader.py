import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import wrms_downloader as wrms


class WrmsDownloaderTests(unittest.TestCase):
    def test_iter_months_handles_month_ends_and_leap_year(self):
        periods = list(wrms.iter_months((2024, 1), 3))
        self.assertEqual(
            [period.start.isoformat() for period in periods],
            ["2024-01-01", "2024-02-01", "2024-03-01"],
        )
        self.assertEqual(
            [period.end.isoformat() for period in periods],
            ["2024-01-31", "2024-02-29", "2024-03-31"],
        )

    def test_iter_months_crosses_year_boundary(self):
        periods = list(wrms.iter_months((2025, 11), 4))
        self.assertEqual(
            [(period.year, period.month) for period in periods],
            [(2025, 11), (2025, 12), (2026, 1), (2026, 2)],
        )

    def test_current_month_is_limited_to_available_day(self):
        periods = list(wrms.iter_months((2026, 8), 2))
        limited = wrms.limit_periods_through(periods, wrms.date(2026, 9, 10))
        self.assertEqual(limited[0].end, wrms.date(2026, 8, 31))
        self.assertEqual(limited[1].end, wrms.date(2026, 9, 10))

    def test_month_output_name_always_includes_year_and_zero_padded_month(self):
        period = next(wrms.iter_months((2025, 1), 1))
        self.assertEqual(wrms.month_output_name(period), "2025_01.xls")

    def test_iter_weeks_splits_month_into_seven_day_ranges(self):
        period = next(wrms.iter_months((2025, 1), 1))
        weeks = list(wrms.iter_weeks(period))
        self.assertEqual(
            [(item.start.day, item.end.day) for item in weeks],
            [(1, 7), (8, 14), (15, 21), (22, 28), (29, 31)],
        )

    def test_iter_days_covers_failed_week(self):
        period = wrms.DateRange(wrms.date(2025, 1, 29), wrms.date(2025, 1, 31))
        self.assertEqual(
            [item.start.day for item in wrms.iter_days(period)],
            [29, 30, 31],
        )

    def test_default_timeout_is_unlimited(self):
        args = wrms.build_parser().parse_args(["--start", "2026-01"])
        self.assertEqual(args.timeout, 0)

    def test_explicit_sources_accept_all_download_types(self):
        args = wrms.build_parser().parse_args(
            [
                "--start",
                "2025-01",
                "--sources",
                "wrms",
                "geumriver",
                "weather-warning",
                "typhoon-forecast",
                "short-term-forecast",
                "radar-observation",
                "processed-training",
            ]
        )
        self.assertEqual(tuple(args.sources), wrms.SOURCE_CHOICES)
        self.assertNotIn("kma-rain", wrms.SOURCE_CHOICES)

    def test_ajax_wait_falls_back_after_two_notices(self):
        with patch.object(wrms, "cdp_eval", return_value=False), patch.object(
            wrms.time, "monotonic", side_effect=[0, 30, 30, 60]
        ), patch.object(wrms.time, "sleep"), patch("builtins.print") as print_mock:
            with self.assertRaisesRegex(
                wrms.IncompleteExportError,
                "두 차례",
            ):
                wrms.wait_for_ajax(None, 0, max_wait_notices=2)

        self.assertEqual(print_mock.call_count, 2)

    def test_rainfall_only_mode_does_not_require_start(self):
        args = wrms.build_parser().parse_args(["--scan-rainfall-only"])
        self.assertTrue(args.scan_rainfall_only)
        self.assertIsNone(args.start)

    def test_normalize_existing_mode_does_not_require_start(self):
        args = wrms.build_parser().parse_args(["--normalize-existing"])
        self.assertTrue(args.normalize_existing)
        self.assertIsNone(args.start)

    def test_non_null_rainfall_treats_zero_as_a_value(self):
        self.assertFalse(wrms.is_non_null_excel_value(None))
        self.assertFalse(wrms.is_non_null_excel_value(""))
        self.assertFalse(wrms.is_non_null_excel_value("   "))
        self.assertTrue(wrms.is_non_null_excel_value(0))
        self.assertTrue(wrms.is_non_null_excel_value(0.0))
        self.assertTrue(wrms.is_non_null_excel_value("0"))

    def test_rainfall_list_contains_only_matching_xls_files(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            for name in ["2025_01.xls", "2025_02.xls", "ignore.txt"]:
                (output_dir / name).touch()

            with patch.object(
                wrms,
                "has_non_null_rainfall",
                side_effect=lambda path: path.name == "2025_02.xls",
            ):
                matched = wrms.update_rainfall_file_list(output_dir)

            self.assertEqual(matched, ["2025_02.xls"])
            self.assertEqual(
                (output_dir / wrms.RAINFALL_LIST_NAME).read_text(encoding="utf-8"),
                "2025_02.xls\n",
            )

    def test_month_failure_falls_back_and_only_failed_week_uses_days(self):
        month = next(wrms.iter_months((2025, 1), 1))
        calls = []

        notice_limits = []

        def fake_save(
            page,
            cdp,
            period,
            target,
            timeout_ms,
            overwrite,
            max_wait_notices=None,
        ):
            calls.append(target.name)
            notice_limits.append((target.name, max_wait_notices))
            if target.name in {"month.xls", "part_02.xls"}:
                raise wrms.IncompleteExportError("test")

        with tempfile.TemporaryDirectory() as directory, patch.object(
            wrms, "save_range", side_effect=fake_save
        ), patch.object(wrms, "normalize_wrms_files", return_value=4464):
            wrms.download_with_fallback(None, None, month, Path(directory), 0, False)

        self.assertEqual(calls[0:3], ["month.xls", "part_01.xls", "part_02.xls"])
        self.assertEqual(
            calls[3:10],
            [f"day_{day:02d}.xls" for day in range(8, 15)],
        )
        self.assertEqual(calls[10:], ["part_03.xls", "part_04.xls", "part_05.xls"])
        self.assertEqual(notice_limits[0], ("month.xls", 2))
        self.assertEqual(notice_limits[1], ("part_01.xls", 2))
        self.assertTrue(
            all(limit is None for name, limit in notice_limits if name.startswith("day_"))
        )

if __name__ == "__main__":
    unittest.main()
