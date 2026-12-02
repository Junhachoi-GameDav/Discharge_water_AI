"""Reuse the existing WRMS browser export for one day; never prompt for secrets."""
from __future__ import annotations
import argparse
import contextlib
import csv
from datetime import date, datetime
import hashlib
import io
import json
import math
import os
import re
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
from services.runtime_config import configured_path
_STAGE = 'preflight'


def ingestion():
    directory = str(ROOT / "services/ingestion")
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import wrms_downloader
    return wrms_downloader


def load_credentials(path=None):
    """Environment first; explicitly authorized local RAW RIS ID/PW section fallback."""
    values = {key: os.environ.get(key, "").strip() for key in ("WRMS_ID", "WRMS_PASSWORD")}
    if all(values.values()):
        return values
    path = Path(path) if path else configured_path("credentials", root=ROOT)
    if not path.is_file():
        return values
    section = False
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if "rawris" in re.sub(r"\s+", "", line).lower():
            section = True
            continue
        if not section:
            continue
        match = re.fullmatch(r"\s*(ID|PW)\s*:\s*(.*?)\s*", line, flags=re.I)
        if match:
            key = "WRMS_ID" if match.group(1).lower() == "id" else "WRMS_PASSWORD"
            if not values[key]:
                values[key] = match.group(2)
        elif line.strip():
            # Do not cross into another account or explanatory section.
            break
        if all(values.values()):
            break
    return values


def credentials_present():
    try:
        return all(load_credentials().values())
    except (OSError, UnicodeError):
        return False


def collect_day(day: date, output: Path, timeout_seconds=90, dry_run=False):
    global _STAGE
    _STAGE = "preflight"
    if not credentials_present():
        return {"status": "credentials-missing", "source": "wrms", "day": day.isoformat()}
    if dry_run:
        return {"status": "dry-run", "source": "wrms", "day": day.isoformat()}
    output.mkdir(parents=True, exist_ok=True)
    # No getpass(), .env, password.txt, interactive login or raw error output.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        _STAGE = "import-dependencies"
        module = ingestion()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            _STAGE = "browser-launch"
            browser = module.launch_browser(playwright, headed=False, channel="msedge")
            try:
                context = browser.new_context(accept_downloads=True)
                page = context.new_page()
                milliseconds = timeout_seconds * 1000
                page.set_default_timeout(milliseconds)
                page.set_default_navigation_timeout(milliseconds)
                credentials = load_credentials()
                _STAGE = "wrms-login"
                module.login(page, credentials["WRMS_ID"], credentials["WRMS_PASSWORD"], milliseconds)
                cdp = context.new_cdp_session(page)
                _STAGE = "wrms-configure"
                module.configure_biryong(cdp, milliseconds)
                target = output / f"{day:%Y_%m_%d}.xls"
                _STAGE = "wrms-export"
                info = module.download_range(page, cdp, module.DateRange(day, day), target, milliseconds)
                geum_status = "unavailable"
                try:
                    _STAGE = "geumriver-export"
                    from geumriver_downloader import download_geumriver_month
                    period = module.MonthRange(day.year, day.month, day, day)
                    download_geumriver_month(context, period, output, milliseconds, True)
                    geum_status = "downloaded"
                except Exception:
                    pass
                return {"status": "downloaded", "source": "wrms", "day": day.isoformat(),
                        "rows": info.data_rows, "geumriver": geum_status}
            finally:
                browser.close()


def finite_level(row):
    try:
        return len(row) > 6 and math.isfinite(float(row[6]))
    except (TypeError, ValueError):
        return False


def semantic_digest(rows):
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, default=str, sort_keys=True).encode()).hexdigest()


def merge_xls(daily: list[Path], root: Path):
    ingestion()
    from data_normalizer import read_wrms_rows, write_wrms_xls, parse_datetime
    grouped = {}
    header = None
    for source in daily:
        header, rows = read_wrms_rows([source])
        for row in rows:
            time = parse_datetime(row[4])
            if time is not None:
                grouped.setdefault((time.year, time.month), {})[time] = row
    dirty, latest, raw_times = [], None, set()
    root.mkdir(parents=True, exist_ok=True)
    for (year, month), updates in sorted(grouped.items()):
        target = root / f"{year}_{month:02d}.xls"
        previous = {}
        if target.exists():
            _, rows = read_wrms_rows([target])
            previous = {parse_datetime(row[4]): row for row in rows}
        before = semantic_digest(sorted(previous.items(), key=lambda item: str(item[0])))
        for instant, incoming in updates.items():
            old = previous.get(instant, [])
            # A partial source correction cannot erase a previously observed cell.
            previous[instant] = [value if value not in (None, "") else (old[i] if i < len(old) else "") for i, value in enumerate(incoming)]
        after = semantic_digest(sorted(previous.items(), key=lambda item: str(item[0])))
        for instant, row in previous.items():
            if instant is not None and finite_level(row):
                raw_times.add(instant)
                latest = max(latest, instant) if latest else instant
        if before != after:
            write_wrms_xls(header, [previous[t] for t in sorted(previous, reverse=True)], target)
            dirty.append(f"{year}_{month:02d}")
    return {"dirty_months": dirty, "latest_actual": latest.isoformat() if latest else None}


def merge_csv(source: Path, target: Path):
    if not source.exists():
        return False
    records, fields = {}, []
    for path in (target, source):
        if not path.exists():
            continue
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            fields = list(dict.fromkeys(fields + (reader.fieldnames or [])))
            for row in reader:
                key = row.get("일시")
                if not key:
                    continue
                measured = ("10분강수량(mm)", "유역대표강우_근사(mm)", "수위(m)", "유량(m3/s)", "해발수위(EL.m)")
                if path == source and not any(row.get(field) not in (None, "") for field in measured):
                    continue
                previous = records.get(key, {})
                records[key] = {field: value if value not in (None, "") else previous.get(field, "") for field, value in row.items()}
    # Empty exports must not replace a valid CSV.
    if not records:
        return False
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=fields)
    writer.writeheader()
    writer.writerows(records[key] for key in sorted(records))
    payload = text.getvalue().encode("utf-8-sig")
    if target.exists() and target.read_bytes() == payload:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    return True


def process_months(keys, output):
    module = ingestion()
    from training_data_processor import build_processed_month
    processed = []
    with contextlib.redirect_stdout(io.StringIO()):
        for key in sorted(set(keys)):
            year, month = map(int, key.split("_"))
            import calendar
            period = module.MonthRange(year, month, date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]))
            target = build_processed_month(period, output, overwrite=True, require_current_rain=False)
            if target is not None:
                processed.append(key)
    return processed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=date.fromisoformat)
    parser.add_argument("--process-month", nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.timeout < 1 or (args.day is not None and args.day > datetime.now().date()) or (args.day is None and not args.process_month):
        parser.error("positive timeout and a non-future day are required")
    try:
        if args.process_month and args.dry_run:
            result = {"status": "dry-run", "months": args.process_month}
        elif args.process_month:
            keys = process_months(args.process_month, args.output)
            result = {"status": "processed" if len(keys) == len(set(args.process_month)) else "process-failed", "months": keys}
        else:
            result = collect_day(args.day, args.output, args.timeout, args.dry_run)
    except Exception as failure:
        result = {"status": "collection-failed", "source": "wrms", "day": args.day.isoformat() if args.day else None, "errorType": type(failure).__name__, "errorStage": _STAGE}
    if not args.dry_run:
        from services.pipeline.runner import atomic_json
        atomic_json(args.output / "source-status.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] in ("downloaded", "dry-run", "processed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
