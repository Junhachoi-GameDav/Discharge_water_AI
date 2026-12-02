import json
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


MODULE_DIR = Path(__file__).resolve().parents[1] / "services" / "ingestion"
sys.path.insert(0, str(MODULE_DIR))
import kma_forecast_downloader as forecast


def month_period(year, month, last_day):
    return SimpleNamespace(
        year=year,
        month=month,
        start=date(year, month, 1),
        end=date(year, month, last_day),
    )


class KmaForecastDownloaderTests(unittest.TestCase):
    def test_irods_generated_filename_is_accepted_without_absolute_path(self):
        self.assertEqual(
            forecast._extract_server_path("장안면_6시간강수량_201812_201812.csv"),
            "장안면_6시간강수량_201812_201812.csv",
        )
        self.assertIsNone(forecast._extract_server_path("요청에 실패했습니다."))

    def test_gts_typhoon_detail_derives_distance_and_12h_position(self):
        cells = [
            "TEST", "2025년 07월 01일 00시", "30", "125", "950", "45", "162",
            "300", "100", "34", "127", "970", "35", "126", "250", "80",
        ]
        payload = "<table><tr>" + "".join(f"<td>{value}</td>" for value in cells) + "</tr></table>"
        rows = forecast.parse_gts_typhoon_html(payload)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["분석시각(KST)"], "2025-07-01 09:00")
        self.assertEqual(rows[0]["예보12H_위도"], 32.0)
        self.assertEqual(rows[0]["예보12H_경도"], 126.0)
        self.assertEqual(rows[0]["강도"], "매우강")
        self.assertGreater(rows[0]["비룡거리(km)"], 0)

    def test_new_village_forecast_uses_jangan_grid_and_daily_dates(self):
        endpoint, form = forecast._village_request_form(
            month_period(2025, 1, 31), "PCP", "F00408"
        )
        self.assertEqual(endpoint, "/mypage/rmt/callDtaReqstIrods4xxNewAjax.do")
        self.assertEqual(form["var3"], "74_103")
        self.assertEqual(form["stnm"], "장안면")
        self.assertEqual(form["req_list"], "20241231|20250131|424|PCP|74_103")
        self.assertEqual(form["apiCd"], "")
        self.assertEqual(form["from_"], "20241231")
        self.assertEqual(form["startDt"], "2024")

    def test_old_village_forecast_uses_monthly_six_hour_rain(self):
        endpoint, form = forecast._village_request_form(
            month_period(2020, 2, 29), "R06", "F00408"
        )
        self.assertEqual(endpoint, "/mypage/rmt/callDtaReqstIrods4xxAjax.do")
        self.assertEqual(form["selectType"], "2")
        self.assertEqual(form["req_list"], "202002|202002|423|R06|74_103")
        self.assertEqual(form["apiCd"], "")
        self.assertEqual(form["pgmNo"], "")
        self.assertEqual(form["startDt"], "2020")
        self.assertEqual(form["startMt"], "02")
        self.assertEqual(form["endDt"], "2020")
        self.assertEqual(form["endMt"], "02")

    def test_old_village_forecast_requests_previous_month_separately(self):
        parts = list(
            forecast._iter_old_village_slices(month_period(2019, 1, 31))
        )
        self.assertEqual(
            [(part.start.isoformat(), part.end.isoformat()) for part in parts],
            [("2018-12-01", "2018-12-31"), ("2019-01-01", "2019-01-31")],
        )

    def test_village_files_are_merged_into_historical_forecast_rows(self):
        header = "format: day,hour,forecast,value location:74_103 Start : 20250101\n"
        payloads = {
            "POP": (header + "1,0200,+22,80\n").encode("utf-8"),
            "PCP": (header + "1,0200,+22,4.5\n").encode("utf-8"),
            "PTY": (header + "1,0200,+22,1\n").encode("utf-8"),
            "SKY": (header + "1,0200,+22,4\n").encode("utf-8"),
        }
        decoded = forecast.decode_kma_csv(
            forecast.merge_village_elements(payloads, month_period(2025, 1, 31))
        )
        rows = list(__import__("csv").reader(decoded.splitlines()))
        self.assertEqual(rows[1][0], "2025-01-01 11:00")
        self.assertEqual(rows[1][1], "2025-01-02 09:00")
        self.assertEqual(rows[1][2], "1")
        self.assertEqual(rows[1][7], "비")
        self.assertEqual(rows[1][12], "80")
        self.assertEqual(rows[1][13], "4.5 mm")

    def test_grid_forecast_uses_portal_zip_download_endpoint(self):
        payload = b"PK\x03\x04forecast-zip"
        response = SimpleNamespace(ok=True, body=lambda: payload)
        post = Mock(return_value=response)
        context = SimpleNamespace(request=SimpleNamespace(post=post))

        self.assertEqual(
            forecast._wait_for_irods_zip(context, "/temporary/file", "test", 1_000),
            payload,
        )
        post.assert_called_once_with(
            f"{forecast.KMA_BASE_URL}/data/rmt/downloadZip.do",
            form={"downFile": "/temporary/file"},
            timeout=1_000,
        )

    def test_irods_empty_path_fails_without_resubmitting_request(self):
        responses = [
            SimpleNamespace(json=lambda: {"data": 2}),
            SimpleNamespace(ok=True, status=200, text=lambda: ""),
        ]
        post = Mock(side_effect=responses)
        get = Mock(return_value=SimpleNamespace(ok=True, status=200))
        context = SimpleNamespace(request=SimpleNamespace(post=post, get=get))

        with self.assertRaisesRegex(RuntimeError, "파일 경로가 없습니다"):
            forecast._request_irods_path(
                context,
                "/mypage/rmt/callDtaReqstIrods4xxNewAjax.do",
                {"req_list": "test"},
                "test",
                1_000,
            )
        self.assertEqual(post.call_count, 2)  # 세션 확인 1회 + 생성 요청 1회
        get.assert_called_once_with(
            forecast.SHORT_TERM_PAGE_URL,
            timeout=1_000,
        )
        _, kwargs = post.call_args_list[1]
        self.assertEqual(kwargs["headers"]["Referer"], forecast.SHORT_TERM_PAGE_URL)
        self.assertEqual(kwargs["headers"]["X-Requested-With"], "XMLHttpRequest")

    def test_irods_generation_uses_logged_in_portal_page_when_available(self):
        session_response = SimpleNamespace(json=lambda: {"data": 2})
        request = SimpleNamespace(post=Mock(return_value=session_response))
        portal_page = SimpleNamespace(
            goto=Mock(return_value=SimpleNamespace(ok=True, status=200)),
            evaluate=Mock(
                return_value=json.dumps(
                    {
                        "ok": True,
                        "status": 200,
                        "text": "/temporary/forecast.zip",
                    }
                )
            ),
        )
        context = SimpleNamespace(request=request, pages=[portal_page])

        path = forecast._request_irods_path(
            context,
            "/mypage/rmt/callDtaReqstIrods4xxAjax.do",
            {"req_list": "201901|201901|423|R06|74_103"},
            "test",
            1_000,
        )

        self.assertEqual(path, "/temporary/forecast.zip")
        portal_page.goto.assert_called_once_with(
            forecast.SHORT_TERM_PAGE_URL,
            wait_until="domcontentloaded",
            timeout=1_000,
        )
        self.assertEqual(portal_page.evaluate.call_count, 2)
        evaluate_args = portal_page.evaluate.call_args_list[-1].args
        self.assertIsInstance(evaluate_args[1], str)
        self.assertEqual(
            json.loads(evaluate_args[1])["form"]["req_list"],
            "201901|201901|423|R06|74_103",
        )
        self.assertEqual(request.post.call_count, 1)  # 세션 확인만 APIRequestContext 사용

    def test_irods_generation_recovers_once_from_page_navigation(self):
        session_response = SimpleNamespace(json=lambda: {"data": 2})
        request = SimpleNamespace(post=Mock(return_value=session_response))
        portal_page = SimpleNamespace(
            url=forecast.SHORT_TERM_PAGE_URL,
            goto=Mock(return_value=SimpleNamespace(ok=True, status=200)),
            evaluate=Mock(
                side_effect=[
                    True,
                    RuntimeError(
                        "Execution context was destroyed, most likely because of a navigation"
                    ),
                    True,
                    json.dumps(
                        {"ok": True, "status": 200, "text": "/temporary/forecast.zip"}
                    ),
                ]
            ),
        )
        context = SimpleNamespace(request=request, pages=[portal_page])
        forecast._SHORT_TERM_PRIMED_CONTEXTS.append(context)

        path = forecast._request_irods_path(
            context,
            "/mypage/rmt/callDtaReqstIrods4xxNewAjax.do",
            {"req_list": "test"},
            "test",
            1_000,
        )

        self.assertEqual(path, "/temporary/forecast.zip")
        portal_page.goto.assert_called_once()
        self.assertEqual(portal_page.evaluate.call_count, 4)
        self.assertEqual(request.post.call_count, 2)

    def test_medium_forecast_keeps_chungbuk_and_normalizes_dates(self):
        payload = (
            "발표시각,지역,예보시각,예보,강수확률(%)\n"
            "2025-01-01 06시,충청북도,2025-01-05 오전,흐리고 비,80\n"
            "2025-01-01 06시,서울.인천.경기,2025-01-05 오전,맑음,10\n"
        ).encode("cp949")
        decoded = forecast.decode_kma_csv(
            forecast.normalize_medium_forecast_csv(
                payload, month_period(2025, 1, 31)
            )
        )
        self.assertIn("2025-01-01 06:00,2025-01-05,오전,4,충청북도,흐리고 비,80", decoded)
        self.assertNotIn("서울", decoded)

    def test_medium_forecast_html_preserves_probability_missing_from_download_sample(self):
        page = """
        <table><tbody>
          <tr><td>2025-01-01 06시</td><td>충청북도</td>
              <td>2025-01-05 오후</td><td>흐리고 비</td><td>80</td></tr>
          <tr><td>2025-01-01 06시</td><td>충청남도</td>
              <td>2025-01-05 오후</td><td>맑음</td><td>10</td></tr>
        </tbody></table>
        """
        decoded = forecast.decode_kma_csv(
            forecast.normalize_medium_forecast_html(
                page, month_period(2025, 1, 31)
            )
        )
        self.assertIn("충청북도,흐리고 비,80", decoded)
        self.assertNotIn("충청남도", decoded)

    def test_village_month_filters_utc_rows_after_kst_conversion(self):
        payload = (
            "format: day,hour,forecast,value location:74_103 Start : 20241231\n"
            "31,1800,+6,70\n"
            "1,1800,+6,90\n"
        ).encode("utf-8")
        decoded = forecast.decode_kma_csv(
            forecast.merge_village_elements(
                {"POP": payload}, month_period(2025, 1, 31)
            )
        )
        self.assertIn("2025-01-01 03:00", decoded)
        self.assertNotIn("2025-02-01 03:00", decoded)

    def test_extended_forecast_precipitation_code_is_made_readable(self):
        issue_at = datetime(2025, 1, 1, 11)
        forecast_at = datetime(2025, 1, 4, 6)
        self.assertEqual(
            forecast._precipitation_text("2", "PCP", issue_at, forecast_at),
            "보통 비(3~15mm/h 미만)",
        )

    def test_warning_csv_keeps_only_boeun_rows(self):
        payload = (
            "발표시각,지역,제목\n"
            "2025-01-01 10:00,충청북도 보은군,호우주의보\n"
            "2025-01-02 10:00,충청북도 청주시,대설주의보\n"
        ).encode("utf-8")
        decoded = forecast.decode_kma_csv(forecast.filter_warning_csv(payload))
        self.assertIn("보은군", decoded)
        self.assertNotIn("청주시", decoded)

    def test_typhoon_csv_is_split_by_month_overlap(self):
        payload = (
            "태풍번호,태풍명,발생,소멸\n"
            "1,하나,2025.01.30 09:00,2025.02.02 15:00\n"
            "2,둘,2025.03.01 09:00,2025.03.03 15:00\n"
        ).encode("utf-8")
        decoded = forecast.decode_kma_csv(
            forecast.filter_typhoon_csv(payload, date(2025, 2, 1), date(2025, 2, 28))
        )
        self.assertIn("하나", decoded)
        self.assertNotIn("둘", decoded)

    def test_forecast_directories_are_distinct(self):
        self.assertEqual(
            {
                forecast.VILLAGE_FORECAST_DIR,
                forecast.MEDIUM_TERM_FORECAST_DIR,
                forecast.WEATHER_WARNING_DIR,
                forecast.TYPHOON_FORECAST_DIR,
            },
            {
                "short_term_forecast",
                "medium_term_forecast",
                "weather_warning",
                "typhoon_forecast",
            },
        )


if __name__ == "__main__":
    unittest.main()
