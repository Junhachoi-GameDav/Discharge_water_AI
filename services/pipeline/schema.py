"""Strict publication contract for the Next.js dashboard snapshot."""
from datetime import datetime, timedelta
import math

UNAVAILABLE = {"unavailable", "needs-export"}


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be ISO text")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timestamp requires timezone")
    return result


def number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_dashboard(data):
    if not isinstance(data, dict) or not text(data.get("mode")):
        raise ValueError("dashboard mode is required")
    timestamp(data.get("generatedAt"))
    origin = timestamp(data.get("origin"))
    reservoir = data.get("reservoir")
    if not isinstance(reservoir, dict) or not all(text(reservoir.get(key)) for key in ("id", "name", "location")):
        raise ValueError("reservoir identity is required")
    for key in ("storage", "storageRate", "floodLevel", "fullLevel", "deadLevel", "totalCapacity", "effectiveCapacity"):
        if key in reservoir and not number(reservoir[key]):
            raise ValueError("reservoir measures must be finite")
    models = data.get("models")
    if not isinstance(models, dict):
        raise ValueError("models are required")
    for key in ("waterLevel", "rainfall", "release"):
        model = models.get(key)
        if not isinstance(model, dict) or not all(text(model.get(field)) for field in ("name", "unit", "source", "status")):
            raise ValueError("model metadata is required")
        if timestamp(model.get("origin")) != origin:
            raise ValueError("model origins must agree")
        points = model.get("points")
        if not isinstance(points, list) or not points:
            raise ValueError("model points are required")
        previous, predictions = None, []
        for point in points:
            if not isinstance(point, dict) or not all(field in point for field in ("time", "actual", "predicted")):
                raise ValueError("point fields are required")
            instant = timestamp(point["time"])
            if (instant - origin).total_seconds() % 600 != 0:
                raise ValueError("points must lie on a ten-minute grid")
            if previous is not None and instant - previous != timedelta(minutes=10):
                raise ValueError("points must be sorted, unique, and contiguous")
            previous = instant
            for field in ("actual", "predicted"):
                if point[field] is not None and not number(point[field]):
                    raise ValueError("point values must be finite numbers or null")
            if "horizonHours" in point and not number(point["horizonHours"]):
                raise ValueError("horizon must be finite")
            if instant > origin and point["predicted"] is not None:
                predictions.append(instant)
        if model["status"] in UNAVAILABLE:
            if predictions:
                raise ValueError("unavailable model cannot publish future predictions")
        elif predictions != [origin + timedelta(minutes=10 * step) for step in range(1, 73)]:
            raise ValueError("available model requires all 72 future predictions")
        metrics = model.get("metrics", [])
        if not isinstance(metrics, list) or any(not isinstance(item, dict) or not text(item.get("label")) or not (isinstance(item.get("value"), str) or number(item.get("value"))) for item in metrics):
            raise ValueError("metrics must contain displayable label/value pairs")
