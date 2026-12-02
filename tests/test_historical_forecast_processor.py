import csv
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import historical_forecast_processor as processor


class HistoricalForecastProcessorTests(unittest.TestCase):
    def period(self):
        return SimpleNamespace(
            year=2019, month=1, start=date(2019, 1, 1), end=date(2019, 1, 1)
        )

    def test_2019_r06_is_converted_to_ten_minute_twelve_hour_forecast(self):
        issue = datetime(2018, 12, 31, 23)
        intervals = [
            processor.ForecastInterval(
                issue, datetime(2018, 12, 31, 23), datetime(2019, 1, 1, 5),
                6.0, 6, "R06",
            ),
            processor.ForecastInterval(
                issue, datetime(2019, 1, 1, 5), datetime(2019, 1, 1, 11),
                12.0, 6, "R06",
            ),
            processor.ForecastInterval(
                issue, datetime(2019, 1, 1, 11), datetime(2019, 1, 1, 17),
                18.0, 6, "R06",
            ),
        ]
        rows = processor.build_historical_forecast_rows(
            self.period(), {issue: intervals}
        )
        first = rows[0]
        self.assertEqual(len(rows), 144)
        self.assertAlmostEqual(
            first["당시예보_향후0_6시간_예상강수량(mm)"], 7.0
        )
        self.assertAlmostEqual(
            first["당시예보_향후6_12시간_예상강수량(mm)"], 13.0
        )
        self.assertAlmostEqual(
            first["당시예보_향후12시간_예상강수량(mm)"], 20.0
        )
        self.assertEqual(first["당시예보_피복시간_향후12시간(h)"], 12.0)
        self.assertEqual(first["당시예보_자료가용"], 1)
        self.assertEqual(first["당시예보_발표시각"], "2018-12-31 23:00")

    def test_latest_issue_never_uses_a_future_announcement(self):
        first_issue = datetime(2018, 12, 31, 23)
        future_issue = datetime(2019, 1, 1, 2)

        def intervals(issue, amount):
            return [
                processor.ForecastInterval(
                    issue,
                    datetime(2019, 1, 1, hour),
                    datetime(2019, 1, 1, hour) + timedelta(hours=6),
                    amount,
                    6,
                    "R06",
                )
                for hour in (0, 6, 12)
            ]

        rows = processor.build_historical_forecast_rows(
            self.period(),
            {
                first_issue: intervals(first_issue, 6.0),
                future_issue: intervals(future_issue, 60.0),
            },
        )
        self.assertEqual(rows[0]["당시예보_발표시각"], "2018-12-31 23:00")
        row_at_two = rows[12]
        self.assertEqual(row_at_two["기준시각"], "2019-01-01 02:00")
        self.assertEqual(row_at_two["당시예보_발표시각"], "2019-01-01 02:00")

    def test_each_slot_uses_latest_forecast_available_at_anchor(self):
        older_issue = datetime(2018, 12, 31, 20)
        latest_issue = datetime(2018, 12, 31, 23)
        grouped = {
            older_issue: [
                processor.ForecastInterval(
                    older_issue,
                    datetime(2019, 1, 1, hour),
                    datetime(2019, 1, 1, hour + 1),
                    1.0,
                    1,
                    "PCP",
                )
                for hour in range(12)
            ],
            # 최신 발표는 +6시간부터만 제공된다. 0~6시간은 이전 발표를
            # 이어 써야 당시 시점의 온전한 12시간 예보가 된다.
            latest_issue: [
                processor.ForecastInterval(
                    latest_issue,
                    datetime(2019, 1, 1, hour),
                    datetime(2019, 1, 1, hour + 1),
                    2.0,
                    1,
                    "PCP",
                )
                for hour in range(6, 12)
            ],
        }
        first = processor.build_historical_forecast_rows(self.period(), grouped)[0]
        self.assertEqual(first["당시예보_자료가용"], 1)
        self.assertEqual(first["당시예보_피복시간_향후12시간(h)"], 12.0)
        self.assertAlmostEqual(first["당시예보_향후0_6시간_예상강수량(mm)"], 6.0)
        self.assertAlmostEqual(first["당시예보_향후6_12시간_예상강수량(mm)"], 12.0)
        self.assertEqual(first["당시예보_발표시각"], "2018-12-31 23:00")

    def test_month_file_preserves_raw_issue_and_coverage_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw_dir = root / "short_term_forecast"
            raw_dir.mkdir()
            raw = raw_dir / "2019_01.csv"
            with raw.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(
                    ["발표시각(KST)", "예보시각(KST)", "예상강수량", "강수량기준"]
                )
                for end_hour, amount in ((5, 6), (11, 12), (17, 18)):
                    writer.writerow(
                        ["2018-12-31 23:00", f"2019-01-01 {end_hour:02d}:00", f"{amount} mm", "6시간"]
                    )
            target = processor.build_historical_forecast_month(
                self.period(), root, overwrite=True
            )
            self.assertIsNotNone(target)
            with target.open("r", encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 144)
            self.assertEqual(rows[0]["당시예보_강수량원본요소"], "R06")
            self.assertEqual(rows[0]["당시예보_향후12시간_예상강수량(mm)"], "20")


if __name__ == "__main__":
    unittest.main()
