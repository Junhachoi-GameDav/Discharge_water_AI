"""Prepare exact 10-minute forecast origins in requested five-day windows, incrementally.
Only history cache is written by inference. Historical source backfill reuses ingestion,
with the same source-merge lock as the live worker. No training or live publishing.
"""
from __future__ import annotations
import csv, json, os, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'scripts'))
from services.pipeline.runner import atomic_json, exclusive_lock, AlreadyRunning
from history_snapshot import reconstruct, local
from services.runtime_config import configured_path
OUTPUT=configured_path('output')
TRAINING=configured_path('training')
DIRECTORY=OUTPUT/'forecasts/window-jobs'
KST=timezone(timedelta(hours=9))
STEP=600000

def read(path,default=None):
    try:return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):return default

def origin_order(start,end,priority):
    return sorted(range(start,end+1,STEP),key=lambda t:(abs(t-priority),t))

def month_rows(start,end):
    """Small source inspection; only true finite measurements qualify for backfill readiness."""
    import math
    from calendar import monthrange
    rows={}; cursor=start.replace(day=1,hour=0,minute=0,second=0,microsecond=0)
    while cursor<=end:
        file=TRAINING/cursor.strftime('%Y_%m.csv')
        if file.exists():
            with file.open(encoding='utf-8-sig',newline='') as stream:
                for row in csv.DictReader(stream):
                    try:t=datetime.fromisoformat(row['관측일시']).replace(tzinfo=KST)
                    except (ValueError,KeyError):continue
                    if start<=t<=end:rows[t]=row
        cursor=(cursor+timedelta(days=monthrange(cursor.year,cursor.month)[1])).replace(day=1)
    return rows

def finite(value):
    import math
    try:return math.isfinite(float(value))
    except (ValueError,TypeError):return False

def backfill(job,save):
    from services.realtime.collector import collect_day,merge_xls,merge_csv,process_months
    start=datetime.fromtimestamp(job['from']/1000,KST)-timedelta(hours=120)
    start=max(start,datetime(2019,1,1,tzinfo=KST))
    end=datetime.fromtimestamp(job['to']/1000,KST)
    rows=month_rows(start,end);days=[];measurement={'waterLevel':'저수위(EL.m)','release':'여수토(수문) 방류량(m3)','rainfall':'유역대표강우_근사_10분(mm)'}[job['model']];day=start.replace(hour=0,minute=0,second=0,microsecond=0)
    while day.date()<=end.date():
        expected=[day+timedelta(minutes=10*i) for i in range(144) if start<=day+timedelta(minutes=10*i)<=end]
        # A few provider gaps stay gaps; entirely absent days are fetched on demand.
        if expected and (sum(finite(rows.get(t,{}).get('저수위(EL.m)')) for t in expected)<len(expected)*.5 or sum(finite(rows.get(t,{}).get(measurement)) for t in expected)<len(expected)*.5):days.append(day.date())
        day+=timedelta(days=1)
    attempts=job.setdefault('collectionAttempts',{})
    for day in days:
        if time.time()-attempts.get(day.isoformat(),0)<3600:continue
        job.update(status='collecting',message=f'{day.isoformat()} 과거 관측 수집 중');save()
        staging=DIRECTORY/'sources'/day.isoformat()
        try:
            # Download outside the live lock. Never hold live ingestion while remote login waits.
            status=collect_day(day,staging,timeout_seconds=30)
            attempts[day.isoformat()]=time.time()
            if status.get('status')!='downloaded':continue
            try:
                with exclusive_lock(OUTPUT/'realtime/worker.lock'):
                    dirty=set(merge_xls([staging/f'{day:%Y_%m_%d}.xls'],OUTPUT)['dirty_months'])
                    for folder in ('geumriver','basin_hydrology'):
                        source=staging/folder/f'{day:%Y_%m}.csv'
                        if merge_csv(source,OUTPUT/folder/source.name):dirty.add(day.strftime('%Y_%m'))
                    if dirty:process_months(dirty,OUTPUT)
                    job['observationRevision']=datetime.now(KST).isoformat()
            except AlreadyRunning:
                attempts.pop(day.isoformat(),None)
                job['message']='실시간 수집 후 과거 관측 병합을 재시도합니다.'
                return False
        except Exception:
            attempts[day.isoformat()]=time.time();job['message']='공급기관의 과거 자료를 가져오지 못했습니다. 재시도 대기 중입니다.'
        save()
        return False  # Yield after one remote day; foreground requests remain responsive.
    return True

def should_continue(deadline,jobs,now=None):
    now=time.monotonic() if now is None else now
    return now<deadline or any(job.get('manual') and job.get('status') in ('queued','collecting','preparing') for job in jobs)

def main():
    os.environ['HYDRO_HISTORY_CACHE']='1'
    DIRECTORY.mkdir(parents=True,exist_ok=True)
    try:
        with exclusive_lock(DIRECTORY/'worker.lock'):
            deadline=time.monotonic()+480;prepared=set()
            while True:
                jobs=[]
                for file in DIRECTORY.glob('*.json'):
                    job=read(file,{})
                    if job.get('model')=='release' and not file.stem.endswith('-spillway-v2'):
                        continue
                    if job.get('status') in ('queued','collecting','preparing'):
                        priority=file.with_suffix('.priority')
                        hint=read(priority,{})
                        rank=hint.get('updatedAt',file.stat().st_mtime)-(0 if hint.get('foreground') else 3600)+(600 if job.get('manual') else 0)
                        jobs.append((rank,file,job))
                if not jobs or not should_continue(deadline,[item[2] for item in jobs]):return
                _,file,job=max(jobs,key=lambda item:item[0])
                def save():
                    job['updatedAt']=datetime.now(KST).isoformat()
                    for attempt in range(10):
                        try:atomic_json(file,job);return
                        except PermissionError:
                            if attempt==9:raise
                            time.sleep(.05*(attempt+1))
                try:
                    if job['model'] not in ('waterLevel','rainfall','release') or job['to']-job['from']>5*86400000 or job['from']<1545868800000:raise ValueError('Invalid bounded job')
                    if file not in prepared:
                        hint=read(file.with_suffix('.priority'),{})
                        focus=max(job['from'],min(job['to'],hint.get('origin',job['priority'])))
                        if focus not in job.get('done',[]):
                            try:
                                origin=local(datetime.fromtimestamp(focus/1000,KST))
                                result=reconstruct(origin,job['model'],OUTPUT/'forecasts/history'/origin.strftime('%Y%m%dT%H%M%z'))
                                if len(result.get('points',[]))==72:job['done']=sorted(set(job.get('done',[]))|{focus});job['completed']=len(job['done']);save()
                            except Exception:pass
                        if not backfill(job,save):continue
                        prepared.add(file)
                    priority_file=file.with_suffix('.priority')
                    priority=read(priority_file,{}).get('origin',job['priority'])
                    done=set(job.get('done',[]));failed=set(job.get('unavailable',[]))
                    start=max(job['from'],1546268400000);end=min(job['to'],int(time.time()*1000)//STEP*STEP)
                    order=origin_order(start,end,priority);job['total']=len(order)
                    pending=[t for t in order if t not in done and t not in failed]
                    if not pending:
                        job.update(status='complete',completed=len(done),missing=len(failed),message='5일 구간 준비 완료' if not failed else '준비 완료 · 입력 또는 당시 예보가 없는 시점은 결측 유지');save();continue
                    stamp=pending[0];origin=local(datetime.fromtimestamp(stamp/1000,KST))
                    job.update(status='preparing',message='관측과 같은 기준 시점의 12시간 예측 준비 중');save()
                    # Each exact-origin result is atomically persisted by the original reconstruction helper.
                    try:
                        result=reconstruct(origin,job['model'],OUTPUT/'forecasts/history'/origin.strftime('%Y%m%dT%H%M%z'))
                        (done if len(result.get('points',[]))==72 else failed).add(stamp)
                    except Exception:failed.add(stamp)
                    job.update(done=sorted(done),unavailable=sorted(failed),completed=len(done),missing=len(failed));save()
                except Exception as error:
                    job.update(status='failed',message='과거 구간 준비 실패',errorType=type(error).__name__);save()
    except AlreadyRunning:return

if __name__=='__main__':main()
