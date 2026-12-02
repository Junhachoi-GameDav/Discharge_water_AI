"""Validated shared runtime settings for the repository's Python services."""
from __future__ import annotations
import copy
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

REPOSITORY = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_FILE = REPOSITORY / "config.json"
DEFAULTS = {
    "schemaVersion": 1,
    "server": {"host": "0.0.0.0", "port": 3000},
    "paths": {
        "python": "C:/Users/user/anaconda3/envs/mldlstudy/python.exe",
        "output": "output",
        "training": "output/processed_training",
        "waterModel": "output/processed_training/v7_retrained_updated_2019_01",
        "releaseModel": "output/processed_training/release_v3_dual_expert/models",
        "snapshot": "apps/web/public/data/dashboard.json",
        "credentials": "services/ingestion/password.txt",
    },
    "collection": {
        "intervalMinutes": 10,
        "wrmsUrl": "https://rawris-am.ekr.or.kr/wrms",
        "geumriverUrl": "https://www.geumriver.go.kr",
        "kmaPortalUrl": "https://data.kma.go.kr",
        "kmaForecastUrl": "https://apihub.kma.go.kr/api/typ02/openApi/VilageFcstInfoService_2.0",
        "kmaGridUrl": "https://apihub.kma.go.kr/api/typ01/cgi-bin/url/nph-dfs_shrt_grd",
        "kmaRadarUrl": "https://apis.data.go.kr/1360000/RadarObsInfoService/getNationalRadarRn",
        "kmaVillageUrl": "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0",
    },
}


def config_file(path: str | Path | None = None) -> Path:
    selected = path if path is not None else os.environ.get("HYDRO_CONFIG_FILE")
    if not selected:
        return DEFAULT_CONFIG_FILE.resolve()
    candidate = Path(selected).expanduser()
    if not candidate.is_absolute():
        candidate = REPOSITORY / candidate
    return candidate.resolve()


def _validate_url(value: object, key: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"collection.{key} must be an absolute HTTP URL")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError(f"collection.{key} must be an absolute HTTP URL")


def load_config(path: str | Path | None = None) -> dict:
    """Load schemaVersion 1 settings; a missing default file keeps legacy defaults."""
    source = config_file(path)
    if not source.exists():
        if path is not None or os.environ.get("HYDRO_CONFIG_FILE"):
            raise ValueError(f"runtime config file does not exist: {source}")
        return copy.deepcopy(DEFAULTS)
    try:
        raw = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("runtime config is unreadable or invalid JSON") from exc
    if not isinstance(raw, dict) or isinstance(raw.get("schemaVersion"), bool) or raw.get("schemaVersion") != 1:
        raise ValueError("runtime config schemaVersion 1 is required")
    result = copy.deepcopy(DEFAULTS)
    for section in ("server", "paths", "collection"):
        value = raw.get(section, {})
        if not isinstance(value, dict):
            raise ValueError(f"{section} must be an object")
        result[section].update(value)
    host, port = result["server"].get("host"), result["server"].get("port")
    if not isinstance(host, str) or not host.strip():
        raise ValueError("server.host must be a nonempty string")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("server.port must be an integer from 1 to 65535")
    for key, value in result["paths"].items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"paths.{key} must be a nonempty path")
    interval = result["collection"].get("intervalMinutes")
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= 1440:
        raise ValueError("collection.intervalMinutes must be an integer from 1 to 1440")
    for key, value in result["collection"].items():
        if key.lower().endswith("url"):
            _validate_url(value, key)
    return result


def setting(section: str, key: str, *, config: dict | None = None):
    current = config if config is not None else load_config()
    return current[section][key]


def configured_path(key: str, *, root: str | Path | None = None, config: dict | None = None, source_path: str | Path | None = None) -> Path:
    """Resolve a configured path from the config directory; custom test roots keep legacy layout."""
    current = config if config is not None else load_config()
    value = Path(current["paths"][key]).expanduser()
    if value.is_absolute():
        return value.resolve()
    source = config_file(source_path)
    base = source.parent
    if root is not None and Path(root).resolve() != REPOSITORY:
        base = Path(root).resolve()
    return (base / value).resolve()


def training_directory(output_dir: str | Path) -> Path:
    output = Path(output_dir).resolve()
    configured_output = configured_path("output")
    if output == configured_output:
        return configured_path("training")
    return output / "processed_training"
