"""Offline boundaries and secret-safe noninteractive realtime tests."""
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services.realtime.collector import collect_day, load_credentials, merge_csv, main
from services.realtime.worker import next_boundary, planned_days, cycle


class RealtimeTests(unittest.TestCase):
    def test_clock_alignment_and_midnight_overlap(self):
        now = datetime(2026, 10, 20, 0, 5, tzinfo=timezone(timedelta(hours=9)))
        self.assertEqual(next_boundary(now).isoformat(), '2026-10-20T00:10:00+09:00')
        self.assertEqual([day.isoformat() for day in planned_days(now, set())], ['2026-10-20', '2026-10-19', '2026-10-18', '2026-10-17', '2026-10-16', '2026-10-15'])
        self.assertEqual(next_boundary(now.replace(hour=23, minute=59)).date().isoformat(), '2026-10-21')
        origin = now.replace(tzinfo=None, minute=0)
        ready = {origin - timedelta(minutes=10*i) for i in range(721)}
        self.assertLessEqual(len(planned_days(now, ready)), 2)
        nearly_ready = {value for i, value in enumerate(sorted(ready)) if i % 50 != 0}
        self.assertLessEqual(len(planned_days(now, nearly_ready)), 2)

    def test_local_file_parser_and_environment_priority_without_secret_output(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'login.txt'
            source.write_text('RAW RIS\nID : local-id\nPW : secret-test\n\nKMA\nID : other\n', encoding='utf-8')
            with patch.dict('os.environ', {}, clear=True):
                self.assertEqual(load_credentials(source), {'WRMS_ID': 'local-id', 'WRMS_PASSWORD': 'secret-test'})
            with patch.dict('os.environ', {'WRMS_ID': 'environment', 'WRMS_PASSWORD': 'environment-secret'}, clear=True):
                self.assertEqual(load_credentials(source)['WRMS_ID'], 'environment')

    def test_missing_credentials_never_imports_browser_or_prompts(self):
        with patch('services.realtime.collector.credentials_present', return_value=False), patch('services.realtime.collector.ingestion') as browser:
            result = collect_day(datetime(2026, 10, 20).date(), Path('unused'))
        self.assertEqual(result['status'], 'credentials-missing')
        browser.assert_not_called()

    def test_csv_merge_preserves_previous_actuals_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, new = root / 'old.csv', root / 'new.csv'
            old.write_text('일시,10분강수량(mm)\n2026-10-20 00:00,3\n', encoding='utf-8-sig')
            new.write_text('일시,10분강수량(mm)\n2026-10-20 00:00,\n2026-10-20 00:10,0\n', encoding='utf-8-sig')
            self.assertTrue(merge_csv(new, old))
            self.assertFalse(merge_csv(new, old))
            with old.open(encoding='utf-8-sig') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([row['10분강수량(mm)'] for row in rows], ['3', '0'])

    def test_process_dry_run_never_executes_processing(self):
        with patch('services.realtime.collector.process_months') as process:
            self.assertEqual(main(['--process-month', '2026_10', '--output', 'unused', '--dry-run']), 0)
        process.assert_not_called()


if __name__ == '__main__':
    unittest.main()
