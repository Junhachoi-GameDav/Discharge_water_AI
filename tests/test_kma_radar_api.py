import base64
import sys
import tempfile
import unittest
import zlib
from datetime import datetime, timedelta
from pathlib import Path


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import kma_radar_api as radar


class KmaRadarApiTests(unittest.TestCase):
    def test_observation_grid_has_recent_twelve_hours_at_ten_minutes(self):
        rows = radar.observation_times(datetime(2026, 9, 28, 12, 37))
        self.assertEqual(len(rows), 73)
        self.assertEqual(rows[0], datetime(2026, 9, 28, 0, 10))
        self.assertEqual(rows[-1], datetime(2026, 9, 28, 12, 10))

    def test_forecast_grid_has_seventy_two_future_rows(self):
        anchor = datetime(2026, 9, 28, 12, 10)
        rows = radar.forecast_times(anchor)
        self.assertEqual(len(rows), 72)
        self.assertEqual(rows[0], datetime(2026, 9, 28, 12, 20))
        self.assertEqual(rows[-1], datetime(2026, 9, 29, 0, 10))

    def test_compressed_grid_extracts_biryong_cell(self):
        rows = [[0.0 for _ in range(5)] for _ in range(5)]
        rows[2][3] = 12.0
        encoded = base64.b64encode(
            zlib.compress(
                "\r\n".join(",".join(str(value) for value in row) for row in rows).encode(
                    "ascii"
                )
            )
        ).decode("ascii")
        original = radar._target_grid_index
        try:
            radar._target_grid_index = lambda *_args, **_kwargs: (3, 2)
            value = radar.extract_biryong_intensity(
                {
                    "cappiCompressData": encoded,
                    "lat": 30,
                    "lon": 120,
                    "gridKm": 1,
                }
            )
        finally:
            radar._target_grid_index = original
        self.assertEqual(value, 12.0)

    def test_biryong_uses_kma_lambert_grid(self):
        self.assertEqual(
            radar._target_grid_index(30.596533, 121.808304, 1.0),
            (562, 636),
        )

    def test_precipitation_text_is_converted_without_hiding_approximations(self):
        self.assertEqual(radar.parse_precipitation_amount("강수없음"), (0.0, "정량값"))
        self.assertEqual(
            radar.parse_precipitation_amount("1.0mm 미만"),
            (0.5, "미만 구간의 중간값"),
        )
        self.assertEqual(
            radar.parse_precipitation_amount("30.0~50.0mm"),
            (40.0, "범위의 중간값"),
        )

    def test_hourly_total_is_preserved_when_split_into_ten_minutes(self):
        anchor = datetime(2026, 9, 28, 12, 0)
        observations = [
            radar.RadarObservation(
                anchor - timedelta(minutes=(5 - index) * 10),
                anchor - timedelta(minutes=(5 - index) * 10),
                intensity,
            )
            for index, intensity in enumerate((0, 3, 6, 9, 6, 0))
        ]
        hourly = [
            radar.HourlyForecast(
                "기상청 초단기예보",
                anchor - timedelta(minutes=30),
                anchor + timedelta(hours=1),
                "RN1",
                "12.0",
                12.0,
                "정량값",
            )
        ]
        rows = radar.build_ten_minute_forecast(anchor, observations, hourly)
        self.assertAlmostEqual(sum(row.amount_mm or 0 for row in rows[:6]), 12.0)
        self.assertTrue(all("레이더형상" in row.allocation_method for row in rows[:6]))

    def test_zero_to_six_hours_prefers_ultra_then_uses_short_forecast(self):
        anchor = datetime(2026, 9, 28, 12, 0)
        ultra = radar.HourlyForecast(
            "기상청 초단기예보", anchor, anchor + timedelta(hours=6),
            "RN1", "6", 6.0, "정량값",
        )
        short = radar.HourlyForecast(
            "기상청 단기예보", anchor, anchor + timedelta(hours=7),
            "PCP", "12", 12.0, "정량값",
        )
        rows = radar.build_ten_minute_forecast(anchor, [], [ultra, short])
        at_six = next(row for row in rows if row.forecast_at == anchor + timedelta(hours=6))
        after_six = next(
            row for row in rows if row.forecast_at == anchor + timedelta(hours=6, minutes=10)
        )
        self.assertEqual(at_six.source, "기상청 초단기예보")
        self.assertEqual(after_six.source, "기상청 단기예보")

    def test_workbook_contains_observations_and_twelve_hour_grid(self):
        import xlrd

        anchor = datetime(2026, 9, 28, 12, 10)
        observations = [
            radar.RadarObservation(anchor, anchor, 6.0),
        ]
        hourly = [
            radar.HourlyForecast(
                "기상청 초단기예보", anchor, anchor.replace(hour=13, minute=0),
                "RN1", "6.0", 6.0, "정량값",
            )
        ]
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "radar.xls"
            radar._write_workbook(target, observations, anchor, hourly)
            workbook = xlrd.open_workbook(target, formatting_info=False)
            self.assertEqual(
                workbook.sheet_names(), ["12시간예측", "예보원자료", "레이더관측"]
            )
            forecast = workbook.sheet_by_name("12시간예측")
            raw = workbook.sheet_by_name("예보원자료")
            observed = workbook.sheet_by_name("레이더관측")
            self.assertEqual(forecast.nrows, 78)
            self.assertEqual(forecast.cell_value(5, 0), "예측시각")
            self.assertEqual(forecast.cell_value(5, 2), "10분 예상강우량(mm)")
            self.assertEqual(forecast.cell_value(6, 2), 1.0)
            self.assertEqual(raw.cell_value(3, 4), "원본값")
            self.assertEqual(raw.cell_value(4, 4), "6.0")
            self.assertEqual(observed.cell_value(3, 2), "강우강도(mm/h)")
            self.assertEqual(observed.cell_value(4, 2), 6.0)
            self.assertEqual(observed.cell_value(4, 3), 1.0)


if __name__ == "__main__":
    unittest.main()
