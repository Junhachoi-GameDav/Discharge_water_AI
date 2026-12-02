"""Fetch only the latest issued KMA API Hub village forecast, with one fallback."""
from __future__ import annotations
import argparse
import contextlib
import csv
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import re
import tempfile

from services.pipeline.runner import atomic_json
from services.runtime_config import configured_path, setting
from .collector import ROOT, ingestion


def api_key(path=None):
    for name in ("KMA_API_HUB_KEY", "KMA_API_KEY"):
        if os.environ.get(name, "").strip():
            return os.environ[name].strip()
    source = Path(path) if path else configured_path("credentials", root=ROOT)
    if source.is_file():
        for line in source.read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(r"\s*api\s*인증키\s*[:=]\s*(.*?)\s*", line, flags=re.I)
            if match:
                return match.group(1)
    return ""


def latest_issues(instant):
    # Official issuance may take several minutes to appear; use a 10-minute publication lag.
    threshold = instant.replace(tzinfo=None) - timedelta(minutes=setting("collection", "intervalMinutes"))
    candidates = [datetime.combine((threshold - timedelta(days=offset)).date(), datetime.min.time()).replace(hour=hour)
                  for offset in (0, 1) for hour in (2, 5, 8, 11, 14, 17, 20, 23)]
    return sorted((issue for issue in candidates if issue <= threshold), reverse=True)[:2]


def safe_code(error):
    current = error
    for _ in range(4):
        code = getattr(current, "code", None)
        if isinstance(code, int):
            return code
        current = getattr(current, "__cause__", None)
        if current is None:
            break
    return None


def forecast_to_intervals(items):
    ingestion()
    from kma_short_forecast_api import normalize_village_items, SHORT_CATEGORIES
    from historical_forecast_processor import ForecastInterval, _parse_amount
    grouped = {}
    for row in normalize_village_items(items, "기상청 API Hub 단기예보조회", SHORT_CATEGORIES):
        amount = _parse_amount(row.get("PCP", ""))
        if amount is None:
            continue
        issue = datetime.strptime(row["발표시각"], "%Y-%m-%d %H:%M")
        end = datetime.strptime(row["예보시각"], "%Y-%m-%d %H:%M")
        grouped.setdefault(issue, []).append(ForecastInterval(issue, end - timedelta(hours=1), end, amount, 1, "PCP"))
    return grouped


def update_forecast(output: Path, state: Path, instant=None, dry_run=False):
    from datetime import timezone
    instant = instant or datetime.now(timezone(timedelta(hours=9)))
    status = {"status": "starting", "source": "kma-api-hub", "attemptedAt": instant.isoformat(), "dirtyMonths": []}
    secret = api_key()
    if not secret:
        status["status"] = "credentials-missing"
        return status
    issues = latest_issues(instant)
    if dry_run:
        status.update(status="dry-run", issueAt=issues[0].isoformat())
        return status
    ingestion()
    from kma_short_forecast_api import _request_items, SHORT_API_URL
    cache = state / "kma-issued"
    cache.mkdir(parents=True, exist_ok=True)
    selected = None
    for issue in issues:
        file = cache / f"{issue:%Y%m%dT%H%M}.json"
        try:
            if file.exists():
                items = json.loads(file.read_text(encoding="utf-8-sig"))["items"]
            else:
                # Secret is passed only in process memory; never log URL or raw exception.
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    items = _request_items(SHORT_API_URL, issue.date(), issue.strftime("%H%M"), secret, 30)
                if items:
                    atomic_json(file, {"issueAt": issue.isoformat(), "fetchedAt": instant.isoformat(), "items": items})
            if items:
                selected = issue
                break
        except Exception as error:
            status.update(status="request-failed", errorType=type(error).__name__, errorCode=safe_code(error), stage="latest-issue-request")
            # Authentication/permission failures should not consume a second issue request.
            if status["errorCode"] in (401, 403):
                return status
    if selected is None:
        status.setdefault("errorType", "NoForecastItems")
        status["status"] = "unavailable"
        return status
    all_items = []
    # Up to two already cached issued forecasts can jointly cover the first forecast hour.
    for issue in issues:
        file = cache / f"{issue:%Y%m%dT%H%M}.json"
        if file.exists():
            all_items.extend(json.loads(file.read_text(encoding="utf-8-sig"))["items"])
    grouped = forecast_to_intervals(all_items)
    from historical_forecast_processor import build_historical_forecast_rows, OUTPUT_FIELDS
    from wrms_downloader import MonthRange
    day = instant.date()
    period = MonthRange(day.year, day.month, day, day)
    rows = build_historical_forecast_rows(period, grouped)
    now_naive = instant.replace(tzinfo=None)
    # Persist only anchors already observable now, without fabricating historical issue coverage.
    incoming = [row for row in rows if min(grouped, default=selected) <= datetime.strptime(row["기준시각"], "%Y-%m-%d %H:%M") <= now_naive]
    for row in incoming:
        row["자료원"] = "기상청 API Hub 단기예보조회 · 실제 발표 캐시"
    target = output / "historical_forecast_12h" / f"{day:%Y_%m}.csv"
    previous = {}
    if target.exists():
        with target.open(encoding="utf-8-sig", newline="") as stream:
            previous = {row["기준시각"]: row for row in csv.DictReader(stream)}
    previous.update({row["기준시각"]: row for row in incoming})
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=OUTPUT_FIELDS)
    writer.writeheader()
    writer.writerows(previous[key] for key in sorted(previous))
    payload = stream.getvalue().encode("utf-8-sig")
    if incoming and (not target.exists() or target.read_bytes() != payload):
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as file:
                temporary = Path(file.name)
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, target)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
        status["dirtyMonths"] = [f"{day:%Y_%m}"]
    current = incoming[-1] if incoming else {}
    status.update(status="available" if current.get("당시예보_자료가용") else "partial-coverage",
                  issueAt=selected.isoformat(), latestAnchor=current.get("기준시각"),
                  coverageHours=current.get("당시예보_피복시간_향후12시간(h)", 0))
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=configured_path("output"))
    parser.add_argument("--state", type=Path, default=configured_path("output") / "realtime")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = update_forecast(args.output, args.state, dry_run=args.dry_run)
    except Exception as error:
        result = {"status": "forecast-failed", "source": "kma-api-hub", "errorType": type(error).__name__, "stage": "forecast-processing", "dirtyMonths": []}
    if not args.dry_run:
        atomic_json(args.state / "kma-status.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] in ("available", "partial-coverage", "dry-run") else 2


if __name__ == "__main__":
    raise SystemExit(main())
