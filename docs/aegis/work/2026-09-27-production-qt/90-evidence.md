# 生产工作台Qt重构 - Evidence

## Final candidate verification — 2026-09-27

- Release: `releases/2026.09.27.1-RC1_production_20260927_141106`
- Frozen source: 454 regression tests + 13 Qt tests passed; no failures/errors/skips; source hashes match.
- Actual EXE self-check passed, including fixed-A optimization and spawned PDF.
- `evidence/copied_package_check.json`: 704 manifest entries verified; copied Chinese path with sanitized environment; two successful GUI launches and clean exits.
- `evidence/copied_package_runtime_logs.txt`: runtime evidence from the copied package.
- `evidence/zip_integrity.json`: 705 ZIP entries, CRC and manifest hashes passed; archive SHA256 recorded.
- Scope: same-host verification. Separate production/clean computers, real DPI and 8-hour operation remain pending.


## EvidenceBundleDraft: local-performance

- Artifact key: historical-fixture
- Slice ID: local-performance
- Type: local-measurement
- Source: docs/aegis/work/2026-09-27-production-qt/evidence/local_verification_scale1.json
- Summary: 只读历史副本1任务11组10实测：预览0.15秒导入0.33秒；不可变批次缓存后切组P95约64毫秒，原SHA256不变；本机非生产机证据
- Verifier: coordinator
- Evidence status: evidence-finalized

## EvidenceBundleDraft: history-scale

- Artifact key: history-scale
- Slice ID: history-scale
- Type: synthetic-benchmark
- Source: docs/aegis/work/2026-09-27-production-qt/evidence/history_scale.json
- Summary: 合成1000任务10000测量，117919744字节；摘要首屏50条约3.1ms，筛选约2.2ms；仅数据库查询，不含UI或采集速度
- Verifier: coordinator
- Evidence status: evidence-finalized
