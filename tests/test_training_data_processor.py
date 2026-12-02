import csv
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import xlwt


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import training_data_processor as processor


class TrainingDataProcessorTests(unittest.TestCase):
    def test_release_prediction_uses_only_matured_past_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            processed = root / "processed_training"
            processed.mkdir()
            fields = [
                "관측일시", "저수율(%)", "강수량_과거6시간(mm)", "비상방류진행",
                "학습목표_향후12시간_비상방류여부",
                "학습목표_향후12시간_방류표시값최대(m3)",
                "학습목표_향후12시간_방류최초까지(분)",
                "학습목표_향후12시간_방류가동시간(분)",
                "학습목표_향후12시간_강수량(mm)",
                "태풍_중심과비룡거리(km)", "태풍_강도",
            ]
            with (processed / "2025_01.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerow({
                    "관측일시": "2025-01-01 00:00", "저수율(%)": 80,
                    "강수량_과거6시간(mm)": 0, "비상방류진행": 0,
                    "학습목표_향후12시간_비상방류여부": 1,
                    "학습목표_향후12시간_방류표시값최대(m3)": 100,
                    "학습목표_향후12시간_방류최초까지(분)": 60,
                    "학습목표_향후12시간_방류가동시간(분)": 120,
                })
                writer.writerow({
                    "관측일시": "2025-01-01 12:00", "저수율(%)": 80,
                    "강수량_과거6시간(mm)": 0, "비상방류진행": 0,
                })
            processor.enrich_release_predictions(root)
            with (processed / "2025_01.csv").open("r", encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[0]["미래방류추정_향후12시간_경험확률"], "")
            self.assertEqual(rows[1]["미래방류추정_향후12시간_경험확률"], "1")
            self.assertEqual(rows[1]["미래방류추정_시점안전"], "1")

    def test_discharge_change_preserves_increase_and_decrease(self):
        self.assertEqual(processor.discharge_change(100.0, 110.0), 10.0)
        self.assertEqual(processor.discharge_change(110.0, 5.0), -105.0)
        self.assertIsNone(processor.discharge_change(None, 5.0))

    def test_short_gap_interpolation_is_flagged(self):
        times = [
            processor.datetime(2025, 1, 1, 0, minute)
            for minute in (0, 10, 20)
        ]
        values, flags = processor._interpolate_short_gaps(times, [1.0, None, 3.0])
        self.assertEqual(values, [1.0, 2.0, 3.0])
        self.assertEqual(flags, [0, 1, 0])

    def test_builds_monthly_training_csv_with_hydrology_features(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "geumriver").mkdir()
            (root / "weather_warning").mkdir()
            (root / "typhoon_forecast").mkdir()
            (root / "basin_hydrology").mkdir()
            (root / "historical_forecast_12h").mkdir()

            workbook = xlwt.Workbook(encoding="utf-8")
            sheet = workbook.add_sheet("비룡")
            for column in range(15):
                sheet.write(0, column, f"열{column}")
            rows = [
                ("2025-01-01 00:00", 1000, 250.0, 50.0, 100.0),
                ("2025-01-01 00:10", 1010, None, 51.0, 110.0),
                ("2025-01-01 00:20", 1020, 252.0, 52.0, 110.0),
            ]
            for row_index, (stamp, storage, level, rate, discharge) in enumerate(rows, 1):
                values = [1, "비룡", "code", "00", stamp, storage, level or "", rate, 15, "", 0, 0, 0, discharge, discharge]
                for column, value in enumerate(values):
                    sheet.write(row_index, column, value)
            workbook.save(str(root / "2025_01.xls"))

            with (root / "geumriver" / "2025_01.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["지점", "지점명", "일시", "10분강수량(mm)", "누가강수량(mm)"])
                writer.writerows([
                    [1, "보은", "2025-01-01 00:00", 0, 0],
                    [1, "보은", "2025-01-01 00:10", 1.5, 1.5],
                    [1, "보은", "2025-01-01 00:20", 0, 1.5],
                ])
            (root / "weather_warning" / "2025_01.csv").write_text(
                "발표시간,지역,발효시각,해당지역,내용\n"
                "2025-01-01 00:00,전국,,충청북도 보은,호우주의보\n",
                encoding="utf-8-sig",
            )
            (root / "typhoon_forecast" / "2025_01.csv").write_text(
                "태풍번호,태풍명,영문명,진행여부,영향도,발생,소멸,비고\n"
                "1,시험,TEST,종료,직접영향,2024.12.31 00:00,2025.01.02 00:00,\n",
                encoding="utf-8-sig",
            )
            (root / "basin_hydrology" / "2025_01.csv").write_text(
                "지점,지점명,수계관계,일시,수위(m),유량(m3/s),해발수위(EL.m)\n"
                "3007640,보은군(탄부교),하류,2025-01-01 00:10,0.7,2.5,135.9\n",
                encoding="utf-8-sig",
            )
            (root / "historical_forecast_12h" / "2025_01.csv").write_text(
                "기준시각,당시예보_자료가용,당시예보_발표시각,"
                "당시예보_발표후경과(분),당시예보_강수량원본요소,"
                "당시예보_원본누적시간(h),당시예보_향후0_6시간_예상강수량(mm),"
                "당시예보_향후6_12시간_예상강수량(mm),"
                "당시예보_향후12시간_예상강수량(mm),"
                "당시예보_피복시간_향후12시간(h),당시예보_10분변환방법\n"
                "2025-01-01 00:10,1,2024-12-31 23:00,70,PCP,1,2,3,5,12,"
                "1시간 누적예보 구간 내 균등배분\n",
                encoding="utf-8-sig",
            )

            period = SimpleNamespace(year=2025, month=1, start=date(2025, 1, 1), end=date(2025, 1, 1))
            target = processor.build_processed_month(period, root, overwrite=True)
            self.assertIsNotNone(target)
            with target.open("r", encoding="utf-8-sig", newline="") as stream:
                output = list(csv.DictReader(stream))

            self.assertEqual(len(output), 144)
            self.assertEqual(output[1]["저수위(EL.m)"], "251")
            self.assertEqual(output[1]["저수자료_단기보간"], "1")
            self.assertEqual(output[1]["전체방류량_10분변화(m3)"], "10")
            self.assertEqual(output[1]["호우특보_최근24시간"], "1")
            self.assertEqual(output[1]["태풍_직접영향"], "1")
            self.assertEqual(output[1]["저수량변화_10분(m3)"], "10")
            self.assertEqual(output[1]["역산순유입량_10분(m3/s)"], "0.016667")
            self.assertIn("선행강우지수", output[1])
            self.assertNotIn("선행강우지수_API", output[1])
            self.assertEqual(output[1]["유역대표강우_근사_10분(mm)"], "1.5")
            self.assertEqual(output[1]["삼가천하류_탄부교_수위(m)"], "0.7")
            self.assertEqual(output[1]["당시예보_향후12시간_예상강수량(mm)"], "5")
            self.assertEqual(output[1]["당시예보_강수량원본요소"], "PCP")

            daily_target, event_target = processor.build_daily_summaries(root)
            with daily_target.open("r", encoding="utf-8-sig", newline="") as stream:
                daily = list(csv.DictReader(stream))
            self.assertEqual(len(daily), 1)
            self.assertEqual(daily[0]["강수량_일합계(mm)"], "1.5")
            self.assertEqual(daily[0]["주요사건일"], "1")
            with event_target.open("r", encoding="utf-8-sig", newline="") as stream:
                events = list(csv.DictReader(stream))
            self.assertEqual(len(events), 1)


if __name__ == "__main__":
    unittest.main()
