"""금강홍수통제소의 비룡 유역 강우와 삼가천 하류 수문자료를 저장한다."""

from __future__ import annotations

import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import csv
import io
import statistics
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode

from services.runtime_config import setting


GEUM_BASE_URL = setting("collection", "geumriverUrl")
GEUM_DOWNLOAD_URL = f"{GEUM_BASE_URL}/servlet/sumun.SumunDownloadCsvServlet"
GEUM_OUTPUT_DIRECTORY = "geumriver"
GEUM_HYDROLOGY_DIRECTORY = "basin_hydrology"
GEUM_WAIT_SECONDS = 10 * 60
GEUM_RETRY_SECONDS = 5
GEUM_MAX_ATTEMPTS = 2

# 정확한 유역면적 가중치가 없으므로 산술평균/중앙값과 가용 지점 수를 함께 저장한다.
GEUM_RAIN_STATIONS = {
    "30074130": "보은군(삼가분교)",
    "30074050": "보은군(관기초교)",
    "30074110": "보은군(송죽초교)",
    "30074080": "보은군(동정리)",
}
GEUM_STATION_CODE = "30074130"
GEUM_STATION_NAME = GEUM_RAIN_STATIONS[GEUM_STATION_CODE]

# 비룡저수지에서 발원한 삼가천의 하류 관측소다.
DOWNSTREAM_STATION_CODE = "3007640"
DOWNSTREAM_STATION_NAME = "보은군(탄부교)"


def _optional_float(value: str) -> float | None:
    text = str(value or "").strip().replace(",", "")
    if not text or text.lower() in {"-", "null", "none"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def decode_geumriver_csv(payload: bytes) -> str:
    for encoding in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("금강홍수통제소 CSV 문자 인코딩을 판별할 수 없습니다.")


def parse_geumriver_csv(payload: bytes) -> dict[datetime, tuple[float | None, float | None]]:
    """강우 CSV의 시간, 10분 우량, 누가우량을 읽는다."""
    reader = csv.reader(io.StringIO(decode_geumriver_csv(payload)))
    header = next(reader, [])
    normalized = [value.strip().replace(" ", "") for value in header]
    if len(header) < 3 or "시간" not in normalized[0] or "우량" not in normalized[1]:
        raise ValueError("금강홍수통제소 응답이 강수량 CSV가 아닙니다.")
    records = {}
    for row in reader:
        if len(row) < 3:
            continue
        try:
            observed_at = datetime.strptime(row[0].strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        records[observed_at] = (_optional_float(row[1]), _optional_float(row[2]))
    return records


def parse_waterlevel_csv(
    payload: bytes,
) -> dict[datetime, tuple[float | None, float | None, float | None]]:
    """수위 CSV의 시간, 수위, 유량, 해발수위를 읽는다."""
    reader = csv.reader(io.StringIO(decode_geumriver_csv(payload)))
    header = next(reader, [])
    normalized = [value.strip().replace(" ", "") for value in header]
    if len(header) < 4 or "시간" not in normalized[0] or "수위" not in normalized[1]:
        raise ValueError("금강홍수통제소 응답이 수위 CSV가 아닙니다.")
    records = {}
    for row in reader:
        if len(row) < 4:
            continue
        try:
            observed_at = datetime.strptime(row[0].strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        records[observed_at] = (
            _optional_float(row[1]),
            _optional_float(row[2]),
            _optional_float(row[3]),
        )
    return records


def geumriver_month_bounds(period) -> tuple[datetime, datetime]:
    start = datetime.combine(period.start, datetime.min.time())
    end = datetime.combine(period.end, datetime.min.time()).replace(hour=23, minute=50)
    return start, end


def _download_timeout(timeout_ms: int) -> int:
    return min(timeout_ms, GEUM_WAIT_SECONDS * 1_000) if timeout_ms else GEUM_WAIT_SECONDS * 1_000


def _fetch_csv(context, data_type: str, station_code: str, start: datetime, end: datetime,
               timeout_ms: int, label: str) -> bytes:
    params = {
        "dataType": data_type,
        "obscd": station_code,
        "sdt": start.strftime("%Y%m%d%H%M"),
        "edt": end.strftime("%Y%m%d%H%M"),
    }
    url = f"{GEUM_DOWNLOAD_URL}?{urlencode(params)}"
    last_error = "응답 없음"
    for attempt in range(1, GEUM_MAX_ATTEMPTS + 1):
        try:
            response = context.request.get(url, timeout=_download_timeout(timeout_ms))
            if response.ok:
                return response.body()
            last_error = f"HTTP {response.status}"
        except Exception as exc:
            last_error = str(exc)
        if attempt < GEUM_MAX_ATTEMPTS:
            print(f"  {label} 응답 실패({attempt}/{GEUM_MAX_ATTEMPTS}). {GEUM_RETRY_SECONDS}초 후 재시도합니다...")
            time.sleep(GEUM_RETRY_SECONDS)
    raise RuntimeError(f"{label} CSV를 받지 못했습니다: {last_error}")


def _write_rainfall_month(station_records, target: Path, start: datetime, end: datetime) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part.csv")
    station_codes = list(GEUM_RAIN_STATIONS)
    headers = [
        "지점", "지점명", "일시", "10분강수량(mm)", "누가강수량(mm)",
        "유역대표강우_근사(mm)", "유역강우_중앙값(mm)", "유역강우_최대(mm)",
        "유역강우_가용지점수", "유역강우_전체지점수", "유역강우_산정방법",
    ] + [f"강우_{GEUM_RAIN_STATIONS[code]}(mm)" for code in station_codes]
    row_count = 0
    with partial.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        current = start
        while current <= end:
            primary_rain, primary_cumulative = station_records.get(GEUM_STATION_CODE, {}).get(
                current, (None, None)
            )
            station_rain = [
                station_records.get(code, {}).get(current, (None, None))[0]
                for code in station_codes
            ]
            available = [value for value in station_rain if value is not None]
            writer.writerow([
                GEUM_STATION_CODE, GEUM_STATION_NAME, current.strftime("%Y-%m-%d %H:%M"),
                "" if primary_rain is None else primary_rain,
                "" if primary_cumulative is None else primary_cumulative,
                "" if not available else sum(available) / len(available),
                "" if not available else statistics.median(available),
                "" if not available else max(available),
                len(available), len(station_codes),
                "보은권 4개 강우계 산술평균(유역면적 가중 아님)",
                *("" if value is None else value for value in station_rain),
            ])
            row_count += 1
            current += timedelta(minutes=10)
    partial.replace(target)
    return row_count


def write_geumriver_month_csv(records, target: Path, start: datetime, end: datetime) -> int:
    """기존 호출 호환: 대표 강우계만 있어도 새 유역강우 형식으로 저장한다."""
    return _write_rainfall_month({GEUM_STATION_CODE: records}, target, start, end)


def _write_hydrology_month(records, target: Path, start: datetime, end: datetime) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part.csv")
    row_count = 0
    with partial.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "지점", "지점명", "수계관계", "일시", "수위(m)", "유량(m3/s)", "해발수위(EL.m)"
        ])
        current = start
        while current <= end:
            level, flow, elevation = records.get(current, (None, None, None))
            writer.writerow([
                DOWNSTREAM_STATION_CODE, DOWNSTREAM_STATION_NAME,
                "비룡저수지 하류(삼가천)-상류 입력 아님",
                current.strftime("%Y-%m-%d %H:%M"),
                "" if level is None else level,
                "" if flow is None else flow,
                "" if elevation is None else elevation,
            ])
            row_count += 1
            current += timedelta(minutes=10)
    partial.replace(target)
    return row_count


def normalized_geumriver_csv_matches(target: Path, start: datetime, end: datetime) -> bool:
    if not target.is_file():
        return False
    try:
        with target.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, [])
            rows = list(reader)
        expected = int((end - start).total_seconds() // 600) + 1
        return (
            "유역대표강우_근사(mm)" in header
            and len(rows) == expected
            and rows[0][2] == start.strftime("%Y-%m-%d %H:%M")
            and rows[-1][2] == end.strftime("%Y-%m-%d %H:%M")
        )
    except (OSError, UnicodeError, ValueError, IndexError):
        return False


def _normalized_hydrology_matches(target: Path, start: datetime, end: datetime) -> bool:
    if not target.is_file():
        return False
    try:
        with target.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, [])
            rows = list(reader)
        expected = int((end - start).total_seconds() // 600) + 1
        return "수계관계" in header and len(rows) == expected
    except (OSError, UnicodeError):
        return False


def download_geumriver_month(context, period, output_dir: Path, timeout_ms: int,
                             overwrite: bool) -> Path:
    start, end = geumriver_month_bounds(period)
    rain_target = output_dir / GEUM_OUTPUT_DIRECTORY / f"{period.year}_{period.month:02d}.csv"
    hydro_target = output_dir / GEUM_HYDROLOGY_DIRECTORY / f"{period.year}_{period.month:02d}.csv"
    if (not overwrite and normalized_geumriver_csv_matches(rain_target, start, end)
            and _normalized_hydrology_matches(hydro_target, start, end)):
        print(f"  금강홍수통제소 유역 강우·하류 수문 파일이 있어 건너뜁니다: {rain_target.name}")
        return rain_target

    station_records = {}
    for code, name in GEUM_RAIN_STATIONS.items():
        try:
            payload = _fetch_csv(
                context, "rfObserList", code, start, end, timeout_ms,
                f"금강홍수통제소 {name} 강우",
            )
            station_records[code] = {
                stamp: values for stamp, values in parse_geumriver_csv(payload).items()
                if start <= stamp <= end
            }
        except Exception as exc:
            if code == GEUM_STATION_CODE:
                raise
            print(f"  경고: {name} 강우를 제외하고 유역 근사를 계속합니다: {exc}")
    rain_rows = _write_rainfall_month(station_records, rain_target, start, end)

    try:
        payload = _fetch_csv(
            context, "wlObserList", DOWNSTREAM_STATION_CODE, start, end, timeout_ms,
            f"금강홍수통제소 {DOWNSTREAM_STATION_NAME} 수위·유량",
        )
        hydrology = {
            stamp: values for stamp, values in parse_waterlevel_csv(payload).items()
            if start <= stamp <= end
        }
    except Exception as exc:
        print(f"  경고: 탄부교 수문자료는 빈 값으로 저장합니다: {exc}")
        hydrology = {}
    hydro_rows = _write_hydrology_month(hydrology, hydro_target, start, end)
    print(
        f"  금강홍수통제소 저장 완료: 유역강우 {rain_target} ({rain_rows:,}행), "
        f"삼가천 하류 {hydro_target} ({hydro_rows:,}행)"
    )
    return rain_target
