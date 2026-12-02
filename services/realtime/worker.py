"""Clock-aligned ten-minute worker. Scheduler uses --once; foreground mode stays alive."""
from __future__ import annotations
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.pipeline.runner import AlreadyRunning, atomic_json, exclusive_lock, publish_snapshot
from services.runtime_config import configured_path, setting
if __package__:
    from .collector import credentials_present, ingestion, merge_csv, merge_xls
    from .forecast import api_key as kma_api_key
else:
    from services.realtime.collector import credentials_present, ingestion, merge_csv, merge_xls
    from services.realtime.forecast import api_key as kma_api_key

KST = timezone(timedelta(hours=9))


def clock():
    return datetime.now(KST)


def next_boundary(instant, interval_minutes=None):
    interval = interval_minutes or setting("collection", "intervalMinutes")
    base = instant.replace(second=0, microsecond=0)
    minute_of_day = base.hour * 60 + base.minute
    remainder = minute_of_day % interval
    return base + timedelta(minutes=interval - remainder if remainder else interval)


def planned_days(instant, available_times, lookback_days=7, max_days=2, attempted_days=None):
    today = instant.date()
    available = set(available_times)
    origin = instant.replace(tzinfo=None, second=0, microsecond=0, minute=instant.minute // 10 * 10)
    # Frozen V3 needs 96h plus feature context. Bootstrap only the bounded 120h window.
    start = origin - timedelta(hours=120)
    missing_days = set()
    cursor = start
    while cursor <= origin:
        if cursor not in available:
            missing_days.add(cursor.date())
        cursor += timedelta(minutes=10)
    window = sorted(time for time in available if start <= time <= origin)
    history_ready = bool(window) and window[0] <= start + timedelta(hours=1) and window[-1] >= origin - timedelta(minutes=30) and len(window) >= 0.9 * 721
    if not history_ready and len(missing_days) > max_days:
        return [today] + [day for day in sorted(missing_days, reverse=True) if day != today][:5]
    chosen = [today]
    overlap = instant - timedelta(hours=1)
    if overlap.date() < today:
        chosen.append(overlap.date())
    for offset in range(1, lookback_days + 1):
        day = today - timedelta(days=offset)
        day_start = datetime.combine(day, datetime.min.time())
        last_attempt = (attempted_days or {}).get(day.isoformat())
        if last_attempt and instant - datetime.fromisoformat(last_attempt) < timedelta(hours=1):
            continue
        if any(day_start + timedelta(minutes=10 * step) not in available for step in range(144)) and day not in chosen:
            chosen.append(day)
        if len(chosen) >= max_days:
            break
    return chosen[:max_days]

def observed_times(output, instant):
    ingestion()
    from data_normalizer import read_wrms_rows, parse_datetime
    from .collector import finite_level
    times = set()
    keys = {(instant - timedelta(days=i)).strftime("%Y_%m") for i in range(40)}
    for key in keys:
        path = output / f"{key}.xls"
        if path.exists():
            _, rows = read_wrms_rows([path])
            times.update(t for row in rows if finite_level(row) and (t := parse_datetime(row[4])) is not None and t <= instant.replace(tzinfo=None))
    return times


def run_command(argv, timeout):
    options = {"cwd": ROOT, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "shell": False}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    process = subprocess.Popen(argv, **options)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        # Kill the whole browser/inference tree before releasing the worker lock.
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=15)
        return 124


def cycle(output: Path, state: Path, python: str, dry_run=False):
    instant = clock()
    status = {"status": "starting", "attemptedAt": instant.isoformat(), "intervalMinutes": setting("collection", "intervalMinutes"),
              "nextAttemptAt": next_boundary(instant).isoformat(), "source": "wrms", "live": False,
              "credentialsPresent": credentials_present(),
              "optionalSources": {"kmaForecast": "configured" if kma_api_key() else "credentials-missing",
                                  "radar": "configured-not-connected" if os.environ.get("DATA_GO_KR_SERVICE_KEY") else "credentials-missing"}}
    def save():
        atomic_json(state / "status.json", status)
        atomic_json(configured_path("snapshot").parent / "realtime-status.json", status)
        return status
    try:
        with exclusive_lock(state / "worker.lock"):
            status["stage"] = "inspect-watermark"
            progress_file = state / "progress.json"
            progress = json.loads(progress_file.read_text(encoding="utf-8-sig")) if progress_file.exists() else {}
            known = observed_times(output, instant)
            latest = max(known) if known else None
            status["lastActualAt"] = latest.replace(tzinfo=KST).isoformat() if latest else None
            status["freshnessMinutes"] = round((instant.replace(tzinfo=None) - latest).total_seconds() / 60, 2) if latest else None
            days = planned_days(instant, known, attempted_days=progress.get("attemptedDays", {}))
            status["plannedDays"] = [day.isoformat() for day in days]
            status["warmingUp"] = len(days) > 2
            if status["warmingUp"]:
                status["status"] = "warming-up"
            if not credentials_present():
                status["status"] = "credentials-missing"
                return save()
            if dry_run:
                status["status"] = "dry-run"
                return save()
            dirty = set(progress.get("pendingMonths", []))
            run = state / "runs" / (instant.strftime("%Y%m%dT%H%M%S-") + uuid.uuid4().hex[:8])
            run.mkdir(parents=True)
            status["runId"] = run.name
            status["collections"] = []
            save()
            daily = []
            deadline = time.monotonic() + 480
            status["stage"] = "collect"
            for day in days:
                if time.monotonic() >= deadline - 120:
                    status["collectionBudgetExhausted"] = True
                    break
                staging = run / day.isoformat()
                code = run_command([python, "-m", "services.realtime.collector", "--day", day.isoformat(), "--output", str(staging), "--timeout", "30"], min(130, max(1, deadline - time.monotonic() - 120)))
                source_status = {"day": day.isoformat(), "exitCode": code}
                details = staging / "source-status.json"
                if details.exists():
                    safe = json.loads(details.read_text(encoding="utf-8-sig"))
                    source_status.update({key: safe[key] for key in ("status", "errorType", "errorStage", "rows", "geumriver") if key in safe})
                status["collections"].append(source_status)
                progress.setdefault("attemptedDays", {})[day.isoformat()] = clock().isoformat()
                atomic_json(progress_file, progress)
                source = staging / f"{day:%Y_%m_%d}.xls"
                if source.exists():
                    daily.append(source)
                    for directory in ("geumriver", "basin_hydrology"):
                        source_csv = staging / directory / f"{day:%Y_%m}.csv"
                        if merge_csv(source_csv, output / directory / source_csv.name):
                            dirty.add(f"{day:%Y_%m}")
            status["stage"] = "merge"
            if daily:
                result = merge_xls(daily, output)
                dirty.update(result["dirty_months"])
            status["stage"] = "forecast"
            forecast_code = run_command([python, "-m", "services.realtime.forecast", "--output", str(output), "--state", str(state)], min(90, max(1, deadline - time.monotonic() - 120)))
            forecast_status_path = state / "kma-status.json"
            status["forecastExitCode"] = forecast_code
            if forecast_status_path.exists():
                forecast_status = json.loads(forecast_status_path.read_text(encoding="utf-8-sig"))
                status["forecast"] = {key: forecast_status[key] for key in ("status", "issueAt", "latestAnchor", "coverageHours", "errorType", "errorCode") if key in forecast_status}
                if forecast_code == 0:
                    dirty.update(forecast_status.get("dirtyMonths", []))
            progress["pendingMonths"] = sorted(dirty)
            atomic_json(progress_file, progress)
            times = observed_times(output, instant)
            latest = max(times) if times else None
            status["lastActualAt"] = latest.replace(tzinfo=KST).isoformat() if latest else None
            status["freshnessMinutes"] = round((instant.replace(tzinfo=None) - latest).total_seconds() / 60, 2) if latest else None
            status["dirtyMonths"] = sorted(dirty)
            if not dirty:
                status["status"] = "no-new-data" if all(item["exitCode"] == 0 for item in status["collections"]) else "collection-failed"
                return save()
            status["stage"] = "process"
            process_code = run_command([python, "-m", "services.realtime.collector", "--output", str(output), "--process-month", *sorted(dirty)], min(90, max(1, deadline - time.monotonic() - 60)))
            status["processExitCode"] = process_code
            if process_code:
                status["status"] = "process-failed"
                return save()
            candidate = run / "candidate.json"
            status["stage"] = "infer"
            inference = run_command([python, "scripts/build_dashboard_snapshot.py", "--origin", "latest", "--output", str(candidate), "--archive-issued"], min(180, max(1, deadline - time.monotonic())))
            status["inferenceExitCode"] = inference
            if inference or not candidate.exists():
                status["status"] = "inference-failed"
                return save()
            status["stage"] = "publish"
            publish_snapshot(candidate, configured_path("snapshot"))
            progress["pendingMonths"] = []
            progress["lastPublishedAt"] = clock().isoformat()
            atomic_json(progress_file, progress)
            # Never claim LIVE merely because this job ran. Freshness is separate evidence.
            status["status"] = "published"
            status["publishedAt"] = progress["lastPublishedAt"]
            status["actualFresh"] = status["freshnessMinutes"] is not None and status["freshnessMinutes"] <= 30
            return save()
    except AlreadyRunning:
        return {"status": "locked", "attemptedAt": instant.isoformat()}
    except Exception as failure:
        status["status"] = "worker-failed"
        status["errorType"] = type(failure).__name__
        return save()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", type=Path, default=configured_path("output"))
    parser.add_argument("--state", type=Path, default=configured_path("output") / "realtime")
    parser.add_argument("--python", default=str(configured_path("python")))
    args = parser.parse_args(argv)
    while True:
        result = cycle(args.output.resolve(), args.state.resolve(), args.python, args.dry_run)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if args.once or args.dry_run:
            return 0 if result["status"] in ("published", "no-new-data", "dry-run") else 2
        deadline = next_boundary(clock(), setting("collection", "intervalMinutes"))
        while clock() < deadline:
            time.sleep(min(30, max(0.1, (deadline - clock()).total_seconds())))


if __name__ == "__main__":
    raise SystemExit(main())
