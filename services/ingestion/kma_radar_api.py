"""비룡 지점 레이더 관측과 초단기·단기 강수예보를 10분 Excel로 저장한다."""

from __future__ import annotations

import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import base64
import json
import math
import re
import time
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlencode
from urllib.request import Request, urlopen

from services.runtime_config import setting


RADAR_API_URL = setting("collection", "kmaRadarUrl")
VILLAGE_FORECAST_API_BASE = setting("collection", "kmaVillageUrl")
ULTRA_FORECAST_API_URL = f"{VILLAGE_FORECAST_API_BASE}/getUltraSrtFcst"
SHORT_FORECAST_API_URL = f"{VILLAGE_FORECAST_API_BASE}/getVilageFcst"
RADAR_OBSERVATION_DIR = "radar_observation"
BIRYONG_LAT = 36.490628
BIRYONG_LON = 127.843119
BIRYONG_NX = 74
BIRYONG_NY = 103
OBSERVATION_DELAY_MINUTES = 20
OBSERVATION_INTERVAL_MINUTES = 10
OBSERVATION_LOOKBACK_HOURS = 12
FORECAST_HORIZON_HOURS = 12


@dataclass(frozen=True)
class RadarObservation:
    requested_at: datetime
    observed_at: datetime | None
    intensity_mm_h: float | None


@dataclass(frozen=True)
class HourlyForecast:
    source: str
    issue_at: datetime
    forecast_at: datetime
    category: str
    raw_value: str
    amount_mm: float | None
    interpretation: str


@dataclass(frozen=True)
class TenMinuteForecast:
    forecast_at: datetime
    lead_minutes: int
    amount_mm: float | None
    source: str
    hourly_forecast_at: datetime | None
    hourly_amount_mm: float | None
    issue_at: datetime | None
    allocation_method: str
    status: str


def floor_to_ten_minutes(value: datetime) -> datetime:
    """초·마이크로초를 버리고 직전 10분 시각으로 내린다."""
    return value.replace(minute=(value.minute // 10) * 10, second=0, microsecond=0)


def observation_times(now: datetime | None = None) -> list[datetime]:
    """자료 지연을 고려한 최근 12시간의 10분 관측시각 73개를 만든다."""
    latest = floor_to_ten_minutes(now or datetime.now()) - timedelta(
        minutes=OBSERVATION_DELAY_MINUTES
    )
    count = OBSERVATION_LOOKBACK_HOURS * 60 // OBSERVATION_INTERVAL_MINUTES
    return [
        latest - timedelta(minutes=offset * OBSERVATION_INTERVAL_MINUTES)
        for offset in range(count, -1, -1)
    ]


def forecast_times(anchor: datetime) -> list[datetime]:
    """관측 기준시각 다음 10분부터 12시간까지 72개 예측시각을 만든다."""
    count = FORECAST_HORIZON_HOURS * 60 // OBSERVATION_INTERVAL_MINUTES
    return [
        anchor + timedelta(minutes=offset * OBSERVATION_INTERVAL_MINUTES)
        for offset in range(1, count + 1)
    ]


def _items_from_response(payload: dict, label: str) -> list[dict]:
    response_data = payload.get("response", {})
    header = response_data.get("header", {})
    code = str(header.get("resultCode", ""))
    if code in {"0", "00"}:
        items = response_data.get("body", {}).get("items", {}) or {}
        rows = items.get("item", []) if isinstance(items, dict) else []
        if isinstance(rows, dict):
            return [rows]
        return rows if isinstance(rows, list) else []
    if code in {"03", "3"}:
        return []
    raise RuntimeError(
        f"{label} API 오류 {code}: {header.get('resultMsg', '알 수 없는 오류')}"
    )


def _request_forecast_items(
    url: str,
    issue_at: datetime,
    service_key: str,
    timeout_seconds: int,
    label: str,
) -> list[dict]:
    params = {
        "serviceKey": unquote(service_key.strip()),
        "pageNo": "1",
        "numOfRows": "2000",
        "dataType": "JSON",
        "base_date": issue_at.strftime("%Y%m%d"),
        "base_time": issue_at.strftime("%H%M"),
        "nx": str(BIRYONG_NX),
        "ny": str(BIRYONG_NY),
    }
    request = Request(
        f"{url}?{urlencode(params)}", headers={"User-Agent": "Mozilla/5.0"}
    )
    timeout = timeout_seconds if timeout_seconds > 0 else 120
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=max(timeout, 30)) as response:
                payload = json.loads(response.read().decode("utf-8"))
            return _items_from_response(payload, label)
        except HTTPError as exc:
            last_error = exc
            if exc.code in {401, 403}:
                raise RuntimeError(
                    f"공공데이터포털 인증키 또는 {label} 이용 권한을 확인하세요."
                ) from exc
            if exc.code not in {429, 500, 502, 503, 504}:
                raise RuntimeError(f"{label} API 요청 실패: HTTP {exc.code}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{label} API 연결에 세 차례 실패했습니다: {last_error}")


def _latest_ultra_issue(reference: datetime) -> datetime:
    """매시 45분 이후에는 그 시각 30분 발표, 그 전에는 직전 발표를 선택한다."""
    hour = reference.replace(minute=30, second=0, microsecond=0)
    return hour if reference.minute >= 45 else hour - timedelta(hours=1)


def _latest_short_issue(reference: datetime) -> datetime:
    """발표 후 약 10분의 공개 지연을 고려해 가장 최근 단기예보 발표를 고른다."""
    available = reference - timedelta(minutes=10)
    for hour in reversed((2, 5, 8, 11, 14, 17, 20, 23)):
        candidate = available.replace(hour=hour, minute=0, second=0, microsecond=0)
        if candidate <= available:
            return candidate
    previous = available - timedelta(days=1)
    return previous.replace(hour=23, minute=0, second=0, microsecond=0)


def parse_precipitation_amount(raw_value: str) -> tuple[float | None, str]:
    """기상청 수치·구간형 강수량 표현을 계산 가능한 대표값으로 바꾼다."""
    text = str(raw_value).strip().replace(" ", "")
    if not text:
        return None, "빈 값"
    if text in {"강수없음", "없음", "0", "0.0", "0mm", "0.0mm"}:
        return 0.0, "정량값"
    numbers = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", text)]
    if not numbers:
        return None, "해석 불가"
    if "미만" in text:
        return numbers[0] / 2, "미만 구간의 중간값"
    if "~" in text or "∼" in text:
        return sum(numbers[:2]) / 2, "범위의 중간값"
    if "이상" in text:
        return numbers[0], "이상 구간의 하한값"
    return numbers[0], "정량값"


def normalize_forecast_items(
    items: list[dict], source: str, category: str
) -> list[HourlyForecast]:
    forecasts: list[HourlyForecast] = []
    for item in items:
        if str(item.get("category", "")) != category:
            continue
        try:
            issue_at = datetime.strptime(
                f"{item['baseDate']}{str(item['baseTime']).zfill(4)}", "%Y%m%d%H%M"
            )
            forecast_at = datetime.strptime(
                f"{item['fcstDate']}{str(item['fcstTime']).zfill(4)}", "%Y%m%d%H%M"
            )
        except (KeyError, ValueError):
            continue
        raw_value = str(item.get("fcstValue", ""))
        amount, interpretation = parse_precipitation_amount(raw_value)
        forecasts.append(
            HourlyForecast(
                source, issue_at, forecast_at, category, raw_value,
                amount, interpretation,
            )
        )
    return sorted(forecasts, key=lambda row: row.forecast_at)


def _request_latest_forecast(
    *, url: str, first_issue: datetime, step_hours: int, attempts: int,
    service_key: str, timeout_seconds: int, label: str, source: str, category: str,
) -> list[HourlyForecast]:
    for offset in range(attempts):
        issue = first_issue - timedelta(hours=step_hours * offset)
        items = _request_forecast_items(url, issue, service_key, timeout_seconds, label)
        rows = normalize_forecast_items(items, source, category)
        if rows:
            return rows
    return []


def fetch_hourly_forecasts(
    reference: datetime, service_key: str, timeout_seconds: int
) -> tuple[list[HourlyForecast], list[str]]:
    """0~6시간 초단기 RN1과 6~12시간 단기 PCP를 조회한다."""
    rows: list[HourlyForecast] = []
    errors: list[str] = []
    try:
        ultra_rows = _request_latest_forecast(
            url=ULTRA_FORECAST_API_URL,
            first_issue=_latest_ultra_issue(reference),
            step_hours=1,
            attempts=3,
            service_key=service_key,
            timeout_seconds=timeout_seconds,
            label="초단기예보",
            source="기상청 초단기예보",
            category="RN1",
        )
        rows.extend(ultra_rows)
        if not ultra_rows:
            errors.append("초단기예보 RN1 자료 없음")
    except RuntimeError as exc:
        errors.append(str(exc))
    try:
        first_issue = _latest_short_issue(reference)
        candidates = [first_issue]
        for _ in range(2):
            candidates.append(_latest_short_issue(candidates[-1] - timedelta(minutes=1)))
        short_rows: list[HourlyForecast] = []
        for issue in candidates:
            items = _request_forecast_items(
                SHORT_FORECAST_API_URL, issue, service_key, timeout_seconds, "단기예보"
            )
            short_rows = normalize_forecast_items(
                items, "기상청 단기예보", "PCP"
            )
            if short_rows:
                break
        rows.extend(short_rows)
        if not short_rows:
            errors.append("단기예보 PCP 자료 없음")
    except RuntimeError as exc:
        errors.append(str(exc))
    return sorted(rows, key=lambda row: (row.forecast_at, row.source)), errors


def _radar_allocation_weights(
    observations: list[RadarObservation],
) -> tuple[list[float], str]:
    recent = observations[-6:]
    valid_count = sum(row.intensity_mm_h is not None for row in recent)
    amounts = [
        max(row.intensity_mm_h or 0.0, 0.0) / 6 for row in recent
    ]
    total = sum(amounts)
    if len(amounts) < 6 or valid_count < 3 or total <= 0:
        return [1 / 6] * 6, "균등배분(최근 레이더 강우 또는 유효자료 부족)"
    radar_weights = [amount / total for amount in amounts]
    return [0.5 / 6 + 0.5 * weight for weight in radar_weights], "레이더형상 50%+균등 50%"


def _forecast_hour_for_interval(when: datetime) -> datetime:
    if when.minute == 0 and when.second == 0:
        return when
    return when.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def build_ten_minute_forecast(
    anchor: datetime,
    observations: list[RadarObservation],
    hourly_forecasts: list[HourlyForecast],
) -> list[TenMinuteForecast]:
    """시간당 공식 예보량을 10분 간격으로 보존적으로 배분한다."""
    weights, method = _radar_allocation_weights(observations)
    by_source = {
        (row.source, row.forecast_at): row for row in hourly_forecasts
    }
    result: list[TenMinuteForecast] = []
    ultra_end = anchor + timedelta(hours=6)
    for when in forecast_times(anchor):
        hourly_at = _forecast_hour_for_interval(when)
        preferred = "기상청 초단기예보" if when <= ultra_end else "기상청 단기예보"
        fallback = "기상청 단기예보" if preferred == "기상청 초단기예보" else ""
        forecast = by_source.get((preferred, hourly_at))
        used_fallback = False
        if forecast is None and fallback:
            forecast = by_source.get((fallback, hourly_at))
            used_fallback = forecast is not None
        lead = int((when - anchor).total_seconds() // 60)
        if forecast is None or forecast.amount_mm is None:
            result.append(
                TenMinuteForecast(
                    when, lead, None, preferred, hourly_at, None, None,
                    method, "해당 시각 예보값 없음",
                )
            )
            continue
        slot = 5 if when.minute == 0 else when.minute // 10 - 1
        status = forecast.interpretation
        if used_fallback:
            status += " / 초단기 누락으로 단기예보 사용"
        result.append(
            TenMinuteForecast(
                when,
                lead,
                forecast.amount_mm * weights[slot],
                forecast.source,
                forecast.forecast_at,
                forecast.amount_mm,
                forecast.issue_at,
                method,
                status,
            )
        )
    return result


def _decode_grid(encoded: str) -> list[list[float | None]]:
    """BASE64+zlib 자료를 숫자 격자로 복원한다."""
    decoded = zlib.decompress(base64.b64decode(encoded)).decode("ascii")
    grid: list[list[float | None]] = []
    for line in decoded.replace("\r\n", "\n").splitlines():
        if not line.strip():
            continue
        row: list[float | None] = []
        for value in line.split(","):
            text = value.strip()
            if not text:
                continue
            number = float(text)
            row.append(None if number in {-128.0, -127.0, -9999.0} else number)
        if row:
            grid.append(row)
    return grid


def _lcc_xy(latitude: float, longitude: float) -> tuple[float, float]:
    """기상청 레이더 LCC 좌표계의 WGS84 위경도를 미터 좌표로 변환한다."""
    semi_major = 6_378_137.0
    flattening = 1 / 298.257223563
    eccentricity = math.sqrt(flattening * (2 - flattening))
    phi = math.radians(latitude)
    lam = math.radians(longitude)
    phi1 = math.radians(30)
    phi2 = math.radians(60)
    phi0 = math.radians(38)
    lam0 = math.radians(126)

    def m(value: float) -> float:
        return math.cos(value) / math.sqrt(
            1 - eccentricity**2 * math.sin(value) ** 2
        )

    def t(value: float) -> float:
        ratio = (1 - eccentricity * math.sin(value)) / (
            1 + eccentricity * math.sin(value)
        )
        return math.tan(math.pi / 4 - value / 2) / ratio ** (eccentricity / 2)

    cone = (math.log(m(phi1)) - math.log(m(phi2))) / (
        math.log(t(phi1)) - math.log(t(phi2))
    )
    scale = m(phi1) / (cone * t(phi1) ** cone)
    radius = semi_major * scale * t(phi) ** cone
    origin_radius = semi_major * scale * t(phi0) ** cone
    theta = cone * (lam - lam0)
    return (
        radius * math.sin(theta),
        origin_radius - radius * math.cos(theta),
    )


def _target_grid_index(
    start_lat: float,
    start_lon: float,
    grid_km: float,
    target_lat: float = BIRYONG_LAT,
    target_lon: float = BIRYONG_LON,
) -> tuple[int, int]:
    """남서쪽 시작점에서 북동방향으로 배열된 LCC 격자의 비룡 위치를 구한다."""
    start_x, start_y = _lcc_xy(start_lat, start_lon)
    target_x, target_y = _lcc_xy(target_lat, target_lon)
    grid_metres = grid_km * 1_000
    return (
        round((target_x - start_x) / grid_metres),
        round((target_y - start_y) / grid_metres),
    )


def extract_biryong_intensity(item: dict) -> float | None:
    """전국 강수량 격자에서 비룡에 해당하는 mm/h 값을 추출한다."""
    grid = _decode_grid(str(item["cappiCompressData"]))
    x, y = _target_grid_index(
        float(item["lat"]),
        float(item["lon"]),
        float(item["gridKm"]),
    )
    if y < 0 or y >= len(grid) or x < 0 or x >= len(grid[y]):
        raise RuntimeError(
            f"비룡 좌표가 레이더 격자 범위를 벗어났습니다: x={x}, y={y}"
        )
    value = grid[y][x]
    return value if value is None or value >= 0 else None


def _request_item(
    when: datetime, service_key: str, timeout_seconds: int
) -> dict | None:
    params = {
        "serviceKey": unquote(service_key.strip()),
        "pageNo": "1",
        "numOfRows": "10",
        "dataType": "JSON",
        "qcType": "NQC",
        "compType": "W",
        "dateTime": when.strftime("%Y%m%d%H%M"),
    }
    request = Request(
        f"{RADAR_API_URL}?{urlencode(params)}",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    timeout = timeout_seconds if timeout_seconds > 0 else 120
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=max(timeout, 30)) as response:
                payload = json.loads(response.read().decode("utf-8"))
            response_data = payload.get("response", {})
            header = response_data.get("header", {})
            code = str(header.get("resultCode", ""))
            if code in {"0", "00"}:
                items = response_data.get("body", {}).get("items", {}) or {}
                item = items.get("item", []) if isinstance(items, dict) else []
                if isinstance(item, list):
                    return item[0] if item else None
                return item if isinstance(item, dict) else None
            if code in {"03", "3"}:
                return None
            raise RuntimeError(
                f"레이더 API 오류 {code}: {header.get('resultMsg', '알 수 없는 오류')}"
            )
        except HTTPError as exc:
            last_error = exc
            if exc.code in {401, 403}:
                raise RuntimeError(
                    "공공데이터포털 인증키 또는 레이더관측자료 이용 권한을 확인하세요."
                ) from exc
            if exc.code not in {429, 500, 502, 503, 504}:
                raise RuntimeError(f"레이더 API 요청 실패: HTTP {exc.code}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError, zlib.error) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"레이더 API 연결에 세 차례 실패했습니다: {last_error}")


def fetch_observation(
    when: datetime, service_key: str, timeout_seconds: int
) -> RadarObservation:
    item = _request_item(when, service_key, timeout_seconds)
    if not item:
        return RadarObservation(when, None, None)
    observed_text = str(item.get("dateTime", ""))
    observed_at = (
        datetime.strptime(observed_text, "%Y%m%d%H%M") if observed_text else None
    )
    return RadarObservation(
        requested_at=when,
        observed_at=observed_at,
        intensity_mm_h=extract_biryong_intensity(item),
    )


def _write_workbook(
    target: Path,
    observations: list[RadarObservation],
    anchor: datetime,
    hourly_forecasts: list[HourlyForecast] | None = None,
    forecast_errors: list[str] | None = None,
) -> None:
    try:
        import xlwt
    except ImportError as exc:
        raise RuntimeError(
            "Excel 저장용 xlwt가 없습니다. requirements.txt를 다시 설치하세요."
        ) from exc

    workbook = xlwt.Workbook(encoding="utf-8")
    title_style = xlwt.easyxf(
        "font: bold on, height 320, colour white; "
        "pattern: pattern solid, fore_colour dark_blue; align: vert centre;"
    )
    header_style = xlwt.easyxf(
        "font: bold on, colour white; pattern: pattern solid, fore_colour teal; "
        "align: horiz center, vert centre; borders: bottom thin;"
    )
    note_style = xlwt.easyxf("font: colour dark_red; align: wrap on;")
    date_style = xlwt.easyxf(num_format_str="yyyy-mm-dd hh:mm")
    number_style = xlwt.easyxf(num_format_str="0.00")
    hourly_forecasts = hourly_forecasts or []
    forecast_errors = forecast_errors or []
    ten_minute_rows = build_ten_minute_forecast(
        anchor, observations, hourly_forecasts
    )

    forecast_sheet = workbook.add_sheet("12시간예측")
    forecast_sheet.write_merge(0, 0, 0, 9, "비룡저수지 향후 12시간 강우량", title_style)
    forecast_sheet.write(
        1,
        0,
        "0~6시간은 초단기예보 RN1, 6~12시간은 단기예보 PCP를 사용합니다. "
        "10분값은 공식 1시간 예보량을 최근 레이더 형상과 균등분포로 배분한 추정값입니다.",
        note_style,
    )
    forecast_sheet.write(2, 0, "예측 기준시각")
    forecast_sheet.write(2, 1, anchor, date_style)
    forecast_sheet.write(3, 0, "자료원")
    forecast_sheet.write(
        3,
        1,
        "기상청 레이더관측자료 + 초단기예보 + 단기예보",
    )
    forecast_sheet.write(4, 0, "조회 상태")
    status_text = "정상" if not forecast_errors else " / ".join(forecast_errors)
    if forecast_errors:
        forecast_sheet.write(4, 1, status_text, note_style)
    else:
        forecast_sheet.write(4, 1, status_text)
    forecast_headers = (
        "예측시각",
        "선행시간(분)",
        "10분 예상강우량(mm)",
        "누적 예상강우량(mm)",
        "사용 자료원",
        "공식 예보시각",
        "공식 1시간 예상강수량(mm)",
        "발표시각",
        "10분 배분방법",
        "상태",
    )
    for column, label in enumerate(forecast_headers):
        forecast_sheet.write(5, column, label, header_style)
    for index, row in enumerate(ten_minute_rows, start=6):
        excel_row = index + 1
        forecast_sheet.write(index, 0, row.forecast_at, date_style)
        forecast_sheet.write(index, 1, row.lead_minutes)
        if row.amount_mm is not None:
            forecast_sheet.write(index, 2, row.amount_mm, number_style)
        forecast_sheet.write(
            index,
            3,
            xlwt.Formula(f'IF(ISNUMBER(C{excel_row}),SUM($C$7:C{excel_row}),"")'),
            number_style,
        )
        forecast_sheet.write(index, 4, row.source)
        if row.hourly_forecast_at is not None:
            forecast_sheet.write(index, 5, row.hourly_forecast_at, date_style)
        if row.hourly_amount_mm is not None:
            forecast_sheet.write(index, 6, row.hourly_amount_mm, number_style)
        if row.issue_at is not None:
            forecast_sheet.write(index, 7, row.issue_at, date_style)
        forecast_sheet.write(index, 8, row.allocation_method)
        forecast_sheet.write(index, 9, row.status)
    forecast_sheet.set_panes_frozen(True)
    forecast_sheet.set_horz_split_pos(6)
    for column, width in enumerate((20, 14, 22, 22, 20, 20, 26, 20, 27, 34)):
        forecast_sheet.col(column).width = width * 256

    source_sheet = workbook.add_sheet("예보원자료")
    source_sheet.write_merge(0, 0, 0, 6, "기상청 강수예보 원자료", title_style)
    source_sheet.write(
        1, 0, "출처: https://www.data.go.kr/data/15084084/openapi.do"
    )
    source_headers = (
        "자료원", "발표시각", "예보시각", "요소", "원본값",
        "계산용 1시간 강수량(mm)", "원본값 해석",
    )
    for column, label in enumerate(source_headers):
        source_sheet.write(3, column, label, header_style)
    for row_index, row in enumerate(hourly_forecasts, start=4):
        source_sheet.write(row_index, 0, row.source)
        source_sheet.write(row_index, 1, row.issue_at, date_style)
        source_sheet.write(row_index, 2, row.forecast_at, date_style)
        source_sheet.write(row_index, 3, row.category)
        source_sheet.write(row_index, 4, row.raw_value)
        if row.amount_mm is not None:
            source_sheet.write(row_index, 5, row.amount_mm, number_style)
        source_sheet.write(row_index, 6, row.interpretation)
    source_sheet.set_panes_frozen(True)
    source_sheet.set_horz_split_pos(4)
    for column, width in enumerate((22, 20, 20, 12, 18, 28, 24)):
        source_sheet.col(column).width = width * 256

    observation_sheet = workbook.add_sheet("레이더관측")
    observation_sheet.write_merge(0, 0, 0, 5, "비룡저수지 최근 12시간 레이더 관측", title_style)
    observation_sheet.write(
        1,
        0,
        "출처: https://www.data.go.kr/data/15057166/openapi.do",
    )
    observation_headers = (
        "요청시각",
        "실제 관측시각",
        "강우강도(mm/h)",
        "10분 환산 강우량(mm)",
        "위도",
        "경도",
    )
    for column, label in enumerate(observation_headers):
        observation_sheet.write(3, column, label, header_style)
    for row_index, observation in enumerate(observations, start=4):
        observation_sheet.write(row_index, 0, observation.requested_at, date_style)
        if observation.observed_at is not None:
            observation_sheet.write(row_index, 1, observation.observed_at, date_style)
        if observation.intensity_mm_h is not None:
            observation_sheet.write(
                row_index, 2, observation.intensity_mm_h, number_style
            )
            observation_sheet.write(
                row_index,
                3,
                observation.intensity_mm_h / 6,
                number_style,
            )
        observation_sheet.write(row_index, 4, BIRYONG_LAT)
        observation_sheet.write(row_index, 5, BIRYONG_LON)
    observation_sheet.set_panes_frozen(True)
    observation_sheet.set_horz_split_pos(4)
    for column, width in enumerate((20, 20, 18, 23, 13, 13)):
        observation_sheet.col(column).width = width * 256

    workbook.save(str(target))


def download_radar_12h_workbook(
    output_dir: Path,
    service_key: str,
    timeout_seconds: int,
    overwrite: bool,
    now: datetime | None = None,
) -> Path:
    """최근 12시간 관측과 향후 12시간 10분 강우예측을 XLS로 저장한다."""
    reference = now or datetime.now()
    times = observation_times(reference)
    anchor = floor_to_ten_minutes(reference)
    target_dir = output_dir / RADAR_OBSERVATION_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"biryong_radar_12h_{anchor:%Y%m%d_%H%M}.xls"
    if target.is_file() and not overwrite:
        print(f"  기존 레이더 Excel을 건너뜁니다: {target.name}")
        return target

    observations = []
    for index, when in enumerate(times, start=1):
        if index == 1 or index % 12 == 0 or index == len(times):
            print(f"  레이더 관측 조회 {index}/{len(times)}: {when:%Y-%m-%d %H:%M}")
        observations.append(fetch_observation(when, service_key, timeout_seconds))
    print("  기상청 초단기·단기 강수예보 조회 중...")
    hourly_forecasts, forecast_errors = fetch_hourly_forecasts(
        reference, service_key, timeout_seconds
    )
    for error in forecast_errors:
        print(f"  예보 조회 경고: {error}")
    _write_workbook(
        target, observations, anchor, hourly_forecasts, forecast_errors
    )
    available = sum(item.intensity_mm_h is not None for item in observations)
    predicted = sum(row.amount_mm is not None for row in hourly_forecasts)
    print(
        f"  레이더 관측·12시간 강우예측 저장 완료: {target} "
        f"(관측값 {available}/{len(observations)}개, 시간예보 {predicted}개)"
    )
    return target
