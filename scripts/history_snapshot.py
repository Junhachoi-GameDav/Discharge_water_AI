"""Read bounded historical observations and reconstruct exact-origin forecast snapshots.

Writes only output/forecasts/history; never publishes production or changes training inputs.
"""
from __future__ import annotations
import argparse, hashlib, json, os, re, sys, tempfile
from datetime import datetime
from pathlib import Path
import pandas as pd
import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from services.runtime_config import configured_path
from services.inference import spillway
DATA=configured_path('training')
CACHE=configured_path('output')/'forecasts/history'
KEYS={'waterLevel':('저수위(EL.m)','Adaptive Router V3','EL.m'),'rainfall':('유역대표강우_근사_10분(mm)','Historical Pattern V2','mm/10분'),'release':(spillway.TARGET,spillway.MODEL,spillway.UNIT)}


def atomic(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as f:
        json.dump(payload,f,ensure_ascii=False,allow_nan=False);f.flush();os.fsync(f.fileno());temporary=f.name
    os.replace(temporary,path)


def local(value):
    t=pd.Timestamp(value)
    if pd.isna(t):raise ValueError('Invalid origin')
    return t.tz_localize('Asia/Seoul') if t.tzinfo is None else t.tz_convert('Asia/Seoul')


def bounds():
    files=sorted(DATA.glob('20??_??.csv'))
    if not files:raise ValueError('No observations')
    result=[]
    for file in (files[0],files[-1]):
        frame=pd.read_csv(file,encoding='utf-8-sig',usecols=['관측일시'])
        dates=pd.to_datetime(frame['관측일시'],errors='coerce').dropna()
        result.append(local(dates.min() if not result else dates.max()))
    return result


def reconstruct(origin,key,directory):
    file=directory/(key+'.json')
    archive_dir=configured_path('output')/'forecasts/issued'
    prefix=origin.strftime('%Y%m%dT%H%M')
    candidates=[]
    for issued_file in archive_dir.glob(prefix+'*.json'):
        if not re.fullmatch(re.escape(prefix)+r'(?:-\d{8}T\d{12})?\.json',issued_file.name):continue
        try:
            issued=json.loads(issued_file.read_text(encoding='utf-8-sig'))
            if local(issued['origin'])!=origin:continue
            issued_at=local(issued.get('issuedAt',issued.get('generatedAt',origin.isoformat())))
            candidates.append((issued_at,issued_file,issued))
        except (OSError,ValueError,KeyError):continue
    expected=[(origin+pd.Timedelta(minutes=10*(i+1))).isoformat() for i in range(72)]
    for issued_at,issued_file,issued in sorted(candidates,key=lambda item:(item[0],item[1].name),reverse=True):
        model=issued.get('models',{}).get(key,{})
        if key=='release' and model.get('series')!=spillway.SERIES:continue
        try:
            exact=[{'time':local(p['time']).isoformat(),'predicted':p['predicted']} for p in model.get('points',[]) if p.get('predicted') is not None and origin<local(p['time'])<=origin+pd.Timedelta(hours=12)]
            valid=len(exact)==72 and [p['time'] for p in exact]==expected and all(np.isfinite(p['predicted']) for p in exact)
        except (ValueError,TypeError,KeyError):valid=False
        if valid:
            return {'origin':origin.isoformat(),'modelKey':key,'points':exact,'source':str(issued_file.relative_to(ROOT)),'provenance':'issued-archive','issuedAt':issued_at.isoformat(),'description':'실시간 작업이 해당 원점에서 발행·보관한 예측 원본','forecastHash':hashlib.sha256(json.dumps({'origin':origin.isoformat(),'model':key,'points':exact},sort_keys=True).encode()).hexdigest()}
    if file.exists():
        saved=json.loads(file.read_text(encoding='utf-8'))
        if saved.get('origin')==origin.isoformat() and saved.get('modelKey')==key and (key!='release' or saved.get('series')==spillway.SERIES):
            if 'forecastHash' not in saved:
                saved['forecastHash']=hashlib.sha256(json.dumps({'origin':origin.isoformat(),'model':key,'points':saved['points']},sort_keys=True).encode()).hexdigest()
                atomic(file,saved)
            return saved
    forecast=None;description='해당 원점의 저장된 예측 없음';source='';provenance='unavailable'
    if key=='waterLevel':
        try:
            from services.inference.water_level import infer
            forecast=infer(origin.isoformat());source=forecast['source'];provenance='reconstructed'
            description='고정된 V3 저장모델로 요청 원점을 복원 계산 · 당시 발행 기록이 아님'
        except Exception:
            description='해당 원점의 V3 입력/가중치 조건을 충족하지 않아 예측을 복원하지 못했습니다.'
    else:
        import importlib.util
        spec=importlib.util.spec_from_file_location('historical_export',ROOT/'scripts/export_dashboard_data.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        naive=origin.tz_localize(None)
        if key=='release':
            try:
                water = reconstruct(origin, 'waterLevel', directory)
                points = spillway.predict(origin, water)
                if points:
                    forecast = {'points': points}
                    source, provenance = 'services/inference/spillway.py', 'spillway-scenario'
                description = spillway.DESCRIPTION
            except (OSError, ValueError, KeyError):
                description = '현재 원점의 여수토 상태 추정에 필요한 수위 예측 또는 관측자료가 부족합니다.'
        else:
            try:
                start=naive-pd.Timedelta(hours=24);end=naive+pd.Timedelta(hours=12)
                frames=[pd.read_csv(DATA/(str(m).replace('-','_')+'.csv'),encoding='utf-8-sig',low_memory=False) for m in pd.period_range(start.to_period('M'),end.to_period('M'),freq='M') if (DATA/(str(m).replace('-','_')+'.csv')).exists()]
                frame=pd.concat(frames,ignore_index=True);frame['관측일시']=pd.to_datetime(frame['관측일시']);frame=frame.sort_values('관측일시').drop_duplicates('관측일시',keep='last').set_index('관측일시')
                values,issue,totals,count=module.rainfall_v2(frame,naive)
                forecast={'points':[{'time':(origin+pd.Timedelta(minutes=10*(i+1))).isoformat(),'predicted':float(v)} for i,v in enumerate(values)]}
                source='당시예보 월 CSV';provenance='reconstructed';description='당시 이용 가능한 예보를 V2 분포로 복원 · 당시 발행 기록이 아님'
            except (ValueError,KeyError,AssertionError):pass
            if forecast is None:
                try:
                    from services.inference.rainfall_analog import infer as rain_analog
                    forecast=rain_analog(origin.isoformat(),root=ROOT)
                    source='services/inference/rainfall_analog.py';provenance='observation-analog'
                    description='요청 원점 이전 강수 관측과 과거 유사사례로 계산한 참고 추정 · 당시 공식 예보가 아님'
                except (ValueError,KeyError,OSError):
                    description='과거 강우 관측 또는 유효한 유사 사례가 부족하여 강우 추정을 만들 수 없습니다.'
    points=forecast['points'] if forecast else []
    expected=[(origin+pd.Timedelta(minutes=10*(i+1))).isoformat() for i in range(72)]
    if points and (len(points)!=72 or [p['time'] for p in points]!=expected or not all(np.isfinite(p['predicted']) for p in points)):
        raise ValueError('Forecast must match exact origin and 72 finite steps')
    result={'origin':origin.isoformat(),'modelKey':key,'points':points,'source':source,'provenance':provenance,'description':description,'reconstructedAt':pd.Timestamp.now(tz='Asia/Seoul').isoformat(),'forecastHash':hashlib.sha256(json.dumps({'origin':origin.isoformat(),'model':key,'points':points},sort_keys=True).encode()).hexdigest()}
    if key=='release':result['series']=spillway.SERIES
    if forecast and forecast.get('metadata'):result['metadata']=forecast['metadata']
    # Missing forecasts are not negative-cached: newly supplied inputs can satisfy later requests.
    if points:atomic(file,result)
    return result


def available_forecast_origins():
    origins=set()
    published=configured_path('snapshot')
    try:
        snapshot=json.loads(published.read_text(encoding='utf-8-sig'))
        if snapshot.get('origin'):origins.add(local(snapshot['origin']).isoformat())
    except (OSError,ValueError,KeyError):pass
    archives=configured_path('output')/'forecasts/issued'
    for file in sorted(archives.glob('*.json'),reverse=True)[:2048]:
        match=re.match(r'^(\d{8}T\d{4})(?:-\d{8}T\d{12})?$',file.stem)
        if not match:continue
        try:
            t=pd.Timestamp(datetime.strptime(match.group(1),'%Y%m%dT%H%M'))
        except ValueError:continue
        origins.add(local(t).isoformat())
    return sorted(origins)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--origin',required=True);parser.add_argument('--model',choices=KEYS,default='waterLevel');parser.add_argument('--hours',type=int,default=24);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();origin=local(args.origin);earliest,latest=bounds()
    if origin.second or origin.microsecond or origin.nanosecond or origin.minute%10:raise ValueError('Origin must be aligned to ten minutes')
    if not earliest<=origin<=latest:raise ValueError('Origin outside available observations')
    if not 1<=args.hours<=720:raise ValueError('hours must be 1..720')
    destination=args.output.resolve()
    if not destination.is_relative_to(CACHE.resolve()):raise ValueError('Output restricted to history cache')
    start=origin-pd.Timedelta(hours=args.hours);end=origin+pd.Timedelta(hours=12)
    col,name,unit=KEYS[args.model];frames=[]
    for m in pd.period_range(start.tz_localize(None).to_period('M'),end.tz_localize(None).to_period('M'),freq='M'):
        file=DATA/(str(m).replace('-','_')+'.csv')
        if file.exists():frames.append(pd.read_csv(file,encoding='utf-8-sig',usecols=lambda name:name in ('관측일시',col)))
    frame=pd.concat(frames,ignore_index=True);frame['time']=pd.to_datetime(frame['관측일시']).dt.tz_localize('Asia/Seoul');frame=frame.sort_values('time').drop_duplicates('time',keep='last').set_index('time')
    folder=CACHE/origin.strftime('%Y%m%dT%H%M%z');saved=reconstruct(origin,args.model,folder)
    predictions={p['time']:p['predicted'] for p in saved['points']}
    points=[]
    for t in pd.date_range(start,end,freq='10min'):
        value=frame.at[t,col] if t in frame.index and col in frame else None
        actual=float(value) if value is not None and pd.notna(value) else None
        if args.model=='release':actual=spillway.observed_state(actual)
        points.append({'time':t.isoformat(),'actual':actual,'predicted':predictions.get(t.isoformat()),'horizonHours':(t-origin).total_seconds()/3600})
    observed=[p['time'] for p in points if p['actual'] is not None]
    model={'name':name,'unit':unit,'origin':origin.isoformat(),'points':points,'status':'historical-replay' if predictions else 'forecast-unavailable','description':saved['description'],'source':saved['source'],'provenance':saved['provenance'],'forecastSource':saved['provenance'],'forecastHash':saved.get('forecastHash'),'issuedAt':saved.get('issuedAt')}
    result={'mode':'history','origin':origin.isoformat(),'observedThrough':max(observed) if observed else None,'earliest':earliest.isoformat(),'latest':latest.isoformat(),'model':model,'forecastAvailable':bool(predictions),'reconstructed':saved['provenance'] in ('reconstructed','saved-cache','spillway-scenario'),'forecastSource':saved['provenance'],'availableForecastOrigins':available_forecast_origins()}
    atomic(destination,result)

if __name__=='__main__':main()
