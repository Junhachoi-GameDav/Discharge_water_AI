"""Static inference-only functions copied from notebook cells 2, 4, 6, 7, 8, 15.
No notebook code is executed at runtime; training and policy search are excluded.
"""

NOTEBOOK_SHA256 = 'e1e9cbc33d1ffbd6919a4d12e18f921fa0d455f0ec84ac409b31f55dce5a7ed2'

NOTEBOOK_SOURCE = 'notebooks/Nomal_water/v4+v7/reservoir_v7_loaded_adaptive_router_v3_holdout_replay.ipynb'

import numpy as np
import pandas as pd
from tensorflow.keras import Model
from tensorflow.keras.layers import Input, LSTM, Dense, Dropout, Concatenate, LayerNormalization

TIME_COL = '관측일시'

LEVEL_COL = '저수위(EL.m)'

def preprocess(df):
    EXPECTED_STEP = pd.Timedelta('10min')
    df['_segment_id'] = (
        df.index.to_series().diff().ne(EXPECTED_STEP).cumsum().to_numpy()
    )

    print('Rows:', len(df), '|', df.index.min(), '~', df.index.max())


    NUMERIC_SOURCE_COLS = [
        "저수량(㎥)",
        "저수위(EL.m)",
        "저수율(%)",

        "여수토 방류량(m3)",
        "여수토(수문) 방류량(m3)",
        "사이펀 방류량(m3)",
        "취수공 방류량(m3)",
        "전체 방류량(m3)",

        "저수자료_원본결측",
        "저수자료_단기보간",

        "강수량_10분(mm)",
        "유역대표강우_근사_10분(mm)",
        "유역강우_중앙값_10분(mm)",
        "유역강우_최대_10분(mm)",
        "유역강우_가용지점수",
        "강수자료_결측",

        "전체방류량_10분변화(m3)",
        "저수량변화_10분(m3)",

        "역산순유입량_10분(m3/s)",
        "역산순유입량_양의성분(m3/s)",
        "역산순유입량_음의성분(m3/s)",
        "선행강우지수",

        "삼가천하류_탄부교_수위(m)",
        "삼가천하류_탄부교_해발수위(EL.m)",
        "삼가천하류_수위자료_가용",

        "방류량_변경",
        "방류진행",
        "비상방류진행",
        "취수방류진행",
        "비상방류_현재연속시간(분)",
        "비상방류_최근6시간가동률",
        "비상방류_최근24시간가동률",

        "기상특보자료_가용",
        "기상특보_최근24시간_건수",
        "호우특보_최근24시간",
        "대설특보_최근24시간",
        "강풍특보_최근24시간",
        "한파특보_최근24시간",

        "태풍자료_가용",
        "태풍_활동중",
        "태풍_직접영향",
        "태풍상세_가용",

        "태풍_중심위도",
        "태풍_중심경도",
        "태풍_중심과비룡거리(km)",
        "태풍_예상최접근거리_0_24H(km)",
        "태풍_이동속도(km/h)",
        "태풍_이동방향(도)",
        "태풍_중심기압(hPa)",
        "태풍_최대풍속(m/s)",
        "태풍_12H예상위도",
        "태풍_12H예상경도",
        "태풍_24H예상위도",
        "태풍_24H예상경도",

        "역산순유입량_과거1시간평균(m3/s)",
        "역산순유입량_과거3시간평균(m3/s)",
        "역산순유입량_과거6시간평균(m3/s)",
        "역산순유입량_과거12시간평균(m3/s)",
        "역산순유입량_과거24시간평균(m3/s)",

        "강수량_과거1시간(mm)",
        "강수량_과거3시간(mm)",
        "강수량_과거6시간(mm)",
        "강수량_과거12시간(mm)",
        "강수량_과거24시간(mm)",
        "강수량_과거72시간(mm)",

        "저수위변화_과거1시간(m)",
        "저수위변화_과거6시간(m)",
        "저수위변화_과거12시간(m)",
        "저수위변화_과거24시간(m)",

        "미래방류추정_향후12시간_경험확률",
        "미래방류추정_과거학습건수",
        "미래방류추정_시점안전",
        "미래방류추정_방류표시값(m3)",
        "미래방류추정_최초까지(분)",
        "미래방류추정_가동시간(분)",

        "태풍기반_예상누적강수_향후12시간(mm)",
        "태풍기반_강수추정_과거학습건수",
        "태풍기반_강수추정_시점안전",
    ]

    for col in NUMERIC_SOURCE_COLS:

        if col in df.columns:

            df[
                col
            ] = pd.to_numeric(
                df[
                    col
                ],
                errors="coerce",
            )

    basin_quality_map = {
        "결측": 0.0,
        "보통": 1.0,
        "높음": 2.0,
    }

    df[
        "유역강우_산정품질_score"
    ] = (
        df[
            "유역강우_산정품질"
        ]
        .map(
            basin_quality_map
        )
    )


    df[
        "역산순유입_방류중분리불가"
    ] = (
        df[
            "역산순유입_품질"
        ]
        .astype(str)
        .str.contains(
            "방류중 분리불가",
            na=False,
        )
        .astype(
            np.float32
        )
    )


    typhoon_intensity_map = {
        "일반": 1.0,
        "중": 2.0,
        "강": 3.0,
        "매우강": 4.0,
        "초강력": 5.0,
    }

    df[
        "태풍_강도_score"
    ] = (
        df[
            "태풍_강도"
        ]
        .map(
            typhoon_intensity_map
        )
    )

    g = df.groupby(
        "_segment_id",
        group_keys=False,
    )

    for bars, name in [
        (6, "1h"),
        (18, "3h"),
        (36, "6h"),
    ]:

        df[
            f"상류수위변화_{name}(m)"
        ] = (
            g[
                "삼가천하류_탄부교_수위(m)"
            ]
            .diff(
                bars
            )
        )


    g = df.groupby(
        "_segment_id",
        group_keys=False,
    )

    for bars, name in [
        (6, "1h"),
        (18, "3h"),
        (36, "6h"),
        (72, "12h"),
    ]:

        df[
            f"유역대표강우_과거{name}(mm)"
        ] = (
            g[
                "유역대표강우_근사_10분(mm)"
            ]
            .transform(
                lambda s, w=bars:
                s.rolling(
                    w,
                    min_periods=w,
                ).sum()
            )
        )

    typhoon_analysis_time = pd.to_datetime(
        df[
            "태풍_분석시각"
        ],
        errors="coerce",
    )

    analysis_age_h = (
        (
            df.index.to_series()
            - typhoon_analysis_time
        )
        .dt.total_seconds()
        / 3600.0
    )

    # 분석시각이 현재 관측시각보다 미래이면 사용 금지
    typhoon_time_safe = (
        analysis_age_h
        >= 0
    )

    typhoon_detail_safe = (
        (
            df[
                "태풍상세_가용"
            ]
            == 1
        )
        &
        typhoon_time_safe
    )

    TYPHOON_DETAIL_COLS = [
        "태풍_중심위도",
        "태풍_중심경도",
        "태풍_중심과비룡거리(km)",
        "태풍_예상최접근거리_0_24H(km)",
        "태풍_이동속도(km/h)",
        "태풍_이동방향(도)",
        "태풍_중심기압(hPa)",
        "태풍_최대풍속(m/s)",
        "태풍_강도_score",
        "태풍_12H예상위도",
        "태풍_12H예상경도",
        "태풍_24H예상위도",
        "태풍_24H예상경도",
    ]

    for col in TYPHOON_DETAIL_COLS:

        df.loc[
            ~typhoon_detail_safe,
            col,
        ] = np.nan


    direction_rad = np.deg2rad(
        df[
            "태풍_이동방향(도)"
        ]
    )

    df[
        "태풍_이동방향_sin"
    ] = np.sin(
        direction_rad
    )

    df[
        "태풍_이동방향_cos"
    ] = np.cos(
        direction_rad
    )


    df[
        "태풍_12H_dlat"
    ] = (
        df[
            "태풍_12H예상위도"
        ]
        -
        df[
            "태풍_중심위도"
        ]
    )

    df[
        "태풍_12H_dlon"
    ] = (
        df[
            "태풍_12H예상경도"
        ]
        -
        df[
            "태풍_중심경도"
        ]
    )

    df[
        "태풍_24H_dlat"
    ] = (
        df[
            "태풍_24H예상위도"
        ]
        -
        df[
            "태풍_중심위도"
        ]
    )

    df[
        "태풍_24H_dlon"
    ] = (
        df[
            "태풍_24H예상경도"
        ]
        -
        df[
            "태풍_중심경도"
        ]
    )

    df[
        "태풍_분석정보_경과시간(h)"
    ] = (
        analysis_age_h
        .where(
            typhoon_detail_safe
        )
        .clip(
            lower=0,
            upper=240,
        )
    )

    df[
        "태풍_상세시점안전"
    ] = (
        typhoon_detail_safe
        .astype(
            np.float32
        )
    )

    release_safe = (
        df[
            "미래방류추정_시점안전"
        ]
        == 1
    )

    release_detail_available = (
        release_safe
        &
        df[
            "미래방류추정_방류표시값(m3)"
        ].notna()
        &
        df[
            "미래방류추정_최초까지(분)"
        ].notna()
        &
        df[
            "미래방류추정_가동시간(분)"
        ].notna()
    )

    df[
        "미래방류추정_상세가용"
    ] = (
        release_detail_available
        .astype(
            np.float32
        )
    )

    release_future_cols = [
        "미래방류추정_향후12시간_경험확률",
        "미래방류추정_과거학습건수",
        "미래방류추정_방류표시값(m3)",
        "미래방류추정_최초까지(분)",
        "미래방류추정_가동시간(분)",
    ]

    for col in release_future_cols:

        df.loc[
            ~release_safe,
            col,
        ] = np.nan


    df[
        "미래방류추정_log학습건수"
    ] = np.log1p(
        df[
            "미래방류추정_과거학습건수"
        ]
    )


    typhoon_rain_safe = (
        df[
            "태풍기반_강수추정_시점안전"
        ]
        == 1
    )

    df[
        "태풍기반_강수추정_가용"
    ] = (
        typhoon_rain_safe
        &
        df[
            "태풍기반_예상누적강수_향후12시간(mm)"
        ].notna()
    ).astype(
        np.float32
    )

    for col in [
        "태풍기반_예상누적강수_향후12시간(mm)",
        "태풍기반_강수추정_과거학습건수",
    ]:

        df.loc[
            ~typhoon_rain_safe,
            col,
        ] = np.nan


    df[
        "태풍기반_강수추정_log학습건수"
    ] = np.log1p(
        df[
            "태풍기반_강수추정_과거학습건수"
        ]
    )

    hour = (
        df.index.hour
        +
        df.index.minute
        / 60.0
    )

    doy = (
        df.index.dayofyear
    )

    df[
        "hour_sin"
    ] = np.sin(
        2
        * np.pi
        * hour
        / 24.0
    )

    df[
        "hour_cos"
    ] = np.cos(
        2
        * np.pi
        * hour
        / 24.0
    )

    df[
        "doy_sin"
    ] = np.sin(
        2
        * np.pi
        * doy
        / 365.25
    )

    df[
        "doy_cos"
    ] = np.cos(
        2
        * np.pi
        * doy
        / 365.25
    )

    PAST_FEATURES = [
        # Reservoir state
        "저수량(㎥)",
        "저수위(EL.m)",
        "저수율(%)",

        # Current/past discharge
        "여수토 방류량(m3)",
        "여수토(수문) 방류량(m3)",
        "사이펀 방류량(m3)",
        "취수공 방류량(m3)",
        "전체 방류량(m3)",
        "전체방류량_10분변화(m3)",
        "방류량_변경",
        "방류진행",
        "비상방류진행",
        "취수방류진행",
        "비상방류_현재연속시간(분)",
        "비상방류_최근6시간가동률",
        "비상방류_최근24시간가동률",

        # Quality
        "저수자료_원본결측",
        "저수자료_단기보간",
        "강수자료_결측",

        # Rain
        "강수량_10분(mm)",
        "유역대표강우_근사_10분(mm)",
        "유역강우_중앙값_10분(mm)",
        "유역강우_최대_10분(mm)",
        "유역강우_가용지점수",
        "유역강우_산정품질_score",

        "강수량_과거1시간(mm)",
        "강수량_과거3시간(mm)",
        "강수량_과거6시간(mm)",
        "강수량_과거12시간(mm)",
        "강수량_과거24시간(mm)",
        "강수량_과거72시간(mm)",

        "유역대표강우_과거1h(mm)",
        "유역대표강우_과거3h(mm)",
        "유역대표강우_과거6h(mm)",
        "유역대표강우_과거12h(mm)",

        # Water balance / inferred inflow
        "저수량변화_10분(m3)",
        "역산순유입량_10분(m3/s)",
        "역산순유입량_양의성분(m3/s)",
        "역산순유입량_음의성분(m3/s)",
        "역산순유입_방류중분리불가",
        "선행강우지수",

        "역산순유입량_과거1시간평균(m3/s)",
        "역산순유입량_과거3시간평균(m3/s)",
        "역산순유입량_과거6시간평균(m3/s)",
        "역산순유입량_과거12시간평균(m3/s)",
        "역산순유입량_과거24시간평균(m3/s)",

        # Upstream
        "삼가천하류_탄부교_수위(m)",
        "삼가천하류_수위자료_가용",
        "상류수위변화_1h(m)",
        "상류수위변화_3h(m)",
        "상류수위변화_6h(m)",

        # Reservoir history
        "저수위변화_과거1시간(m)",
        "저수위변화_과거6시간(m)",
        "저수위변화_과거12시간(m)",
        "저수위변화_과거24시간(m)",
    ]


    CONTEXT_FEATURES = [
        # Weather warnings
        "기상특보자료_가용",
        "기상특보_최근24시간_건수",
        "호우특보_최근24시간",
        "대설특보_최근24시간",
        "강풍특보_최근24시간",
        "한파특보_최근24시간",

        # Typhoon
        "태풍자료_가용",
        "태풍_활동중",
        "태풍_직접영향",
        "태풍상세_가용",
        "태풍_상세시점안전",

        "태풍_중심과비룡거리(km)",
        "태풍_예상최접근거리_0_24H(km)",
        "태풍_이동속도(km/h)",
        "태풍_이동방향_sin",
        "태풍_이동방향_cos",
        "태풍_중심기압(hPa)",
        "태풍_최대풍속(m/s)",
        "태풍_강도_score",
        "태풍_12H_dlat",
        "태풍_12H_dlon",
        "태풍_24H_dlat",
        "태풍_24H_dlon",
        "태풍_분석정보_경과시간(h)",

        # Future discharge estimation
        "미래방류추정_향후12시간_경험확률",
        "미래방류추정_log학습건수",
        "미래방류추정_시점안전",
        "미래방류추정_상세가용",
        "미래방류추정_방류표시값(m3)",
        "미래방류추정_최초까지(분)",
        "미래방류추정_가동시간(분)",

        # Typhoon rainfall estimation
        "태풍기반_강수추정_가용",
        "태풍기반_예상누적강수_향후12시간(mm)",
        "태풍기반_강수추정_log학습건수",
        "태풍기반_강수추정_시점안전",

        # Calendar
        "hour_sin",
        "hour_cos",
        "doy_sin",
        "doy_cos",
    ]


    assert not any(
        col.startswith(
            "학습목표_"
        )
        for col in (
            PAST_FEATURES
            +
            CONTEXT_FEATURES
        )
    )

    print(
        "PAST_FEATURES:",
        len(
            PAST_FEATURES
        )
    )

    print(
        "CONTEXT_FEATURES:",
        len(
            CONTEXT_FEATURES
        )
    )

    print('PAST/CONTEXT:', len(PAST_FEATURES), len(CONTEXT_FEATURES))

    return df, PAST_FEATURES, CONTEXT_FEATURES


def inverse_path(y, bases):
    return (np.sinh(np.asarray(y, np.float32)) * np.asarray(bases, np.float32)).astype(np.float32)

def build_release_profile(end_rows):
    end_rows = np.asarray(end_rows, np.int64)
    profile = np.zeros((len(end_rows), PATH_STEPS, 2), np.float32)
    for i, row in enumerate(end_rows):
        p = release_prob_raw[row]
        p = float(np.clip(p if np.isfinite(p) else 0.0, 0.0, 1.0))
        detail = release_detail_raw[row] >= 0.5
        amount = release_amount_raw[row]
        start = release_start_raw[row]
        duration = release_duration_raw[row]
        if detail and np.isfinite(start) and np.isfinite(duration):
            duration = max(float(duration), 10.0)
            active = (STEP_MINUTES >= float(start)) & (STEP_MINUTES <= float(start) + duration)
            profile[i, active, 0] = p
            if np.isfinite(amount):
                profile[i, active, 1] = p * float(amount) / float(release_amount_scale)
        else:
            profile[i, :, 0] = p
    return profile

def build_normal_trajectory_model_inference():
    past_input = Input((LOOKBACK, len(PAST_FEATURES)), name='past_input')
    context_input = Input((len(CONTEXT_FEATURES),), name='context_input')
    release_input = Input((PATH_STEPS, 2), name='release_input')

    p = LSTM(96, name='past_lstm')(past_input)
    p = LayerNormalization()(p)
    p = Dense(64, activation='relu')(p)
    p = Dropout(0.20)(p)

    c = Dense(64, activation='relu')(context_input)
    c = LayerNormalization()(c)
    c = Dropout(0.15)(c)
    c = Dense(32, activation='relu')(c)

    r = LSTM(16, name='release_lstm')(release_input)
    r = Dense(16, activation='relu')(r)

    z = Concatenate()([p, c, r])
    z = Dense(128, activation='relu')(z)
    z = Dropout(0.20)(z)
    z = Dense(64, activation='relu')(z)
    out = Dense(PATH_STEPS, name='trajectory_output')(z)
    return Model([past_input, context_input, release_input], out)

def suppress_future_spikes(raw_paths):
    raw = np.asarray(raw_paths, np.float64)
    out = raw.copy()
    mask = np.zeros_like(out, bool)
    src = raw.copy()
    steps = raw.shape[1]
    prev, cur, nxt = src[:, :-2], src[:, 1:-1], src[:, 2:]
    mid = 0.5 * (prev + nxt)
    resid, ls, rs = cur - mid, cur - prev, nxt - cur
    boundary = np.abs(nxt - prev)
    one = ((ls * rs < 0) & (np.abs(resid) >= SPIKE_LOCAL_THRESHOLD)
           & (np.abs(ls) >= SPIKE_STEP_THRESHOLD) & (np.abs(rs) >= SPIKE_STEP_THRESHOLD)
           & (boundary <= np.maximum(SPIKE_RETURN_ABS, SPIKE_RETURN_RATIO * (np.abs(ls) + np.abs(rs)))))
    out[:, 1:-1][one] = mid[one]
    mask[:, 1:-1][one] = True
    if steps >= 4:
        for i in range(1, steps - 2):
            a, b, c, d = src[:, i - 1], src[:, i], src[:, i + 1], src[:, i + 2]
            eb, ec = a + (d-a)/3.0, a + 2.0*(d-a)/3.0
            rb, rc = b-eb, c-ec
            pair = ((rb*rc > 0)
                    & (np.abs(rb) >= SPIKE_LOCAL_THRESHOLD*TWO_POINT_MULTIPLIER)
                    & (np.abs(rc) >= SPIKE_LOCAL_THRESHOLD*TWO_POINT_MULTIPLIER))
            pair &= np.abs(d-a) <= np.maximum(SPIKE_RETURN_ABS, SPIKE_RETURN_RATIO*2.0*np.maximum(np.abs(rb), np.abs(rc)))
            pair &= ~(mask[:, i] | mask[:, i+1])
            if np.any(pair):
                out[pair, i], out[pair, i+1] = eb[pair], ec[pair]
                mask[pair, i], mask[pair, i+1] = True, True
    return out.astype(np.float32), mask

def path_shape_features(paths):
    p = np.asarray(paths, np.float32)
    d = np.diff(np.concatenate([np.zeros((len(p), 1), np.float32), p], axis=1), axis=1)
    anchor = p[:, ANCHOR_IDX]
    peak_idx = np.argmax(np.abs(p), axis=1).astype(np.float32) / float(PATH_STEPS)
    return np.column_stack([
        anchor, np.nanmax(p, axis=1), np.nanmin(p, axis=1), np.nanmax(np.abs(p), axis=1),
        np.nanmean(np.abs(d), axis=1), np.nanstd(d, axis=1), np.nanquantile(np.abs(d), 0.90, axis=1), peak_idx,
        anchor[:, 1]-anchor[:, 0], anchor[:, 2]-anchor[:, 1], anchor[:, 3]-anchor[:, 2]
    ]).astype(np.float32)

def _predict_mag(model, X, scale, cap):
    z = np.asarray(model.predict(X), float)
    z = np.clip(z, 0.0, 8.0)
    return np.clip(np.expm1(z)*float(scale), 0.0, float(cap)).astype(np.float32)

def _predict_up_probability(model, X):
    proba = model.predict_proba(X)
    classes = np.asarray(model.classes_)
    if proba.shape[1] == 1:
        return np.ones(len(X), np.float32) if int(classes[0]) == 1 else np.zeros(len(X), np.float32)
    return proba[:, int(np.flatnonzero(classes == 1)[0])].astype(np.float32)

def predict_pure_xgb_anchors(bundle, X):
    hard = np.zeros((len(X), 4), np.float32)
    p_up_all = np.zeros((len(X), 4), np.float32)
    for j in range(4):
        p_up = _predict_up_probability(bundle['dir_models'][j], X)
        up_mag = _predict_mag(bundle['mag_up_models'][j], X, bundle['mag_up_scales'][j], bundle['mag_up_caps'][j])
        dn_mag = _predict_mag(bundle['mag_down_models'][j], X, bundle['mag_down_scales'][j], bundle['mag_down_caps'][j])
        hard[:, j] = np.where(p_up >= 0.5, up_mag, -dn_mag).astype(np.float32)
        p_up_all[:, j] = p_up
    return hard, p_up_all

def storage_to_level(s):
    return np.interp(np.asarray(s, float), STAGE_S_UNIQ, STAGE_H_UNIQ, left=STAGE_H_UNIQ[0], right=STAGE_H_UNIQ[-1])

def warp_shape_to_anchors(base_paths, target_anchors, strength=None):
    base = np.asarray(base_paths, np.float64)
    target_anchors = np.asarray(target_anchors, np.float64)
    if strength is None:
        strength = np.ones(len(base), np.float64)
    strength = np.asarray(strength, np.float64).reshape(-1, 1)
    ext = np.concatenate([np.zeros((len(base), 1)), base], axis=1)
    anchor_pos = np.array([0, 6, 18, 36, 72])
    base_anchor = ext[:, anchor_pos]
    target_ext = np.concatenate([np.zeros((len(base), 1)), target_anchors], axis=1)
    corr_anchor = (target_ext - base_anchor) * strength
    corr = np.zeros_like(ext)
    for k in range(len(anchor_pos)-1):
        a, b = anchor_pos[k], anchor_pos[k+1]
        u = np.linspace(0.0, 1.0, b-a+1)[None, :]
        corr[:, a:b+1] = corr_anchor[:, [k]]*(1.0-u) + corr_anchor[:, [k+1]]*u
    return (ext[:, 1:] + corr[:, 1:]).astype(np.float32)

def direction_score_v7(p_up, xgb_anchor):
    p_up = np.asarray(p_up, float)
    xgb_anchor = np.asarray(xgb_anchor, float)
    w = np.array([0.10, 0.20, 0.25, 0.35], float)
    prob_score = np.sum(p_up*w[None, :], axis=1)
    sign_vote = np.mean(xgb_anchor > 0.005, axis=1)
    return np.clip(prob_score + 0.10*sign_vote, 0.0, 1.0)

def predict_down_sr_batch(X_selected, end_rows):
    if DOWN_FINAL_BUNDLE_V4 is None:
        return np.zeros((len(X_selected), 4), np.float32)
    Xd = np.asarray(X_selected)[:, DOWN_SR_LOCAL_IDX_V4]
    end_rows = np.asarray(end_rows, np.int64)
    s0 = storage_all[end_rows]
    h0 = level_values[end_rows].astype(float)
    out = np.zeros((len(Xd), 4), np.float32)
    for j, h in enumerate(ANCHOR_HOURS):
        z = np.asarray(DOWN_FINAL_BUNDLE_V4['models'][j].predict(Xd), float)
        q = np.sinh(np.clip(z, -6.0, 6.0))*float(DOWN_FINAL_BUNDLE_V4['scales'][j])
        q = np.clip(q, -float(DOWN_FINAL_BUNDLE_V4['caps'][j]), float(DOWN_FINAL_BUNDLE_V4['caps'][j]))
        s1 = s0 + q*(float(h)*3600.0)
        out[:, j] = (storage_to_level(s1)-h0).astype(np.float32)
    return out

def build_v7_target_anchors(spike_anchor, xgb_anchor, hard_normal, small_route, event_route, conf_up, conf_down, strong_up, sr_delta):
    spike_anchor = np.asarray(spike_anchor, np.float32)
    xgb_anchor = np.asarray(xgb_anchor, np.float32)
    out = spike_anchor.copy()
    hard_normal = np.asarray(hard_normal, bool)
    small_route = np.asarray(small_route, bool)
    conf_up = np.asarray(conf_up, bool)
    conf_down = np.asarray(conf_down, bool)
    strong_up = np.asarray(strong_up, bool)
    sr = np.asarray(sr_delta, np.float32)

    for j, h in enumerate(ANCHOR_HOURS):
        if int(h) != 12 and SMALL_POLICY_V6[int(h)] == 'XGB':
            out[small_route, j] = xgb_anchor[small_route, j]

    for j in range(4):
        out[conf_up, j] = xgb_anchor[conf_up, j]
    out[strong_up, 3] = xgb_anchor[strong_up, 3]*float(UP12_STRONG_MULT_V7)

    if np.any(conf_down):
        out[conf_down, 0] = xgb_anchor[conf_down, 0]
        out[conf_down, 1] = xgb_anchor[conf_down, 1]
        w = float(DOWN_BLEND_V4[1])
        valid_sr = conf_down & (sr[:, 1] < -0.001)
        if w > 0 and np.any(valid_sr):
            out[valid_sr, 1] = (1.0-w)*xgb_anchor[valid_sr, 1] + w*sr[valid_sr, 1]
        out[conf_down, 2] = spike_anchor[conf_down, 2]
        out[conf_down, 3] = spike_anchor[conf_down, 3]

    out[hard_normal] = spike_anchor[hard_normal]
    return out.astype(np.float32)

def _direction_soft_membership(dir_score):
    s = np.asarray(dir_score, np.float32)
    lo = float(DIR_DOWN_THR_V7)
    hi = float(DIR_UP_THR_V7)
    u = np.clip((s - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
    up = 0.5 - 0.5 * np.cos(np.pi * u)
    return up.astype(np.float32), (1.0 - up).astype(np.float32)

def adaptive_memberships(prob, dir_score):
    prob = np.asarray(prob, np.float32)
    up, down = _direction_soft_membership(dir_score)
    m = np.column_stack([
        prob[:, 0],
        prob[:, 1],
        prob[:, 2] * up,
        prob[:, 2] * down,
        prob[:, 3] * up,
        prob[:, 3] * down,
    ]).astype(np.float32)
    z = np.maximum(np.sum(m, axis=1, keepdims=True), 1e-8)
    return m / z

def dominant_memberships(prob, dir_score, hard_thr=1.10, soft_floor=0.35):
    m = adaptive_memberships(prob, dir_score)
    hard_thr = float(hard_thr)
    if hard_thr > 1.0:
        return m
    top_idx = np.argmax(m, axis=1)
    top = m[np.arange(len(m)), top_idx]
    floor = min(float(soft_floor), hard_thr - 1e-3)
    u = np.clip((top - floor) / max(hard_thr - floor, 1e-6), 0.0, 1.0)
    alpha = 0.5 - 0.5 * np.cos(np.pi * u)
    onehot = np.zeros_like(m)
    onehot[np.arange(len(m)), top_idx] = 1.0
    out = (1.0 - alpha[:, None]) * m + alpha[:, None] * onehot
    z = np.maximum(np.sum(out, axis=1, keepdims=True), 1e-8)
    return (out / z).astype(np.float32)

def _smooth_curve_from_anchor_weights(anchor_w):
    anchor_h = np.asarray([0.0, 1.0, 3.0, 6.0, 12.0], np.float32)
    anchor_v = np.concatenate([[0.0], np.asarray(anchor_w, np.float32)])
    out = np.zeros(PATH_STEPS, np.float32)
    for i, h in enumerate(LEAD_HOURS):
        k = int(np.searchsorted(anchor_h, h, side='right') - 1)
        k = max(0, min(k, len(anchor_h)-2))
        a, b = float(anchor_h[k]), float(anchor_h[k+1])
        u = np.clip((float(h)-a) / max(b-a, 1e-6), 0.0, 1.0)
        u = 0.5 - 0.5 * np.cos(np.pi * u)
        out[i] = float(anchor_v[k]) * (1.0-u) + float(anchor_v[k+1]) * u
    return out

def _curve_from_anchor_values(anchor_v):
    anchor_h = np.asarray([1.0, 3.0, 6.0, 12.0], np.float32)
    v = np.asarray(anchor_v, np.float32)
    return np.interp(LEAD_HOURS, anchor_h, v, left=float(v[0]), right=float(v[-1])).astype(np.float32)

def down_risk_score(dir_score, xgb_anchor, p_up):
    _, dir_down = _direction_soft_membership(dir_score)
    xa = np.asarray(xgb_anchor, np.float32)
    pu = np.asarray(p_up, np.float32)
    if pu.ndim == 1:
        pu = pu[:, None]
    if pu.shape[1] >= 4:
        pdown_long = 1.0 - np.mean(pu[:, 2:4], axis=1)
    else:
        pdown_long = 1.0 - np.mean(pu, axis=1)
    neg_vote = np.mean((xa[:, 1:4] < -0.005).astype(np.float32), axis=1)
    neg_mag = np.clip(np.max(np.maximum(-xa[:, 2:4], 0.0), axis=1) / 0.20, 0.0, 1.0)
    risk = 0.45*dir_down + 0.30*pdown_long + 0.15*neg_vote + 0.10*neg_mag
    return np.clip(risk, 0.0, 1.0).astype(np.float32)

def _router_weight_matrix(prob, dir_score, xgb_anchor, p_up, cfg, strong_up=None):
    hard_thr = float(cfg['dominant_hard_thr'])
    m = dominant_memberships(prob, dir_score, hard_thr=hard_thr, soft_floor=float(cfg['dominant_soft_floor']))
    w = np.clip(m @ BENEFIT_CURVES, 0.0, 1.0).astype(np.float32)

    # Keep the good UP hardening only when the holdout approves it.
    if bool(cfg.get('up_hard', False)) and strong_up is not None:
        su = np.asarray(strong_up, bool)
        if np.any(su):
            w[su] = np.maximum(w[su], UP_HARD_CURVE[None, :])

    # Horizon-aware Normal suppression. Long horizons are protected more strongly.
    gamma_anchor = NORMAL_GAMMA_PROFILES[str(cfg['normal_profile'])]
    gamma_curve = _curve_from_anchor_values(gamma_anchor)
    if np.any(gamma_curve > 0):
        pnormal = np.clip(np.asarray(prob, np.float32)[:, 0], 0.0, 1.0)
        scale = np.power(np.maximum(1.0-pnormal[:, None], 1e-4), gamma_curve[None, :])
        w *= scale.astype(np.float32)

    # Down-risk safety no longer depends on conf_down only.
    risk = down_risk_score(dir_score, xgb_anchor, p_up)
    down_thr = float(cfg['down_risk_thr'])
    cap_anchor = DOWN_CAP_PROFILES[str(cfg['down_cap_profile'])]
    cap_curve = _curve_from_anchor_values(cap_anchor)
    if str(cfg['down_cap_profile']) != 'NONE':
        u = np.clip((risk-down_thr) / max(1.0-down_thr, 1e-6), 0.0, 1.0)
        gate = 0.5 - 0.5*np.cos(np.pi*u)
        allowed = (1.0-gate[:, None]) + gate[:, None]*cap_curve[None, :]
        w = np.minimum(w, allowed.astype(np.float32))

    return np.clip(w, 0.0, 1.0).astype(np.float32), risk, m

def adaptive_weight_matrix(prob, dir_score, xgb_anchor=None, p_up=None, strong_up=None):
    # Public wrapper used by Replay. The frozen 2024-selected configuration is always used.
    if xgb_anchor is None or p_up is None:
        raise ValueError('Adaptive V3 requires xgb_anchor and p_up for Down-risk safety.')
    w, risk, membership = _router_weight_matrix(
        prob, dir_score, xgb_anchor, p_up, SELECTED_ROUTER_CFG, strong_up
    )
    return w

def adaptive_dominant_group(prob_row, dir_score_value):
    m = dominant_memberships(
        np.asarray(prob_row, np.float32).reshape(1, -1),
        np.asarray([dir_score_value], np.float32),
        hard_thr=float(SELECTED_ROUTER_CFG['dominant_hard_thr']),
        soft_floor=float(SELECTED_ROUTER_CFG['dominant_soft_floor']),
    )[0]
    return BENEFIT_GROUPS[int(np.argmax(m))]

def _latest_live_end_row():
    for r in range(len(df)-1, LOOKBACK-2, -1):
        s = r-LOOKBACK+1
        if segment_values[s] == segment_values[r] and np.isfinite(level_values[r]):
            return int(r)
    raise RuntimeError('No continuous 24h / 10-minute history window was found.')

def _normal_live_path(end_row):
    past = PAST_RAW[end_row-LOOKBACK+1:end_row+1][None, ...].astype(np.float32)
    n, t, f = past.shape
    flat = past.reshape(-1, f)
    flat = past_scaler.transform(past_imputer.transform(flat))
    past_x = flat.reshape(n, t, f).astype(np.float32)
    context_x = context_scaler.transform(context_imputer.transform(CONTEXT_RAW[[end_row]])).astype(np.float32)
    release_x = build_release_profile(np.asarray([end_row], np.int64))
    pred_t = normal_model({'past_input': past_x, 'context_input': context_x, 'release_input': release_x}, training=False).numpy()
    return inverse_path(pred_t, path_bases)

def predict_live_compare(end_row=None):
    if end_row is None:
        end_row = _latest_live_end_row()
    end_row = int(end_row)
    origin = pd.Timestamp(df.index[end_row])
    current = float(level_values[end_row])

    raw = _normal_live_path(end_row)
    spike, _ = suppress_future_spikes(raw)
    X_full = np.concatenate([
        np.concatenate([PAST_RAW[[end_row]], CONTEXT_RAW[[end_row]]], axis=1).astype(np.float32),
        path_shape_features(spike)
    ], axis=1).astype(np.float32)
    X_full[~np.isfinite(X_full)] = np.nan
    X = X_full[:, USE_FEATURE_IDX]

    prob = FINAL_BUNDLE['gate'].predict_proba(X).astype(np.float32)
    xgb_anchor, p_up = predict_pure_xgb_anchors(FINAL_BUNDLE, X)
    pred_mag = np.max(np.abs(xgb_anchor), axis=1)

    pn, ps = prob[:,0], prob[:,1]
    ple = prob[:,2] + prob[:,3]
    pe = prob[:,3]
    pev = 1.0 - pn

    hard_normal = (pn >= NORMAL_P_THR_V6) & (pred_mag <= NORMAL_MAG_MAX_V6)
    large_route_v4 = (ple >= LARGE_P_THR_V4) & (pred_mag >= LARGE_MAG_FLOOR_V4)
    large_route_v6 = large_route_v4 & (~hard_normal)
    small_route_v6 = ((~hard_normal) & (~large_route_v6) & (ps >= SMALL_P_THR_V6)
                      & (pred_mag >= SMALL_MAG_MIN_V6) & (pred_mag < SMALL_MAG_MAX_V6))
    event_route = ((~hard_normal) & (pev >= EVENT_P_THR_V7) & (ple >= LARGE_P_THR_V7) & (pred_mag >= EVENT_MAG_MIN_V7))
    small_route = small_route_v6 & (~event_route)

    dir_score = direction_score_v7(p_up, xgb_anchor)
    conf_up = event_route & (dir_score >= DIR_UP_THR_V7)
    conf_down = event_route & (~conf_up) & (dir_score <= DIR_DOWN_THR_V7)
    ambig = event_route & (~conf_up) & (~conf_down)
    strong_up = conf_up & ((pe >= STRONG_EXT_P_THR_V7) | (pred_mag >= STRONG_MAG_MIN_V7))

    sr = predict_down_sr_batch(X, np.asarray([end_row], np.int64))
    target_anchor = build_v7_target_anchors(spike[:, ANCHOR_IDX], xgb_anchor, hard_normal, small_route, event_route, conf_up, conf_down, strong_up, sr)
    v7 = warp_shape_to_anchors(spike, target_anchor)

    w = adaptive_weight_matrix(prob, dir_score, xgb_anchor=xgb_anchor, p_up=p_up, strong_up=strong_up)[0]
    hybrid = ((1.0-w)*spike[0] + w*v7[0]).astype(np.float32)
    active = bool(np.max(w) > 0.05)
    adaptive_group = adaptive_dominant_group(prob[0], float(dir_score[0]))
    down_risk = float(down_risk_score(dir_score, xgb_anchor, p_up)[0])

    if bool(hard_normal[0]): route = 'HARD_NORMAL / V4+Spike'
    elif bool(strong_up[0]): route = 'STRONG_UP / V7'
    elif bool(conf_up[0]): route = 'CONF_UP / V7'
    elif bool(conf_down[0]): route = 'CONF_DOWN / asymmetric'
    elif bool(ambig[0]): route = 'AMBIG / Spike'
    elif bool(small_route[0]): route = 'SMALL'
    else: route = 'SPIKE_BASE'

    return {
        'end_row': end_row, 'origin': origin, 'current_level': current,
        'v4_path': spike[0], 'v7_path': v7[0], 'hybrid_path': hybrid, 'hybrid_weight': w,
        'hybrid_active': active, 'route': route, 'adaptive_group': adaptive_group,
        'prob': prob[0], 'p_up': p_up[0], 'xgb_anchor': xgb_anchor[0],
        'dir_score': float(dir_score[0]), 'down_risk': down_risk,
        'router_cfg': SELECTED_ROUTER_CFG.copy(),
    }

NORMAL_GAMMA_PROFILES = {
    'NONE': np.asarray([0.0, 0.0, 0.0, 0.0], np.float32),
    'MILD': np.asarray([0.0, 0.5, 1.0, 1.5], np.float32),
    'MEDIUM': np.asarray([0.20, 0.8, 1.8, 2.8], np.float32),
    'STRONG': np.asarray([0.35, 1.2, 2.5, 4.0], np.float32),
}

DOWN_CAP_PROFILES = {
    'NONE': np.asarray([1.0, 1.0, 1.0, 1.0], np.float32),
    'MILD': np.asarray([1.0, 1.0, 0.75, 0.50], np.float32),
    'STRONG': np.asarray([1.0, 0.85, 0.40, 0.10], np.float32),
    'HARD_LONG': np.asarray([1.0, 0.75, 0.20, 0.00], np.float32),
}

SHAPE_FEATURE_NAMES = [
    'v4_1h','v4_3h','v4_6h','v4_12h','v4_max','v4_min','v4_peak_abs','v4_mean_abs_step',
    'v4_step_std','v4_step_q90','v4_peak_pos','v4_inc_1_3','v4_inc_3_6','v4_inc_6_12'
]

DOWN_SR_KEYWORDS_V4 = ['저수량','저수위','저수율','방류','역산순유입','수위변화','상류수위변화','강수','API','v4_']
