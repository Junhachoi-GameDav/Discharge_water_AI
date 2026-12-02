"""Run only reviewed argv commands and atomically publish validated JSON."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
from .schema import validate_dashboard
from services.runtime_config import configured_path

STAGES = ("collect", "process", "infer", "publish")
REPOSITORY = Path(__file__).resolve().parents[2]


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path: Path, data):
    """Replace a JSON file only after complete serialization, write, and fsync."""
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pipeline-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def publish_snapshot(source: Path, destination: Path):
    """Invalid/partial candidates cannot replace the last successful snapshot."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise ValueError("candidate and destination must differ")
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    validate_dashboard(data)
    atomic_json(destination, data)


class AlreadyRunning(RuntimeError):
    pass


@contextmanager
def exclusive_lock(path: Path):
    """Atomic mkdir works across Windows/Unix processes. Never steal stale locks."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.mkdir()
    except FileExistsError:
        raise AlreadyRunning("pipeline lock is held") from None
    try:
        atomic_json(path / "owner.json", {"pid": os.getpid(), "started_at": now()})
        yield
    finally:
        (path / "owner.json").unlink(missing_ok=True)
        path.rmdir()


def resolved_path(value, root):
    path = Path(value)
    return path if path.is_absolute() else Path(root) / path


def prepare_commands(config, run_dir, root):
    commands, missing = {}, []
    stages = config.get("stages", {})
    if not isinstance(stages, dict):
        raise ValueError("stages must be an object")
    for stage in STAGES:
        spec = stages.get(stage, {})
        if not isinstance(spec, dict):
            raise ValueError("stage must be an object")
        argv = spec.get("command", [])
        if not isinstance(argv, list) or any(not isinstance(arg, str) or not arg for arg in argv):
            raise ValueError("commands must be arrays of nonempty strings")
        if not argv:
            missing.append(stage)
            continue
        replacements = {"{python}": sys.executable, "{run_dir}": str(run_dir), "{repo}": str(root)}
        for old, new in replacements.items():
            argv = [arg.replace(old, new) for arg in argv]
        timeout = spec.get("timeout_seconds", 900)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 86400:
            raise ValueError("timeout_seconds must be in (0, 86400]")
        required_env = spec.get("required_env", [])
        if not isinstance(required_env, list) or any(not isinstance(key, str) or not key for key in required_env):
            raise ValueError("required_env must list environment variable names")
        commands[stage] = {"command": argv, "timeout": timeout, "required_env": required_env}
    if "publish" in commands:
        # The final stage is always our atomic publisher. Never run a configurable shell copy.
        argv = commands["publish"]["command"]
        prefix = [sys.executable, "-m", "services.pipeline", "publish", "--source"]
        if len(argv) != 8 or argv[:5] != prefix or argv[6] != "--destination":
            raise ValueError("publish must use the built-in atomic publisher")
        source, destination = Path(argv[5]), resolved_path(argv[7], root)
        if source.resolve() != (run_dir / "candidate.json").resolve():
            raise ValueError("publish source must be {run_dir}/candidate.json")
        if destination.resolve() == source.resolve():
            raise ValueError("publish destination must differ from candidate")
    return commands, missing


def run_pipeline(config_path: Path, *, dry_run=True, root=REPOSITORY):
    root = Path(root).resolve()
    config = json.loads(Path(config_path).read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict) or config.get("version") != 1:
        raise ValueError("configuration version 1 is required")
    state = resolved_path(config.get("state_dir", str(configured_path("output", root=root) / "pipeline")), root).resolve()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:10]
    run_dir = state / "runs" / run_id
    manifest = {"run_id": run_id, "started_at": now(), "mode": "dry-run" if dry_run else "execute",
                "status": "running", "stages": [], "missing_stages": []}
    # No argv, environment values, child output, or exception text enters the manifest.
    with exclusive_lock(state / "pipeline.lock"):
        run_dir.mkdir(parents=True)
        path = run_dir / "manifest.json"
        try:
            commands, missing = prepare_commands(config, run_dir, root)
            manifest["missing_stages"] = missing
            manifest["stages"] = [{"name": name, "status": "not-configured" if name in missing else "planned"} for name in STAGES]
            if missing:
                manifest["status"] = "not-configured"
            elif dry_run:
                manifest["status"] = "dry-run"
            elif config.get("command_config_enabled") is not True:
                manifest["status"] = "disabled"
            elif any(not os.environ.get(key) for spec in commands.values() for key in spec["required_env"]):
                manifest["status"] = "environment-missing"
            else:
                atomic_json(path, manifest)
                for record in manifest["stages"]:
                    name = record["name"]
                    record.update(status="running", started_at=now())
                    atomic_json(path, manifest)
                    spec = commands[name]
                    try:
                        completed = subprocess.run(spec["command"], cwd=root, shell=False,
                                                   timeout=spec["timeout"], stdin=subprocess.DEVNULL,
                                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                   check=False)
                        record["exit_code"] = completed.returncode
                        record["status"] = "success" if completed.returncode == 0 else "failed"
                    except subprocess.TimeoutExpired:
                        record["status"] = "timeout"
                    except OSError:
                        record["status"] = "launch-failed"
                    record["finished_at"] = now()
                    if record["status"] != "success":
                        manifest["status"] = "failed"
                        for pending in manifest["stages"]:
                            if pending["status"] == "planned":
                                pending["status"] = "skipped"
                        break
                    atomic_json(path, manifest)
                else:
                    manifest["status"] = "success"
        except (ValueError, TypeError, KeyError):
            manifest["status"] = "invalid-config"
        finally:
            manifest["finished_at"] = now()
            atomic_json(path, manifest)
    return manifest, path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run")
    run.add_argument("--config", type=Path, default=REPOSITORY / "infra/pipeline.example.json")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="default; never launches configured commands")
    mode.add_argument("--execute", action="store_true", help="requires reviewed command_config_enabled=true")
    publish = sub.add_parser("publish")
    publish.add_argument("--source", type=Path, required=True)
    publish.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "publish":
            publish_snapshot(args.source, args.destination)
            return 0
        manifest, path = run_pipeline(args.config, dry_run=not args.execute)
        print(json.dumps({"status": manifest["status"], "manifest": str(path)}, ensure_ascii=False))
        return 0 if manifest["status"] in ("success", "dry-run") else 2
    except AlreadyRunning:
        print('{"status":"locked"}')
        return 3
    except (OSError, ValueError, TypeError):
        print('{"status":"error","detail":"check configuration and input files"}')
        return 2
