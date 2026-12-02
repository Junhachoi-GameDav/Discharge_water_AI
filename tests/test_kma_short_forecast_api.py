import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import kma_short_forecast_api as api


class KmaVillageForecastApiTests(unittest.TestCase):
    def test_quota_message_is_not_misreported_as_permission_error(self):
        self.assertTrue(api._looks_like_quota_message("일일 최대 호출 용량 제한"))
        self.assertTrue(api._looks_like_quota_message("���� �ִ� ȣ�� �뷮"))
        self.assertFalse(api._looks_like_quota_message("API 사용 권한이 없습니다"))

    def test_api_range_is_only_recent_three_days(self):
        self.assertEqual(api.api_available_start(date(2026, 9, 14)), date(2026, 9, 12))

    def test_normalizes_vertical_items_to_weather_row(self):
        common = {
            "baseDate": "20260914", "baseTime": "0500",
            "fcstDate": "20260914", "fcstTime": "0600", "nx": 74, "ny": 103,
        }
        items = [
            {**common, "category": "TMP", "fcstValue": "17"},
            {**common, "category": "SKY", "fcstValue": "4"},
            {**common, "category": "PTY", "fcstValue": "1"},
            {**common, "category": "PCP", "fcstValue": "2.5"},
        ]
        rows = api.normalize_village_items(
            items, "기상청 API Hub 단기예보조회", api.SHORT_CATEGORIES
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["발표시각"], "2026-09-14 05:00")
        self.assertEqual(rows[0]["예보시각"], "2026-09-14 06:00")
        self.assertEqual(rows[0]["하늘상태"], "흐림")
        self.assertEqual(rows[0]["강수형태"], "비")
        self.assertEqual(rows[0]["PCP"], "2.5")

    def test_separates_different_issue_times(self):
        items = [
            {"baseDate": "20260914", "baseTime": issue, "category": "SKY",
             "fcstDate": "20260914", "fcstTime": "0700", "fcstValue": value}
            for issue, value in (("0500", "1"), ("0600", "3"))
        ]
        rows = api.normalize_village_items(items, "source", api.SHORT_CATEGORIES)
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["SKY"] for row in rows], ["1", "3"])

    def test_merge_preserves_history_and_replaces_same_forecast(self):
        existing = [
            {"발표시각": "2026-09-12 05:00", "예보시각": "2026-09-12 06:00", "SKY": "1"},
            {"발표시각": "2026-09-13 05:00", "예보시각": "2026-09-13 06:00", "SKY": "3"},
        ]
        incoming = [
            {"발표시각": "2026-09-13 05:00", "예보시각": "2026-09-13 06:00", "SKY": "4"},
            {"발표시각": "2026-09-14 05:00", "예보시각": "2026-09-14 06:00", "SKY": "1"},
        ]
        merged = api.merge_forecast_rows(existing, incoming)
        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[1]["SKY"], "4")

    def test_historical_old_format_maps_t3h_and_r06_to_normalized_columns(self):
        def fake_value(_issue, forecast, variable, _key, _timeout):
            values = {"SKY": "3", "PTY": "1", "POP": "70", "REH": "85", "T3H": "-1", "R06": "4"}
            return values[variable]

        with patch.object(api, "_grid_point_value", side_effect=fake_value):
            rows = api._historical_day_rows(date(2019, 1, 1), "key", 30)

        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0]["TMP"], "-1")
        self.assertEqual(rows[0]["PCP"], "4")
        self.assertEqual(rows[0]["강수량원본요소"], "R06")
        self.assertEqual(rows[0]["강수량누적시간_h"], "6")
        self.assertEqual(rows[0]["하늘상태"], "구름많음")

    def test_historical_new_format_uses_tmp_and_pcp(self):
        with patch.object(api, "_grid_point_value", return_value="1"):
            rows = api._historical_day_rows(date(2022, 1, 1), "key", 30)
        self.assertEqual(rows[0]["기온원본요소"], "TMP")
        self.assertEqual(rows[0]["강수량원본요소"], "PCP")
        self.assertEqual(rows[0]["강수량누적시간_h"], "1")


if __name__ == "__main__":
    unittest.main()
