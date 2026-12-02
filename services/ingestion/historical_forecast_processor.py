"""과거 동네예보를 당시 시점 기준의 향후 12시간 강수특성으로 변환한다."""

from __future__ import annotations

import csv
import os
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path


HISTORICAL_FORECAST_12H_DIR = "historical_forecast_12h"
TEN_MINUTES = timedelta(minutes=10)
PROCESSING_VERSION = "2-slot-latest"

OUTPUT_FIELDS = (
    "기준시각",
    "자료원",
    "당시예보_가공버전",
    "당시예보_발표시각",
    "당시예보_발표후경과(분)",
    "당시예보_강수량원본요소",
    "당시예보_원본누적시간(h)",
    "당시예보_향후0_6시간_예상강수량(mm)",
    "당시예보_향후6_12시간_예상강수량(mm)",
    "당시예보_향후12시간_예상강수량(mm)",
    "당시예보_피복시간_향후0_6시간(h)",
    "당시예보_피복시간_향후6_12시간(h)",
    "당시예보_피복시간_향후12시간(h)",
    "당시예보_10분변환방법",
    "당시예보_자료가용",
)


@dataclass(frozen=True)
class ForecastInterval:
    issue_at: datetime
    start_at: datetime
    end_at: datetime
    amount_mm: float
    basis_hours: int
    element: str


def _parse_datetime(value: str) -> datetime | None:
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None


def _parse_amount(value: str) -> float | None:
    text = str(value).strip().replace(" ", "")
    if not text:
        return None
    if "강수없음" in text or text in {"0", "0.0", "0mm", "0.0mm"}:
        return 0.0
    numbers = [float(item) for item in re.findall(r"\d+(?:\.\d+)?", text)]
    if not numbers:
        return None
    if "미만" in text:
        return numbers[0] / 2
    if "~" in text or "∼" in text:
        return sum(numbers[:2]) / 2
    return numbers[0]


def read_forecast_intervals(
    source_paths: list[Path],
) -> dict[datetime, list[ForecastInterval]]:
    """월별 원본 CSV를 발표시각별 강수 예보구간으로 읽는다."""
    grouped: dict[datetime, list[ForecastInterval]] = defaultdict(list)
    seen: set[tuple[datetime, datetime, int]] = set()
    for path in source_paths:
        if not path.is_file() or path.stat().st_size == 0:
            continue
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                issue_at = _parse_datetime(row.get("발표시각(KST)", ""))
                forecast_at = _parse_datetime(row.get("예보시각(KST)", ""))
                amount = _parse_amount(row.get("예상강수량", ""))
                basis_text = str(row.get("강수량기준", ""))
                if issue_at is None or forecast_at is None or amount is None:
                    continue
                basis_hours = 6 if "6" in basis_text else 1
                key = (issue_at, forecast_at, basis_hours)
                if key in seen:
                    continue
                seen.add(key)
                grouped[issue_at].append(
                    ForecastInterval(
                        issue_at=issue_at,
                        start_at=forecast_at - timedelta(hours=basis_hours),
                        end_at=forecast_at,
                        amount_mm=amount,
                        basis_hours=basis_hours,
                        element="R06" if basis_hours == 6 else "PCP",
                    )
                )
    for rows in grouped.values():
        rows.sort(key=lambda row: row.end_at)
    return grouped


def _slot_profile(intervals: list[ForecastInterval]) -> dict[datetime, float]:
    """발표 1건의 공식 누적구간을 10분 종료시각별 예상량으로 펼친다."""
    selected: dict[datetime, tuple[datetime, float]] = {}
    for interval in intervals:
        per_slot = interval.amount_mm / (interval.basis_hours * 6)
        slot_end = interval.start_at + TEN_MINUTES
        while slot_end <= interval.end_at:
            current = selected.get(slot_end)
            # 구형 R06이 겹쳐 제공되면 가장 가까운 종료시각의 예보 하나만 사용한다.
            if current is None or interval.end_at < current[0]:
                selected[slot_end] = (interval.end_at, per_slot)
            slot_end += TEN_MINUTES
    return {slot: value for slot, (_end, value) in selected.items()}


def _window_amount(
    profile: dict[datetime, tuple[datetime, float, int, str]],
    start: datetime,
    end: datetime,
) -> tuple[float | None, float, set[datetime], set[int], set[str]]:
    """시각별 최신 가용 예보에서 요청 창의 예상량과 출처를 구한다."""
    values: list[float] = []
    issues: set[datetime] = set()
    bases: set[int] = set()
    elements: set[str] = set()
    slot_end = start + TEN_MINUTES
    while slot_end <= end:
        if slot_end in profile:
            issue_at, value, basis_hours, element = profile[slot_end]
            values.append(value)
            issues.add(issue_at)
            bases.add(basis_hours)
            elements.add(element)
        slot_end += TEN_MINUTES
    return (sum(values) if values else None), len(values) / 6, issues, bases, elements


def build_historical_forecast_rows(
    period, grouped: dict[datetime, list[ForecastInterval]]
) -> list[dict[str, object]]:
    """월 전체 10분 시각에 당시 이용 가능했던 최신 12시간 예보를 붙인다."""
    issue_times = sorted(grouped)
    profiles = {issue: _slot_profile(intervals) for issue, intervals in grouped.items()}
    month_start = datetime.combine(period.start, datetime.min.time())
    month_end = datetime.combine(period.end + timedelta(days=1), datetime.min.time())
    rows: list[dict[str, object]] = []
    # 같은 발표 한 건만 고르면 최신 단기예보가 아직 제공하지 않는 앞쪽
    # 0~6시간이 비게 된다. 기준시각까지 발표된 자료를 시각별로 누적하며,
    # 각 예보 대상시각마다 가장 최근 발표값을 유지한다.
    latest_by_slot: dict[datetime, tuple[datetime, float, int, str]] = {}
    next_issue_index = 0
    anchor = month_start
    while anchor < month_end:
        while (
            next_issue_index < len(issue_times)
            and issue_times[next_issue_index] <= anchor
        ):
            new_issue = issue_times[next_issue_index]
            intervals = grouped[new_issue]
            basis_hours = intervals[0].basis_hours if intervals else 0
            element = intervals[0].element if intervals else ""
            for slot_end, value in profiles[new_issue].items():
                latest_by_slot[slot_end] = (
                    new_issue,
                    value,
                    basis_hours,
                    element,
                )
            next_issue_index += 1

        first_amount, first_coverage, first_issues, first_bases, first_elements = _window_amount(
            latest_by_slot, anchor, anchor + timedelta(hours=6)
        )
        second_amount, second_coverage, second_issues, second_bases, second_elements = _window_amount(
            latest_by_slot, anchor + timedelta(hours=6), anchor + timedelta(hours=12)
        )
        full_coverage = first_coverage >= 6 and second_coverage >= 6
        total_amount = (
            first_amount + second_amount
            if full_coverage and first_amount is not None and second_amount is not None
            else None
        )
        used_issues = first_issues | second_issues
        used_bases = first_bases | second_bases
        used_elements = first_elements | second_elements
        issue_at = max(used_issues) if used_issues else None
        basis_text = ",".join(str(value) for value in sorted(used_bases))
        element = ",".join(sorted(used_elements))
        rows.append(
            {
                "기준시각": anchor.strftime("%Y-%m-%d %H:%M"),
                "자료원": "기상청 기상자료개방포털 과거 동네예보",
                "당시예보_가공버전": PROCESSING_VERSION,
                "당시예보_발표시각": (
                    issue_at.strftime("%Y-%m-%d %H:%M") if issue_at else ""
                ),
                "당시예보_발표후경과(분)": (
                    int((anchor - issue_at).total_seconds() // 60) if issue_at else ""
                ),
                "당시예보_강수량원본요소": element,
                "당시예보_원본누적시간(h)": basis_text,
                "당시예보_향후0_6시간_예상강수량(mm)": first_amount,
                "당시예보_향후6_12시간_예상강수량(mm)": second_amount,
                "당시예보_향후12시간_예상강수량(mm)": total_amount,
                "당시예보_피복시간_향후0_6시간(h)": first_coverage,
                "당시예보_피복시간_향후6_12시간(h)": second_coverage,
                "당시예보_피복시간_향후12시간(h)": first_coverage + second_coverage,
                "당시예보_10분변환방법": (
                    f"시각별 최신 가용예보 연결 후 {basis_text}시간 누적구간 내 균등배분"
                    if basis_text else ""
                ),
                "당시예보_자료가용": int(full_coverage),
            }
        )
        anchor += TEN_MINUTES
    return rows


def _format(value: object) -> object:
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return value


def build_historical_forecast_month(
    period, output_dir: Path, overwrite: bool = False
) -> Path | None:
    """단기예보 원본에서 월별 10분·향후 12시간 예보특성 CSV를 만든다."""
    raw_dir = output_dir / "short_term_forecast"
    raw = raw_dir / f"{period.year}_{period.month:02d}.csv"
    if not raw.is_file():
        print(f"  {period.year}-{period.month:02d}: 과거 단기예보 원본이 없어 건너뜁니다.")
        return None
    target_dir = output_dir / HISTORICAL_FORECAST_12H_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{period.year}_{period.month:02d}.csv"
    current_version = False
    if target.is_file() and target.stat().st_size > 0:
        try:
            with target.open("r", encoding="utf-8-sig", newline="") as stream:
                first_row = next(csv.DictReader(stream), {})
            current_version = (
                first_row.get("당시예보_가공버전") == PROCESSING_VERSION
            )
        except (OSError, UnicodeError, csv.Error):
            current_version = False
    if (
        not overwrite
        and current_version
        and target.stat().st_mtime >= raw.stat().st_mtime
    ):
        print(f"  당시 12시간 강우예보 파일이 이미 있어 건너뜁니다: {target.name}")
        return target

    intervals = read_forecast_intervals([raw])
    rows = build_historical_forecast_rows(period, intervals)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8-sig", newline="", delete=False,
        dir=target_dir, suffix=".tmp",
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=OUTPUT_FIELDS)
        writer.writeheader()
        writer.writerows(
            {key: _format(value) for key, value in row.items()} for row in rows
        )
        temporary = Path(stream.name)
    os.replace(temporary, target)
    available = sum(int(row["당시예보_자료가용"]) for row in rows)
    print(
        f"  당시 12시간 강우예보 저장 완료: {target} "
        f"({len(rows):,}행, 예보 가용 {available:,}행)"
    )
    return target
