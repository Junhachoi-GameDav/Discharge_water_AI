# Saved Adaptive Router V3 inference

Use the existing environment; no package installation or training is required:

```powershell
python -m services.inference.water_level --origin 2025-07-17T22:00:00+09:00 --output output/water_v3_dashboard.json
python -m services.inference.water_level --origin latest --output output/water_v3_latest.json
```

The CLI checks the pinned source identity and the SHA256 values of ten model artifacts against `infra/models/water-v3-policy.json`. The policy must be approved and calibrated through 2024. It reads at most 120 hours ending at the origin from local monthly CSVs; future rows are discarded before feature reconstruction. It requires the exact requested ten-minute observation and a continuous trained input window. Existing feature availability masks are preserved.

`water_v3_core.py` statically copies only the preprocessing and allowlisted inference functions from source notebook cells 2, 4, 6, 7, 8, and 15. Its header records source identity and SHA256. Notebook execution, fitting, validation sweeps, policy search, and V4/V7 output substitution are excluded. V4 is the trained base expert inside the actual V3 routing composition.

Output contains 72 absolute EL.m predictions, provenance hashes, route details, and the input cutoff. The current level is added once to the V3 delta path. Results use a temporary file plus atomic replacement. All of `output/processed_training` is protected from output writes.

Verification on 2025-07-17 22:00 Asia/Seoul: 72 finite predictions; route STRONG_UP / V7; base expert versus saved `test_predictions.npz.normal_test_path` maximum absolute difference 1.4901161193847656e-07 m. Latest local observation 2026-09-13 23:50 also produced 72 finite values. Latest output is kept separately from the 2025 dashboard snapshot.

Live monthly inputs may omit nine historical discharge/typhoon profile columns. The adapter supplies only schema defaults in memory: safety/count indicators are zero, forecast quantities/probabilities/times remain NaN, and original notebook masks plus trained imputers are unchanged. `metadata.optionalInputMetadata` lists absent columns and defaults. Required reservoir state/discharge observation columns are never synthesized.
