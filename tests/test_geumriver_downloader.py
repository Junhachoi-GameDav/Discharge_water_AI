import csv
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import geumriver_downloader as geum


SAMPLE = (
    '"시간","우량","누가 우량"\n'
    '"2025-01-01 00:10","1.20","1.20"\n'
    '"2025-01-01 00:00","0.00","0.00"\n'
).encode("utf-8")


class Period:
    year = 2025
    month = 1
    start = date(2025, 1, 1)
    end = date(2025, 1, 1)


class GeumriverDownloaderTests(unittest.TestCase):
    def test_parse_official_csv(self):
        records = geum.parse_geumriver_csv(SAMPLE)
        self.assertEqual(records[datetime(2025, 1, 1, 0, 10)], (1.2, 1.2))
        self.assertEqual(records[datetime(2025, 1, 1, 0, 0)], (0.0, 0.0))

    def test_write_normalizes_to_complete_ascending_ten_minute_grid(self):
        records = geum.parse_geumriver_csv(SAMPLE)
        start, end = geum.geumriver_month_bounds(Period)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "2025_01.csv"
            count = geum.write_geumriver_month_csv(records, target, start, end)
            self.assertEqual(count, 144)
            self.assertTrue(geum.normalized_geumriver_csv_matches(target, start, end))
            with target.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows[1][2], "2025-01-01 00:00")
            self.assertEqual(rows[2][2], "2025-01-01 00:10")
            self.assertEqual(rows[2][3], "1.2")

    def test_output_uses_separate_source_directory(self):
        target = Path("output") / geum.GEUM_OUTPUT_DIRECTORY / "2025_01.csv"
        self.assertEqual(target.as_posix(), "output/geumriver/2025_01.csv")


if __name__ == "__main__":
    unittest.main()
