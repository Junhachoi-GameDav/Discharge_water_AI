"""관측 자료를 10분 단위 모델 학습용 월 CSV로 결합한다.

원본 WRMS/금강홍수통제소 파일은 수정하지 않는다. 실제 예보가 없는 기간에
예보값을 꾸며 넣지 않고, 과거 시점까지 알 수 있는 입력 변수와 이후 관측값으로
계산한 학습 목표를 명확히 구분해 저장한다.
"""

from __future__ import annotations

import csv
import os
import tempfile
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import date, datetime, timedelta
from pathlib import Path

from data_normalizer import parse_datetime


PROCESSED_TRAINING_DIR = "processed_training"
from services.runtime_config import training_directory
DAILY_SUMMARY_NAME = "daily_summary.csv"
EVENT_DAYS_NAME = "event_days.csv"
LOOKBACK = timedelta(hours=72)
TEN_MINUTES = timedelta(minutes=10)

WRMS_COLUMNS = {
    "저수량(㎥)": 5,
    "저수위(EL.m)": 6,
    "저수율(%)": 7,
    "전압(V)": 8,
    "여수토 방류량(m3)": 10,
    "여수토(수문) 방류량(m3)": 11,
    "사이펀 방류량(m3)": 12,
    "취수공 방류량(m3)": 13,
    "전체 방류량(m3)": 14,
}
RESERVOIR_FIELDS = ("저수량(㎥)", "저수위(EL.m)", "저수율(%)")
DISCHARGE_FIELDS = tuple(name for name in WRMS_COLUMNS if "방류량" in name)
EMERGENCY_DISCHARGE_FIELDS = DISCHARGE_FIELDS[:3]
RAIN_WINDOWS = (1, 3, 6, 12, 24, 72)
LEVEL_TARGET_HOURS = (1, 6, 12, 24)
EVENT_TARGET_HOURS = (6, 12, 24)


def _number(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _previous_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _source_month_paths(root: Path, period, subdirectory: str, suffix: str) -> list[Path]:
    previous_year, previous_month = _previous_month(period.year, period.month)
    next_year, next_month = _next_month(period.year, period.month)
    candidates = (
        root / subdirectory / f"{previous_year}_{previous_month:02d}{suffix}",
        root / subdirectory / f"{period.year}_{period.month:02d}{suffix}",
        root / subdirectory / f"{next_year}_{next_month:02d}{suffix}",
    )
    return [path for path in candidates if path.is_file()]


def _read_wrms(paths: list[Path], earliest: datetime, latest: datetime) -> dict[datetime, dict]:
    import xlrd

    records: dict[datetime, dict] = {}
    for path in paths:
        workbook = xlrd.open_workbook(path, on_demand=True)
        try:
            sheet = workbook.sheet_by_index(0)
            for row_index in range(1, sheet.nrows):
                row = sheet.row_values(row_index)
                if len(row) < 15:
                    continue
                observed_at = parse_datetime(row[4])
                if observed_at is None or not earliest <= observed_at <= latest:
                    continue
                records[observed_at] = {
                    name: _number(row[index]) for name, index in WRMS_COLUMNS.items()
                }
        finally:
            workbook.release_resources()
    return records


def _read_rain(paths: list[Path], earliest: datetime, latest: datetime) -> dict[datetime, dict]:
    records: dict[datetime, dict] = {}
    for path in paths:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                observed_at = parse_datetime(row.get("일시", ""))
                if observed_at is not None and earliest <= observed_at <= latest:
                    primary = _number(row.get("10분강수량(mm)"))
                    basin = _number(row.get("유역대표강우_근사(mm)"))
                    records[observed_at] = {
                        "basin": basin if basin is not None else primary,
                        "primary": primary,
                        "median": _number(row.get("유역강우_중앙값(mm)")),
                        "maximum": _number(row.get("유역강우_최대(mm)")),
                        "available": _number(row.get("유역강우_가용지점수")),
                        "total": _number(row.get("유역강우_전체지점수")),
                    }
    return records


def _read_hydrology(paths: list[Path], earliest: datetime, latest: datetime) -> dict[datetime, dict]:
    records: dict[datetime, dict] = {}
    for path in paths:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                observed_at = parse_datetime(row.get("일시", ""))
                if observed_at is not None and earliest <= observed_at <= latest:
                    records[observed_at] = {
                        "level": _number(row.get("수위(m)")),
                        "flow": _number(row.get("유량(m3/s)")),
                        "elevation": _number(row.get("해발수위(EL.m)")),
                    }
    return records


def _read_historical_forecasts(
    paths: list[Path], earliest: datetime, latest: datetime
) -> dict[datetime, dict]:
    records: dict[datetime, dict] = {}
    for path in paths:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                anchor = parse_datetime(row.get("기준시각", ""))
                if anchor is None or not earliest <= anchor <= latest:
                    continue
                records[anchor] = {
                    "available": _number(row.get("당시예보_자료가용")),
                    "issue_at": row.get("당시예보_발표시각", ""),
                    "age_minutes": _number(row.get("당시예보_발표후경과(분)")),
                    "element": row.get("당시예보_강수량원본요소", ""),
                    "basis_hours": _number(row.get("당시예보_원본누적시간(h)")),
                    "rain_0_6": _number(
                        row.get("당시예보_향후0_6시간_예상강수량(mm)")
                    ),
                    "rain_6_12": _number(
                        row.get("당시예보_향후6_12시간_예상강수량(mm)")
                    ),
                    "rain_12": _number(
                        row.get("당시예보_향후12시간_예상강수량(mm)")
                    ),
                    "coverage_12": _number(
                        row.get("당시예보_피복시간_향후12시간(h)")
                    ),
                    "method": row.get("당시예보_10분변환방법", ""),
                }
    return records


def _csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file() or path.stat().st_size == 0:
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _read_warning_events(root: Path, earliest: datetime, latest: datetime) -> list[tuple[datetime, str]]:
    events: dict[tuple[datetime, str], None] = {}
    warning_dir = root / "weather_warning"
    if not warning_dir.is_dir():
        return []
    for path in warning_dir.glob("*.csv"):
        for row in _csv_rows(path):
            issued_at = parse_datetime(row.get("발표시간", ""))
            text = " ".join(str(value) for value in row.values())
            if issued_at is None or not earliest <= issued_at <= latest:
                continue
            if "보은" not in text and "충청북도" not in text:
                continue
            events[(issued_at, text)] = None
    return sorted(events)


def _read_typhoon_intervals(root: Path) -> list[tuple[datetime, datetime, str]]:
    intervals: dict[tuple[datetime, datetime, str], None] = {}
    typhoon_dir = root / "typhoon_forecast"
    if not typhoon_dir.is_dir():
        return []
    for path in typhoon_dir.glob("*.csv"):
        for row in _csv_rows(path):
            started = parse_datetime(str(row.get("발생", "")).replace(".", "-").strip())
            ended = parse_datetime(str(row.get("소멸", "")).replace(".", "-").strip())
            if started is None:
                continue
            ended = ended or started + timedelta(days=14)
            influence = str(row.get("영향도", ""))
            intervals[(started, ended, influence)] = None
    return sorted(intervals)


def _read_typhoon_details(root: Path) -> tuple[list[datetime], dict[datetime, dict]]:
    records = {}
    detail_dir = root / "typhoon_detail"
    if not detail_dir.is_dir():
        return [], records
    for path in detail_dir.glob("*.csv"):
        for row in _csv_rows(path):
            issued_at = parse_datetime(row.get("분석시각(KST)", ""))
            if issued_at is not None:
                records[issued_at] = row
    return sorted(records), records


def discharge_change(previous: float | None, current: float | None) -> float | None:
    """연속한 두 시각의 방류량 변화량을 반환한다."""
    if previous is None or current is None:
        return None
    return current - previous


def _interpolate_short_gaps(
    timestamps: list[datetime], values: list[float | None], max_gap: int = 6
) -> tuple[list[float | None], list[int]]:
    filled = list(values)
    flags = [0] * len(values)
    index = 0
    while index < len(values):
        if values[index] is not None:
            index += 1
            continue
        start = index
        while index < len(values) and values[index] is None:
            index += 1
        end = index
        missing_count = end - start
        if start == 0 or end == len(values) or missing_count > max_gap:
            continue
        if timestamps[end] - timestamps[start - 1] != TEN_MINUTES * (missing_count + 1):
            continue
        left, right = values[start - 1], values[end]
        if left is None or right is None:
            continue
        for offset in range(1, missing_count + 1):
            filled[start + offset - 1] = left + (right - left) * offset / (missing_count + 1)
            flags[start + offset - 1] = 1
    return filled, flags


def _rolling_rain(
    timestamps: list[datetime], rain: list[float | None], hours: int
) -> list[float | None]:
    window: deque[tuple[datetime, float | None]] = deque()
    total = 0.0
    missing = 0
    result: list[float | None] = []
    for observed_at, value in zip(timestamps, rain):
        window.append((observed_at, value))
        if value is None:
            missing += 1
        else:
            total += value
        lower = observed_at - timedelta(hours=hours)
        while window and window[0][0] <= lower:
            _, old = window.popleft()
            if old is None:
                missing -= 1
            else:
                total -= old
        expected = hours * 6
        result.append(total if len(window) == expected and missing == 0 else None)
    return result


def _rolling_mean(
    timestamps: list[datetime], values: list[float | None], hours: int
) -> list[float | None]:
    totals = _rolling_rain(timestamps, values, hours)
    count = hours * 6
    return [value / count if value is not None else None for value in totals]


def _antecedent_precipitation_index(
    values: list[float | None], decay: float = 0.98
) -> list[float | None]:
    """과거 강우만 사용한 선행강우지수를 계산한다."""
    result = []
    state = 0.0
    valid_run = 0
    for value in values:
        if value is None:
            result.append(None)
            valid_run = 0
            continue
        if valid_run == 0:
            state = value
        else:
            state = value + decay * state
        valid_run += 1
        result.append(state)
    return result


def _release_recency_features(flags: list[int], missing: list[int]) -> tuple[list, list, list]:
    recent_6h, recent_24h = [], []
    current_duration = []
    run = 0
    for index, flag in enumerate(flags):
        run = run + 10 if flag and not missing[index] else 0
        current_duration.append(run if not missing[index] else None)
        for steps, target in ((36, recent_6h), (144, recent_24h)):
            start = max(0, index - steps + 1)
            window_flags = flags[start:index + 1]
            window_missing = missing[start:index + 1]
            target.append(
                None if any(window_missing) or len(window_flags) < steps
                else sum(window_flags) / len(window_flags)
            )
    return recent_6h, recent_24h, current_duration


def _future_release_stats(
    values: list[float | None], flags: list[int], missing: list[int], index: int, hours: int
) -> tuple[float | None, int | None, int | None]:
    """향후 방류의 최대 표시값, 최초 시작까지 분, 가동 분을 학습목표로 만든다."""
    end = index + hours * 6
    if end >= len(values) or any(missing[index + 1:end + 1]):
        return None, None, None
    future_flags = flags[index + 1:end + 1]
    active_values = [
        value for value, flag in zip(values[index + 1:end + 1], future_flags)
        if flag and value is not None
    ]
    if not any(future_flags):
        return 0.0, -1, 0
    first = next(position for position, flag in enumerate(future_flags, start=1) if flag)
    return max(active_values) if active_values else None, first * 10, sum(future_flags) * 10


def _future_sum(
    timestamps: list[datetime], values: list[float | None], hours: int
) -> list[float | None]:
    by_time = dict(zip(timestamps, values))
    result = []
    steps = hours * 6
    for observed_at in timestamps:
        future = [by_time.get(observed_at + TEN_MINUTES * step) for step in range(1, steps + 1)]
        result.append(sum(future) if all(value is not None for value in future) else None)
    return result


def _write_csv(target: Path, rows: list[dict], fieldnames: list[str]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8-sig", newline="", delete=False, dir=target.parent, suffix=".tmp"
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        temporary = Path(stream.name)
    os.replace(temporary, target)


def _format(value):
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return value


def _processed_is_current(target: Path, dependencies: list[Path]) -> bool:
    if not target.is_file() or target.stat().st_size == 0:
        return False
    with target.open("r", encoding="utf-8-sig", newline="") as stream:
        header = next(csv.reader(stream), [])
    required = {
        "유역대표강우_근사_10분(mm)",
        "선행강우지수",
        "역산순유입량_10분(m3/s)",
        "학습목표_향후12시간_방류최초까지(분)",
        "미래방류추정_향후12시간_경험확률",
        "학습목표_향후12시간_저수위(m)",
        "당시예보_향후12시간_예상강수량(mm)",
    }
    if not required.issubset(header):
        return False
    target_time = target.stat().st_mtime
    return all(not path.is_file() or path.stat().st_mtime <= target_time for path in dependencies)


def build_processed_month(period, output_dir: Path, overwrite: bool = False, *, require_current_rain: bool = True) -> Path | None:
    """한 달의 관측·이벤트 자료와 미래 학습 목표를 월 CSV로 만든다."""
    target = training_directory(output_dir) / f"{period.year}_{period.month:02d}.csv"
    wrms_paths = _source_month_paths(output_dir, period, "", ".xls")
    rain_paths = _source_month_paths(output_dir, period, "geumriver", ".csv")
    hydrology_paths = _source_month_paths(output_dir, period, "basin_hydrology", ".csv")
    historical_forecast_paths = _source_month_paths(
        output_dir, period, "historical_forecast_12h", ".csv"
    )
    current_wrms = output_dir / f"{period.year}_{period.month:02d}.xls"
    current_rain = output_dir / "geumriver" / f"{period.year}_{period.month:02d}.csv"
    if not current_wrms.is_file() or (require_current_rain and not current_rain.is_file()):
        print(
            f"  {period.year}-{period.month:02d}: WRMS 또는 금강홍수통제소 파일이 없어 "
            "학습자료를 건너뜁니다."
        )
        return None
    event_paths = [
        output_dir / directory / f"{period.year}_{period.month:02d}.csv"
        for directory in ("weather_warning", "typhoon_forecast")
    ]
    event_paths.extend(_source_month_paths(output_dir, period, "typhoon_detail", ".csv"))
    if not overwrite and _processed_is_current(
        target,
        wrms_paths + rain_paths + hydrology_paths + historical_forecast_paths + event_paths,
    ):
        print(f"  최신 학습자료가 이미 있어 건너뜀: {target}")
        return target

    month_start = datetime.combine(period.start, datetime.min.time())
    month_end = datetime.combine(period.end + timedelta(days=1), datetime.min.time()) - TEN_MINUTES
    earliest = month_start - LOOKBACK
    future_end = month_end + timedelta(hours=max(LEVEL_TARGET_HOURS))
    reservoir = _read_wrms(wrms_paths, earliest, future_end)
    rainfall = _read_rain(rain_paths, earliest, future_end)
    hydrology = _read_hydrology(hydrology_paths, earliest, future_end)
    historical_forecasts = _read_historical_forecasts(
        historical_forecast_paths, month_start, month_end
    )
    all_times = []
    current_time = earliest
    while current_time <= future_end:
        all_times.append(current_time)
        current_time += TEN_MINUTES
    output_indexes = [index for index, value in enumerate(all_times) if month_start <= value <= month_end]
    if not any(month_start <= value <= month_end for value in reservoir):
        print(f"  {period.year}-{period.month:02d}: WRMS 관측 행이 없어 건너뜁니다.")
        return None

    reservoir_missing_flags = [
        int(any(reservoir.get(observed_at, {}).get(field) is None for field in RESERVOIR_FIELDS))
        for observed_at in all_times
    ]
    series: dict[str, list[float | None]] = {
        field: [reservoir.get(observed_at, {}).get(field) for observed_at in all_times]
        for field in WRMS_COLUMNS
    }
    imputed_flags = [0] * len(all_times)
    for field in RESERVOIR_FIELDS:
        series[field], flags = _interpolate_short_gaps(all_times, series[field])
        imputed_flags = [max(old, new) for old, new in zip(imputed_flags, flags)]

    rain_values = [rainfall.get(observed_at, {}).get("basin") for observed_at in all_times]
    primary_rain = [rainfall.get(observed_at, {}).get("primary") for observed_at in all_times]
    rain_median = [rainfall.get(observed_at, {}).get("median") for observed_at in all_times]
    rain_maximum = [rainfall.get(observed_at, {}).get("maximum") for observed_at in all_times]
    rain_station_count = [rainfall.get(observed_at, {}).get("available") for observed_at in all_times]
    rain_rolls = {hours: _rolling_rain(all_times, rain_values, hours) for hours in RAIN_WINDOWS}
    antecedent_rain_index = _antecedent_precipitation_index(rain_values)
    future_rain = {hours: _future_sum(all_times, rain_values, hours) for hours in EVENT_TARGET_HOURS}

    warning_events = _read_warning_events(
        output_dir, month_start - timedelta(hours=24), month_end
    )
    typhoons = _read_typhoon_intervals(output_dir)
    typhoon_times, typhoon_details = _read_typhoon_details(output_dir)
    warning_window: deque[tuple[datetime, str]] = deque()
    warning_index = 0

    changes: list[float | None] = []
    total_values = series["전체 방류량(m3)"]
    for index, current in enumerate(total_values):
        previous = total_values[index - 1] if index else None
        if index and all_times[index] - all_times[index - 1] != TEN_MINUTES:
            previous = None
        changes.append(discharge_change(previous, current))
    storage_changes: list[float | None] = []
    storage_values = series["저수량(㎥)"]
    for index, current in enumerate(storage_values):
        previous = storage_values[index - 1] if index else None
        storage_changes.append(discharge_change(previous, current))
    # Δ저수량/시간은 유입량에서 방류·증발 등을 뺀 순변화 대용치다. 실제 총유입량으로
    # 오인하지 않도록 이름에 '추정순'을 명시한다.
    net_inflow_proxy = [
        value / TEN_MINUTES.total_seconds() if value is not None else None
        for value in storage_changes
    ]
    net_inflow_rolls = {
        hours: _rolling_mean(all_times, net_inflow_proxy, hours) for hours in (1, 3, 6, 12, 24)
    }
    discharge_present = [
        int(value is not None and value > 0) for value in total_values
    ]
    emergency_release_flags = [
        int(any((series[field][index] or 0) > 0 for field in EMERGENCY_DISCHARGE_FIELDS))
        for index in range(len(all_times))
    ]
    emergency_missing = [
        int(any(series[field][index] is None for field in EMERGENCY_DISCHARGE_FIELDS))
        for index in range(len(all_times))
    ]
    release_prefix = [0]
    release_missing_prefix = [0]
    for flag in emergency_release_flags:
        release_prefix.append(release_prefix[-1] + flag)
    for flag in emergency_missing:
        release_missing_prefix.append(release_missing_prefix[-1] + flag)
    release_6h, release_24h, release_duration = _release_recency_features(
        emergency_release_flags, emergency_missing
    )

    warning_available = (
        output_dir / "weather_warning" / f"{period.year}_{period.month:02d}.csv"
    ).is_file()
    typhoon_available = (
        output_dir / "typhoon_forecast" / f"{period.year}_{period.month:02d}.csv"
    ).is_file()

    rows: list[dict] = []
    time_to_index = {value: index for index, value in enumerate(all_times)}
    for index in output_indexes:
        observed_at = all_times[index]
        while warning_index < len(warning_events) and warning_events[warning_index][0] <= observed_at:
            warning_window.append(warning_events[warning_index])
            warning_index += 1
        cutoff = observed_at - timedelta(hours=24)
        while warning_window and warning_window[0][0] <= cutoff:
            warning_window.popleft()
        warning_text = " ".join(text for _, text in warning_window)
        active_typhoons = [
            influence for started, ended, influence in typhoons if started <= observed_at <= ended
        ]
        detail_position = bisect_right(typhoon_times, observed_at) - 1
        detail_time = typhoon_times[detail_position] if detail_position >= 0 else None
        detail = typhoon_details.get(detail_time, {}) if detail_time is not None else {}
        if detail_time is not None and observed_at - detail_time > timedelta(hours=18):
            detail = {}
        forecast = historical_forecasts.get(observed_at, {})

        row = {
            "자료구분": "과거 관측·물수지 파생 학습자료",
            "파생값주의": "역산순유입은 저수량 변화 대용치이며 실제 총유입량이 아님",
            "관측일시": observed_at.strftime("%Y-%m-%d %H:%M"),
            **{field: series[field][index] for field in WRMS_COLUMNS},
            "저수자료_원본결측": reservoir_missing_flags[index],
            "저수자료_단기보간": imputed_flags[index],
            "강수량_10분(mm)": primary_rain[index],
            "유역대표강우_근사_10분(mm)": rain_values[index],
            "유역강우_중앙값_10분(mm)": rain_median[index],
            "유역강우_최대_10분(mm)": rain_maximum[index],
            "유역강우_가용지점수": rain_station_count[index],
            "유역강우_산정품질": (
                "높음" if (rain_station_count[index] or 0) >= 4 else
                "보통" if (rain_station_count[index] or 0) >= 2 else
                "낮음" if rain_values[index] is not None else "결측"
            ),
            "강수자료_결측": int(rain_values[index] is None),
            "당시예보_자료가용": forecast.get("available"),
            "당시예보_발표시각": forecast.get("issue_at", ""),
            "당시예보_발표후경과(분)": forecast.get("age_minutes"),
            "당시예보_강수량원본요소": forecast.get("element", ""),
            "당시예보_원본누적시간(h)": forecast.get("basis_hours"),
            "당시예보_향후0_6시간_예상강수량(mm)": forecast.get("rain_0_6"),
            "당시예보_향후6_12시간_예상강수량(mm)": forecast.get("rain_6_12"),
            "당시예보_향후12시간_예상강수량(mm)": forecast.get("rain_12"),
            "당시예보_피복시간_향후12시간(h)": forecast.get("coverage_12"),
            "당시예보_10분변환방법": forecast.get("method", ""),
            "전체방류량_10분변화(m3)": changes[index],
            "저수량변화_10분(m3)": storage_changes[index],
            "역산순유입량_10분(m3/s)": net_inflow_proxy[index],
            "역산순유입량_양의성분(m3/s)": (
                max(net_inflow_proxy[index], 0) if net_inflow_proxy[index] is not None else None
            ),
            "역산순유입량_음의성분(m3/s)": (
                min(net_inflow_proxy[index], 0) if net_inflow_proxy[index] is not None else None
            ),
            "역산순유입_품질": (
                "저수량변화 대용-방류중 분리불가" if discharge_present[index]
                else "저수량변화 대용-증발침투 미보정"
            ),
            "선행강우지수": antecedent_rain_index[index],
            "삼가천하류_탄부교_수위(m)": hydrology.get(observed_at, {}).get("level"),
            "삼가천하류_탄부교_유량(m3/s)": hydrology.get(observed_at, {}).get("flow"),
            "삼가천하류_탄부교_해발수위(EL.m)": hydrology.get(observed_at, {}).get("elevation"),
            "삼가천하류_수위자료_가용": int(
                hydrology.get(observed_at, {}).get("level") is not None
            ),
            "삼가천하류_유량자료_가용": int(
                hydrology.get(observed_at, {}).get("flow") is not None
            ),
            "방류량_변경": int(changes[index] is not None and changes[index] != 0),
            "방류진행": discharge_present[index],
            "비상방류진행": emergency_release_flags[index],
            "취수방류진행": int(
                series["취수공 방류량(m3)"][index] is not None
                and series["취수공 방류량(m3)"][index] > 0
            ),
            "비상방류_현재연속시간(분)": release_duration[index],
            "비상방류_최근6시간가동률": release_6h[index],
            "비상방류_최근24시간가동률": release_24h[index],
            "기상특보자료_가용": int(warning_available),
            "기상특보_최근24시간_건수": len(warning_window) if warning_available else None,
            "호우특보_최근24시간": int("호우" in warning_text) if warning_available else None,
            "대설특보_최근24시간": int("대설" in warning_text) if warning_available else None,
            "강풍특보_최근24시간": int("강풍" in warning_text) if warning_available else None,
            "한파특보_최근24시간": int("한파" in warning_text) if warning_available else None,
            "태풍자료_가용": int(typhoon_available),
            "태풍_활동중": int(bool(active_typhoons)) if typhoon_available else None,
            "태풍_직접영향": (
                int(any("직접" in value or "상륙" in value for value in active_typhoons))
                if typhoon_available else None
            ),
            "태풍상세_가용": int(bool(detail)),
            "태풍_분석시각": detail.get("분석시각(KST)", ""),
            "태풍_중심위도": _number(detail.get("중심위도")),
            "태풍_중심경도": _number(detail.get("중심경도")),
            "태풍_중심과비룡거리(km)": _number(detail.get("비룡거리(km)")),
            "태풍_예상최접근거리_0_24H(km)": _number(detail.get("예상최접근거리_0_24H(km)")),
            "태풍_이동속도(km/h)": _number(detail.get("이동속도_24H기준(km/h)")),
            "태풍_이동방향(도)": _number(detail.get("이동방향_24H기준(도)")),
            "태풍_중심기압(hPa)": _number(detail.get("중심기압(hPa)")),
            "태풍_최대풍속(m/s)": _number(detail.get("최대풍속(m/s)")),
            "태풍_강도": detail.get("강도", ""),
            "태풍_12H예상위도": _number(detail.get("예보12H_위도")),
            "태풍_12H예상경도": _number(detail.get("예보12H_경도")),
            "태풍_24H예상위도": _number(detail.get("예보24H_위도")),
            "태풍_24H예상경도": _number(detail.get("예보24H_경도")),
        }
        for hours in (1, 3, 6, 12, 24):
            row[f"역산순유입량_과거{hours}시간평균(m3/s)"] = net_inflow_rolls[hours][index]
        for hours in RAIN_WINDOWS:
            row[f"강수량_과거{hours}시간(mm)"] = rain_rolls[hours][index]
        for hours in LEVEL_TARGET_HOURS:
            past_index = time_to_index.get(observed_at - timedelta(hours=hours))
            past_level = series["저수위(EL.m)"][past_index] if past_index is not None else None
            level = series["저수위(EL.m)"][index]
            row[f"저수위변화_과거{hours}시간(m)"] = (
                level - past_level if level is not None and past_level is not None else None
            )
            future_index = time_to_index.get(observed_at + timedelta(hours=hours))
            future_level = series["저수위(EL.m)"][future_index] if future_index is not None else None
            row[f"학습목표_향후{hours}시간_저수위(m)"] = future_level
            row[f"학습목표_향후{hours}시간_저수위변화(m)"] = (
                future_level - level if future_level is not None and level is not None else None
            )
        for hours in EVENT_TARGET_HOURS:
            row[f"학습목표_향후{hours}시간_강수량(mm)"] = future_rain[hours][index]
            future_index = time_to_index.get(observed_at + timedelta(hours=hours))
            if future_index is None:
                row[f"학습목표_향후{hours}시간_비상방류여부"] = None
            elif release_missing_prefix[future_index + 1] - release_missing_prefix[index + 1] > 0:
                row[f"학습목표_향후{hours}시간_비상방류여부"] = None
            else:
                row[f"학습목표_향후{hours}시간_비상방류여부"] = int(
                    release_prefix[future_index + 1] - release_prefix[index + 1] > 0
                )
            maximum, first_minutes, active_minutes = _future_release_stats(
                total_values, emergency_release_flags, emergency_missing, index, hours
            )
            row[f"학습목표_향후{hours}시간_방류표시값최대(m3)"] = maximum
            row[f"학습목표_향후{hours}시간_방류최초까지(분)"] = first_minutes
            row[f"학습목표_향후{hours}시간_방류가동시간(분)"] = active_minutes
        rows.append({key: _format(value) for key, value in row.items()})

    fieldnames = list(rows[0])
    _write_csv(target, rows, fieldnames)
    print(
        f"  학습용 월 파일 저장 완료: {target} "
        f"({len(rows):,}행, 비상방류 구간 "
        f"{sum(emergency_release_flags[index] for index in output_indexes):,}개)"
    )
    return target


def build_daily_summaries(output_dir: Path) -> tuple[Path, Path]:
    """월별 학습자료를 일 단위로 요약하고 주요 사건 날짜를 따로 저장한다."""
    processed_dir = training_directory(output_dir)
    monthly_files = sorted(processed_dir.glob("????_??.csv"))
    daily: dict[str, dict] = {}
    for path in monthly_files:
        for row in _csv_rows(path):
            day = row.get("관측일시", "")[:10]
            if not day:
                continue
            record = daily.setdefault(
                day,
                {
                    "날짜": day,
                    "10분행수": 0,
                    "저수자료_원본결측행": 0,
                    "저수자료_보간행": 0,
                    "강수자료_결측행": 0,
                    "강수량_일합계(mm)": 0.0,
                    "유역대표강우_근사_일합계(mm)": 0.0,
                    "저수위_시작(m)": None,
                    "저수위_종료(m)": None,
                    "저수위_최저(m)": None,
                    "저수위_최고(m)": None,
                    "전체방류량_최대(m3)": None,
                    "방류량_변경": 0,
                    "비상방류진행": 0,
                    "취수방류진행": 0,
                    "기상특보_최근24시간": 0,
                    "호우특보": 0,
                    "태풍_활동중": 0,
                    "태풍_직접영향": 0,
                },
            )
            record["10분행수"] += 1
            record["저수자료_원본결측행"] += int(row.get("저수자료_원본결측") or 0)
            record["저수자료_보간행"] += int(row.get("저수자료_단기보간") or 0)
            record["강수자료_결측행"] += int(row.get("강수자료_결측") or 0)
            rain = _number(row.get("강수량_10분(mm)"))
            if rain is not None:
                record["강수량_일합계(mm)"] += rain
            basin_rain = _number(row.get("유역대표강우_근사_10분(mm)"))
            if basin_rain is not None:
                record["유역대표강우_근사_일합계(mm)"] += basin_rain
            level = _number(row.get("저수위(EL.m)"))
            if level is not None:
                if record["저수위_시작(m)"] is None:
                    record["저수위_시작(m)"] = level
                record["저수위_종료(m)"] = level
                record["저수위_최저(m)"] = (
                    level if record["저수위_최저(m)"] is None else min(record["저수위_최저(m)"], level)
                )
                record["저수위_최고(m)"] = (
                    level if record["저수위_최고(m)"] is None else max(record["저수위_최고(m)"], level)
                )
            discharge = _number(row.get("전체 방류량(m3)"))
            if discharge is not None:
                record["전체방류량_최대(m3)"] = (
                    discharge
                    if record["전체방류량_최대(m3)"] is None
                    else max(record["전체방류량_최대(m3)"], discharge)
                )
            for source, target in (
                ("방류량_변경", "방류량_변경"),
                ("비상방류진행", "비상방류진행"),
                ("취수방류진행", "취수방류진행"),
                ("호우특보_최근24시간", "호우특보"),
                ("태풍_활동중", "태풍_활동중"),
                ("태풍_직접영향", "태풍_직접영향"),
            ):
                record[target] = max(record[target], int(row.get(source) or 0))
            warning_count = _number(row.get("기상특보_최근24시간_건수"))
            if warning_count is not None:
                record["기상특보_최근24시간"] = max(
                    record["기상특보_최근24시간"], int(warning_count > 0)
                )

    rows = []
    for record in daily.values():
        start_level = record["저수위_시작(m)"]
        end_level = record["저수위_종료(m)"]
        record["저수위_일변화(m)"] = (
            end_level - start_level
            if start_level is not None and end_level is not None
            else None
        )
        record["주요사건일"] = int(
            record["유역대표강우_근사_일합계(mm)"] > 0
            or record["비상방류진행"]
            or record["기상특보_최근24시간"]
            or record["태풍_활동중"]
        )
        rows.append({key: _format(value) for key, value in record.items()})

    if not rows:
        raise ValueError("일 단위로 요약할 학습자료가 없습니다.")
    fieldnames = list(rows[0])
    daily_target = processed_dir / DAILY_SUMMARY_NAME
    event_target = processed_dir / EVENT_DAYS_NAME
    _write_csv(daily_target, rows, fieldnames)
    _write_csv(
        event_target,
        [row for row in rows if str(row["주요사건일"]) == "1"],
        fieldnames,
    )
    print(
        f"  일별 요약 저장 완료: {daily_target} ({len(rows):,}일), "
        f"주요 사건일 {sum(str(row['주요사건일']) == '1' for row in rows):,}일"
    )
    return daily_target, event_target


def _release_history_key(row: dict[str, str]) -> tuple:
    observed_at = parse_datetime(row.get("관측일시", ""))
    rate = _number(row.get("저수율(%)"))
    rain = _number(row.get("강수량_과거6시간(mm)"))
    return (
        observed_at.month if observed_at else 0,
        (observed_at.hour // 3) if observed_at else 0,
        int(_number(row.get("비상방류진행")) or 0),
        -1 if rate is None else min(int(rate // 10), 10),
        -1 if rain is None else (0 if rain == 0 else 1 if rain < 10 else 2 if rain < 30 else 3),
    )


def enrich_release_predictions(output_dir: Path) -> int:
    """오직 12시간 이상 지난 과거 사례로 향후 방류 경험확률을 붙인다.

    같은 자료 전체를 한꺼번에 학습하면 미래정보 누출이 생기므로, 각 행 시점에서
    결과가 이미 확정된 과거 행만 통계에 편입한다.
    """
    monthly_files = sorted(training_directory(output_dir).glob("????_??.csv"))
    pending = deque()
    rain_pending = deque()
    grouped = defaultdict(lambda: {"n": 0, "yes": 0, "max_sum": 0.0,
                                   "max_n": 0, "first_sum": 0.0, "first_n": 0,
                                   "duration_sum": 0.0, "duration_n": 0})
    global_n = global_yes = 0
    typhoon_rain = defaultdict(lambda: {"n": 0, "sum": 0.0})
    typhoon_rain_n = 0
    typhoon_rain_sum = 0.0
    updated = 0

    def learn(key, label, maximum, first, duration):
        nonlocal global_n, global_yes
        stats = grouped[key]
        stats["n"] += 1
        stats["yes"] += label
        global_n += 1
        global_yes += label
        if label:
            for value, sum_key, n_key in (
                (maximum, "max_sum", "max_n"),
                (first, "first_sum", "first_n"),
                (duration, "duration_sum", "duration_n"),
            ):
                if value is not None and value >= 0:
                    stats[sum_key] += value
                    stats[n_key] += 1

    for path in monthly_files:
        rows = _csv_rows(path)
        if not rows:
            continue
        for row in rows:
            observed_at = parse_datetime(row.get("관측일시", ""))
            if observed_at is None:
                continue
            while pending and pending[0][0] <= observed_at:
                _, key, label, maximum, first, duration = pending.popleft()
                learn(key, label, maximum, first, duration)
            while rain_pending and rain_pending[0][0] <= observed_at:
                _, rain_key, rain_target = rain_pending.popleft()
                typhoon_rain[rain_key]["n"] += 1
                typhoon_rain[rain_key]["sum"] += rain_target
                typhoon_rain_n += 1
                typhoon_rain_sum += rain_target

            key = _release_history_key(row)
            stats = grouped[key]
            if global_n:
                prior_rate = global_yes / global_n
                probability = (stats["yes"] + prior_rate * 20) / (stats["n"] + 20)
                row["미래방류추정_향후12시간_경험확률"] = _format(probability)
                row["미래방류추정_과거학습건수"] = str(stats["n"])
                row["미래방류추정_시점안전"] = "1"
                row["미래방류추정_방류표시값(m3)"] = _format(
                    stats["max_sum"] / stats["max_n"] if stats["max_n"] else None
                )
                row["미래방류추정_최초까지(분)"] = _format(
                    stats["first_sum"] / stats["first_n"] if stats["first_n"] else None
                )
                row["미래방류추정_가동시간(분)"] = _format(
                    stats["duration_sum"] / stats["duration_n"] if stats["duration_n"] else None
                )
            else:
                for field in (
                    "미래방류추정_향후12시간_경험확률", "미래방류추정_과거학습건수",
                    "미래방류추정_시점안전", "미래방류추정_방류표시값(m3)",
                    "미래방류추정_최초까지(분)", "미래방류추정_가동시간(분)",
                ):
                    row[field] = ""

            label_value = _number(row.get("학습목표_향후12시간_비상방류여부"))
            if label_value is not None:
                pending.append((
                    observed_at + timedelta(hours=12), key, int(label_value),
                    _number(row.get("학습목표_향후12시간_방류표시값최대(m3)")),
                    _number(row.get("학습목표_향후12시간_방류최초까지(분)")),
                    _number(row.get("학습목표_향후12시간_방류가동시간(분)")),
                ))

            distance = _number(row.get("태풍_중심과비룡거리(km)"))
            rain_target = _number(row.get("학습목표_향후12시간_강수량(mm)"))
            if distance is not None:
                rain_key = (
                    observed_at.month,
                    row.get("태풍_강도", ""),
                    0 if distance < 200 else 1 if distance < 500 else 2 if distance < 1000 else 3,
                )
                rain_stats = typhoon_rain[rain_key]
                if rain_stats["n"]:
                    estimate = rain_stats["sum"] / rain_stats["n"]
                elif typhoon_rain_n:
                    estimate = typhoon_rain_sum / typhoon_rain_n
                else:
                    estimate = None
                row["태풍기반_예상누적강수_향후12시간(mm)"] = _format(estimate)
                row["태풍기반_강수추정_과거학습건수"] = str(rain_stats["n"])
                row["태풍기반_강수추정_시점안전"] = "1" if estimate is not None else ""
                if rain_target is not None:
                    rain_pending.append((observed_at + timedelta(hours=12), rain_key, rain_target))
            else:
                row["태풍기반_예상누적강수_향후12시간(mm)"] = ""
                row["태풍기반_강수추정_과거학습건수"] = ""
                row["태풍기반_강수추정_시점안전"] = ""

        _write_csv(path, rows, list(rows[0]))
        updated += len(rows)
    if monthly_files:
        print(f"  과거 사례 기반 미래방류 추정 열 갱신 완료: {updated:,}행")
    return updated
