"""Causal observation-analog rainfall baseline for missing issued forecasts.

Uses only fixed historical observations through the 2023 calibration cutoff and
requires a complete six-hour observed context at the requested origin. This is
an illustrative analog estimate, never a substitute for an issued forecast.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from services.runtime_config import configured_path
import threading

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CALIBRATION_CUTOFF = pd.Timestamp('2023-12-31 23:50:00', tz='Asia/Seoul')
RAIN_COLUMN = '유역대표강우_근사_10분(mm)'
STEP = pd.Timedelta(minutes=10)
HISTORY_STEPS = 36
TARGET_STEPS = 72
CANDIDATE_STRIDE = 6
NEIGHBOR_COUNT = 48

_source_lock = threading.Lock()
_source_cache: dict[tuple, pd.DataFrame] = {}


def _local_timestamp(value) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        raise ValueError('origin must be a valid timestamp')
    return timestamp.tz_localize('Asia/Seoul') if timestamp.tzinfo is None else timestamp.tz_convert('Asia/Seoul')


def _feature(window: np.ndarray, timestamp: pd.Timestamp) -> np.ndarray:
    # Rain totals use observed 10-minute depths; the wet fraction describes event shape.
    day = timestamp.dayofyear - 1
    hour = timestamp.hour + timestamp.minute / 60
    return np.asarray([
        window[-6:].sum(), window[-18:].sum(), window.sum(),
        np.count_nonzero(window > 0) / len(window),
        np.sin(2 * np.pi * day / 365.2425), np.cos(2 * np.pi * day / 365.2425),
        np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24),
    ], dtype=float)


# Fixed domain scales, not fitted parameters: 1h, 3h, 6h rain (mm), wet fraction,
# and unit-amplitude cyclic coordinates for season and time of day.
_FEATURE_SCALE = np.asarray([5.0, 10.0, 15.0, 0.35, 0.7, 0.7, 0.7, 0.7])


def _as_series(times, values=None) -> pd.Series:
    if isinstance(times, pd.DataFrame):
        frame = times
        if values is None:
            if RAIN_COLUMN not in frame.columns:
                raise ValueError(f'missing rainfall column: {RAIN_COLUMN}')
            values = frame[RAIN_COLUMN].to_numpy()
        times = frame.index if not isinstance(frame.index, pd.RangeIndex) else frame['관측일시']
    elif isinstance(times, pd.Series) and values is None:
        values = times.to_numpy()
        times = times.index
    if values is None:
        raise ValueError('rainfall values are required')
    index = pd.DatetimeIndex(pd.to_datetime(times, errors='coerce'))
    if index.tz is None:
        index = index.tz_localize('Asia/Seoul')
    else:
        index = index.tz_convert('Asia/Seoul')
    numeric = pd.to_numeric(pd.Series(values), errors='coerce').to_numpy(dtype=float, copy=True)
    numeric[~np.isfinite(numeric) | (numeric < 0)] = np.nan
    series = pd.Series(numeric, index=index).dropna().groupby(level=0).last().sort_index()
    return series


def _regular_window(series: pd.Series, end: pd.Timestamp, steps: int) -> np.ndarray | None:
    index = pd.date_range(end=end, periods=steps, freq=STEP)
    if not index.isin(series.index).all():
        return None
    values = series.reindex(index).to_numpy(dtype=float)
    if len(values) != steps or not np.isfinite(values).all() or (values < 0).any():
        return None
    return values


def analog_forecast(times, values=None, origin=None) -> dict:
    """Return 72 ten-minute analog estimates; accepts timestamp/value arrays or a DataFrame.

    Candidate origins are sampled every six source rows (one hour). Each uses a
    fully observed prior six hours and a fully observed following twelve hours.
    Both candidate origin and target end must be within the frozen cutoff, and
    the complete candidate target must end no later than the request origin.
    """
    if origin is None:
        raise ValueError('origin is required')
    request_origin = _local_timestamp(origin)
    if request_origin.minute % 10 or request_origin.second or request_origin.microsecond:
        raise ValueError('origin must be on a 10-minute boundary')
    series = _as_series(times, values)
    context = _regular_window(series, request_origin, HISTORY_STEPS)
    if context is None:
        raise ValueError('a continuous six-hour nonnegative rainfall observation window is required')

    from numpy.lib.stride_tricks import sliding_window_view
    first = series.index.min().ceil('10min')
    last = min(CALIBRATION_CUTOFF - STEP * TARGET_STEPS, request_origin - STEP * TARGET_STEPS)
    if last < first:
        raise ValueError('no eligible historical rainfall analogs before the request origin')
    full_index = pd.date_range(start=first, end=series.index.max().floor('10min'), freq=STEP)
    values = series.reindex(full_index).to_numpy(dtype=float)
    # Each 108-sample window contains the 36-sample context and its 72-sample target.
    windows = sliding_window_view(values, HISTORY_STEPS + TARGET_STEPS)
    candidate_positions = np.flatnonzero((full_index.minute == 0) & (full_index <= last))
    starts = candidate_positions - (HISTORY_STEPS - 1)
    eligible = (starts >= 0) & (starts < len(windows))
    candidate_positions, starts = candidate_positions[eligible], starts[eligible]
    if not len(starts):
        raise ValueError('no complete eligible historical rainfall analogs')
    samples = windows[starts]
    complete = np.isfinite(samples).all(axis=1) & (samples >= 0).all(axis=1)
    samples, candidate_positions = samples[complete], candidate_positions[complete]
    if not len(samples):
        raise ValueError('no complete eligible historical rainfall analogs')
    contexts, targets = samples[:, :HISTORY_STEPS], samples[:, HISTORY_STEPS:]
    candidate_times = full_index.take(candidate_positions)
    days = candidate_times.dayofyear.to_numpy() - 1
    hours = candidate_times.hour.to_numpy() + candidate_times.minute.to_numpy() / 60
    features = np.column_stack((
        contexts[:, -6:].sum(axis=1), contexts[:, -18:].sum(axis=1), contexts.sum(axis=1),
        (contexts > 0).sum(axis=1) / HISTORY_STEPS,
        np.sin(2 * np.pi * days / 365.2425), np.cos(2 * np.pi * days / 365.2425),
        np.sin(2 * np.pi * hours / 24), np.cos(2 * np.pi * hours / 24),
    ))
    distances = np.linalg.norm((features - _feature(context, request_origin)) / _FEATURE_SCALE, axis=1)
    count = min(NEIGHBOR_COUNT, len(distances))
    selected = np.argpartition(distances, count - 1)[:count]
    selected = selected[np.argsort(distances[selected], kind='stable')]
    local_distance = distances[selected]
    weights = np.exp(-0.5 * np.square(local_distance / max(float(local_distance[0]) + 0.15, 0.15)))
    weights /= weights.sum()
    forecast = weights @ targets[selected]
    forecast = np.maximum(forecast, 0.0)
    forecast_times = pd.date_range(start=request_origin + STEP, periods=TARGET_STEPS, freq=STEP)
    return {
        'origin': request_origin.isoformat(),
        'points': [{'time': timestamp.isoformat(), 'predicted': float(value)} for timestamp, value in zip(forecast_times, forecast)],
        'provenance': 'observation-analog',
        'description': '관측 기반 참고 추정 · 공식 당시 예보 아님',
        'metadata': {
            'method': 'observation-analog',
            'futureObservationsUsed': False,
            'candidateTargetThrough': (candidate_times.take(selected).max() + STEP * TARGET_STEPS).isoformat(),
            'calibrationCutoff': CALIBRATION_CUTOFF.isoformat(),
            'inputThrough': request_origin.isoformat(),
            'candidateCount': len(features),
            'neighborCount': int(count),
        },
    }


def _load_observations(root: Path, origin: pd.Timestamp) -> pd.DataFrame:
    directory = configured_path('training', root=root)
    files = sorted(file for file in directory.glob('20??_??.csv') if file.stem <= origin.strftime('%Y_%m'))
    if not files:
        raise ValueError('no processed rainfall observations are available')
    signature = tuple((str(file.resolve()), file.stat().st_mtime_ns, file.stat().st_size) for file in files)
    with _source_lock:
        cached = _source_cache.get(signature)
        if cached is not None:
            return cached.copy()
    frames = []
    for file in files:
        frame = pd.read_csv(file, encoding='utf-8-sig', usecols=['관측일시', RAIN_COLUMN])
        parsed = pd.to_datetime(frame['관측일시'], errors='coerce')
        if parsed.dt.tz is None:
            parsed = parsed.dt.tz_localize('Asia/Seoul')
        else:
            parsed = parsed.dt.tz_convert('Asia/Seoul')
        values = pd.to_numeric(frame[RAIN_COLUMN], errors='coerce')
        frames.append(pd.DataFrame({'time': parsed, RAIN_COLUMN: values}).dropna(subset=['time']))
    result = pd.concat(frames, ignore_index=True).sort_values('time').drop_duplicates('time', keep='last')
    result = result.set_index('time')
    with _source_lock:
        _source_cache.clear()
        _source_cache[signature] = result
    return result.copy()


def infer(origin, root: Path = ROOT) -> dict:
    """Infer from bounded, cached processed observations; this does not fit a model."""
    timestamp = _local_timestamp(origin)
    frame = _load_observations(Path(root), timestamp)
    return analog_forecast(frame, origin=timestamp)
