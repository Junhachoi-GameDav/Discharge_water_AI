"""Run one frozen Adaptive Router V3 prediction using trusted local artifacts.

Example (the existing mldlstudy environment contains TensorFlow and XGBoost):
  python -m services.inference.water_level --origin latest --output output/water_v3_dashboard.json
No notebook execution, model fitting, policy tuning, or future observation input.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from .history_resources import csv as cached_csv, model as cached_model
from services.runtime_config import configured_path
ROOT = Path(__file__).resolve().parents[2]
RUN_REL = 'output/processed_training/v7_retrained_updated_2019_01'
ARTIFACTS = (
    'v7_runtime_config.joblib', 'v4_normal/config.json',
    'v4_normal/context_imputer.pkl', 'v4_normal/context_scaler.pkl',
    'v4_normal/normal_trajectory.weights.h5', 'v4_normal/past_imputer.pkl',
    'v4_normal/past_scaler.pkl', 'v4_normal/path_bases.npy',
    'xgb/down_sr_bundle_v4.joblib', 'xgb/hybrid_xgb_bundle_v2.joblib',
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def load_policy(root: Path, policy_path: Path):
    policy = json.loads(policy_path.read_text(encoding='utf-8-sig'))
    if policy.get('schemaVersion') != 1 or policy.get('routerApproved') is not True:
        raise ValueError('An approved schemaVersion 1 frozen policy is required')
    if not str(policy['calibrationThrough']).startswith('2024-12-31'):
        raise ValueError('Only the frozen through-2024 calibration is permitted')
    artifact_dir = configured_path("waterModel", root=root)
    for relative in ARTIFACTS:
        expected = policy['artifactSha256'].get(relative)
        if not expected or sha256(artifact_dir / relative) != expected:
            raise ValueError(f'Artifact SHA256 mismatch: {relative}')
    return policy, artifact_dir


def validate_core_provenance(policy, core):
    if core.NOTEBOOK_SHA256 != policy['notebookSha256']:
        raise ValueError('Static inference core and policy provenance differ')


def local_origin(value, pd):
    time = pd.Timestamp(value)
    if pd.isna(time):
        raise ValueError('origin is not a timestamp')
    time = time.tz_localize('Asia/Seoul') if time.tzinfo is None else time.tz_convert('Asia/Seoul')
    if time.second or time.microsecond or time.nanosecond or time.minute % 10:
        raise ValueError('origin must be on a 10-minute boundary')
    return time


def load_input(csv_dir, wanted, core, pd, np):
    """Read local monthly CSVs, retaining only [origin-120h, origin]."""
    files = sorted(csv_dir.glob('20??_??.csv'))
    if not files:
        raise FileNotFoundError(f'No monthly observation CSVs in {csv_dir}')
    if wanted == 'latest':
        for candidate in reversed(files):
            probe = cached_csv(pd,candidate, encoding='utf-8-sig', usecols=[core.TIME_COL, core.LEVEL_COL])
            times = pd.to_datetime(probe[core.TIME_COL], errors='coerce')
            valid = times.notna() & pd.to_numeric(probe[core.LEVEL_COL], errors='coerce').notna()
            if valid.any():
                wanted = local_origin(times[valid].max(), pd)
                break
        else:
            raise ValueError('No finite observation available for latest origin')
    else:
        wanted = local_origin(wanted, pd)
    naive = wanted.tz_localize(None)
    start = naive - pd.Timedelta(hours=120)
    keys = set(pd.period_range(start.to_period('M'), naive.to_period('M'), freq='M').strftime('%Y_%m'))
    frames, used_files = [], []
    for file in files:
        if file.stem not in keys:
            continue
        retained = []
        for chunk in cached_csv(pd,file, encoding='utf-8-sig', low_memory=False, chunksize=10000):
            times = pd.to_datetime(chunk[core.TIME_COL], errors='coerce')
            mask = times.between(start, naive)
            if mask.any():
                selected = chunk.loc[mask].copy()
                selected[core.TIME_COL] = times[mask]
                retained.append(selected)
        if retained:
            frames.extend(retained)
            used_files.append(file)
    if not frames:
        raise ValueError('No observation history exists for requested origin')
    raw = pd.concat(frames, ignore_index=True).dropna(subset=[core.TIME_COL]).sort_values(core.TIME_COL).drop_duplicates(subset=[core.TIME_COL], keep='last').set_index(core.TIME_COL)
    if naive not in raw.index or raw.index.max() > naive:
        raise ValueError('Exact origin observation missing or future-input boundary violated')
    if raw.index.min() > naive - pd.Timedelta(hours=96):
        raise ValueError('At least 96 hours are required for 24h inputs plus 72h feature lookback')
    if not np.isfinite(pd.to_numeric(raw.loc[naive, core.LEVEL_COL], errors='coerce')):
        raise ValueError('Current water level must be finite')
    return wanted, raw, used_files


# Optional historical-profile inputs from source notebook cell 2. Never observations.
OPTIONAL_PROFILE_COLUMNS = ('미래방류추정_향후12시간_경험확률', '미래방류추정_과거학습건수', '미래방류추정_시점안전', '미래방류추정_방류표시값(m3)', '미래방류추정_최초까지(분)', '미래방류추정_가동시간(분)', '태풍기반_예상누적강수_향후12시간(mm)', '태풍기반_강수추정_과거학습건수', '태풍기반_강수추정_시점안전')
OPTIONAL_ZERO_COLUMNS = ('미래방류추정_과거학습건수', '미래방류추정_시점안전', '태풍기반_강수추정_과거학습건수', '태풍기반_강수추정_시점안전')
REQUIRED_OBSERVATION_COLUMNS = ('저수량(㎥)', '저수위(EL.m)', '저수율(%)', '여수토 방류량(m3)', '여수토(수문) 방류량(m3)', '사이펀 방류량(m3)', '취수공 방류량(m3)', '전체 방류량(m3)')


def prepare_optional_inputs(frame):
    """Supply unavailable-profile schema without manufacturing measurements or forecasts."""
    missing_required = [column for column in REQUIRED_OBSERVATION_COLUMNS if column not in frame.columns]
    if missing_required:
        raise ValueError('Required observation columns missing: ' + ', '.join(missing_required))
    result = frame.copy()
    absent = [column for column in OPTIONAL_PROFILE_COLUMNS if column not in result.columns]
    for column in absent:
        result[column] = 0.0 if column in OPTIONAL_ZERO_COLUMNS else float('nan')
    return result, {
        'absentColumns': absent,
        'zeroDefaultColumns': [column for column in absent if column in OPTIONAL_ZERO_COLUMNS],
        'nanDefaultColumns': [column for column in absent if column not in OPTIONAL_ZERO_COLUMNS],
        'policy': 'Absent optional profile safety/count inputs default to zero; forecast quantities remain NaN. Original notebook availability masks and trained imputers are retained.',
        'sourceCsvModified': False,
    }


def infer(origin: str, root: Path = ROOT):
    policy_path = root / 'infra/models/water-v3-policy.json'
    policy, artifact_dir = load_policy(root, policy_path)
    os.environ.setdefault('TF_CPP_MIN_LOG_LEVEL', '2')
    import numpy as np
    import pandas as pd
    import joblib
    import tensorflow as tf
    from . import water_v3_core as core
    validate_core_provenance(policy, core)
    np.random.seed(42)
    tf.random.set_seed(42)
    wanted, raw, used_files = load_input(configured_path('training', root=root), origin, core, pd, np)
    prepared, optional_metadata = prepare_optional_inputs(raw)
    core.df, core.PAST_FEATURES, core.CONTEXT_FEATURES = core.preprocess(prepared)
    config = json.loads((artifact_dir / 'v4_normal/config.json').read_text(encoding='utf-8'))
    if core.PAST_FEATURES != config['PAST_FEATURES'] or core.CONTEXT_FEATURES != config['CONTEXT_FEATURES']:
        raise ValueError('Feature order differs from trained artifacts')
    core.LOOKBACK, core.PATH_STEPS = int(config['LOOKBACK']), int(config['PATH_STEPS'])
    if core.PATH_STEPS != 72:
        raise ValueError('Expected trained 72-step horizon')
    core.release_amount_scale = float(config['release_amount_scale'])
    core.path_bases = np.load(artifact_dir / 'v4_normal/path_bases.npy').astype(np.float32)
    for attr, relative in [
        ('past_imputer','v4_normal/past_imputer.pkl'), ('past_scaler','v4_normal/past_scaler.pkl'),
        ('context_imputer','v4_normal/context_imputer.pkl'), ('context_scaler','v4_normal/context_scaler.pkl'),
        ('FINAL_BUNDLE','xgb/hybrid_xgb_bundle_v2.joblib'), ('DOWN_FINAL_BUNDLE_V4','xgb/down_sr_bundle_v4.joblib')]:
        setattr(core, attr, joblib.load(artifact_dir / relative))
    runtime = joblib.load(artifact_dir / 'v7_runtime_config.joblib')
    for key, value in runtime.items():
        setattr(core, key, value)
    core.USE_FEATURE_IDX = np.asarray(runtime['USE_FEATURE_IDX'], int)
    core.USE_FEATURE_NAMES = list(runtime['USE_FEATURE_NAMES'])
    core.DOWN_BLEND_V4 = np.asarray(runtime['DOWN_BLEND_V4'], float)
    all_features = [f'past::{x}' for x in core.PAST_FEATURES] + [f'ctx::{x}' for x in core.CONTEXT_FEATURES] + core.SHAPE_FEATURE_NAMES
    if [all_features[i] for i in core.USE_FEATURE_IDX] != core.USE_FEATURE_NAMES:
        raise ValueError('XGBoost feature order differs from trained artifacts')
    core.DOWN_SR_LOCAL_IDX_V4 = np.array([i for i,name in enumerate(core.USE_FEATURE_NAMES) if any(k in name for k in core.DOWN_SR_KEYWORDS_V4)], dtype=int)
    core.ANCHOR_HOURS = np.array([1,3,6,12], dtype=int)
    core.ANCHOR_IDX = np.array([6,18,36,72], dtype=int)-1
    core.STEP_MINUTES = np.arange(1,73)*10.0
    core.LEAD_HOURS = np.arange(1,73,dtype=np.float32)/6.0
    core.STAGE_H_UNIQ = np.asarray(core.FINAL_BUNDLE['stage_h_grid'], float)
    core.STAGE_S_UNIQ = np.asarray(core.FINAL_BUNDLE['stage_s_grid'], float)
    for attr, key in [('SPIKE_LOCAL_THRESHOLD','localThreshold'),('SPIKE_STEP_THRESHOLD','stepThreshold'),('SPIKE_RETURN_RATIO','returnRatio'),('SPIKE_RETURN_ABS','returnAbs'),('TWO_POINT_MULTIPLIER','twoPointMultiplier')]:
        setattr(core, attr, float(policy['spike'][key]))
    core.BENEFIT_GROUPS = tuple(policy['benefitGroups'])
    core.BENEFIT_ANCHOR_WEIGHT = np.asarray(policy['benefitAnchorWeights'], np.float32)
    if core.BENEFIT_ANCHOR_WEIGHT.shape != (6,4):
        raise ValueError('Invalid frozen benefit profile shape')
    core.BENEFIT_CURVES = np.stack([core._smooth_curve_from_anchor_weights(row) for row in core.BENEFIT_ANCHOR_WEIGHT]).astype(np.float32)
    core.UP_HARD_CURVE = np.max(core.BENEFIT_CURVES[[2,4]],axis=0).astype(np.float32)
    core.SELECTED_ROUTER_CFG = policy['selectedRouter'].copy()
    core.PAST_RAW = core.df[core.PAST_FEATURES].apply(pd.to_numeric,errors='coerce').to_numpy(np.float32)
    core.CONTEXT_RAW = core.df[core.CONTEXT_FEATURES].apply(pd.to_numeric,errors='coerce').to_numpy(np.float32)
    core.level_values = pd.to_numeric(core.df[core.LEVEL_COL],errors='coerce').to_numpy(np.float32)
    core.segment_values = core.df['_segment_id'].to_numpy()
    core.storage_all = pd.to_numeric(core.df['저수량(㎥)'],errors='coerce').to_numpy(np.float64)
    columns = {'release_prob_raw': '미래방류추정_향후12시간_경험확률', 'release_amount_raw': '미래방류추정_방류표시값(m3)', 'release_start_raw': '미래방류추정_최초까지(분)', 'release_duration_raw': '미래방류추정_가동시간(분)', 'release_detail_raw': '미래방류추정_상세가용'}
    for attr, col in columns.items():
        values = pd.to_numeric(core.df[col],errors='coerce')
        setattr(core,attr,(values.fillna(0) if attr=='release_detail_raw' else values).to_numpy(np.float32))
    end_row = len(core.df)-1
    if end_row < core.LOOKBACK-1 or core.segment_values[end_row-core.LOOKBACK+1] != core.segment_values[end_row]:
        raise ValueError('Origin requires an uninterrupted trained history window')
    core.normal_model = cached_model(core.build_normal_trajectory_model_inference, artifact_dir / 'v4_normal/normal_trajectory.weights.h5')
    result = core.predict_live_compare(end_row)
    delta = np.asarray(result['hybrid_path'],float)
    if delta.shape != (72,) or not np.isfinite(delta).all():
        raise ValueError('Expected 72 finite Adaptive V3 deltas')
    current = float(result['current_level'])
    times = pd.date_range(wanted + pd.Timedelta(minutes=10),periods=72,freq='10min')
    return {
        'model':'Adaptive V3 Holdout','origin':wanted.isoformat(),'unit':'EL.m',
        'intervalMinutes':10,'horizonMinutes':720,'currentLevel':current,
        'source':core.NOTEBOOK_SOURCE,'exportedVariable':'saved-artifact single-origin inference',
        'holdoutApproved':True,'routerConfig':policy['selectedRouter'],
        'points':[{'time':t.isoformat(),'predicted':float(current+v)} for t,v in zip(times,delta)],
        'metadata':{
            'method':'saved-artifact-inference','futureObservationsUsed':False,
            'optionalInputMetadata': optional_metadata,
            'inputStart':raw.index.min().tz_localize('Asia/Seoul').isoformat(),
            'inputThrough':wanted.isoformat(),'inputRows':len(raw),
            'inputFiles':[str(p.relative_to(root)).replace('\\','/') for p in used_files],
            'inputFileSha256':{str(p.relative_to(root)).replace('\\','/'):sha256(p) for p in used_files},
            'notebookSha256':policy['notebookSha256'],'policySha256':sha256(policy_path),
            'artifactSha256':policy['artifactSha256'],'calibrationThrough':policy['calibrationThrough'],
            'route':result['route'],'adaptiveGroup':result['adaptive_group'],
            'hybridActive':result['hybrid_active'],'directionScore':result['dir_score'],
            'downRisk':result['down_risk'],'inferenceOnly':True,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin', required=True, help='ISO timestamp (Asia/Seoul default), or latest')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        destination = args.output.resolve()
        output_root=configured_path('output')
        training_root=configured_path('training')
        if not destination.is_relative_to(output_root.resolve()):
            raise ValueError('Output must be under output; trained artifacts are read-only')
        if destination.is_relative_to(training_root.resolve()):
            raise ValueError('Cannot write inside processed_training: original inputs and artifacts are read-only')
        payload = infer(args.origin)
        destination.parent.mkdir(parents=True,exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent,
                                             prefix=f'.{destination.name}.', suffix='.tmp', delete=False) as handle:
                temporary = Path(handle.name)
                json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
        print(json.dumps({'output':str(destination),'origin':payload['origin'],'points':len(payload['points']),'route':payload['metadata']['route']},ensure_ascii=False))
    except Exception as error:
        print(f'V3 inference failed: {error}',file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
