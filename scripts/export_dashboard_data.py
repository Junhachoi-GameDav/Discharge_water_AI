"""Export historical observations and frozen predictions; never trains models.
Run: python scripts/export_dashboard_data.py [--water-v3 path.json]
"""
from __future__ import annotations
import argparse, io, json, pickle, zipfile, sys
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from services.runtime_config import configured_path
from services.inference import spillway
DATA = configured_path('training')
ORIGIN = pd.Timestamp('2025-07-17 22:00')
OBS = '유역대표강우_근사_10분(mm)'

class ArrayReader(pickle.Unpickler):
    def find_class(self, module, name):
        if module in ('numpy.core.multiarray', 'numpy._core.multiarray') and name == '_reconstruct':
            return np._core.multiarray._reconstruct
        if module == 'numpy' and name in ('ndarray', 'dtype'):
            return getattr(np, name)
        raise pickle.UnpicklingError(f'Unsupported cache type: {module}.{name}')

def cache_times(path):
    # Object-dtype timestamps are strings; reject arbitrary executable pickle globals.
    with zipfile.ZipFile(path) as z, z.open('times.npy') as f:
        version = np.lib.format.read_magic(f)
        if version == (1, 0): np.lib.format.read_array_header_1_0(f)
        else: np.lib.format.read_array_header_2_0(f)
        values = ArrayReader(io.BytesIO(f.read())).load()
    if not all(isinstance(v, str) for v in values):
        raise ValueError('Cache timestamps must be strings')
    return pd.DatetimeIndex(values)

def smooth(x, radius):
    offsets = np.arange(-radius*3, radius*3+1)
    kernel = np.exp(-.5*(offsets/max(radius,1))**2)
    kernel /= kernel.sum()
    return np.convolve(np.pad(x, len(offsets)//2, mode='edge'), kernel, mode='valid')

def project(x, totals):
    y = np.maximum(np.nan_to_num(np.asarray(x, float), nan=0.), 0.)
    for k, total in enumerate(totals):
        sl = slice(k*36, (k+1)*36)
        mass = float(y[sl].sum())
        y[sl] = 0. if total <= 1e-12 else total/36 if mass <= 1e-12 else y[sl]*total/mass
        y[k*36+int(np.argmax(y[sl]))] += total-float(y[sl].sum())
    return y

def rainfall_v2(frame, origin):
    r = frame.loc[origin]
    issue = pd.Timestamp(r['당시예보_발표시각'])
    assert 0 <= (origin-issue).total_seconds()/3600 <= 12
    assert r['당시예보_자료가용'] >= .5 and r['당시예보_피복시간_향후12시간(h)'] >= 12
    totals = [float(r[f'당시예보_향후{span}시간_예상강수량(mm)']) for span in ['0_6','6_12']]
    assert all(np.isfinite(t) and t >= 0 for t in totals)
    # Exact V2 analog equations; training library uses observations through 2023 only.
    history = pd.concat([pd.read_csv(p, usecols=['관측일시',OBS], encoding='utf-8-sig')
                         for p in sorted(DATA.glob('20??_??.csv')) if p.name[:4] <= '2023'])
    history['관측일시'] = pd.to_datetime(history['관측일시'])
    history = history.sort_values('관측일시').drop_duplicates('관측일시').set_index('관측일시')
    obs = history[OBS].to_numpy(float)
    segments = np.cumsum(np.r_[True, np.diff(history.index.asi8) != 600_000_000_000])
    records = []
    for i in range(36, len(obs)-36, 12):
        target = obs[i+1:i+37]; previous = obs[i-17:i+1]
        if segments[i-17] != segments[i+36] or not np.isfinite(obs[i-17:i+37]).all() or (obs[i-17:i+37]<0).any(): continue
        total = float(target.sum())
        if total >= .25: records.append((total, previous[-6:].sum(), previous.sum(), target/total))
    amounts = np.array([r[0] for r in records]); last1=np.array([r[1] for r in records]); last3=np.array([r[2] for r in records]); shapes=np.array([r[3] for r in records])
    past = frame.loc[origin-pd.Timedelta(minutes=170):origin,OBS].to_numpy(float)
    past_ok = len(past)==18 and np.isfinite(past).all() and (past>=0).all()
    pieces=[]
    for j,total in enumerate(totals):
        if total <= 1e-12: pieces.append(np.zeros(36)); continue
        if len(records)<8 or not past_ok: pieces.append(np.full(36,total/36)); continue
        strength=.75 if j==0 else .25
        dist=abs(np.log1p(amounts)-np.log1p(total))+strength*(.7*abs(np.log1p(last1)-np.log1p(past[-6:].sum()))+.35*abs(np.log1p(last3)-np.log1p(past.sum())))
        chosen=np.argsort(dist)[:18]; weights=np.exp(-np.clip(dist[chosen],0,30))
        shape=np.maximum(smooth(np.average(shapes[chosen],weights=weights,axis=0),2),0.)
        shape/=shape.sum()
        pieces.append(total*(.90*shape+.10/36))
    x=project(np.concatenate(pieces),totals)
    for _ in range(5): x=project(.35*x+.65*smooth(x,3),totals)
    if totals[0]<=1e-12 and totals[1]>1e-12: x[36]=0.; x=project(x,totals)
    if totals[1]<=1e-12 and totals[0]>1e-12: x[35]=0.; x=project(x,totals)
    assert np.allclose([x[:36].sum(),x[36:].sum()],totals,atol=1e-7)
    return x,issue,totals,len(records)

def iso(t): return pd.Timestamp(t).isoformat()+'+09:00'
def finite(v): return round(float(v),6) if pd.notna(v) and np.isfinite(v) else None

def main():
    import os, tempfile
    parser=argparse.ArgumentParser()
    parser.add_argument('--water-v3',type=Path)
    parser.add_argument('--origin',default=ORIGIN.isoformat(),help='ISO KST timestamp or latest')
    parser.add_argument('--output',type=Path,default=configured_path('snapshot'))
    args=parser.parse_args()
    if args.origin=='latest':
        latest_file=sorted(DATA.glob('20??_??.csv'))[-1]
        dates=pd.read_csv(latest_file,usecols=['관측일시','저수위(EL.m)'],encoding='utf-8-sig')
        valid=pd.to_numeric(dates['저수위(EL.m)'],errors='coerce').notna()
        origin=pd.to_datetime(dates.loc[valid,'관측일시']).max()
    else:
        origin=pd.Timestamp(args.origin)
        if origin.tzinfo is not None: origin=origin.tz_convert('Asia/Seoul').tz_localize(None)
    if origin.minute%10 or origin.second or origin.microsecond: raise ValueError('Origin must be on a ten-minute boundary')
    start=origin-pd.Timedelta(hours=24);end=origin+pd.Timedelta(hours=12)
    months=pd.period_range(start.to_period('M'),end.to_period('M'),freq='M')
    source_files=[DATA/(str(m).replace('-','_')+'.csv') for m in months]
    frame=pd.concat([pd.read_csv(p,encoding='utf-8-sig',low_memory=False) for p in source_files if p.exists()],ignore_index=True)
    frame['관측일시']=pd.to_datetime(frame['관측일시']);frame=frame.sort_values('관측일시').drop_duplicates('관측일시',keep='last').set_index('관측일시')
    if origin not in frame.index: raise ValueError('Requested origin is absent from observations')
    history=frame.loc[start:origin]
    if len(history)!=145 or not (history.index.to_series().diff().dropna()==pd.Timedelta(minutes=10)).all():
        raise ValueError('A continuous 24-hour observation window is required')
    rain=None;rain_note='당시 예보 연결 대기';issue=None;totals=[];count=0
    try:
        rain,issue,totals,count=rainfall_v2(frame,origin)
        rain_note=f'당시 예보 {issue:%m-%d %H:%M} · V2 분포(최근 강우 결측 시 smooth 대체) · 2023년까지 {count:,}개 강우 패턴 · 0~6h {totals[0]:g}mm / 6~12h {totals[1]:g}mm. 10분 강우 시점은 연구 분포입니다.'
    except (AssertionError,KeyError,ValueError):
        rain_note='해당 원점의 유효한 당시 12시간 예보가 없어 강우 예측 연결 대기'
    timeline=pd.date_range(start,end,freq='10min');window=frame.reindex(timeline)
    models={}
    definitions=[('waterLevel','Adaptive Router V3','EL.m','저수위(EL.m)',None),('rainfall','Historical Pattern V2 · analog','mm/10분',OBS,rain),('release',spillway.MODEL,spillway.UNIT,spillway.TARGET,None)]
    for key,name,unit,col,pred in definitions:
        points=[]
        for t,row in window.iterrows():
            step=int((t-origin).total_seconds()/600)
            points.append({'time':iso(t),'actual':finite(row.get(col)),'predicted':finite(pred[step-1]) if pred is not None and 1<=step<=72 else None,'horizonHours':step/6})
        models[key]={'name':name,'unit':unit,'source':', '.join(str(p.relative_to(ROOT)).replace(chr(92),'/') for p in source_files if p.exists()),'status':'historical-replay' if pred is not None else 'needs-export','origin':iso(origin),'points':points,'metrics':[]}
    models['waterLevel']['description']='Adaptive V3 단일 원점 추론 결과 연결 대기'
    models['rainfall']['description']=rain_note
    models['release'].update(series=spillway.SERIES, description=spillway.DESCRIPTION)
    for point in models['release']['points']:
        point['observedVolume'] = point['actual']
        point['actual'] = spillway.observed_state(point['actual'])
    water_path=args.water_v3
    automatic=configured_path('output')/'water_v3_dashboard.json'
    if water_path is None and automatic.exists():
        candidate=json.loads(automatic.read_text(encoding='utf-8-sig'))
        if pd.Timestamp(candidate['origin'])==pd.Timestamp(iso(origin)): water_path=automatic
    if water_path:
        w=json.loads(water_path.read_text(encoding='utf-8-sig'))
        if pd.Timestamp(w['origin'])!=pd.Timestamp(iso(origin)): raise ValueError('Water origin must match snapshot origin')
        if abs(float(w['currentLevel'])-float(frame.loc[origin,'저수위(EL.m)']))>1e-3: raise ValueError('Water baseline differs from source observations')
        wp={p['time']:p['predicted'] for p in w['points']}
        if len(w['points'])!=72 or len(wp)!=72 or not all(np.isfinite(v) for v in wp.values()): raise ValueError('Water requires 72 finite unique prediction points')
        future=[p for p in models['waterLevel']['points'] if p['horizonHours']>0]
        if set(wp)!={p['time'] for p in future}: raise ValueError('Expected all 72 ten-minute timestamps')
        for p in future: p['predicted']=finite(wp[p['time']])
        models['waterLevel'].update(status='historical-replay',description='저장된 가중치와 고정된 2024 V3 정책으로 실제 추론한 12시간 경로',source=str(water_path),metadata=w.get('metadata',{}))
        try:
            scenario = spillway.predict(iso(origin), w)
        except (OSError, ValueError, KeyError):
            scenario = []
        if scenario:
            values = {point['time']: point['predicted'] for point in scenario}
            for point in models['release']['points']:
                point['predicted'] = values.get(point['time'])
            models['release'].update(status='historical-replay', provenance='spillway-scenario')
    current=frame.loc[origin]
    result={'mode':'historical-replay','generatedAt':pd.Timestamp.now(tz='Asia/Seoul').isoformat(),'origin':iso(origin),'reservoir':{'id':'biryong','name':'비룡저수지','location':'충청북도 보은군','storage':finite(current['저수량(㎥)']),'storageRate':finite(current['저수율(%)'])},'models':models}
    payload=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)
    output=args.output.resolve();output.parent.mkdir(parents=True,exist_ok=True)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=output.parent,delete=False) as f:
            temp=Path(f.name);f.write(payload);f.flush();os.fsync(f.fileno())
        os.replace(temp,output)
    finally:
        if temp is not None: temp.unlink(missing_ok=True)
    print(f'Exported {output}: {len(window)} points/model, origin={origin}; all alignment checks passed before atomic publication.')

if __name__=='__main__': main()
