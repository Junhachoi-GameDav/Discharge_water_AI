"""Spillway V2 scenario adapted from the water-balance replay notebook."""
from functools import lru_cache

import numpy as np
import pandas as pd

from services.runtime_config import configured_path
from .history_resources import csv as cached_csv

TARGET = '여수토(수문) 방류량(m3)'
MODEL = '여수토 V2 물수지 추정'
SERIES = 'spillway-gate-v2'
UNIT = 'ON/OFF'
DESCRIPTION = 'WRMS 여수토 양수 기록과 V2 상태 추정 비교 · 수문 개폐 실측이 아닙니다.'
TIME, LEVEL, STORAGE, INTAKE = '관측일시', '저수위(EL.m)', '저수량(㎥)', '취수공 방류량(m3)'


def observed_state(value):
    return int(value > 0) if value is not None and np.isfinite(value) and value >= 0 else None


@lru_cache(maxsize=4)
def calibration(files, cutoff):
    rows = []
    for filename, _, _ in files:
        frame = cached_csv(pd, filename, encoding='utf-8-sig', usecols=[TIME, LEVEL, STORAGE])
        rows.append(frame)
    if not rows:
        return None
    frame = pd.concat(rows, ignore_index=True).drop_duplicates(TIME, keep='last')
    frame = frame.loc[pd.to_datetime(frame[TIME], errors='coerce') <= cutoff]
    levels = pd.to_numeric(frame[LEVEL], errors='coerce')
    storage = pd.to_numeric(frame[STORAGE], errors='coerce')
    valid = levels.between(0, 1000) & np.isfinite(storage) & (storage > 0)
    if valid.sum() < 30:
        return None
    curve = storage[valid].groupby(levels[valid].round(3)).median().sort_index()
    if len(curve) < 5 or curve.max() - curve.min() < 1:
        return None
    return curve.index.to_numpy(), np.maximum.accumulate(curve.to_numpy()), levels[valid].quantile(.995)


def predict(origin, water):
    """Return an aligned 72-step scenario, or no forecast when inputs are insufficient."""
    start = pd.Timestamp(origin).tz_convert('Asia/Seoul')
    naive = start.tz_localize(None)
    expected = pd.date_range(start + pd.Timedelta(minutes=10), periods=72, freq='10min')
    if pd.Timestamp(water['origin']) != start or [pd.Timestamp(p['time']) for p in water['points']] != list(expected):
        return []
    directory = configured_path('training')
    paths = sorted(directory.glob('20??_??.csv'))
    cutoff = min(pd.Timestamp('2023-12-31 23:50'), naive)
    files = tuple((p, p.stat().st_mtime_ns, p.stat().st_size)
                  for p in paths if p.stem <= cutoff.strftime('%Y_%m'))
    fitted = calibration(files, cutoff)
    if fitted is None:
        return []
    heights, volumes, gate = fitted
    first = naive - pd.Timedelta(hours=6, minutes=10)
    rows = [cached_csv(pd, p, encoding='utf-8-sig', usecols=[TIME, LEVEL, STORAGE, INTAKE])
            for p in paths if first.strftime('%Y_%m') <= p.stem <= naive.strftime('%Y_%m')]
    if not rows:
        return []
    frame = pd.concat(rows, ignore_index=True)
    frame[TIME] = pd.to_datetime(frame[TIME], errors='coerce')
    frame = frame.drop_duplicates(TIME, keep='last').set_index(TIME)
    frame = frame.reindex(pd.date_range(first, naive, freq='10min'))
    stage, storage, intake = (pd.to_numeric(frame[key], errors='coerce').to_numpy(float)
                              for key in (LEVEL, STORAGE, INTAKE))
    # The notebook assumes the intake column is a daily volume.
    intake = intake[1:] / 144
    delta = np.diff(storage)
    valid = np.isfinite(delta) & np.isfinite(intake) & (intake >= 0)
    clean = valid & (stage[1:] < gate)
    if clean.sum() < 6:
        clean = valid
    if clean.sum() < 3:
        return []
    supply = max(0, float(np.median((delta + intake)[clean])))
    current_intake = float(np.median(intake[valid][-12:]))
    levels = np.array([stage[-1], *(p['predicted'] for p in water['points'])], dtype=float)
    if not np.all(np.isfinite(levels) & (levels >= heights[0]) & (levels <= heights[-1])):
        return []
    change = np.diff(np.interp(levels, heights, volumes))
    candidate = (levels[1:] >= gate) & (supply - current_intake - change >= 30)
    on, positive, negative = False, 0, 0
    points = []
    for time, active in zip(expected, candidate):
        positive = positive + 1 if active else 0
        negative = 0 if active else negative + 1
        if positive >= 2:
            on = True
        elif negative >= 3:
            on = False
        points.append({'time': time.isoformat(), 'predicted': int(on)})
    return points
