"""Build a candidate dashboard from real V3 inference; publish is a separate step."""
from __future__ import annotations
import argparse,json,os,subprocess,sys,tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from services.runtime_config import configured_path

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--origin',default='latest')
    p.add_argument('--archive-issued',action='store_true')
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--python',default=sys.executable,help='Python with the existing TensorFlow/XGBoost model environment')
    args=p.parse_args()
    output=args.output.resolve()
    if output==configured_path('snapshot').resolve():
        p.error('Write a candidate path; use the atomic publisher to update the web snapshot')
    output.parent.mkdir(parents=True,exist_ok=True)
    # Keep stage artifacts beside candidate for audit; no model/original CSV modifications.
    water=output.parent/'water-v3.json'
    env=os.environ.copy();env.setdefault('TF_CPP_MIN_LOG_LEVEL','2');env.setdefault('PYTHONIOENCODING','utf-8')
    subprocess.run([args.python,'-m','services.inference.water_level','--origin',args.origin,'--output',str(water)],cwd=ROOT,env=env,check=True,timeout=600)
    record=json.loads(water.read_text(encoding='utf-8-sig'))
    subprocess.run([args.python,str(ROOT/'scripts/export_dashboard_data.py'),'--origin',record['origin'],'--water-v3',str(water),'--output',str(output)],cwd=ROOT,env=env,check=True,timeout=600)
    if args.archive_issued:
        from datetime import datetime,timedelta
        snapshot=json.loads(output.read_text(encoding='utf-8'))
        origin=datetime.fromisoformat(snapshot['origin'])
        age=datetime.now(origin.tzinfo)-origin
        if age<timedelta(0) or age>timedelta(minutes=30):raise ValueError('Cannot archive stale or future reconstruction as an issued live forecast')
        snapshot['mode']='live'
        snapshot['issuedAt']=datetime.now(origin.tzinfo).isoformat()
        for model in snapshot['models'].values():
            if model['status']!='needs-export':model['status']='connected'
            for point in model['points']:
                if datetime.fromisoformat(point['time'])>origin:
                    point['actual']=None
                    if 'observedVolume' in point:point['observedVolume']=None
        from services.pipeline.runner import atomic_json
        atomic_json(output,snapshot)
        archive=configured_path('output')/'forecasts/issued'/(origin.strftime('%Y%m%dT%H%M')+'.json')
        archive.parent.mkdir(parents=True,exist_ok=True)
        if not archive.exists():
            # Never overwrite a forecast that was originally issued at this origin.
            atomic_json(archive,snapshot)
        else:
            import hashlib
            def forecast_signature(value):
                paths={key:[(point['time'],point['predicted']) for point in model['points'] if point['predicted'] is not None] for key,model in value['models'].items()}
                return hashlib.sha256(json.dumps(paths,sort_keys=True).encode()).hexdigest()
            versions=sorted(archive.parent.glob(origin.strftime('%Y%m%dT%H%M')+'*.json'))
            previous=max((json.loads(version.read_text(encoding='utf-8')) for version in versions),key=lambda item:item.get('issuedAt',item['generatedAt']))
            if forecast_signature(previous)!=forecast_signature(snapshot):
                revision=archive.with_name(origin.strftime('%Y%m%dT%H%M')+'-'+datetime.now(origin.tzinfo).strftime('%Y%m%dT%H%M%S%f')+'.json')
                atomic_json(revision,snapshot)

    print(json.dumps({'status':'candidate-ready','origin':record['origin'],'candidate':str(output),'waterForecast':str(water)},ensure_ascii=False))

if __name__=='__main__': main()
