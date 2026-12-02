"""WRMS XLS의 10분 단위 정규화."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable


WRMS_DATETIME_COLUMN = 4
WRMS_PART_PATTERN = re.compile(r"^(\d{4})_(\d{2})_(?:w\d+|\d{2})\.xls$", re.I)
WRMS_MONTH_PATTERN = re.compile(r"^(\d{4})_(\d{2})\.xls$", re.I)


def parse_datetime(value) -> datetime | None:
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(" 24:00"):
        base = datetime.strptime(text[:10], "%Y-%m-%d")
        return base + timedelta(days=1)
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def is_ten_minute_time(value) -> bool:
    observed_at = parse_datetime(value)
    return observed_at is not None and observed_at.minute % 10 == 0 and observed_at.second == 0


def read_wrms_rows(paths: Iterable[Path]) -> tuple[list, list[list]]:
    import xlrd

    header: list | None = None
    rows_by_time: dict[datetime, list] = {}
    for path in paths:
        workbook = xlrd.open_workbook(path, on_demand=True)
        try:
            sheet = workbook.sheet_by_index(0)
            if header is None and sheet.nrows:
                header = sheet.row_values(0)
            for row_index in range(1, sheet.nrows):
                row = sheet.row_values(row_index)
                if len(row) <= WRMS_DATETIME_COLUMN:
                    continue
                observed_at = parse_datetime(row[WRMS_DATETIME_COLUMN])
                if observed_at is None or observed_at.minute % 10 != 0 or observed_at.second:
                    continue
                rows_by_time[observed_at] = row
        finally:
            workbook.release_resources()

    if header is None:
        raise ValueError("정규화할 WRMS Excel 머리글이 없습니다.")
    rows = [rows_by_time[key] for key in sorted(rows_by_time, reverse=True)]
    return header, rows


def write_wrms_xls(header: list, rows: list[list], target: Path) -> None:
    try:
        import xlwt
    except ImportError as exc:
        raise RuntimeError(
            "월별 XLS 생성용 xlwt가 없습니다. requirements.txt를 다시 설치하세요."
        ) from exc

    workbook = xlwt.Workbook(encoding="utf-8")
    sheet = workbook.add_sheet("비룡")
    header_style = xlwt.easyxf("font: bold on; align: horiz center")
    for column, value in enumerate(header):
        sheet.write(0, column, value, header_style)
    for row_index, row in enumerate(rows, start=1):
        for column, value in enumerate(row):
            sheet.write(row_index, column, value)

    partial = target.with_suffix(".normalized.part.xls")
    workbook.save(str(partial))
    partial.replace(target)


def normalize_wrms_files(paths: Iterable[Path], target: Path) -> int:
    sources = list(paths)
    if not sources:
        raise ValueError("정규화할 WRMS Excel 파일이 없습니다.")
    header, rows = read_wrms_rows(sources)
    write_wrms_xls(header, rows, target)
    return len(rows)


def find_existing_wrms_groups(output_dir: Path) -> dict[tuple[int, int], list[Path]]:
    groups: dict[tuple[int, int], list[Path]] = defaultdict(list)
    for path in output_dir.glob("*.xls"):
        match = WRMS_MONTH_PATTERN.match(path.name) or WRMS_PART_PATTERN.match(path.name)
        if match:
            groups[(int(match.group(1)), int(match.group(2)))].append(path)
    return dict(groups)


def normalize_existing_wrms(output_dir: Path, *, remove_parts: bool = True) -> list[Path]:
    normalized: list[Path] = []
    for (year, month), sources in sorted(find_existing_wrms_groups(output_dir).items()):
        target = output_dir / f"{year}_{month:02d}.xls"
        row_count = normalize_wrms_files(sorted(sources), target)
        if row_count == 0:
            raise ValueError(f"{year}-{month:02d} 정규화 결과가 비어 있습니다.")

        if remove_parts:
            for source in sources:
                if source.resolve() != target.resolve():
                    source.unlink(missing_ok=True)
        normalized.append(target)
    return normalized


def decode_kma_csv(payload: bytes) -> str:
    for encoding in ("cp949", "utf-8-sig", "euc-kr"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("기상청 CSV 문자 인코딩을 판별할 수 없습니다.")
