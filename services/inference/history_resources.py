"""Bounded per-process resources for history preparation only. Never caches predictions.
Source cache uses mtime/size; callers still apply each exact-origin causal input boundary.
"""
import os
from collections import OrderedDict
_frames=OrderedDict();_models=OrderedDict()
def enabled():return os.environ.get('HYDRO_HISTORY_CACHE')=='1'
def csv(pd,file,**kwargs):
    if not enabled():return pd.read_csv(file,**kwargs)
    file=str(file);stat=os.stat(file);columns=kwargs.get('usecols')
    # Column predicates come from one frozen release policy; distinguish named usecols.
    signature=tuple(columns) if isinstance(columns,(list,tuple)) else ('predicate' if callable(columns) else 'all')
    key=(file,stat.st_mtime_ns,stat.st_size,str(signature));cached=_frames.get(key)
    if cached is None:
        args={k:v for k,v in kwargs.items() if k!='chunksize'};cached=pd.read_csv(file,**args);_frames[key]=cached
        while len(_frames)>128:_frames.popitem(last=False)
    else:_frames.move_to_end(key)
    # A caller may assign timestamps or feature columns; cached source is never modified.
    chunk=kwargs.get('chunksize')
    return (cached.iloc[i:i+chunk].copy() for i in range(0,len(cached),chunk)) if chunk else cached.copy()
def model(factory,file):
    if not enabled():
        result=factory();result.load_weights(file);return result
    stat=os.stat(file);key=(str(file),stat.st_mtime_ns,stat.st_size)
    if key not in _models:
        result=factory();result.load_weights(file);_models[key]=result
        while len(_models)>2:_models.popitem(last=False)
    return _models[key]

_release_prefix=None
def release_features(core,frame,signature):
    global _release_prefix
    if not enabled():return core.build_features(frame)
    if _release_prefix is not None:
        saved_keys,last,features,names=_release_prefix
        if saved_keys[:len(signature)]==signature and last>=frame.index[-1]:
            core.df=frame.copy()
            return features.loc[:frame.index[-1]],names
    features,names=core.build_features(frame)
    _release_prefix=(signature,frame.index[-1],features,names)
    return features,names
