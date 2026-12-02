"""Causal input boundary and provenance tests; no TensorFlow model load required."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd
from services.inference.water_level import load_input,load_policy,local_origin,validate_core_provenance,ROOT
from services.inference.release_level import validate_core_provenance as validate_release_core_provenance
from services.runtime_config import configured_path

class WaterInferenceTests(unittest.TestCase):
    def test_origin_timezone_and_ten_minute_boundary(self):
        self.assertEqual(local_origin('2025-07-17T13:00:00Z',pd).isoformat(),'2025-07-17T22:00:00+09:00')
        with self.assertRaises(ValueError):local_origin('2025-07-17T22:01:00+09:00',pd)

    def test_future_observations_are_excluded_before_preprocessing(self):
        with tempfile.TemporaryDirectory() as directory:
            origin=pd.Timestamp('2025-07-17 22:00')
            dates=pd.date_range(origin-pd.Timedelta(hours=120),origin+pd.Timedelta(minutes=20),freq='10min')
            levels=np.full(len(dates),252.)
            levels[-2:]=99999.
            data=pd.DataFrame({'관측일시':dates,'저수위(EL.m)':levels})
            data.to_csv(Path(directory)/'2025_07.csv',encoding='utf-8-sig',index=False)
            wanted,raw,_=load_input(Path(directory),'2025-07-17T22:00:00+09:00',SimpleNamespace(TIME_COL='관측일시',LEVEL_COL='저수위(EL.m)'),pd,np)
            self.assertEqual(raw.index.max(),origin)
            self.assertEqual(len(raw),721)
            self.assertEqual(float(raw['저수위(EL.m)'].max()),252.)
            self.assertEqual(wanted.hour,22)

    def test_absent_origin_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            dates=pd.date_range('2025-07-12',periods=720,freq='10min')
            pd.DataFrame({'관측일시':dates,'저수위(EL.m)':252.}).to_csv(Path(directory)/'2025_07.csv',encoding='utf-8-sig',index=False)
            with self.assertRaisesRegex(ValueError,'Exact origin'):
                load_input(Path(directory),'2025-07-17T22:00:00+09:00',SimpleNamespace(TIME_COL='관측일시',LEVEL_COL='저수위(EL.m)'),pd,np)

    def test_missing_policy_source_notebook_does_not_block_validation(self):
        source=ROOT/'infra/models/water-v3-policy.json'
        policy=json.loads(source.read_text(encoding='utf-8-sig'))
        policy['policySource']='notebooks/does-not-exist.ipynb'
        with tempfile.TemporaryDirectory() as directory:
            policy_path=Path(directory)/'water-policy.json'
            policy_path.write_text(json.dumps(policy),encoding='utf-8')
            artifact_dir=configured_path('waterModel')
            def digest(path):
                relative=Path(path).relative_to(artifact_dir).as_posix()
                return policy['artifactSha256'][relative]
            with patch('services.inference.water_level.sha256',side_effect=digest):
                loaded,_=load_policy(ROOT,policy_path)
        self.assertEqual(loaded['policySource'],'notebooks/does-not-exist.ipynb')

    def test_wrong_policy_or_core_identity_is_rejected(self):
        policy=json.loads((ROOT/'infra/models/water-v3-policy.json').read_text(encoding='utf-8-sig'))
        with self.assertRaisesRegex(ValueError,'Static inference core and policy provenance differ'):
            validate_core_provenance(policy,SimpleNamespace(NOTEBOOK_SHA256='wrong'))
        release_policy=json.loads((ROOT/'infra/models/release-v9-policy.json').read_text(encoding='utf-8-sig'))
        with self.assertRaisesRegex(ValueError,'V9 notebook provenance mismatch'):
            validate_release_core_provenance(release_policy,SimpleNamespace(NOTEBOOK_SHA256='wrong'))

    def test_exact_policy_core_identity_is_accepted(self):
        policy=json.loads((ROOT/'infra/models/water-v3-policy.json').read_text(encoding='utf-8-sig'))
        validate_core_provenance(policy,SimpleNamespace(NOTEBOOK_SHA256=policy['notebookSha256']))
        release_policy=json.loads((ROOT/'infra/models/release-v9-policy.json').read_text(encoding='utf-8-sig'))
        validate_release_core_provenance(release_policy,SimpleNamespace(NOTEBOOK_SHA256=release_policy['notebookSha256']))

    def test_wrong_artifact_hash_is_rejected(self):
        policy=ROOT/'infra/models/water-v3-policy.json'
        with patch('services.inference.water_level.sha256',return_value='unexpected'):
            with self.assertRaisesRegex(ValueError,'Artifact SHA256 mismatch'):
                load_policy(ROOT,policy)


if __name__=='__main__':unittest.main()
