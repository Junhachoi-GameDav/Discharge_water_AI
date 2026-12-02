from __future__ import annotations

import unittest
import numpy as np
import pandas as pd

from services.inference.rainfall_analog import analog_forecast

STEP = pd.Timedelta(minutes=10)


def synthetic_series(days=24, start='2023-01-01 00:00', origin_offset_days=20):
    index = pd.date_range(start, periods=days * 144, freq=STEP, tz='Asia/Seoul')
    i = np.arange(len(index), dtype=int)
    values = np.where((i % 173) < 8, ((i % 5) + 1) * 0.4, 0.0)
    return index, values.astype(float), index[origin_offset_days * 144]


class RainfallAnalogTests(unittest.TestCase):
    def test_forecast_has_72_steps_and_causal_metadata(self):
        index, values, origin = synthetic_series()
        result = analog_forecast(index, values, origin)
        self.assertEqual(len(result['points']), 72)
        self.assertEqual(result['provenance'], 'observation-analog')
        self.assertEqual(result['metadata']['inputThrough'], origin.isoformat())
        self.assertTrue(result['metadata']['calibrationCutoff'].startswith('2023-12-31'))
        self.assertEqual(pd.Timestamp(result['points'][0]['time']), origin + STEP)
        self.assertEqual(pd.Timestamp(result['points'][-1]['time']), origin + pd.Timedelta(hours=12))

    def test_future_observation_tampering_cannot_change_forecast(self):
        index, values, origin = synthetic_series()
        baseline = analog_forecast(index, values, origin)
        altered = values.copy()
        altered[index > origin] += 1000
        changed = analog_forecast(index, altered, origin)
        self.assertEqual([p['predicted'] for p in baseline['points']], [p['predicted'] for p in changed['points']])
        self.assertEqual(baseline['metadata']['candidateCount'], changed['metadata']['candidateCount'])

    def test_candidate_targets_must_end_by_request_origin(self):
        index, values, origin = synthetic_series(days=16, origin_offset_days=12)
        baseline = analog_forecast(index, values, origin)
        altered = values.copy()
        # This interval can only be a post-origin target for candidate origins
        # whose 12-hour target would violate the request cutoff.
        altered[index > origin] = 9999
        changed = analog_forecast(index, altered, origin)
        self.assertEqual(baseline['metadata']['candidateCount'], changed['metadata']['candidateCount'])
        self.assertEqual([p['predicted'] for p in baseline['points']], [p['predicted'] for p in changed['points']])

    def test_gap_in_required_origin_context_is_rejected(self):
        index, values, origin = synthetic_series()
        values = values.copy()
        values[index == origin - pd.Timedelta(hours=2)] = np.nan
        with self.assertRaisesRegex(ValueError, 'continuous six-hour'):
            analog_forecast(index, values, origin)

    def test_no_eligible_history_is_reported_explicitly(self):
        index = pd.date_range('2023-01-01', periods=36, freq=STEP, tz='Asia/Seoul')
        values = np.zeros(36, dtype=float)
        origin = index[-1]
        with self.assertRaisesRegex(ValueError, 'no eligible historical rainfall analogs|no complete eligible'):
            analog_forecast(index, values, origin)

    def test_incomplete_candidate_context_or_target_is_skipped(self):
        index, values, origin = synthetic_series()
        baseline = analog_forecast(index, values, origin)
        values = values.copy()
        values[index == index[10 * 144 + 30]] = np.nan
        result = analog_forecast(index, values, origin)
        self.assertGreater(result['metadata']['candidateCount'], 0)
        self.assertLess(result['metadata']['candidateCount'], baseline['metadata']['candidateCount'])


if __name__ == '__main__':
    unittest.main()
