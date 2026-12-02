"""Export actual Adaptive V3 results from an already executed notebook; never infer or fit."""
from collections.abc import Mapping
import json
from pathlib import Path

DEFAULT_ORIGIN = '2025-07-17T22:00:00+09:00'
NOTEBOOK_SOURCE = 'notebooks/Nomal_water/v4+v7/reservoir_v7_loaded_adaptive_router_v3_holdout_replay.ipynb'


def export_water_v3(namespace, output_path, origin=DEFAULT_ORIGIN):
    """Export 72 EL.m points from notebook globals() or an existing replay r.

    HYBRID_TEST_PATH and r['hybrid_path'] are delta H, so current level is
    added once. Naive observation timestamps mean Asia/Seoul. No fallback,
    interpolation, inference, future truth, or notebook execution occurs.
    """
    import numpy as np
    import pandas as pd

    if not isinstance(namespace, Mapping):
        raise TypeError('Expected notebook globals() or replay result mapping')

    def local_time(value):
        result = pd.Timestamp(value)
        if pd.isna(result):
            raise ValueError('Missing origin timestamp')
        if result.tzinfo is None:
            result = result.tz_localize('Asia/Seoul')
        return result.tz_convert('Asia/Seoul')

    wanted = local_time(origin)
    if wanted.second or wanted.microsecond or wanted.nanosecond or wanted.minute % 10:
        raise ValueError('origin must be on a 10-minute observation boundary')
    required = {'HYBRID_TEST_PATH', 'current_test', 'test_current_times'}
    if required.issubset(namespace):
        times = pd.DatetimeIndex([local_time(t) for t in namespace['test_current_times']])
        paths = np.asarray(namespace['HYBRID_TEST_PATH'])
        levels = np.asarray(namespace['current_test'])
        if paths.shape != (len(times), 72) or levels.shape != (len(times),):
            raise ValueError('Required alignment: times/current=(N,), HYBRID_TEST_PATH=(N,72)')
        matches = np.flatnonzero(times == wanted)
        if len(matches) != 1:
            raise ValueError(f'Expected exactly one V3 origin, found {len(matches)}: {wanted}')
        index = int(matches[0])
        delta = np.asarray(paths[index], dtype=float)
        current = float(levels[index])
        mode = 'HYBRID_TEST_PATH'
        config = namespace.get('SELECTED_ROUTER_CFG')
        approval = namespace.get('ROUTER_APPROVED')
    elif {'origin', 'current_level', 'hybrid_path'}.issubset(namespace):
        if local_time(namespace['origin']) != wanted:
            raise ValueError('Replay origin must exactly match requested origin')
        delta = np.asarray(namespace['hybrid_path'], dtype=float)
        current = float(namespace['current_level'])
        mode = 'replay.hybrid_path'
        config = namespace.get('router_cfg')
        approval = None
    else:
        raise ValueError('Existing Adaptive V3 output required; V4/V7 caches cannot substitute')
    if delta.shape != (72,) or not np.isfinite(delta).all() or not np.isfinite(current):
        raise ValueError('Expected 72 finite deltas and a finite current level')
    future = pd.date_range(wanted + pd.Timedelta(minutes=10), periods=72, freq='10min')
    payload = {
        'model': 'Adaptive V3 Holdout', 'origin': wanted.isoformat(),
        'unit': 'EL.m', 'intervalMinutes': 10, 'horizonMinutes': 720,
        'currentLevel': current, 'source': NOTEBOOK_SOURCE, 'exportedVariable': mode,
        'points': [{'time': t.isoformat(), 'predicted': float(v)}
                   for t, v in zip(future, current + delta)],
    }
    if approval is not None:
        payload['holdoutApproved'] = bool(approval)
    if config is not None:
        payload['routerConfig'] = {str(k): v.item() if isinstance(v, np.generic) else v
                                   for k, v in config.items()}
    destination = Path(output_path).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    return payload
