"""Inference-only saved V9 Residual LSTM + prediction-only Spike Guard."""
from __future__ import annotations
import argparse,hashlib,json,os,tempfile
from pathlib import Path
from .history_resources import csv as cached_csv, model as cached_model, release_features
from services.runtime_config import configured_path
ROOT=Path(__file__).resolve().parents[2]

def sha256(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()

def validate_core_provenance(policy,core):
    if policy.get('notebookSha256')!=core.NOTEBOOK_SHA256:raise ValueError('V9 notebook provenance mismatch')


def infer(origin,root=ROOT):
    import numpy as np,pandas as pd,joblib
    from . import release_v9_core as core
    from .water_level import local_origin
    policy_path=root/'infra/models/release-v9-policy.json'
    policy=json.loads(policy_path.read_text(encoding='utf-8'))
    validate_core_provenance(policy,core)
    modeldir=configured_path('releaseModel',root=root)
    sig=policy['signature']
    for filename,digest in policy['artifactSha256'].items():
        if sha256(modeldir/filename)!=digest:raise ValueError('V9 artifact provenance mismatch')
    files=sorted(configured_path('training',root=root).glob('20??_??.csv'))
    if origin=='latest':
        for p in reversed(files):
            d=cached_csv(pd,p,usecols=['관측일시','전체 방류량(m3)'],encoding='utf-8-sig')
            valid=pd.to_numeric(d['전체 방류량(m3)'],errors='coerce').notna()
            if valid.any():origin=pd.to_datetime(d.loc[valid,'관측일시']).max();break
    wanted=local_origin(origin,pd);naive=wanted.tz_localize(None)
    frames=[]
    for p in files:
        if p.stem>naive.strftime('%Y_%m'):continue
        d=cached_csv(pd,p,encoding='utf-8-sig',usecols=lambda c:c in policy['sourceColumns'],low_memory=False)
        d['관측일시']=pd.to_datetime(d['관측일시'],errors='coerce');d=d.loc[d['관측일시']<=naive]
        if len(d):frames.append(d)
    if not frames:raise ValueError('No release observations')
    df=pd.concat(frames,ignore_index=True).dropna(subset=['관측일시']).sort_values('관측일시').drop_duplicates('관측일시',keep='last').set_index('관측일시')
    if df.index[-1]!=naive:raise ValueError('Exact release origin not observed')
    history=df.iloc[-144:]
    if len(history)!=144 or not (history.index.to_series().diff().dropna()==pd.Timedelta(minutes=10)).all():raise ValueError('Release origin requires continuous 24h history')
    current=np.float32(pd.to_numeric(df.iloc[-1]['전체 방류량(m3)'],errors='coerce'))
    if not np.isfinite(current) or current<0:raise ValueError('Current release must be finite and nonnegative')
    core.REL_ABS_FLOOR=policy['constants']['absFloor'];core.REL_ON_FLOOR=policy['constants']['onFloor'];core.REL_UPPER_TRAIN=policy['constants']['upperTrain']
    source_paths=[policy_path]+[p for p in files if p.stem<=naive.strftime('%Y_%m')]
    signature=tuple((str(p),p.stat().st_mtime_ns,p.stat().st_size) for p in source_paths)
    r3,features=release_features(core,df,signature)
    if features!=policy['features']:raise ValueError('V9 features differ from frozen order')
    x=r3.iloc[-144:][features].to_numpy(np.float32);med=np.asarray(policy['trainingMedians'],np.float32)
    x=np.where(np.isfinite(x),x,med[None,:]).astype(np.float32)
    core.SEQ_FEATURES=[c for c in features if c not in ['release_profile_start_min','release_profile_duration_min']]
    positions=[features.index(c) for c in core.SEQ_FEATURES]
    scaler=joblib.load(modeldir/f'residual_scaler_{sig}.joblib')
    if scaler.n_features_in_!=len(positions):raise ValueError('V9 scaler feature count mismatch')
    sequence=np.clip(scaler.transform(x[:,positions]),-15,15).astype(np.float32)[None,:,:]
    os.environ.setdefault('TF_CPP_MIN_LOG_LEVEL','2')
    model=cached_model(core.make_residual_lstm,modeldir/f'residual_lstm_{sig}.weights.h5')
    residual=model(sequence,training=False).numpy()
    raw=np.clip(np.expm1(np.clip(residual+np.log1p(np.array([[current]],np.float32)),0,20)),0,max(core.REL_UPPER_TRAIN*5,core.REL_ON_FLOOR*20)).astype(np.float32)
    corrected,mask=core.suppress_release_lstm_spikes(raw,np.array([current],np.float32))
    if corrected.shape!=(1,72) or not np.isfinite(corrected).all():raise ValueError('Expected 72 finite V9 predictions')
    times=pd.date_range(wanted+pd.Timedelta(minutes=10),periods=72,freq='10min')
    return {'model':'Residual LSTM V9 + Spike Guard','origin':wanted.isoformat(),'unit':'m³/관측값','intervalMinutes':10,'currentRelease':float(current),'points':[{'time':t.isoformat(),'predicted':float(v)} for t,v in zip(times,corrected[0])],'metadata':{'method':'saved-artifact-inference','futureObservationsUsed':False,'inputThrough':wanted.isoformat(),'calibrationThrough':policy['calibrationThrough'],'notebookSha256':core.NOTEBOOK_SHA256,'artifactSha256':policy['artifactSha256'],'policySha256':sha256(policy_path),'correctedPoints':int(mask.sum()),'inferenceOnly':True}}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--origin',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    output=a.output.resolve()
    output_root=configured_path('output');training_root=configured_path('training')
    if not output.is_relative_to(output_root.resolve()) or output.is_relative_to(training_root.resolve()):p.error('Output must be a non-training path beneath output')
    result=infer(a.origin);output.parent.mkdir(parents=True,exist_ok=True);temp=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=output.parent,delete=False) as f:
            temp=Path(f.name);json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False);f.flush();os.fsync(f.fileno())
        os.replace(temp,output)
    finally:
        if temp:temp.unlink(missing_ok=True)
    print(json.dumps({'origin':result['origin'],'points':len(result['points']),'output':str(output)},ensure_ascii=False))
if __name__=='__main__':main()
