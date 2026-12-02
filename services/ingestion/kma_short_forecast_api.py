"""기상청 API Hub의 보은 단기예보를 월 CSV로 저장한다."""

from __future__ import annotations

import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import csv
import json
import os
import re
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from services.runtime_config import setting


API_BASE = setting("collection", "kmaForecastUrl")
SHORT_API_URL = f"{API_BASE}/getVilageFcst"
SHORT_GRID_API_URL = setting("collection", "kmaGridUrl")
SHORT_TERM_FORECAST_DIR = "short_term_forecast"
BIRYONG_NX = 74
BIRYONG_NY = 103
API_HISTORY_DAYS = 3
SHORT_FORMAT_CHANGE = date(2021, 6, 29)
GRID_TARGET_INDEX = (BIRYONG_NY - 1) * 149 + (BIRYONG_NX - 1)
HISTORICAL_OFFSETS_HOURS = (1, 4, 7, 10, 13, 16, 19, 22)
HISTORICAL_BASE_VARIABLES = ("SKY", "PTY", "POP", "REH")

SHORT_ISSUE_TIMES = ("0200", "0500", "0800", "1100", "1400", "1700", "2000", "2300")
SHORT_CATEGORIES = (
    "TMP", "TMX", "TMN", "UUU", "VVV", "VEC", "WSD", "SKY", "PTY",
    "POP", "PCP", "SNO", "REH", "WAV",
)
BASE_FIELDS = (
    "자료원", "발표시각", "예보시각", "격자X", "격자Y",
    "기온원본요소", "강수량원본요소", "강수량누적시간_h",
)

SKY_LABELS = {"1": "맑음", "2": "구름조금", "3": "구름많음", "4": "흐림"}
PRECIP_LABELS = {
    "0": "없음", "1": "비", "2": "비/눈", "3": "눈", "4": "소나기",
    "5": "빗방울", "6": "빗방울/눈날림", "7": "눈날림",
}


class KmaApiQuotaExceededError(RuntimeError):
    """기상청 API Hub의 일일 최대 호출량을 모두 사용한 경우."""


def _looks_like_quota_message(detail: str) -> bool:
    # API Hub가 일부 오류 문구를 이미 깨진 문자로 반환하는 경우까지 판별한다.
    return any(marker in detail for marker in ("호출", "용량", "제한", "ȣ��", "�뷮"))


def api_available_start(today: date | None = None) -> date:
    """지점조회 API가 허용하는 가장 오래된 날짜(오늘 포함 최근 3일)."""
    return (today or date.today()) - timedelta(days=API_HISTORY_DAYS - 1)


def _timestamp(day: str, clock: str) -> str:
    return datetime.strptime(day + clock, "%Y%m%d%H%M").strftime("%Y-%m-%d %H:%M")


def _decode_error(payload: bytes) -> str:
    for encoding in ("utf-8", "euc-kr", "cp949"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


def _request_items(
    url: str,
    day: date,
    issue_time: str,
    api_key: str,
    timeout_seconds: int,
) -> list[dict]:
    params = {
        "pageNo": "1", "numOfRows": "5000", "dataType": "JSON",
        "base_date": day.strftime("%Y%m%d"), "base_time": issue_time,
        "nx": str(BIRYONG_NX), "ny": str(BIRYONG_NY), "authKey": api_key,
    }
    request = Request(f"{url}?{urlencode(params)}", headers={"User-Agent": "Mozilla/5.0"})
    timeout = timeout_seconds if timeout_seconds > 0 else 120
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=max(timeout, 30)) as response:
                payload = response.read()
            result = json.loads(payload.decode("utf-8"))
            response_data = result.get("response", {})
            header = response_data.get("header", {})
            code = str(header.get("resultCode", ""))
            if code == "00":
                items = response_data.get("body", {}).get("items", {}).get("item", [])
                return items if isinstance(items, list) else []
            if code in {"03", "10"}:
                return []
            raise RuntimeError(
                f"기상청 예보 API 오류 {code}: {header.get('resultMsg', '알 수 없는 오류')}"
            )
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise RuntimeError(
                    "기상청 API 인증키에 4.3 단기예보조회 권한이 없습니다."
                ) from exc
            last_error = exc
            if exc.code not in {429, 500, 502, 503, 504}:
                detail = _decode_error(exc.read())
                raise RuntimeError(f"기상청 예보 API 요청 실패: HTTP {exc.code} {detail[:160]}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"기상청 예보 API 연결에 세 차례 실패했습니다: {last_error}")


def normalize_village_items(
    items: list[dict], source_name: str, categories: tuple[str, ...]
) -> list[dict[str, str]]:
    """요소별 세로 응답을 발표·예보시각별 가로 행으로 합친다."""
    grouped: dict[tuple[str, str, str, str], dict[str, str]] = defaultdict(dict)
    for item in items:
        base_date = str(item.get("baseDate", ""))
        base_time = str(item.get("baseTime", "")).zfill(4)
        forecast_date = str(item.get("fcstDate", ""))
        forecast_time = str(item.get("fcstTime", "")).zfill(4)
        category = str(item.get("category", ""))
        if not (base_date and forecast_date and category):
            continue
        grouped[(base_date, base_time, forecast_date, forecast_time)][category] = str(
            item.get("fcstValue", "")
        )

    rows: list[dict[str, str]] = []
    for (base_date, base_time, forecast_date, forecast_time), values in grouped.items():
        row = {
            "자료원": source_name,
            "발표시각": _timestamp(base_date, base_time),
            "예보시각": _timestamp(forecast_date, forecast_time),
            "격자X": str(BIRYONG_NX), "격자Y": str(BIRYONG_NY),
            "기온원본요소": "T1H" if "T1H" in categories else "TMP",
            "강수량원본요소": "RN1" if "RN1" in categories else "PCP",
            "강수량누적시간_h": "1",
            **{category: values.get(category, "") for category in categories},
        }
        row["하늘상태"] = SKY_LABELS.get(row.get("SKY", ""), "")
        row["강수형태"] = PRECIP_LABELS.get(row.get("PTY", ""), "")
        rows.append(row)
    rows.sort(key=lambda row: (row["발표시각"], row["예보시각"]))
    return rows


def _read_current_rows(path: Path, source_name: str) -> list[dict[str, str]]:
    if not path.is_file() or path.stat().st_size == 0:
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        accepted_sources = {source_name}
        if "단기" in source_name:
            accepted_sources.update(
                {
                    "기상청 API Hub 단기예보조회",
                    "기상청 API Hub 과거 단기 격자예보",
                }
            )
        if rows and all(row.get("자료원") in accepted_sources for row in rows):
            return rows
        return []
    except (OSError, UnicodeError):
        return []


def merge_forecast_rows(
    existing: list[dict[str, str]], incoming: list[dict[str, str]]
) -> list[dict[str, str]]:
    """같은 발표·예보시각은 새 응답으로 교체하고 기존 이력은 보존한다."""
    merged = {
        (row.get("발표시각", ""), row.get("예보시각", "")): row
        for row in (*existing, *incoming)
        if row.get("발표시각") and row.get("예보시각")
    }
    return sorted(merged.values(), key=lambda row: (row["발표시각"], row["예보시각"]))


def _write_rows(target: Path, rows: list[dict[str, str]], categories: tuple[str, ...]) -> None:
    fieldnames = (*BASE_FIELDS, *categories, "하늘상태", "강수형태")
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8-sig", newline="", delete=False,
        dir=target.parent, suffix=".tmp",
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
        temporary = Path(stream.name)
    os.replace(temporary, target)


def _grid_point_value(
    issue: datetime,
    forecast: datetime,
    variable: str,
    api_key: str,
    timeout_seconds: int,
) -> str:
    """전국 ASCII 격자를 끝까지 저장하지 않고 비룡 인덱스까지만 읽는다."""
    params = {
        "tmfc": issue.strftime("%Y%m%d%H"),
        "tmef": forecast.strftime("%Y%m%d%H"),
        "vars": variable,
        "authKey": api_key,
    }
    request = Request(
        f"{SHORT_GRID_API_URL}?{urlencode(params)}",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    timeout = timeout_seconds if timeout_seconds > 0 else 120
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=max(timeout, 30)) as response:
                remainder = b""
                value_index = 0
                while True:
                    chunk = response.read(16384)
                    if not chunk:
                        break
                    parts = (remainder + chunk).split(b",")
                    remainder = parts.pop()
                    for part in parts:
                        match = re.search(rb"-?\d+(?:\.\d+)?", part)
                        if not match:
                            continue
                        if value_index == GRID_TARGET_INDEX:
                            value = float(match.group())
                            return "" if value <= -90 else f"{value:g}"
                        value_index += 1
            last_error = RuntimeError("격자 응답에서 비룡 값을 찾지 못했습니다.")
        except HTTPError as exc:
            detail = _decode_error(exc.read())
            if exc.code == 403 and _looks_like_quota_message(detail):
                raise KmaApiQuotaExceededError(
                    "기상청 격자 API의 일일 최대 호출량을 모두 사용했습니다."
                ) from exc
            if exc.code in {401, 403}:
                raise RuntimeError(
                    "기상청 API 인증키에 2.1 단기예보 격자자료 권한이 없습니다."
                ) from exc
            if exc.code not in {429, 500, 502, 503, 504}:
                raise RuntimeError(
                    f"과거 단기예보 격자 API 요청 실패: HTTP {exc.code} {detail[:160]}"
                ) from exc
            last_error = exc
        except (URLError, TimeoutError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"과거 단기예보 격자 API가 세 차례 실패했습니다: {last_error}")


def _historical_day_rows(
    day: date, api_key: str, timeout_seconds: int
) -> list[dict[str, str]]:
    issue = datetime.combine(day, datetime.min.time()).replace(hour=5)
    old_format = day < SHORT_FORMAT_CHANGE
    temperature_variable = "T3H" if old_format else "TMP"
    precipitation_variable = "R06" if old_format else "PCP"
    tasks = []
    for offset in HISTORICAL_OFFSETS_HOURS:
        forecast = issue + timedelta(hours=offset)
        for variable in (
            *HISTORICAL_BASE_VARIABLES,
            temperature_variable,
            precipitation_variable,
        ):
            # 구형 R06은 6시간 누적값이 생산되는 시각에만 요청한다.
            if variable == "R06" and forecast.hour not in {0, 6, 12, 18}:
                continue
            tasks.append((forecast, variable))

    values: dict[datetime, dict[str, str]] = defaultdict(dict)
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(
                _grid_point_value,
                issue,
                forecast,
                variable,
                api_key,
                timeout_seconds,
            ): (forecast, variable)
            for forecast, variable in tasks
        }
        for future in as_completed(futures):
            forecast, variable = futures[future]
            values[forecast][variable] = future.result()

    rows = []
    for forecast in sorted(values):
        raw = values[forecast]
        sky = raw.get("SKY", "")
        precip_type = raw.get("PTY", "")
        row = {
            "자료원": "기상청 API Hub 과거 단기 격자예보",
            "발표시각": issue.strftime("%Y-%m-%d %H:%M"),
            "예보시각": forecast.strftime("%Y-%m-%d %H:%M"),
            "격자X": str(BIRYONG_NX),
            "격자Y": str(BIRYONG_NY),
            "기온원본요소": temperature_variable,
            "강수량원본요소": precipitation_variable,
            "강수량누적시간_h": "6" if old_format else "1",
            **{category: "" for category in SHORT_CATEGORIES},
            "하늘상태": SKY_LABELS.get(sky, ""),
            "강수형태": PRECIP_LABELS.get(precip_type, ""),
        }
        row.update({key: raw.get(key, "") for key in HISTORICAL_BASE_VARIABLES})
        row["TMP"] = raw.get(temperature_variable, "")
        row["PCP"] = raw.get(precipitation_variable, "")
        rows.append(row)
    return rows


def download_historical_short_forecast_month(
    period, output_dir: Path, api_key: str, timeout_seconds: int, overwrite: bool
) -> Path | None:
    """매일 05시 발표의 +1~+22시간 3시간 간격 예보를 비룡 값만 누적한다."""
    historical_end = min(period.end, api_available_start() - timedelta(days=1))
    if period.start > historical_end:
        return None
    target_dir = output_dir / SHORT_TERM_FORECAST_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{period.year}_{period.month:02d}.csv"
    source_name = "기상청 API Hub 과거 단기 격자예보"
    existing = [] if overwrite else _read_current_rows(target, source_name)
    completed_days = {row.get("발표시각", "")[:10] for row in existing}
    rows = existing
    current = period.start
    total_days = (historical_end - period.start).days + 1
    while current <= historical_end:
        if current.isoformat() not in completed_days:
            print(
                f"  과거 격자 단기예보 [{(current - period.start).days + 1}/{total_days}] "
                f"{current} 05시 발표 수집 중..."
            )
            rows = merge_forecast_rows(
                rows, _historical_day_rows(current, api_key, timeout_seconds)
            )
            _write_rows(target, rows, SHORT_CATEGORIES)
        current += timedelta(days=1)
    print(f"  과거 단기예보 월 파일 저장 완료: {target} ({len(rows):,}행)")
    return target


def _download_month(
    *, period, output_dir: Path, api_key: str, timeout_seconds: int, overwrite: bool,
    api_url: str, directory_name: str, source_name: str,
    issue_times: tuple[str, ...], categories: tuple[str, ...],
) -> Path | None:
    request_start = max(period.start, api_available_start())
    request_end = min(period.end, date.today())
    if request_start > request_end:
        print(f"  {period.year}-{period.month:02d}: 지점조회 API는 최근 3일만 제공하여 건너뜁니다.")
        return None

    target_dir = output_dir / directory_name
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{period.year}_{period.month:02d}.csv"
    # 단기예보는 같은 월 파일에 과거 격자자료와 최근 지점자료가 함께 들어간다.
    preserve_historical = source_name == "기상청 API Hub 단기예보조회"
    existing_rows = (
        _read_current_rows(target, source_name)
        if preserve_historical or not overwrite
        else []
    )

    all_items: list[dict] = []
    current = request_start
    total_calls = ((request_end - request_start).days + 1) * len(issue_times)
    completed = 0
    while current <= request_end:
        for issue_time in issue_times:
            completed += 1
            if completed == 1 or completed % 24 == 0 or completed == total_calls:
                print(f"  API 발표자료 조회 {completed}/{total_calls}: {current} {issue_time}")
            all_items.extend(_request_items(api_url, current, issue_time, api_key, timeout_seconds))
        current += timedelta(days=1)

    month_prefix = f"{period.year}-{period.month:02d}-"
    incoming_rows = [
        row
        for row in normalize_village_items(all_items, source_name, categories)
        if row["발표시각"].startswith(month_prefix)
    ]
    rows = merge_forecast_rows(existing_rows, incoming_rows)
    if not rows:
        print(f"  {period.year}-{period.month:02d}: API가 반환한 예보 행이 없습니다.")
        return None

    _write_rows(target, rows, categories)
    print(
        f"  월 파일 누적 저장 완료: {target} "
        f"(신규 조회 {len(incoming_rows):,}행, 전체 {len(rows):,}행)"
    )
    return target


def download_short_term_forecast_month(
    period, output_dir: Path, api_key: str, timeout_seconds: int, overwrite: bool
) -> Path | None:
    return _download_month(
        period=period, output_dir=output_dir, api_key=api_key,
        timeout_seconds=timeout_seconds, overwrite=overwrite, api_url=SHORT_API_URL,
        directory_name=SHORT_TERM_FORECAST_DIR,
        source_name="기상청 API Hub 단기예보조회",
        issue_times=SHORT_ISSUE_TIMES, categories=SHORT_CATEGORIES,
    )
