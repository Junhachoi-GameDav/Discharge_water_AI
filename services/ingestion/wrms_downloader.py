"""WRMS 비룡 저수지 자료를 월/주/일 단위로 안전하게 다운로드하는 도구."""

from __future__ import annotations

import argparse
import calendar
import getpass
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
from typing import Iterator

from data_normalizer import normalize_existing_wrms, normalize_wrms_files, parse_datetime
from services.runtime_config import configured_path, setting, training_directory
from geumriver_downloader import download_geumriver_month
from kma_portal import (
    KMA_DEFAULT_PURPOSE,
    KmaSessionExpiredError,
    login_kma,
)
from kma_forecast_downloader import (
    SHORT_TERM_FORECAST_DIR,
    TYPHOON_DETAIL_DIR,
    TYPHOON_FORECAST_DIR,
    WEATHER_WARNING_DIR,
    download_historical_rain_forecast_month,
    download_typhoon_forecast_months,
    download_weather_warning_month,
)
from historical_forecast_processor import (
    HISTORICAL_FORECAST_12H_DIR,
    build_historical_forecast_month,
)
from kma_radar_api import RADAR_OBSERVATION_DIR, download_radar_12h_workbook
from training_data_processor import (
    PROCESSED_TRAINING_DIR,
    build_daily_summaries,
    build_processed_month,
    enrich_release_predictions,
)


BASE_URL = setting("collection", "wrmsUrl")
DATA_URL = f"{BASE_URL}/dataview/wrms_reservoir"
RAINFALL_COLUMN_INDEX = 9
RAINFALL_LIST_NAME = "rainfall_files.txt"
FALLBACK_WAIT_NOTICES = 2
SOURCE_CHOICES = (
    "wrms",
    "geumriver",
    "weather-warning",
    "typhoon-forecast",
    "short-term-forecast",
    "radar-observation",
    "processed-training",
)


@dataclass(frozen=True)
class MonthRange:
    year: int
    month: int
    start: date
    end: date


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date


@dataclass(frozen=True)
class SpreadsheetInfo:
    data_rows: int
    dated_rows: int
    first_date: date | None
    last_date: date | None


class IncompleteExportError(RuntimeError):
    """화면 조회 건수보다 Excel 결과가 적거나 기간이 잘못된 경우."""


def parse_start(value: str) -> tuple[int, int]:
    """YYYY-MM 형식의 시작 월을 검사한다."""
    try:
        year_text, month_text = value.split("-", maxsplit=1)
        year, month = int(year_text), int(month_text)
        date(year, month, 1)
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError("시작 월은 YYYY-MM 형식이어야 합니다.") from exc
    return year, month


def iter_months(start: tuple[int, int], count: int) -> Iterator[MonthRange]:
    if count < 1:
        raise ValueError("개월 수는 1 이상이어야 합니다.")

    start_year, start_month = start
    base_index = start_year * 12 + start_month - 1
    for offset in range(count):
        month_index = base_index + offset
        year, zero_based_month = divmod(month_index, 12)
        month = zero_based_month + 1
        last_day = calendar.monthrange(year, month)[1]
        yield MonthRange(
            year=year,
            month=month,
            start=date(year, month, 1),
            end=date(year, month, last_day),
        )


def limit_periods_through(
    periods: list[MonthRange], through: date
) -> list[MonthRange]:
    """미래 날짜를 제외하고 마지막 월을 사용 가능한 날짜까지만 자른다."""
    limited = []
    for period in periods:
        if period.start > through:
            continue
        limited.append(
            MonthRange(
                period.year,
                period.month,
                period.start,
                min(period.end, through),
            )
        )
    return limited


def month_output_name(period: MonthRange) -> str:
    return f"{period.year}_{period.month:02d}.xls"


def iter_weeks(period: MonthRange) -> Iterator[DateRange]:
    """한 달을 1~7일, 8~14일 ... 형태의 최대 7일 구간으로 나눈다."""
    current = period.start
    while current <= period.end:
        end = min(current + timedelta(days=6), period.end)
        yield DateRange(current, end)
        current = end + timedelta(days=1)


def iter_days(period: DateRange) -> Iterator[DateRange]:
    current = period.start
    while current <= period.end:
        yield DateRange(current, current)
        current += timedelta(days=1)


def cdp_eval(cdp, expression: str):
    result = cdp.send(
        "Runtime.evaluate",
        {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        },
    )
    if result.get("exceptionDetails"):
        description = result["exceptionDetails"].get("exception", {}).get("description")
        raise RuntimeError(description or "브라우저 페이지 스크립트 실행에 실패했습니다.")
    return result.get("result", {}).get("value")


def wait_for_ajax(cdp, timeout_ms: int, max_wait_notices: int | None = None) -> None:
    """사이트의 jQuery 요청과 로딩 가림막이 끝날 때까지 기다린다."""
    deadline = None if timeout_ms == 0 else time.monotonic() + timeout_ms / 1_000
    next_notice = time.monotonic() + 30
    notice_count = 0
    while deadline is None or time.monotonic() < deadline:
        done = cdp_eval(
            cdp,
            """
            (() => {
              const ajaxDone = !window.jQuery || window.jQuery.active === 0;
              const blockers = [...document.querySelectorAll('.blockUI')]
                .some(el => getComputedStyle(el).display !== 'none');
              return ajaxDone && !blockers;
            })()
            """
        )
        if done:
            return
        if time.monotonic() >= next_notice:
            print("  사이트가 조회 결과를 만드는 중입니다. 계속 기다립니다...")
            notice_count += 1
            if max_wait_notices is not None and notice_count >= max_wait_notices:
                raise IncompleteExportError(
                    "조회 대기가 두 차례 계속되어 더 작은 기간으로 전환합니다."
                )
            next_notice = time.monotonic() + 30
        time.sleep(0.25)
    raise TimeoutError("사이트의 데이터 조회가 제한 시간 안에 끝나지 않았습니다.")


def select_and_wait(
    cdp,
    selector: str,
    value: str,
    dependent: str | None = None,
    timeout_ms: int = 0,
) -> None:
    selected = cdp_eval(
        cdp,
        f"""
        (() => {{
          const selector = {json.dumps(selector)};
          const value = {json.dumps(value)};
          const element = document.querySelector(selector);
          if (!element || ![...element.options].some(option => option.value === value)) {{
            return false;
          }}
          element.value = value;
          element.dispatchEvent(new Event('change', {{bubbles: true}}));
          return true;
        }})()
        """,
    )
    if not selected:
        raise RuntimeError(f"선택 항목을 찾지 못했습니다: {selector}={value}")

    if not dependent:
        return
    deadline = None if timeout_ms == 0 else time.monotonic() + timeout_ms / 1_000
    next_notice = time.monotonic() + 30
    while deadline is None or time.monotonic() < deadline:
        if cdp_eval(
            cdp,
            f"document.querySelector({json.dumps(dependent)})?.options.length > 1",
        ):
            return
        if time.monotonic() >= next_notice:
            print(f"  사이트에서 선택 목록({dependent})을 불러오는 중입니다. 계속 기다립니다...")
            next_notice = time.monotonic() + 30
        time.sleep(0.25)
    raise TimeoutError(f"연결된 선택 목록을 불러오지 못했습니다: {dependent}")


def login(page, username: str, password: str, timeout_ms: int) -> None:
    page.goto(DATA_URL, wait_until="domcontentloaded")
    if "/login" not in page.url:
        return

    page.locator('input[type="text"]:visible').first.fill(username)
    page.locator('input[type="password"]:visible').first.fill(password)
    page.locator("#user_login").click()
    page.wait_for_url(lambda url: "/login" not in url, timeout=timeout_ms)
    page.goto(DATA_URL, wait_until="domcontentloaded")

    if "/login" in page.url:
        raise RuntimeError("로그인에 실패했습니다. 아이디와 비밀번호를 확인하세요.")


def configure_biryong(cdp, timeout_ms: int) -> None:
    """농어촌공사 > 충북 > 보은 > 비룡 > 10분별을 선택한다."""
    select_and_wait(cdp, "#s_equip_manage_gbn", "01", timeout_ms=timeout_ms)
    select_and_wait(
        cdp, "#s_buseo_head_code", "313", "#s_buseo_branch_code", timeout_ms
    )
    select_and_wait(cdp, "#s_buseo_branch_code", "3132100", "#s_equip_no", timeout_ms)

    values_json = cdp_eval(
        cdp,
        """
        JSON.stringify([...document.querySelector('#s_equip_no').options]
          .map(option => ({text: option.textContent.trim(), value: option.value})))
        """
    )
    values = json.loads(values_json)
    biryong = next((item for item in values if item["text"] == "비룡"), None)
    if not biryong:
        raise RuntimeError("보은 지사의 '비룡' 시설을 찾지 못했습니다.")

    select_and_wait(cdp, "#s_equip_no", biryong["value"], timeout_ms=timeout_ms)
    select_and_wait(cdp, "#s_kind_time", "minute", timeout_ms=timeout_ms)


def set_date(cdp, selector: str, value: date) -> None:
    cdp_eval(
        cdp,
        f"""
        (() => {{
          const selector = {json.dumps(selector)};
          const dateText = {json.dumps(value.isoformat())};
          const element = document.querySelector(selector);
          element.value = dateText;
          element.dispatchEvent(new Event('input', {{bubbles: true}}));
          element.dispatchEvent(new Event('change', {{bubbles: true}}));
          element.dispatchEvent(new Event('blur', {{bubbles: true}}));
        }})()
        """,
    )


def looks_like_spreadsheet(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 512:
        return False
    header = path.read_bytes()[:16].lstrip().lower()
    return not header.startswith((b"<!doctype", b"<html", b"{"))


def inspect_spreadsheet(path: Path) -> SpreadsheetInfo:
    try:
        import xlrd
    except ImportError as exc:
        raise RuntimeError(
            "Excel 검증용 xlrd가 없습니다. requirements.txt를 다시 설치하세요."
        ) from exc

    try:
        workbook = xlrd.open_workbook(path, on_demand=True)
        sheet = workbook.sheet_by_index(0)
        data_rows = max(sheet.nrows - 1, 0)
        dates: list[date] = []
        for row in range(1, sheet.nrows):
            value = sheet.cell_value(row, 4) if sheet.ncols > 4 else ""
            text = str(value).strip()
            if len(text) >= 10:
                try:
                    dates.append(date.fromisoformat(text[:10]))
                except ValueError:
                    continue
        workbook.release_resources()
    except Exception as exc:
        raise IncompleteExportError(f"Excel 내용을 읽을 수 없습니다: {exc}") from exc

    return SpreadsheetInfo(
        data_rows=data_rows,
        dated_rows=len(dates),
        first_date=min(dates) if dates else None,
        last_date=max(dates) if dates else None,
    )


def is_non_null_excel_value(value) -> bool:
    return value is not None and (not isinstance(value, str) or value.strip() != "")


def has_non_null_rainfall(path: Path) -> bool:
    """강우량 열에 빈 셀이 아닌 값이 하나라도 있는지 확인한다. 숫자 0도 값이다."""
    try:
        import xlrd
    except ImportError as exc:
        raise RuntimeError(
            "강우량 검사용 xlrd가 없습니다. requirements.txt를 다시 설치하세요."
        ) from exc

    workbook = xlrd.open_workbook(path, on_demand=True)
    try:
        sheet = workbook.sheet_by_index(0)
        if sheet.ncols <= RAINFALL_COLUMN_INDEX:
            return False
        return any(
            is_non_null_excel_value(sheet.cell_value(row, RAINFALL_COLUMN_INDEX))
            for row in range(1, sheet.nrows)
        )
    finally:
        workbook.release_resources()


def update_rainfall_file_list(output_dir: Path) -> list[str]:
    """출력 폴더를 다시 검사해 강우량 값이 있는 XLS 파일 목록을 갱신한다."""
    matched: list[str] = []
    for path in sorted(output_dir.glob("*.xls"), key=lambda item: item.name.lower()):
        try:
            if has_non_null_rainfall(path):
                matched.append(path.name)
        except Exception as exc:
            print(f"  강우량 검사 건너뜀 ({path.name}): {exc}", file=sys.stderr)

    target = output_dir / RAINFALL_LIST_NAME
    partial = target.with_suffix(target.suffix + ".part")
    contents = "".join(f"{name}\n" for name in matched)
    partial.write_text(contents, encoding="utf-8")
    partial.replace(target)
    return matched


def spreadsheet_matches(path: Path, period: DateRange) -> bool:
    if not looks_like_spreadsheet(path):
        return False
    try:
        info = inspect_spreadsheet(path)
    except IncompleteExportError:
        return False
    return (
        info.data_rows > 0
        and info.dated_rows == info.data_rows
        and info.first_date is not None
        and info.last_date is not None
        and period.start <= info.first_date <= period.end
        and period.start <= info.last_date <= period.end
    )


def spreadsheet_is_ten_minute(path: Path) -> bool:
    import xlrd

    workbook = xlrd.open_workbook(path, on_demand=True)
    try:
        sheet = workbook.sheet_by_index(0)
        if sheet.nrows <= 1 or sheet.ncols <= 4:
            return False
        for row in range(1, sheet.nrows):
            observed_at = parse_datetime(sheet.cell_value(row, 4))
            if observed_at is None or observed_at.minute % 10 or observed_at.second:
                return False
        return True
    finally:
        workbook.release_resources()


def grid_row_count(cdp, period: DateRange) -> int:
    """현재 조회 결과 중 요청 기간에 해당하는 화면 행 수를 센다."""
    value = cdp_eval(
        cdp,
        f"""
        (() => {{
          const start = {json.dumps(period.start.isoformat())};
          const end = {json.dumps(period.end.isoformat())};
          return [...document.querySelectorAll('#jsgrid .jsgrid-grid-body tr')]
            .filter(row => {{
              const cells = row.querySelectorAll('td');
              const day = (cells[4]?.innerText || '').trim().slice(0, 10);
              return day >= start && day <= end;
            }}).length;
        }})()
        """,
    )
    return int(value or 0)


def download_range(
    page,
    cdp,
    period: DateRange,
    target: Path,
    timeout_ms: int,
    max_wait_notices: int | None = None,
) -> SpreadsheetInfo:
    set_date(cdp, "#s_start_date", period.start)
    set_date(cdp, "#s_end_date", period.end)

    cdp_eval(cdp, "document.querySelector('#equipFluxBaseSearchBtn').click()")
    wait_for_ajax(cdp, timeout_ms, max_wait_notices)
    source_rows = grid_row_count(cdp, period)

    if timeout_ms == 0:
        print("  서버에서 Excel 파일을 만드는 중입니다. 시간 제한 없이 기다립니다...")
    with page.expect_download(timeout=timeout_ms) as download_info:
        cdp_eval(cdp, "document.querySelector('#equipFluxBaseExcelBtn').click()")
    download = download_info.value

    partial = target.with_suffix(target.suffix + ".part")
    download.save_as(partial)
    if download.failure():
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"사이트 다운로드 실패: {download.failure()}")
    if not looks_like_spreadsheet(partial):
        partial.unlink(missing_ok=True)
        raise RuntimeError("다운로드 결과가 Excel 파일이 아닙니다. 세션 만료 여부를 확인하세요.")

    try:
        info = inspect_spreadsheet(partial)
        if info.data_rows == 0 and period.start < period.end:
            raise IncompleteExportError(
                "여러 날짜를 조회했지만 Excel이 비어 있습니다. "
                "원본 무자료 여부를 확인하기 위해 더 작은 기간으로 나눕니다."
            )
        if info.data_rows < source_rows:
            raise IncompleteExportError(
                f"화면에는 {source_rows:,}행이 있지만 Excel에는 "
                f"{info.data_rows:,}행만 생성되었습니다."
            )
        if info.data_rows > 0 and (
            info.dated_rows != info.data_rows
            or info.first_date is None
            or info.last_date is None
            or not period.start <= info.first_date <= period.end
            or not period.start <= info.last_date <= period.end
        ):
            raise IncompleteExportError(
                "Excel 안의 날짜가 요청 기간과 일치하지 않습니다."
            )
    except Exception:
        partial.unlink(missing_ok=True)
        raise

    partial.replace(target)
    if period.start == period.end and source_rows == 0 and info.data_rows == 0:
        print("  이 기간은 사이트 원본 조회 결과에도 데이터가 없습니다.")
    return info


def existing_file_is_valid(target: Path, period: DateRange, overwrite: bool) -> bool:
    if not target.exists() or overwrite:
        return False
    if spreadsheet_matches(target, period):
        print(f"  이미 존재하는 정상 파일을 건너뜁니다: {target.name}")
        return True
    print(f"  기존 파일이 비어 있거나 기간이 달라 다시 받습니다: {target.name}")
    return False


def save_range(
    page,
    cdp,
    period: DateRange,
    target: Path,
    timeout_ms: int,
    overwrite: bool,
    max_wait_notices: int | None = None,
) -> None:
    if existing_file_is_valid(target, period, overwrite):
        return
    print(f"  {period.start} ~ {period.end} -> {target.name}")
    info = download_range(page, cdp, period, target, timeout_ms, max_wait_notices)
    print(f"  저장 완료: {target} ({info.data_rows:,}행, {target.stat().st_size:,} bytes)")


def download_with_fallback(page, cdp, month: MonthRange, output_dir: Path, timeout_ms: int, overwrite: bool) -> None:
    month_range = DateRange(month.start, month.end)
    month_target = output_dir / month_output_name(month)
    if month_target.exists() and not overwrite and spreadsheet_matches(month_target, month_range):
        if spreadsheet_is_ten_minute(month_target):
            print(f"  이미 존재하는 10분 월 파일을 건너뜁니다: {month_target.name}")
            return
        row_count = normalize_wrms_files([month_target], month_target)
        print(f"  기존 월 파일 10분 정규화 완료: {month_target.name} ({row_count:,}행)")
        return

    with tempfile.TemporaryDirectory(prefix=f"wrms_{month.year}_{month.month:02d}_") as directory:
        temporary_dir = Path(directory)
        raw_files: list[Path] = []
        month_raw = temporary_dir / "month.xls"
        try:
            save_range(
                page,
                cdp,
                month_range,
                month_raw,
                timeout_ms,
                True,
                FALLBACK_WAIT_NOTICES,
            )
            raw_files.append(month_raw)
        except IncompleteExportError as exc:
            print(f"  월 단위 Excel이 불완전합니다: {exc}")
            print("  내부 처리용 7일 구간으로 나누어 다시 다운로드합니다.")

            for week_number, week in enumerate(iter_weeks(month), start=1):
                week_raw = temporary_dir / f"part_{week_number:02d}.xls"
                try:
                    save_range(
                        page,
                        cdp,
                        week,
                        week_raw,
                        timeout_ms,
                        True,
                        FALLBACK_WAIT_NOTICES,
                    )
                    raw_files.append(week_raw)
                    continue
                except IncompleteExportError as week_exc:
                    print(f"  {week_number}번째 구간 Excel이 불완전합니다: {week_exc}")
                    print("  이 구간만 내부 처리용 1일 단위로 나누어 다시 다운로드합니다.")

                for day_range in iter_days(week):
                    day_raw = temporary_dir / f"day_{day_range.start.day:02d}.xls"
                    save_range(page, cdp, day_range, day_raw, timeout_ms, True)
                    raw_files.append(day_raw)

        row_count = normalize_wrms_files(raw_files, month_target)
        print(f"  WRMS 10분 월 파일 저장 완료: {month_target} ({row_count:,}행)")


def launch_browser(playwright, *, headed: bool, channel: str):
    if channel == "chromium":
        return playwright.chromium.launch(headless=not headed)
    try:
        return playwright.chromium.launch(channel=channel, headless=not headed)
    except Exception as channel_error:
        try:
            return playwright.chromium.launch(headless=not headed)
        except Exception as bundled_error:
            raise RuntimeError(
                f"'{channel}' 브라우저를 실행할 수 없습니다. "
                "Microsoft Edge를 설치하거나 'python -m playwright install chromium'을 실행하세요."
            ) from bundled_error


def run(args: argparse.Namespace) -> int:
    output_dir = args.output.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.scan_rainfall_only:
        rainfall_files = update_rainfall_file_list(output_dir)
        print(
            f"강우량 값이 있는 파일 목록 갱신: {output_dir / RAINFALL_LIST_NAME} "
            f"({len(rainfall_files)}개)"
        )
        return 0

    if args.normalize_existing:
        normalized = normalize_existing_wrms(output_dir)
        print(f"기존 WRMS 파일 10분 월 단위 정규화 완료: {len(normalized)}개월")
        return 0

    # 완료된 어제 자료까지만 요청하여 미래 예보월을 만들지 않는다.
    periods = limit_periods_through(
        list(iter_months(args.start, args.months)),
        date.today() - timedelta(days=1),
    )
    if not periods:
        print("선택한 범위에 아직 다운로드 가능한 날짜가 없습니다.", file=sys.stderr)
        return 2
    if args.sources:
        selected_sources = set(args.sources)
        need_wrms = "wrms" in selected_sources
        need_geumriver = "geumriver" in selected_sources
        need_weather_warning = "weather-warning" in selected_sources
        need_typhoon_forecast = "typhoon-forecast" in selected_sources
        need_short_term_forecast = "short-term-forecast" in selected_sources
        need_radar_observation = "radar-observation" in selected_sources
        need_processed_training = "processed-training" in selected_sources
    else:
        need_wrms = not args.geumriver_only
        need_geumriver = args.with_geumriver or args.geumriver_only
        need_weather_warning = False
        need_typhoon_forecast = False
        need_short_term_forecast = False
        need_radar_observation = False
        need_processed_training = False
    need_kma_account = (
        need_weather_warning or need_typhoon_forecast or need_short_term_forecast
    )
    need_browser = need_wrms or need_geumriver or need_kma_account
    for enabled, directory_name in (
        (need_weather_warning, WEATHER_WARNING_DIR),
        (need_typhoon_forecast, TYPHOON_FORECAST_DIR),
        (need_typhoon_forecast, TYPHOON_DETAIL_DIR),
        (need_short_term_forecast, SHORT_TERM_FORECAST_DIR),
        (need_short_term_forecast, HISTORICAL_FORECAST_12H_DIR),
        (need_radar_observation, RADAR_OBSERVATION_DIR),
        (need_processed_training, PROCESSED_TRAINING_DIR),
    ):
        if enabled:
            (training_directory(output_dir) if directory_name == PROCESSED_TRAINING_DIR else output_dir / directory_name).mkdir(parents=True, exist_ok=True)

    username = args.username or os.getenv("WRMS_ID") or ""
    password = ""
    if need_wrms:
        username = username or input("WRMS 아이디: ").strip()
        if not username:
            return 2
        password = os.getenv("WRMS_PASSWORD") or getpass.getpass("WRMS 비밀번호: ")
        if not password:
            print("WRMS 비밀번호가 입력되지 않았습니다.", file=sys.stderr)
            return 2

    kma_username = args.kma_username or os.getenv("KMA_ID") or ""
    kma_password = ""
    if need_kma_account:
        if not kma_username:
            kma_username = input("기상청 기상자료개방포털 아이디(이메일): ").strip()
        kma_password = os.getenv("KMA_PASSWORD") or getpass.getpass("기상청 비밀번호: ")
        if not kma_username or not kma_password:
            print("기상청 계정 또는 비밀번호가 입력되지 않았습니다.", file=sys.stderr)
            return 2

    data_service_key = os.getenv("DATA_GO_KR_SERVICE_KEY") or ""
    if need_radar_observation and not data_service_key:
        data_service_key = getpass.getpass("공공데이터포털 일반 인증키: ").strip()
        if not data_service_key:
            print("공공데이터포털 인증키가 입력되지 않았습니다.", file=sys.stderr)
            return 2

    def process_radar_file() -> None:
        if not need_radar_observation:
            return
        print(
            "[기상청 강우 통합] 최근 12시간 레이더 관측과 "
            "향후 12시간 초단기·단기예보 생성 중..."
        )
        download_radar_12h_workbook(
            output_dir,
            data_service_key,
            args.timeout,
            args.overwrite,
        )

    def process_training_files() -> None:
        if not need_processed_training:
            return
        for index, period in enumerate(periods, start=1):
            label = f"{period.year}-{period.month:02d}"
            print(
                f"[학습자료 가공 {index}/{len(periods)}] {label} "
                "유역강우·수문·방류·특보·태풍 결합 중..."
            )
            build_processed_month(period, output_dir, args.overwrite)
        enrich_release_predictions(output_dir)
        build_daily_summaries(output_dir)

    if not need_browser:
        process_radar_file()
        process_training_files()
        print(f"완료: {output_dir}")
        return 0

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "Playwright가 없습니다. 먼저 다음을 실행하세요:\n"
            "  python -m pip install -r services/ingestion/requirements.txt",
            file=sys.stderr,
        )
        return 2

    try:
        with sync_playwright() as playwright:
            browser = launch_browser(playwright, headed=args.headed, channel=args.browser_channel)
            timeout_ms = args.timeout * 1_000

            if need_wrms:
                context = browser.new_context(accept_downloads=True)
                page = context.new_page()
                cdp = context.new_cdp_session(page)
                page.set_default_timeout(timeout_ms)
                page.set_default_navigation_timeout(timeout_ms)
                try:
                    login(page, username, password, timeout_ms)
                    configure_biryong(cdp, timeout_ms)

                    for index, period in enumerate(periods, start=1):
                        label = f"{period.year}-{period.month:02d}"
                        print(f"[WRMS {index}/{len(periods)}] {label} 다운로드 및 정규화 중...")
                        download_with_fallback(
                            page, cdp, period, output_dir, timeout_ms, args.overwrite
                        )
                finally:
                    context.close()

            if need_geumriver:
                geumriver_context = browser.new_context()
                try:
                    for index, period in enumerate(periods, start=1):
                        label = f"{period.year}-{period.month:02d}"
                        print(
                            f"[금강홍수통제소 {index}/{len(periods)}] "
                            f"{label} 비룡 유역강우·삼가천 하류 수문 다운로드 중..."
                        )
                        download_geumriver_month(
                            geumriver_context,
                            period,
                            output_dir,
                            timeout_ms,
                            args.overwrite,
                        )
                finally:
                    geumriver_context.close()

            if need_kma_account:
                kma_context = browser.new_context()
                try:
                    login_kma(kma_context, kma_username, kma_password, timeout_ms)

                    def run_with_kma_reauthentication(action):
                        while True:
                            try:
                                return action()
                            except KmaSessionExpiredError as exc:
                                print(f"  {exc}")
                                print("  기상청에 자동으로 다시 로그인한 뒤 재시도합니다...")
                                login_kma(kma_context, kma_username, kma_password, timeout_ms)

                    # 과거 예보는 가공자료의 핵심 입력이므로 먼저 확인한다.
                    # 실패할 경우 특보 전 기간을 기다린 뒤 알게 되는 일을 막는다.
                    if need_short_term_forecast:
                        for index, period in enumerate(periods, start=1):
                            label = f"{period.year}-{period.month:02d}"
                            print(
                                f"[과거 12시간 강우예보 {index}/{len(periods)}] "
                                f"{label} 당시 단기예보 다운로드·10분 집계 중..."
                            )
                            run_with_kma_reauthentication(
                                lambda period=period: download_historical_rain_forecast_month(
                                    kma_context,
                                    period,
                                    output_dir,
                                    args.kma_purpose,
                                    timeout_ms,
                                    args.overwrite,
                                )
                            )
                            build_historical_forecast_month(
                                period, output_dir, args.overwrite
                            )

                    if need_weather_warning:
                        for index, period in enumerate(periods, start=1):
                            label = f"{period.year}-{period.month:02d}"
                            print(
                                f"[기상특보 {index}/{len(periods)}] "
                                f"{label} 보은 지역 다운로드 중..."
                            )
                            run_with_kma_reauthentication(
                                lambda period=period: download_weather_warning_month(
                                    kma_context,
                                    period,
                                    output_dir,
                                    args.kma_purpose,
                                    timeout_ms,
                                    args.overwrite,
                                )
                            )

                    if need_typhoon_forecast:
                        print(f"[태풍예보] 선택한 {len(periods)}개월 다운로드 중...")
                        run_with_kma_reauthentication(
                            lambda: download_typhoon_forecast_months(
                                kma_context,
                                periods,
                                output_dir,
                                args.kma_purpose,
                                timeout_ms,
                                args.overwrite,
                            )
                        )
                finally:
                    kma_context.close()

            browser.close()
    finally:
        if need_wrms:
            rainfall_files = update_rainfall_file_list(output_dir)
            print(
                f"WRMS 원본 강우량 값이 있는 XLS 목록 갱신: "
                f"{output_dir / RAINFALL_LIST_NAME} ({len(rainfall_files)}개)"
            )

    process_radar_file()
    process_training_files()

    print(f"완료: {output_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "WRMS 비룡 저수지, 금강홍수통제소 유역 수문, 기상특보·태풍과 학습자료를 "
            "선택한 월 범위에 맞춰 저장합니다."
        )
    )
    parser.add_argument(
        "--start",
        type=parse_start,
        metavar="YYYY-MM",
        help="다운로드 시작 월 (예: 2025-01)",
    )
    parser.add_argument("--months", type=int, default=12, help="받을 개월 수 (기본값: 12)")
    parser.add_argument(
        "--output",
        type=Path,
        default=configured_path("output"),
        help="저장 폴더 (기본값: output)",
    )
    parser.add_argument("--username", help="WRMS 아이디 (기본값: WRMS_ID )")
    parser.add_argument("--headed", action="store_true", help="브라우저 화면을 표시")
    parser.add_argument("--overwrite", action="store_true", help="기존 파일을 다시 다운로드")
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="대기 제한 시간(초). 0은 무제한 대기이며 기본값입니다.",
    )
    parser.add_argument("--browser-channel", default="chromium", help="사용할 브라우저 채널")
    parser.add_argument(
        "--sources",
        nargs="+",
        choices=SOURCE_CHOICES,
        help=(
            "처리할 자료원 직접 선택: wrms geumriver "
            "weather-warning typhoon-forecast short-term-forecast "
            "radar-observation processed-training"
        ),
    )
    parser.add_argument(
        "--with-geumriver",
        action="store_true",
        help="금강홍수통제소 보은군(삼가분교) 10분 강수량도 월별 CSV로 저장",
    )
    parser.add_argument(
        "--geumriver-only",
        action="store_true",
        help="WRMS와 기상청은 건너뛰고 금강홍수통제소 강수량만 처리",
    )
    parser.add_argument(
        "--kma-username",
        help="기상청 기상자료개방포털 아이디 (기본값: KMA_ID 또는 실행 중 입력)",
    )
    parser.add_argument(
        "--kma-purpose",
        default=KMA_DEFAULT_PURPOSE,
        help="기상청 자료 이용목적 코드 (기본값: F00408 학술/연구)",
    )
    parser.add_argument(
        "--normalize-existing",
        action="store_true",
        help="기존 월/주/일 WRMS XLS를 10분 월 파일로 합치고 조각 파일 삭제",
    )
    parser.add_argument(
        "--scan-rainfall-only",
        action="store_true",
        help="다운로드 없이 출력 폴더의 강우량 파일 목록만 갱신",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.scan_rainfall_only and not args.normalize_existing and args.start is None:
        parser.error("다운로드할 때는 --start YYYY-MM이 필요합니다.")
    if args.months < 1:
        parser.error("--months는 1 이상이어야 합니다.")
    if args.timeout < 0 or 0 < args.timeout < 10:
        parser.error("--timeout은 0(무제한) 또는 10초 이상이어야 합니다.")
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n사용자가 다운로드를 중단했습니다.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
