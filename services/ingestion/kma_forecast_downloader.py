"""기상청 단기·중기예보와 특보·태풍예보를 월 CSV로 저장한다."""

from __future__ import annotations

import calendar
import csv
import html
import io
import json
import math
import re
import time
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from data_normalizer import decode_kma_csv
from kma_portal import (
    KMA_BASE_URL,
    KMA_FILE_WAIT_SECONDS,
    KMA_NOTICE_INTERVAL_SECONDS,
    KMA_RETRY_INTERVAL_SECONDS,
    _check_download_session,
    _request_timeout,
)


SHORT_TERM_FORECAST_DIR = "short_term_forecast"
MEDIUM_TERM_FORECAST_DIR = "medium_term_forecast"
# 이전 코드에서 사용하던 이름은 단기예보 별칭으로 남긴다.
VILLAGE_FORECAST_DIR = SHORT_TERM_FORECAST_DIR
WEATHER_WARNING_DIR = "weather_warning"
TYPHOON_FORECAST_DIR = "typhoon_forecast"
TYPHOON_DETAIL_DIR = "typhoon_detail"

TYPHOON_DETAIL_HEADER = [
    "태풍명", "분석시각(KST)", "중심위도", "중심경도", "중심기압(hPa)",
    "최대풍속(m/s)", "강풍반경(km)", "폭풍반경(km)",
    "예보12H_위도", "예보12H_경도", "예보24H_위도", "예보24H_경도",
    "예보24H_중심기압(hPa)", "예보24H_최대풍속(m/s)",
    "이동속도_24H기준(km/h)", "이동방향_24H기준(도)", "강도",
    "비룡거리(km)", "예상최접근거리_0_24H(km)", "자료원",
]
GTS_TYP_PAGE_URL = f"{KMA_BASE_URL}/data/ogd/selectGtsTypList.do?pgmNo=711"
BIRYONG_LATITUDE = 36.4635
BIRYONG_LONGITUDE = 127.7730

SHORT_TERM_PAGE_URL = f"{KMA_BASE_URL}/data/rmt/rmtList.do?code=420&pgmNo=572"
MEDIUM_TERM_PAGE_URL = f"{KMA_BASE_URL}/data/weatherReport/mrfList.do?pgmNo=646"
VILLAGE_PAGE_URL = SHORT_TERM_PAGE_URL
VILLAGE_LOCATION_NAME = "충청북도 보은군 장안면"
VILLAGE_GRID = "74_103"
_SHORT_TERM_PRIMED_CONTEXTS: list[object] = []
VILLAGE_NEW_START = date(2021, 7, 1)
VILLAGE_NEW_ELEMENTS = {
    "PCP": "1시간강수량",
    "POP": "강수확률",
    "PTY": "강수형태",
    "SKY": "하늘상태",
    "TMP": "1시간기온",
    "REH": "습도",
}
VILLAGE_OLD_ELEMENTS = {
    "R06": "6시간강수량",
    "POP": "강수확률",
    "PTY": "강수형태",
    "SKY": "하늘상태",
    "T3H": "3시간기온",
    "REH": "습도",
}

VILLAGE_CSV_HEADER = [
    "발표시각(KST)",
    "예보시각(KST)",
    "예보일차",
    "예보시간차",
    "지역",
    "격자X",
    "격자Y",
    "날씨",
    "하늘상태",
    "하늘상태코드",
    "강수형태",
    "강수형태코드",
    "강수확률(%)",
    "예상강수량",
    "강수량기준",
    "기온(°C)",
    "습도(%)",
    "풍향(도)",
    "풍속(m/s)",
    "동서바람성분(m/s)",
    "남북바람성분(m/s)",
    "뇌전",
]

SKY_LABELS = {"1": "맑음", "2": "맑음", "3": "구름많음", "4": "흐림"}
PTY_LABELS = {"0": "강수 없음", "1": "비", "2": "비/눈", "3": "눈", "4": "소나기"}
PTY_LABELS.update({"5": "빗방울", "6": "빗방울/눈날림", "7": "눈날림"})

MEDIUM_FORECAST_CSV_HEADER = [
    "발표시각(KST)",
    "예보일자",
    "시간대",
    "예보일차",
    "지역",
    "날씨",
    "강수확률(%)",
]
MEDIUM_REGION_KEYWORD = "충청북도"

WARNING_STATION = "_108"
WARNING_KEYWORD = "보은"
GRID_FORECAST_MAX_DAYS = 5


@dataclass(frozen=True)
class ForecastSlice:
    year: int
    month: int
    start: date
    end: date


def _is_complete_month(period) -> bool:
    return period.end.day == calendar.monthrange(period.year, period.month)[1]


def _deadline(timeout_ms: int) -> float:
    seconds = timeout_ms / 1_000 if timeout_ms else KMA_FILE_WAIT_SECONDS
    return time.monotonic() + min(seconds, KMA_FILE_WAIT_SECONDS)


def _check_deadline(deadline: float, message: str) -> None:
    if time.monotonic() >= deadline:
        raise TimeoutError(message)


def _extract_server_path(text: str) -> str | None:
    candidate = text.strip().strip('"')
    lowered = candidate.lower()
    if candidate.startswith("/") and not lowered.startswith(("/login", "/error")):
        return candidate
    # 동네예보 iRODS 생성기는 서버 설정에 따라 전체 임시 경로 대신
    # downloadZip.do가 그대로 받는 CSV 파일명만 반환하기도 한다.
    if (
        not any(token in candidate for token in ("요청에 실패", "오류", "실패"))
        and re.fullmatch(r"[^/\\\r\n]+\.(?:csv|zip)", candidate, re.I)
    ):
        return candidate
    return None


def _is_file_payload(payload: bytes) -> bool:
    stripped = payload.lstrip().lower()
    return len(payload) > 10 and not stripped.startswith((b"<!doctype html", b"<html"))


def _is_zip_payload(payload: bytes) -> bool:
    """ZIP 다운로드의 짧은 오류문을 파일로 오인하지 않는다."""
    return len(payload) >= 4 and payload.startswith(b"PK")


def _wait_for_generated_path(context, endpoint: str, form: dict, label: str, timeout_ms: int) -> str:
    deadline = _deadline(timeout_ms)
    next_notice = time.monotonic() + KMA_NOTICE_INTERVAL_SECONDS
    while True:
        _check_deadline(deadline, f"기상청 {label} 파일 생성 대기시간을 초과했습니다.")
        try:
            response = context.request.post(
                f"{KMA_BASE_URL}{endpoint}",
                form=form,
                timeout=_request_timeout(timeout_ms),
            )
            path = _extract_server_path(response.text()) if response.ok else None
            if path:
                return path
        except Exception:
            pass

        now = time.monotonic()
        if now >= next_notice:
            _check_download_session(context, label, timeout_ms)
            print(f"  기상청이 {label} 파일을 만드는 중입니다. 계속 기다립니다...")
            next_notice = now + KMA_NOTICE_INTERVAL_SECONDS
        time.sleep(KMA_RETRY_INTERVAL_SECONDS)


def _request_irods_path(
    context, endpoint: str, form: dict, label: str, timeout_ms: int
) -> str:
    """동네예보 생성 요청은 포털 화면과 동일하게 한 번만 제출한다."""
    _check_download_session(context, label, timeout_ms)
    context_is_primed = any(item is context for item in _SHORT_TERM_PRIMED_CONTEXTS)
    pages = list(getattr(context, "pages", []))
    # 재로그인하면 새 페이지가 뒤에 추가되므로 가장 최근 로그인 페이지를 쓴다.
    portal_page = pages[-1] if pages else None

    def prepare_portal_page(force_navigation: bool = False) -> None:
        nonlocal context_is_primed
        if portal_page is None:
            return
        current_url = getattr(portal_page, "url", "")
        wrong_page = isinstance(current_url, str) and current_url and (
            "/data/rmt/rmtList.do" not in current_url or "code=420" not in current_url
        )
        if force_navigation or not context_is_primed or wrong_page:
            page_response = portal_page.goto(
                SHORT_TERM_PAGE_URL,
                wait_until="domcontentloaded",
                timeout=_request_timeout(timeout_ms),
            )
            if page_response is not None and not page_response.ok:
                raise RuntimeError(
                    f"기상청 단기예보 화면 준비 실패: HTTP {page_response.status}"
                )
            if not context_is_primed:
                _SHORT_TERM_PRIMED_CONTEXTS.append(context)
                context_is_primed = True

        # 단기예보 화면으로 이동하면 포털의 10분 자동 로그아웃 시간이 다시
        # 설정된다. 긴 월별 작업 도중 화면이 이동하지 않도록 매 요청마다 연장한다.
        portal_page.evaluate(
            """
            () => {
              if (typeof GDSsessionExpireTime !== "undefined") {
                GDSsessionExpireTime = Date.now() + 24 * 60 * 60 * 1000;
              }
              return true;
            }
            """
        )

    if portal_page is None and not context_is_primed:
        # 로그인은 기상특보(410) 화면에서 수행된다. 단기예보 생성기는
        # 420 화면을 먼저 조회해 둔 세션을 전제로 동작하므로 생성 요청 전에
        # 실제 단기예보 화면을 한 번 열어 포털 세션을 초기화한다.
        page_response = context.request.get(
            SHORT_TERM_PAGE_URL,
            timeout=_request_timeout(timeout_ms),
        )
        if not page_response.ok:
            raise RuntimeError(
                f"기상청 단기예보 화면 준비 실패: HTTP {page_response.status}"
            )
        _SHORT_TERM_PRIMED_CONTEXTS.append(context)
    if portal_page is not None:
        # 포털의 jQuery AJAX와 같은 브라우저 세션/출처에서 요청한다.
        # 현재 Playwright 조합은 중첩 dict를 evaluate 인자로 넘기면
        # refs.set 오류가 날 수 있으므로 인자와 반환값을 문자열로 제한한다.
        request_json = json.dumps(
            {"endpoint": endpoint, "form": form},
            ensure_ascii=False,
        )
        evaluation_script = """
            async (requestJson) => {
              const {endpoint, form: requested} = JSON.parse(requestJson);
              const dsForm = document.querySelector("#dsForm");
              if (!dsForm) {
                return JSON.stringify({
                  ok: false,
                  status: 0,
                  text: "단기예보 화면의 dsForm을 찾지 못했습니다.",
                });
              }

              const setValue = (name, value) => {
                const field = dsForm.querySelector(`[name="${name}"]`);
                if (field) field.value = value == null ? "" : String(value);
              };
              for (const name of [
                "data_code", "from", "to", "reqst_purpose_cd",
                "txtVar3Nm", "txtVar1Nm", "selectType",
                "startDt", "startMt", "endDt", "endMt",
              ]) {
                setValue(name, requested[name]);
              }
              if (requested.selectType === "1") {
                setValue("from_", requested.from_);
                setValue("to_", requested.to_);
              }

              // 공식 dataOrder()와 같은 순서와 중복 구조를 만든다.
              // 선택된 var1은 dsForm 직렬화에 한 번 들어가고, 아래에서
              // req_list를 풀어 var1을 다시 한 번 추가한다.
              dsForm.querySelectorAll('input[name="var1"], input[name="var3"], input[name="req_list"]')
                .forEach((node) => node.remove());
              const appendHidden = (name, value) => {
                const input = document.createElement("input");
                input.type = "hidden";
                input.name = name;
                input.value = value == null ? "" : String(value);
                dsForm.appendChild(input);
              };
              appendHidden("var1", requested.var1);
              appendHidden("req_list", requested.req_list);

              const body = new URLSearchParams(new FormData(dsForm));
              body.append("var1", requested.var1);
              body.append("var3", requested.var3);
              body.append("stnm", requested.stnm);
              body.append("elcd", requested.elcd);
              body.append("strtm", requested.strtm);
              body.append("endtm", requested.endtm);
              const response = await fetch(endpoint, {
                method: "POST",
                credentials: "same-origin",
                headers: {"X-Requested-With": "XMLHttpRequest"},
                body,
              });
              return JSON.stringify({
                ok: response.ok,
                status: response.status,
                text: await response.text(),
              });
            }
            """
        for attempt in range(2):
            try:
                prepare_portal_page(force_navigation=attempt > 0)
                result_json = portal_page.evaluate(evaluation_script, request_json)
                break
            except Exception as exc:
                message = str(exc).lower()
                navigation_error = (
                    "execution context was destroyed" in message
                    or "most likely because of a navigation" in message
                )
                if attempt == 0 and navigation_error:
                    print(
                        "  기상청 화면이 자동 이동되어 로그인 상태를 확인한 뒤 "
                        "현재 요청을 한 번 다시 시도합니다..."
                    )
                    _check_download_session(context, label, timeout_ms)
                    continue
                raise
        result = json.loads(result_json)
        if not result["ok"]:
            raise RuntimeError(
                f"기상청 {label} 생성 요청 실패: HTTP {result['status']}"
            )
        response_text = result["text"]
    else:
        response = context.request.post(
            f"{KMA_BASE_URL}{endpoint}",
            form=form,
            headers={
                "Referer": SHORT_TERM_PAGE_URL,
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=_request_timeout(timeout_ms),
        )
        if not response.ok:
            raise RuntimeError(f"기상청 {label} 생성 요청 실패: HTTP {response.status}")
        response_text = response.text()
    server_path = _extract_server_path(response_text)
    if not server_path:
        response_hint = re.sub(r"\s+", " ", response_text).strip()[:160]
        hint_text = f" (서버 응답: {response_hint!r})" if response_hint else " (서버 응답이 비어 있음)"
        raise RuntimeError(
            f"기상청 {label} 생성 응답에 파일 경로가 없습니다. "
            "해당 기간·요소에 자료가 없거나 포털 요청 형식이 변경됐을 수 있습니다."
            f"{hint_text}"
        )
    return server_path


def _iter_grid_forecast_slices(period, max_days: int = GRID_FORECAST_MAX_DAYS):
    """신형 동네예보의 포털 한도에 맞춰 최대 5일씩 나눈다."""
    current = period.start
    while current <= period.end:
        end = min(current + timedelta(days=max_days - 1), period.end)
        yield ForecastSlice(period.year, period.month, current, end)
        current = end + timedelta(days=1)


def _wait_for_file(context, server_path: str, label: str, timeout_ms: int) -> bytes:
    deadline = _deadline(timeout_ms)
    next_notice = time.monotonic() + KMA_NOTICE_INTERVAL_SECONDS
    while True:
        _check_deadline(deadline, f"기상청 {label} 파일 다운로드 대기시간을 초과했습니다.")
        try:
            response = context.request.post(
                f"{KMA_BASE_URL}/download/fileDownload.do",
                form={"file": server_path},
                timeout=_request_timeout(timeout_ms),
            )
            payload = response.body()
            if response.ok and _is_file_payload(payload):
                final = context.request.post(
                    f"{KMA_BASE_URL}/download/fileDownload.do",
                    form={"file": server_path, "delYn": "Y"},
                    timeout=_request_timeout(timeout_ms),
                )
                if final.ok and _is_file_payload(final.body()):
                    return final.body()
                return payload
        except Exception:
            pass

        now = time.monotonic()
        if now >= next_notice:
            _check_download_session(context, label, timeout_ms)
            print(f"  기상청 {label} 파일이 준비될 때까지 계속 기다립니다...")
            next_notice = now + KMA_NOTICE_INTERVAL_SECONDS
        time.sleep(KMA_RETRY_INTERVAL_SECONDS)


def _wait_for_irods_zip(context, server_path: str, label: str, timeout_ms: int) -> bytes:
    """동네예보 전용 ZIP 주소에서 생성된 요소 파일을 받는다."""
    deadline = _deadline(timeout_ms)
    next_notice = time.monotonic() + KMA_NOTICE_INTERVAL_SECONDS
    while True:
        _check_deadline(deadline, f"기상청 {label} ZIP 다운로드 대기시간을 초과했습니다.")
        try:
            response = context.request.post(
                f"{KMA_BASE_URL}/data/rmt/downloadZip.do",
                form={"downFile": server_path},
                timeout=_request_timeout(timeout_ms),
            )
            payload = response.body()
            if response.ok and _is_zip_payload(payload):
                return payload
        except Exception:
            pass

        now = time.monotonic()
        if now >= next_notice:
            _check_download_session(context, label, timeout_ms)
            print(f"  기상청 {label} ZIP 파일이 준비될 때까지 계속 기다립니다...")
            next_notice = now + KMA_NOTICE_INTERVAL_SECONDS
        time.sleep(KMA_RETRY_INTERVAL_SECONDS)


def _request_registration(
    context,
    *,
    start: str,
    end: str,
    middle_class: str,
    data_form: str,
    fileset: str,
    elements: str,
    purpose: str,
    timeout_ms: int,
    large_class: str = "WRN",
) -> dict:
    response = context.request.post(
        f"{KMA_BASE_URL}/data/common/processRltmRequstAjax.do",
        form={
            "processSt": "G00203",
            "reqstPurposeCd": purpose,
            "ftpYn": "N",
            "sviceSe": "F00102",
            "startDt": start,
            "endDt": end,
            "lrgClssCd": large_class,
            "mddlClssCd": middle_class,
            "dataFormCd": data_form,
            "fileSizeMgs": "0",
            "fileCoursNms": "",
            "dwldSetupPd": "0",
            "filesetSns": fileset,
            "filesetDtlSns": elements,
            "fileType": "csv",
        },
        timeout=_request_timeout(timeout_ms),
    )
    if not response.ok:
        raise RuntimeError(f"기상청 {middle_class} 자료 이용목적 등록 실패: HTTP {response.status}")
    result = response.json()
    if not result.get("dataReqstSn"):
        raise RuntimeError(f"기상청 {middle_class} 자료신청 번호가 없습니다: {result}")
    return result


def _write_bytes(target: Path, payload: bytes) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    partial.write_bytes(payload)
    partial.replace(target)
    return target


def _csv_rows(payload: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(decode_kma_csv(payload))))


def _encode_csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerows(rows)
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def _village_csv_text(payload: bytes) -> str:
    """포털이 개별 CSV 또는 ZIP 중 어느 쪽을 반환해도 본문을 꺼낸다."""
    stream = io.BytesIO(payload)
    if zipfile.is_zipfile(stream):
        with zipfile.ZipFile(stream) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
            csv_name = next((name for name in names if name.lower().endswith(".csv")), None)
            if csv_name is None:
                raise ValueError("동네예보 ZIP 안에 CSV 파일이 없습니다.")
            return decode_kma_csv(archive.read(csv_name))
    return decode_kma_csv(payload)


def _parse_village_header(header: str) -> tuple[date, tuple[str, str]]:
    start_match = re.search(r"Start\s*:\s*(\d{6,8})", header, re.I)
    location_match = re.search(r"location\s*:\s*(\d+)_(\d+)", header, re.I)
    if start_match is None or location_match is None:
        raise ValueError(f"동네예보 CSV 머리글 형식을 알 수 없습니다: {header[:160]}")

    start_text = start_match.group(1)
    start = datetime.strptime(
        start_text + ("01" if len(start_text) == 6 else ""), "%Y%m%d"
    ).date()
    return start, location_match.groups()


def parse_village_element(
    payload: bytes,
) -> tuple[tuple[str, str], dict[tuple[datetime, datetime], str]]:
    """파일셋 요소를 (발표 KST, 예보 KST)별 값으로 변환한다."""
    rows = csv.reader(io.StringIO(_village_csv_text(payload)))
    header = next(rows, None)
    if not header:
        raise ValueError("동네예보 CSV가 비어 있습니다.")
    start, grid = _parse_village_header(",".join(header))

    cursor = start
    values: dict[tuple[datetime, datetime], str] = {}
    for row in rows:
        if len(row) < 4:
            continue
        try:
            day = int(row[0].strip())
            issue_time = datetime.strptime(row[1].strip().zfill(4), "%H%M").time()
            lead_hours = int(row[2].strip().lstrip("+"))
        except ValueError:
            continue

        # 한 파일이 월 경계를 넘더라도 day가 다시 1이 되는 지점을 순서대로 찾는다.
        for _ in range(370):
            if cursor.day == day:
                break
            cursor += timedelta(days=1)
        else:
            continue

        issue_utc = datetime.combine(cursor, issue_time)
        issue_kst = issue_utc + timedelta(hours=9)
        forecast_utc = issue_utc + timedelta(hours=lead_hours)
        forecast_kst = forecast_utc + timedelta(hours=9)
        value = row[3].strip()
        if value != "-1":
            values[(issue_kst, forecast_kst)] = value
    return grid, values


def _code_text(value: str) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value.strip() if value else ""
    return str(int(number)) if number.is_integer() else str(number)


def _precipitation_text(
    value: str, element: str, issue_at: datetime, forecast_at: datetime
) -> str:
    if not value:
        return ""
    code = _code_text(value)
    forecast_day = (forecast_at.date() - issue_at.date()).days
    early_issue = issue_at.hour in {2, 5, 8, 11, 14}
    normal_last_day = 2 if early_issue else 3
    if (
        element == "PCP"
        and issue_at.date() >= date(2024, 11, 28)
        and forecast_day > normal_last_day
    ):
        qualitative = {
            "0": "강수 없음",
            "1": "약한 비(3mm/h 미만)",
            "2": "보통 비(3~15mm/h 미만)",
            "3": "강한 비(15mm/h 이상)",
        }
        return qualitative.get(code, value)
    try:
        amount = float(value)
    except ValueError:
        return value
    amount_text = str(int(amount)) if amount.is_integer() else str(amount)
    return f"{amount_text} mm"


def _merge_grid_forecast_elements(
    payloads: dict[str, bytes | list[bytes]],
    period,
) -> bytes:
    """격자예보 요소 파일을 발표·예보시각 기준의 월 CSV로 합친다."""
    merged: dict[tuple[datetime, datetime], dict[str, str]] = defaultdict(dict)
    grid = tuple(VILLAGE_GRID.split("_"))
    for element, element_payloads in payloads.items():
        if isinstance(element_payloads, bytes):
            element_payloads = [element_payloads]
        for payload in element_payloads:
            parsed_grid, values = parse_village_element(payload)
            grid = parsed_grid
            for key, value in values.items():
                merged[key][element] = value

    rows: list[list[str]] = [VILLAGE_CSV_HEADER]
    for (issue_at, forecast_at), values in sorted(merged.items()):
        # 월 첫날 00시에도 직전 발표 예보를 사용할 수 있도록 전날 발표분을 보존한다.
        if not (period.start - timedelta(days=1) <= issue_at.date() <= period.end):
            continue
        sky_code = _code_text(values.get("SKY", ""))
        pty_code = _code_text(values.get("PTY", ""))
        sky = SKY_LABELS.get(sky_code, "")
        precipitation_type = PTY_LABELS.get(pty_code, "")
        weather = precipitation_type if pty_code and pty_code != "0" else sky
        rain_element = next((key for key in ("PCP", "R06") if key in values), "")
        rain_basis = "6시간" if rain_element == "R06" else "1시간" if rain_element else ""
        rows.append(
            [
                issue_at.strftime("%Y-%m-%d %H:%M"),
                forecast_at.strftime("%Y-%m-%d %H:%M"),
                str((forecast_at.date() - issue_at.date()).days),
                str(int((forecast_at - issue_at).total_seconds() // 3600)),
                VILLAGE_LOCATION_NAME,
                grid[0],
                grid[1],
                weather,
                sky,
                sky_code,
                precipitation_type,
                pty_code,
                values.get("POP", ""),
                _precipitation_text(values.get(rain_element, ""), rain_element, issue_at, forecast_at),
                rain_basis,
                values.get("T1H", values.get("TMP", values.get("T3H", ""))),
                values.get("REH", ""),
                values.get("VEC", ""),
                values.get("WSD", ""),
                values.get("UUU", ""),
                values.get("VVV", ""),
                values.get("LGT", ""),
            ]
        )
    if len(rows) == 1:
        raise ValueError(f"{period.year}-{period.month:02d} 동네예보를 변환했지만 유효한 행이 없습니다.")
    return _encode_csv(rows)


def merge_village_elements(payloads: dict[str, bytes], period) -> bytes:
    """단기예보 요소별 파일을 사람이 읽기 쉬운 월 CSV로 합친다."""
    return _merge_grid_forecast_elements(payloads, period)


def normalized_village_csv_matches(target: Path) -> bool:
    if not target.is_file() or target.stat().st_size <= 3:
        return False
    try:
        with target.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            return next(reader, []) == VILLAGE_CSV_HEADER and next(reader, None) is not None
    except (OSError, UnicodeError):
        return False


def filter_warning_csv(payload: bytes, keyword: str = WARNING_KEYWORD) -> bytes:
    rows = _csv_rows(payload)
    if not rows:
        return b"\xef\xbb\xbf"
    selected = [rows[0]]
    selected.extend(row for row in rows[1:] if keyword in " ".join(row))
    return _encode_csv(selected)


def _parse_date_cell(value: str) -> date | None:
    match = re.search(r"(20\d{2})[.\-/]?(\d{2})[.\-/]?(\d{2})", value)
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def filter_typhoon_csv(payload: bytes, start: date, end: date) -> bytes:
    rows = _csv_rows(payload)
    if not rows:
        return b"\xef\xbb\xbf"
    header = rows[0]
    start_index = next((i for i, value in enumerate(header) if "발생" in value), None)
    end_index = next((i for i, value in enumerate(header) if "소멸" in value), None)
    selected = [header]
    for row in rows[1:]:
        dates = [_parse_date_cell(value) for value in row]
        row_start = dates[start_index] if start_index is not None and start_index < len(dates) else None
        row_end = dates[end_index] if end_index is not None and end_index < len(dates) else None
        valid_dates = [value for value in dates if value is not None]
        row_start = row_start or (min(valid_dates) if valid_dates else None)
        row_end = row_end or row_start
        if row_start is not None and row_end is not None and row_start <= end and row_end >= start:
            selected.append(row)
    return _encode_csv(selected)


def _village_request_form(period, element: str, purpose: str) -> tuple[str, dict]:
    if period.start >= VILLAGE_NEW_START:
        # 조회시각은 UTC이므로 월 첫날 00~08시 KST 발표분을 얻기 위해 전날부터 요청한다.
        start = (period.start - timedelta(days=1)).strftime("%Y%m%d")
        end = period.end.strftime("%Y%m%d")
        code = "424"
        endpoint = "/mypage/rmt/callDtaReqstIrods4xxNewAjax.do"
        select_type = "1"
    else:
        # 구 단기예보 생성기는 연월 경계를 한 요청에 넣으면 '요청에
        # 실패했습니다.'를 반환하는 경우가 있어 한 달씩 별도로 요청한다.
        start = period.start.strftime("%Y%m")
        end = period.end.strftime("%Y%m")
        code = "423"
        endpoint = "/mypage/rmt/callDtaReqstIrods4xxAjax.do"
        select_type = "2"

    form = {
        # 아래 빈 값과 날짜 선택 필드도 포털 dsForm.serialize() 결과에 포함된다.
        # 임의의 apiCd/menuNo를 보내면 구 단기예보 생성기가 빈 응답을 돌려줄 수 있다.
        "apiCd": "",
        "data_code": code,
        "hour": "",
        "pgmNo": "",
        "menuNo": "",
        "pageIndex": "1",
        "from": start,
        "to": end,
        "reqst_purpose_cd": purpose,
        "file_size": "",
        "recordCountPerPage": "10",
        "txtVar3Nm": "장안면",
        "txtVar1Nm": (VILLAGE_NEW_ELEMENTS | VILLAGE_OLD_ELEMENTS)[element],
        "selectType": select_type,
        "startDt": start[:4],
        "startMt": start[4:6],
        "endDt": end[:4],
        "endMt": end[4:6],
        "from_": start if select_type == "1" else "",
        "to_": end if select_type == "1" else "",
        "req_list": f"{start}|{end}|{code}|{element}|{VILLAGE_GRID}",
        "var1": element,
        "var3": VILLAGE_GRID,
        "stnm": "장안면",
        "elcd": (VILLAGE_NEW_ELEMENTS | VILLAGE_OLD_ELEMENTS)[element],
        "strtm": start,
        "endtm": end,
    }
    return endpoint, form


def _iter_old_village_slices(period):
    """월 경계 예보를 위해 이전 달과 대상 달을 각각 한 번씩 요청한다."""
    previous_end = period.start.replace(day=1) - timedelta(days=1)
    previous_start = previous_end.replace(day=1)
    yield ForecastSlice(
        previous_start.year,
        previous_start.month,
        previous_start,
        previous_end,
    )
    yield ForecastSlice(period.year, period.month, period.start, period.end)


def _download_grid_forecast_month(
    context,
    period,
    output_dir: Path,
    purpose: str,
    timeout_ms: int,
    overwrite: bool,
    *,
    directory: str,
    elements: dict[str, str],
    request_form,
    merge,
    label_prefix: str,
) -> Path:
    target = output_dir / directory / f"{period.year}_{period.month:02d}.csv"
    if not overwrite and _is_complete_month(period) and normalized_village_csv_matches(target):
        print(f"  {label_prefix} 파일이 이미 있어 건너뜁니다: {target.name}")
        return target

    payloads: dict[str, bytes | list[bytes]] = {}
    for element, name in elements.items():
        endpoint, _ = request_form(period, element, purpose)
        request_periods = (
            list(_iter_grid_forecast_slices(period))
            if endpoint.endswith("NewAjax.do")
            else list(_iter_old_village_slices(period))
        )
        if not endpoint.endswith("NewAjax.do"):
            previous = request_periods[0]
            print(
                f"  ※ {previous.year}-{previous.month:02d} 자료는 "
                f"{period.year}-{period.month:02d}-01 00시의 당시 예보를 복원하기 위한 "
                "경계 입력이며 최종 저장기간에는 포함되지 않습니다."
            )
        element_payloads = []
        for part_index, request_period in enumerate(request_periods, start=1):
            range_text = (
                f"{request_period.start:%Y-%m-%d}~{request_period.end:%Y-%m-%d}"
            )
            label = f"{range_text} 장안면 {label_prefix} {name}"
            if len(request_periods) > 1:
                print(
                    f"  {label_prefix} {name} "
                    f"[{part_index}/{len(request_periods)}] {range_text} 요청 중..."
                )
            endpoint, form = request_form(request_period, element, purpose)
            server_path = _request_irods_path(
                context, endpoint, form, label, timeout_ms
            )
            element_payloads.append(
                _wait_for_irods_zip(context, server_path, label, timeout_ms)
            )
        payloads[element] = element_payloads

    _write_bytes(target, merge(payloads, period))
    print(f"  장안면 {label_prefix} CSV 저장 완료: {target} ({len(payloads)}개 요소 병합)")
    return target


def download_village_forecast_month(
    context, period, output_dir: Path, purpose: str, timeout_ms: int, overwrite: bool
) -> Path:
    elements = VILLAGE_NEW_ELEMENTS if period.start >= VILLAGE_NEW_START else VILLAGE_OLD_ELEMENTS
    return _download_grid_forecast_month(
        context,
        period,
        output_dir,
        purpose,
        timeout_ms,
        overwrite,
        directory=SHORT_TERM_FORECAST_DIR,
        elements=elements,
        request_form=_village_request_form,
        merge=merge_village_elements,
        label_prefix="단기예보",
    )


download_short_term_forecast_month = download_village_forecast_month


def download_historical_rain_forecast_month(
    context, period, output_dir: Path, purpose: str, timeout_ms: int, overwrite: bool
) -> Path:
    """과거시점 12시간 강우특성에 필요한 PCP 또는 R06만 월별로 받는다."""
    elements = {"PCP": VILLAGE_NEW_ELEMENTS["PCP"]}
    if period.start < VILLAGE_NEW_START:
        elements = {"R06": VILLAGE_OLD_ELEMENTS["R06"]}
    return _download_grid_forecast_month(
        context,
        period,
        output_dir,
        purpose,
        timeout_ms,
        overwrite,
        directory=SHORT_TERM_FORECAST_DIR,
        elements=elements,
        request_form=_village_request_form,
        merge=merge_village_elements,
        label_prefix="과거 강수 단기예보",
    )


def _parse_medium_datetime(value: str) -> datetime | None:
    match = re.search(r"(20\d{2})-(\d{2})-(\d{2})(?:\s+(\d{1,2})시)?", value)
    if not match:
        return None
    year, month, day, hour = match.groups()
    try:
        return datetime(int(year), int(month), int(day), int(hour or 0))
    except ValueError:
        return None


def normalize_medium_forecast_csv(
    payload: bytes, period, keyword: str = MEDIUM_REGION_KEYWORD
) -> bytes:
    rows = _csv_rows(payload)
    if not rows:
        raise ValueError("중기예보 CSV가 비어 있습니다.")
    header = rows[0]

    def find_column(*terms: str) -> int | None:
        return next(
            (index for index, value in enumerate(header) if all(term in value for term in terms)),
            None,
        )

    issue_index = find_column("발표", "시각")
    region_index = find_column("지역")
    target_index = find_column("예보", "시각")
    weather_index = next(
        (
            index
            for index, value in enumerate(header)
            if "예보" in value and "시각" not in value
        ),
        None,
    )
    probability_index = find_column("강수확률")
    required = (issue_index, region_index, target_index, weather_index)
    if any(index is None for index in required):
        raise ValueError(f"중기예보 CSV 열을 판별할 수 없습니다: {header}")

    normalized: list[list[str]] = [MEDIUM_FORECAST_CSV_HEADER]
    for row in rows[1:]:
        if max(index for index in required if index is not None) >= len(row):
            continue
        region = row[region_index].strip()
        if keyword not in region:
            continue
        issue_at = _parse_medium_datetime(row[issue_index])
        target_at = _parse_medium_datetime(row[target_index])
        if issue_at is None or target_at is None:
            continue
        if not (period.start <= issue_at.date() <= period.end):
            continue
        target_text = row[target_index]
        time_band = "오전" if "오전" in target_text else "오후" if "오후" in target_text else "종일"
        probability = (
            row[probability_index].strip()
            if probability_index is not None and probability_index < len(row)
            else ""
        )
        normalized.append(
            [
                issue_at.strftime("%Y-%m-%d %H:%M"),
                target_at.strftime("%Y-%m-%d"),
                time_band,
                str((target_at.date() - issue_at.date()).days),
                region,
                row[weather_index].strip(),
                probability,
            ]
        )
    if len(normalized) == 1:
        raise ValueError(
            f"{period.year}-{period.month:02d} 중기예보에서 {keyword} 행을 찾지 못했습니다."
        )
    return _encode_csv(normalized)


def normalize_medium_forecast_html(
    page_html: str, period, keyword: str = MEDIUM_REGION_KEYWORD
) -> bytes:
    """중기예보 조회표에서 CSV 다운로드에 빠지는 강수확률까지 보존한다."""
    source_rows: list[list[str]] = []
    for row_html in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page_html, re.I | re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row_html, re.I | re.S)
        if len(cells) < 5:
            continue
        source_rows.append(
            [
                html.unescape(re.sub(r"<[^>]+>", "", cell)).strip()
                for cell in cells[:5]
            ]
        )
    payload = _encode_csv(
        [["발표시각", "지역", "예보시각", "예보", "강수확률(%)"], *source_rows]
    )
    return normalize_medium_forecast_csv(payload, period, keyword)


def download_medium_term_forecast_month(
    context, period, output_dir: Path, purpose: str, timeout_ms: int, overwrite: bool
) -> Path:
    target = output_dir / MEDIUM_TERM_FORECAST_DIR / f"{period.year}_{period.month:02d}.csv"
    if (
        target.is_file()
        and not overwrite
        and _is_complete_month(period)
        and target.stat().st_size > 3
    ):
        print(f"  중기예보 파일이 이미 있어 건너뜁니다: {target.name}")
        return target

    start = period.start.strftime("%Y%m%d")
    end = period.end.strftime("%Y%m%d")
    form = {
        "lrgClssCd": "WTF",
        "mddlClssCd": "WTF04",
        "serviceSe": "F00102",
        "dataFormCd": "F00502",
        "pgmNo": "646",
        "menuNo": "635",
        "stnIds": "_108",
        "elementCds": "WL",
        "startDt": start,
        "endDt": end,
        "pageIndex": "1",
        # 포털은 안내문과 달리 이 값을 크게 주면 선택 기간의 상세 행을 모두 반환한다.
        "schListCnt": "100000",
    }
    label = f"{period.year}-{period.month:02d} 충청북도 중기예보"
    response = context.request.post(
        MEDIUM_TERM_PAGE_URL,
        form=form,
        timeout=_request_timeout(timeout_ms),
    )
    if not response.ok:
        raise RuntimeError(f"기상청 {label} 조회 실패: HTTP {response.status}")
    _write_bytes(target, normalize_medium_forecast_html(response.text(), period))
    print(f"  충청북도 중기예보 저장 완료: {target}")
    return target


def download_weather_warning_month(
    context, period, output_dir: Path, purpose: str, timeout_ms: int, overwrite: bool
) -> Path:
    target = output_dir / WEATHER_WARNING_DIR / f"{period.year}_{period.month:02d}.csv"
    if (
        target.exists()
        and not overwrite
        and _is_complete_month(period)
        and target.stat().st_size > 3
    ):
        print(f"  기상특보 파일이 이미 있어 건너뜁니다: {target.name}")
        return target

    start = period.start.strftime("%Y%m%d")
    end = period.end.strftime("%Y%m%d")
    request_ids = _request_registration(
        context,
        start=start,
        end=end,
        middle_class="WRN01",
        data_form="F00502",
        fileset=WARNING_STATION,
        elements="",
        purpose=purpose,
        timeout_ms=timeout_ms,
    )
    form = {
        "fileType": "csv",
        "lrgClssCd": "WRN",
        "mddlClssCd": "WRN01",
        "serviceSe": "F00102",
        "dataFormCd": "F00502",
        "pgmNo": "647",
        "menuNo": "631",
        "stnIds": WARNING_STATION,
        "elementCds": "",
        "elementNms": "",
        "reqstPurposeCd": purpose,
        "dataReqstSn": str(request_ids["dataReqstSn"]),
        "startDt": start,
        "endDt": end,
        "pageIndex": "1",
        "schListCnt": "10",
    }
    label = f"{period.year}-{period.month:02d} 보은 기상특보"
    server_path = _wait_for_generated_path(
        context, "/data/weatherReport/downloadWsrDataCSV.do", form, label, timeout_ms
    )
    payload = _wait_for_file(context, server_path, label, timeout_ms)
    _write_bytes(target, filter_warning_csv(payload))
    print(f"  보은 기상특보 저장 완료: {target}")
    return target


def _download_typhoon_year(context, year: int, purpose: str, timeout_ms: int) -> bytes:
    year_text = str(year)
    request_ids = _request_registration(
        context,
        start=year_text,
        end=year_text,
        middle_class="WRN03",
        data_form="F00503",
        fileset="_0",
        elements="TYP",
        purpose=purpose,
        timeout_ms=timeout_ms,
    )
    form = {
        "fileType": "csv",
        "lrgClssCd": "WRN",
        "mddlClssCd": "WRN03",
        "serviceSe": "F00102",
        "dataFormCd": "F00503",
        "pgmNo": "688",
        "menuNo": "773",
        "stnIds": "_0",
        "elementCds": "TYP",
        "reqstPurposeCd": purpose,
        "dataReqstSn": str(request_ids["dataReqstSn"]),
        "startDt": year_text,
        "endDt": year_text,
        "pageIndex": "1",
        "schListCnt": "10",
    }
    label = f"{year} 태풍예보"
    server_path = _wait_for_generated_path(
        context, "/data/typhoonData/downloadTypListDataCSV.do", form, label, timeout_ms
    )
    return _wait_for_file(context, server_path, label, timeout_ms)


def _float_or_none(value: str) -> float | None:
    try:
        text = str(value or "").strip().replace(",", "")
        return float(text) if text and text != "-" else None
    except ValueError:
        return None


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    value = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _typhoon_intensity(max_wind: float | None) -> str:
    if max_wind is None:
        return ""
    if max_wind >= 54:
        return "초강력"
    if max_wind >= 44:
        return "매우강"
    if max_wind >= 33:
        return "강"
    if max_wind >= 25:
        return "중"
    return "일반"


def _parse_gts_time(value: str) -> datetime | None:
    match = re.search(r"(20\d{2})\D+(\d{1,2})\D+(\d{1,2})\D+(\d{1,2})", value)
    if not match:
        return None
    try:
        # 화면 표는 UTC이므로 KST로 변환한다.
        return datetime(*(int(part) for part in match.groups())) + timedelta(hours=9)
    except ValueError:
        return None


def parse_gts_typhoon_html(page_html: str) -> list[dict]:
    """GTS 태풍예보 표를 위치·강도·거리 파생값으로 정규화한다."""
    results = []
    for row_html in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page_html, re.I | re.S):
        cells = [
            html.unescape(re.sub(r"<[^>]+>", "", value)).strip()
            for value in re.findall(r"<td\b[^>]*>(.*?)</td>", row_html, re.I | re.S)
        ]
        if len(cells) < 16:
            continue
        issued_at = _parse_gts_time(cells[1])
        lat, lon = _float_or_none(cells[2]), _float_or_none(cells[3])
        lat24, lon24 = _float_or_none(cells[9]), _float_or_none(cells[10])
        if issued_at is None or lat is None or lon is None:
            continue
        max_wind = _float_or_none(cells[5])
        lat12 = (lat + lat24) / 2 if lat24 is not None else None
        lon12 = (lon + lon24) / 2 if lon24 is not None else None
        current_distance = _distance_km(lat, lon, BIRYONG_LATITUDE, BIRYONG_LONGITUDE)
        distances = [current_distance]
        if lat12 is not None and lon12 is not None:
            distances.append(_distance_km(lat12, lon12, BIRYONG_LATITUDE, BIRYONG_LONGITUDE))
        if lat24 is not None and lon24 is not None:
            distances.append(_distance_km(lat24, lon24, BIRYONG_LATITUDE, BIRYONG_LONGITUDE))
        travel = _distance_km(lat, lon, lat24, lon24) if lat24 is not None and lon24 is not None else None
        results.append({
            "태풍명": cells[0],
            "분석시각(KST)": issued_at.strftime("%Y-%m-%d %H:%M"),
            "중심위도": lat, "중심경도": lon,
            "중심기압(hPa)": _float_or_none(cells[4]),
            "최대풍속(m/s)": max_wind,
            "강풍반경(km)": _float_or_none(cells[7]),
            "폭풍반경(km)": _float_or_none(cells[8]),
            "예보12H_위도": lat12, "예보12H_경도": lon12,
            "예보24H_위도": lat24, "예보24H_경도": lon24,
            "예보24H_중심기압(hPa)": _float_or_none(cells[11]),
            "예보24H_최대풍속(m/s)": _float_or_none(cells[12]),
            "이동속도_24H기준(km/h)": travel / 24 if travel is not None else None,
            "이동방향_24H기준(도)": _bearing(lat, lon, lat24, lon24)
            if lat24 is not None and lon24 is not None else None,
            "강도": _typhoon_intensity(max_wind),
            "비룡거리(km)": current_distance,
            "예상최접근거리_0_24H(km)": min(distances),
            "자료원": "기상청 GTS 태풍예보(TYP); 12H 위치는 0-24H 선형보간",
        })
    return results


def _download_typhoon_detail_year(context, year: int, timeout_ms: int) -> list[dict]:
    response = context.request.post(
        f"{KMA_BASE_URL}/data/ogd/processTypListAjax.do",
        form={"startDt": str(year), "endDt": str(year), "pgmNo": "711"},
        timeout=_request_timeout(timeout_ms),
    )
    if not response.ok:
        raise RuntimeError(f"기상청 {year}년 상세 태풍 목록 실패: HTTP {response.status}")
    data = json.loads(response.text())
    results = []
    storms = data.get("typList", [])
    for index, storm in enumerate(storms, start=1):
        name = storm.get("typEngNm") or storm.get("typNameLst") or ""
        print(f"  상세 태풍 [{index}/{len(storms)}] {year} {name} 위치·강도 수집 중...")
        detail = context.request.post(
            GTS_TYP_PAGE_URL,
            form={
                "startDt": str(year), "endDt": str(year),
                "typYear": str(storm.get("year", year)),
                "typNo": str(storm.get("typNo", "")),
                "typNameLst": str(storm.get("typNameLst", "")),
                "pageIndex": "1", "schListCnt": "10000", "pgmNo": "711",
            },
            timeout=_request_timeout(timeout_ms),
        )
        if detail.ok:
            results.extend(parse_gts_typhoon_html(detail.text()))
    unique = {(
        row["태풍명"], row["분석시각(KST)"]
    ): row for row in results}
    return sorted(unique.values(), key=lambda row: row["분석시각(KST)"])


def _write_typhoon_detail_month(rows: list[dict], period, target: Path) -> None:
    selected = [
        row for row in rows
        if period.start <= datetime.strptime(row["분석시각(KST)"], "%Y-%m-%d %H:%M").date() <= period.end
    ]
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=TYPHOON_DETAIL_HEADER)
        writer.writeheader()
        writer.writerows(selected)


def download_typhoon_forecast_months(
    context, periods, output_dir: Path, purpose: str, timeout_ms: int, overwrite: bool
) -> list[Path]:
    by_year = defaultdict(list)
    detail_by_year = defaultdict(list)
    for period in periods:
        target = output_dir / TYPHOON_FORECAST_DIR / f"{period.year}_{period.month:02d}.csv"
        detail_target = output_dir / TYPHOON_DETAIL_DIR / f"{period.year}_{period.month:02d}.csv"
        if (
            target.exists()
            and not overwrite
            and _is_complete_month(period)
            and target.stat().st_size > 3
        ):
            print(f"  태풍예보 파일이 이미 있어 건너뜁니다: {target.name}")
        else:
            by_year[period.year].append((period, target))
        if overwrite or not detail_target.is_file() or detail_target.stat().st_size <= 3:
            detail_by_year[period.year].append((period, detail_target))

    results: list[Path] = []
    for year, targets in sorted(by_year.items()):
        payload = _download_typhoon_year(context, year, purpose, timeout_ms)
        for period, target in targets:
            _write_bytes(target, filter_typhoon_csv(payload, period.start, period.end))
            print(f"  월별 태풍예보 저장 완료: {target}")
            results.append(target)
    for year, targets in sorted(detail_by_year.items()):
        detail_rows = _download_typhoon_detail_year(context, year, timeout_ms)
        for period, target in targets:
            _write_typhoon_detail_month(detail_rows, period, target)
            print(f"  월별 상세 태풍 위치·강도 저장 완료: {target}")
            results.append(target)
    return results
