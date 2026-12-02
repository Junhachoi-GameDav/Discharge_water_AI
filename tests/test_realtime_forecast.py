"""Current issued forecast coverage and secret-safe error tests; no network."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from services.realtime.collector import ingestion
from services.realtime.forecast import api_key, latest_issues, update_forecast


class CurrentForecastTests(unittest.TestCase):
    def test_issue_selection_never_uses_unpublished_or_future_issue(self):
        instant = datetime(2026, 10, 20, 0, 5, tzinfo=timezone(timedelta(hours=9)))
        self.assertEqual([issue.isoformat() for issue in latest_issues(instant)], ['2026-10-19T23:00:00', '2026-10-19T20:00:00'])

    def test_api_key_parser_reads_only_exact_authorized_field(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {}, clear=True):
            source = Path(folder) / 'account.txt'
            source.write_text('RAW RIS\nID: account\nPW: password\napi 인증키: api-test-secret\n', encoding='utf-8')
            self.assertEqual(api_key(source), 'api-test-secret')

    def test_current_issue_produces_twelve_hour_coverage_and_caches_without_secret(self):
        ingestion()
        instant = datetime(2026, 10, 20, 9, 0, tzinfo=timezone(timedelta(hours=9)))
        items = [{'baseDate': '20261020', 'baseTime': '0800', 'fcstDate': '20261020', 'fcstTime': f'{hour:02d}00', 'category': 'PCP', 'fcstValue': '1.2'} for hour in range(9, 23)]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch('services.realtime.forecast.api_key', return_value='api-test-secret'), patch('kma_short_forecast_api._request_items', return_value=items) as request:
                result = update_forecast(root / 'output', root / 'state', instant)
                second = update_forecast(root / 'output', root / 'state', instant)
            self.assertEqual(result['status'], 'available')
            self.assertEqual(result['coverageHours'], 12)
            self.assertEqual(result['dirtyMonths'], ['2026_10'])
            self.assertEqual(second['dirtyMonths'], [])
            self.assertEqual(request.call_count, 1)
            for path in root.rglob('*'):
                if path.is_file():
                    self.assertNotIn('api-test-secret', path.read_text(encoding='utf-8-sig'))

    def test_permission_failure_never_logs_url_secret_or_retries_another_issue(self):
        ingestion()
        failure = HTTPError('https://invalid/?authKey=api-test-secret', 403, 'forbidden', None, None)
        with tempfile.TemporaryDirectory() as folder, patch('services.realtime.forecast.api_key', return_value='api-test-secret'), patch('kma_short_forecast_api._request_items', side_effect=failure) as request:
            result = update_forecast(Path(folder) / 'output', Path(folder) / 'state', datetime(2026, 10, 20, 9, 0))
        self.assertEqual(result['errorCode'], 403)
        self.assertEqual(request.call_count, 1)
        self.assertNotIn('api-test-secret', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
