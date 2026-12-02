import sys
import unittest
from pathlib import Path
from unittest.mock import patch


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import kma_portal as kma


class FakeResponse:
    def __init__(self, json_data=None):
        self._json_data = json_data

    def json(self):
        return self._json_data


class FakeRequest:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return next(self.responses)


class FakeContext:
    def __init__(self, responses):
        self.request = FakeRequest(responses)


class KmaPortalTests(unittest.TestCase):
    @patch.object(kma.time, "sleep", return_value=None)
    def test_login_waits_for_session_and_accepts_string_two(self, _sleep):
        context = FakeContext(
            [
                FakeResponse({"code": "00", "data": 1}),
                FakeResponse({"code": "00", "data": "2"}),
            ]
        )
        kma._wait_for_kma_session(
            context,
            {"code": "00", "msg": "", "data": {}},
            0,
        )
        self.assertEqual(len(context.request.calls), 2)

    def test_login_reports_required_portal_reagreement(self):
        with self.assertRaisesRegex(RuntimeError, "재동의"):
            kma._validate_login_result(
                {"code": "00", "msg": "", "data": {"reAgreeYn": "Y"}}
            )

    def test_download_session_expiry_is_reported(self):
        context = FakeContext([FakeResponse({"code": "00", "data": 1})])
        with self.assertRaisesRegex(kma.KmaSessionExpiredError, "세션이 만료"):
            kma._check_download_session(context, "단기예보", 0)

    def test_default_file_wait_is_limited_to_ten_minutes(self):
        with patch.object(kma.time, "monotonic", return_value=100.0):
            self.assertEqual(kma._deadline(0), 700.0)
            self.assertEqual(kma._deadline(30_000), 130.0)
            self.assertEqual(kma._deadline(3_600_000), 700.0)


if __name__ == "__main__":
    unittest.main()
