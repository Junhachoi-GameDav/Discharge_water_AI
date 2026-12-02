"""History preparation boundary, source invalidation and exact-prefix cache tests."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import numpy as np
from services.inference import history_resources as resources
from services.inference import release_v9_core as core
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from prepare_history_window import origin_order,should_continue

class HistoryWindowTests(unittest.TestCase):
 def test_manual_full_window_survives_automatic_worker_time_budget(self):
  self.assertTrue(should_continue(10,[{'manual':True,'status':'preparing'}],now=11))
  self.assertFalse(should_continue(10,[{'manual':False,'status':'preparing'}],now=11))
  self.assertFalse(should_continue(10,[{'manual':True,'status':'complete'}],now=11))
 def tearDown(self):
  resources._frames.clear();resources._models.clear();resources._release_prefix=None
 def test_origin_priority_is_exact_and_covers_entire_requested_window(self):
  ordered=origin_order(0,5*86400000-600000,1200000)
  self.assertEqual(len(ordered),720);self.assertEqual(ordered[:3],[1200000,600000,1800000]);self.assertEqual(set(ordered),set(range(0,5*86400000,600000)))
 def test_source_cache_invalidates_and_never_mutates_shared_frame(self):
  with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'HYDRO_HISTORY_CACHE':'1'}):
   file=Path(tmp)/'a.csv';file.write_text('value\n1\n',encoding='utf-8')
   copy=resources.csv(pd,file);copy.loc[0,'value']=999
   self.assertEqual(resources.csv(pd,file).iloc[0,0],1)
   file.write_text('value\n12345\n',encoding='utf-8');self.assertEqual(resources.csv(pd,file).iloc[0,0],12345)
 def test_cached_release_prefix_matches_causal_recalculation_with_extreme_future(self):
  frame=pd.DataFrame({'전체 방류량(m3)':np.arange(400,dtype=float)+100000},index=pd.date_range('2026-10-01',periods=400,freq='10min'))
  prefix=frame.iloc[:300].copy();frame.iloc[300:,0]=999999999
  with patch.dict(os.environ,{'HYDRO_HISTORY_CACHE':'1'}):
   resources.release_features(core,frame,(('source',1,1),))
   cached,names=resources.release_features(core,prefix,(('source',1,1),))
  expected,expected_names=core.build_features(prefix)
  self.assertEqual(names,expected_names);pd.testing.assert_frame_equal(cached,expected)
 def test_feature_cache_rebuilds_after_source_revision(self):
  frame=pd.DataFrame({'전체 방류량(m3)':np.arange(300,dtype=float)+100000},index=pd.date_range('2026-10-01',periods=300,freq='10min'))
  with patch.dict(os.environ,{'HYDRO_HISTORY_CACHE':'1'}):
   resources.release_features(core,frame,(('source',1,1),))
   frame.iloc[-1,0]=200000
   revised,_=resources.release_features(core,frame,(('source',2,1),))
   self.assertEqual(revised.iloc[-1]['q'],200000)
if __name__=='__main__':unittest.main()
