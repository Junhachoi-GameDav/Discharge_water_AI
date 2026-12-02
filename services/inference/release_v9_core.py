"""Static inference-only V9 functions from source notebook. No fitting or notebook execution."""
import numpy as np
import pandas as pd
NOTEBOOK_SHA256='38da9911461abdad42dd13d3d41648f633728b5b9df06f951fb84f4c9ec88a76'
REL_LOOKBACK=144
REL_STEPS=72
RELEASE_COL="전체 방류량(m3)"
WATER_BALANCE_UNIT_CONFIRMED=False
ENABLE_SAFE_RELEASE_PROFILE=True
HOURS=[1,3,6,12]
REL_ABS_FLOOR=60.0
REL_ON_FLOOR=81480.0
REL_UPPER_TRAIN=186300.0
REL_REL_FRAC=.02
SPIKE_GUARD_START_PROTECT=3
SPIKE_GUARD_RELATIVE_FLOOR=.0015
SPIKE_GUARD_NOISE_MULT=1.6
SPIKE_GUARD_RETURN_RATIO=.22
SPIKE_GUARD_TWO_POINT_MULT=1.5
def col(name, default=np.nan):
    if name not in df.columns:
        return pd.Series(default, index=df.index, dtype=float)
    return pd.to_numeric(df[name], errors='coerce').astype(float)

def build_features(frame):
    global df
    df=frame.copy()
    df["_segment_id"]=df.index.to_series().diff().ne(pd.Timedelta(minutes=10)).cumsum().to_numpy()
    q = col(RELEASE_COL).clip(lower=0)
    raw_q = q.to_numpy(np.float64)
    seg = df['_segment_id'].to_numpy()
    grp = q.groupby(df['_segment_id'])
    r3 = pd.DataFrame(index=df.index)
    r3['q'] = q
    r3['logq'] = np.log1p(q)
    r3['rel_on'] = (q > REL_ON_FLOOR).astype(float)
    for lag, name in [(1, '10m'), (3, '30m'), (6, '1h'), (18, '3h'), (36, '6h'), (72, '12h'), (144, '24h')]:
        r3[f'q_lag_{name}'] = grp.shift(lag)
        r3[f'q_diff_{name}'] = q - grp.shift(lag)
    for size, name in [(6, '1h'), (18, '3h'), (36, '6h'), (72, '12h'), (144, '24h')]:
        roll = q.groupby(df['_segment_id']).rolling(size, min_periods=2)
        r3[f'q_mean_{name}'] = roll.mean().droplevel(0)
        r3[f'q_std_{name}'] = roll.std().droplevel(0)
        r3[f'q_max_{name}'] = roll.max().droplevel(0)
    last_delta = (q - grp.shift(1)).abs().fillna(0)
    r3['q_change_recent'] = (last_delta >= np.maximum(REL_ABS_FLOOR, REL_REL_FRAC * q)).astype(float)
    for size, name in [(6, '1h'), (36, '6h'), (144, '24h')]:
        r3[f'change_count_{name}'] = r3['q_change_recent'].groupby(df['_segment_id']).transform(lambda x: x.rolling(size, min_periods=1).sum())
    blocks = (r3['q_change_recent'].gt(0) | pd.Series(seg).ne(pd.Series(seg).shift()).to_numpy()).cumsum()
    r3['since_last_change_min'] = r3['q_change_recent'].groupby(blocks).cumcount().to_numpy() * 10.0
    on_blocks = (r3['rel_on'].ne(r3['rel_on'].shift()) | pd.Series(seg).ne(pd.Series(seg).shift()).to_numpy()).cumsum()
    r3['current_on_duration_min'] = r3['rel_on'].groupby(on_blocks).cumcount().to_numpy() * 10.0 * r3['rel_on'].to_numpy()
    HYDRO = ['저수위(EL.m)', '저수량(㎥)', '저수율(%)', '역산순유입량_10분(m3/s)', '역산순유입량_과거1시간평균(m3/s)', '역산순유입량_과거3시간평균(m3/s)', '역산순유입량_과거6시간평균(m3/s)', '역산순유입량_과거12시간평균(m3/s)', '역산순유입량_과거24시간평균(m3/s)', '강수량_과거1시간(mm)', '강수량_과거3시간(mm)', '강수량_과거6시간(mm)', '강수량_과거12시간(mm)', '강수량_과거24시간(mm)', '강수량_과거72시간(mm)', '저수위변화_과거1시간(m)', '저수위변화_과거6시간(m)', '방류량_변경', '방류진행', '비상방류진행', '취수방류진행', '호우특보_최근24시간', '태풍_활동중', '태풍_직접영향', '태풍_예상최접근거리_0_24H(km)', '태풍기반_예상누적강수_향후12시간(mm)']
    for k in HYDRO:
        r3[k] = col(k)
    causal_ok = (col('미래방류추정_시점안전', 0).fillna(0) >= 0.5) & ENABLE_SAFE_RELEASE_PROFILE
    has_detail = causal_ok & col('미래방류추정_최초까지(분)').notna() & col('미래방류추정_가동시간(분)').notna()
    r3['release_profile_available'] = has_detail.astype(float)
    r3['release_profile_p'] = col('미래방류추정_향후12시간_경험확률').where(causal_ok, 0).clip(0, 1).fillna(0)
    r3['release_profile_amount'] = col('미래방류추정_방류표시값(m3)').where(has_detail, 0).fillna(0)
    r3['release_profile_start_min'] = col('미래방류추정_최초까지(분)').where(has_detail, np.nan)
    r3['release_profile_duration_min'] = col('미래방류추정_가동시간(분)').where(has_detail, np.nan)
    for h in HOURS:
        step = float(h * 60)
        start = r3['release_profile_start_min']
        duration = r3['release_profile_duration_min']
        active = has_detail & (start <= step) & (start + duration >= step)
        r3[f'release_profile_prob_{h}h'] = np.where(active, r3['release_profile_p'], 0.0)
        r3[f'release_profile_q_{h}h'] = np.where(active, r3['release_profile_amount'] * r3['release_profile_p'], 0.0)
    storage = col('저수량(㎥)')
    inflow = col('역산순유입량_10분(m3/s)')
    r3['storage_delta_1h'] = storage - storage.groupby(df['_segment_id']).shift(6)
    r3['storage_delta_3h'] = storage - storage.groupby(df['_segment_id']).shift(18)
    r3['inflow_accel_1h'] = inflow - inflow.groupby(df['_segment_id']).shift(6)
    if WATER_BALANCE_UNIT_CONFIRMED:
        r3['q_rate_m3s'] = q / 600.0
        r3['observed_netflow_m3s'] = inflow - r3['q_rate_m3s']
        r3['mass_balance_resid_1h'] = r3['storage_delta_1h'] / 3600.0 - r3['observed_netflow_m3s']
    else:
        r3['q_rate_m3s'] = np.nan
        r3['observed_netflow_m3s'] = np.nan
        r3['mass_balance_resid_1h'] = np.nan
    hour = df.index.hour + df.index.minute / 60
    r3['hour_sin'] = np.sin(2 * np.pi * hour / 24.0)
    r3['hour_cos'] = np.cos(2 * np.pi * hour / 24.0)
    r3['month_sin'] = np.sin(2 * np.pi * (df.index.month - 1) / 12.0)
    r3['month_cos'] = np.cos(2 * np.pi * (df.index.month - 1) / 12.0)
    FEATURE_NAMES = [c for c in r3.columns if c not in ['mass_balance_resid_1h', 'q_rate_m3s', 'observed_netflow_m3s'] or WATER_BALANCE_UNIT_CONFIRMED]
    OP_FEATURES = [c for c in FEATURE_NAMES if c.startswith('q_') or c.startswith('rel_') or c.startswith('change_') or c.startswith('current_') or c.startswith('since_') or c.startswith('release_profile_') or (c in ['방류진행', '방류량_변경', '비상방류진행', '취수방류진행', 'hour_sin', 'hour_cos', 'month_sin', 'month_cos'])]
    BAL_FEATURES = [c for c in FEATURE_NAMES if c not in OP_FEATURES or c in ['q', 'q_diff_1h', 'q_diff_3h', 'q_mean_6h']]
    return r3, FEATURE_NAMES


def make_residual_lstm():
    import tensorflow as tf
    from tensorflow.keras.layers import Input, LSTM, Dense, Dropout, LayerNormalization
    from tensorflow.keras.models import Model
    x = inp = Input(shape=(REL_LOOKBACK, len(SEQ_FEATURES)), name='release_history')
    x = LSTM(72, return_sequences=True)(x)
    x = LayerNormalization()(x)
    x = LSTM(48)(x)
    x = Dense(64, activation='relu')(x)
    x = Dropout(0.18)(x)
    out = Dense(REL_STEPS, activation='linear', name='delta_logq_72')(x)
    model = Model(inp, out)
    model.compile(optimizer=tf.keras.optimizers.Adam(0.0005, clipnorm=1.0), loss=tf.keras.losses.Huber(delta=0.18))
    return model


def suppress_release_lstm_spikes(forecast, q_now, *, enabled=True):
    """Prediction-only 72-step isolated-spike correction. No labels, no look-ahead observations.

    Parameters
    ----------
    forecast: 2D, absolute predicted discharge, (origins, 72)
    q_now: 1D, current observed discharge at each forecast origin
    Returns: (corrected [absolute Q], changed_bool_mask)
    """
    x = np.asarray(forecast, np.float64)
    q0 = np.asarray(q_now, np.float64).reshape(-1)
    if x.ndim != 2 or x.shape[1] != REL_STEPS or len(q0) != len(x):
        raise ValueError(f'방류 Spike Guard 입력크기 오류: forecast={x.shape}, q0={q0.shape}')
    if not np.isfinite(x).all() or not np.isfinite(q0).all():
        raise ValueError('방류 Spike Guard 입력에 비정상 NaN/Inf가 있습니다')
    out = x.copy()
    mask = np.zeros(x.shape, dtype=bool)
    if not enabled or not len(x):
        return (out.astype(np.float32), mask)
    all_step = np.abs(np.diff(np.concatenate([q0[:, None], x], axis=1), axis=1))
    typical_step = np.median(all_step, axis=1)
    floor = np.maximum.reduce([np.full(len(x), float(REL_ABS_FLOOR), dtype=float), SPIKE_GUARD_RELATIVE_FLOOR * np.maximum(np.abs(q0), float(REL_ON_FLOOR)), SPIKE_GUARD_NOISE_MULT * typical_step])
    margin = np.maximum(float(REL_ABS_FLOOR) * 0.5, 1e-06)
    prev = x[:, :-2]
    mid = x[:, 1:-1]
    nex = x[:, 2:]
    rise = mid - prev
    fall = nex - mid
    center = (prev + nex) * 0.5
    resid = np.abs(mid - center)
    returned = np.abs(nex - prev) <= np.maximum(margin, SPIKE_GUARD_RETURN_RATIO * (np.abs(rise) + np.abs(fall)))
    one = (rise * fall < 0) & (resid >= floor[:, None]) & returned
    one[:, :max(0, SPIKE_GUARD_START_PROTECT - 1)] = False
    out[:, 1:-1][one] = center[one]
    mask[:, 1:-1][one] = True
    for k in range(max(1, SPIKE_GUARD_START_PROTECT), REL_STEPS - 2):
        a = x[:, k - 1]
        b = x[:, k]
        c = x[:, k + 1]
        d = x[:, k + 2]
        interp_b = a + (d - a) / 3.0
        interp_c = a + 2.0 * (d - a) / 3.0
        dev_b = b - interp_b
        dev_c = c - interp_c
        paired = (dev_b * dev_c > 0) & (np.abs(dev_b) >= floor * SPIKE_GUARD_TWO_POINT_MULT) & (np.abs(dev_c) >= floor * SPIKE_GUARD_TWO_POINT_MULT)
        paired &= np.abs(d - a) <= np.maximum(margin, 2 * SPIKE_GUARD_RETURN_RATIO * np.maximum(np.abs(dev_b), np.abs(dev_c)))
        paired &= ~(mask[:, k] | mask[:, k + 1])
        if np.any(paired):
            out[paired, k] = interp_b[paired]
            out[paired, k + 1] = interp_c[paired]
            mask[paired, k] = True
            mask[paired, k + 1] = True
    out = np.maximum(out, 0.0)
    return (out.astype(np.float32), mask)
