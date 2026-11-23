# 生产工作台Qt重构 - Intent

## TaskIntentDraft

- Requested outcome: 执行已确认的路线2：Qt生产主界面、原计算核心、本机SQLite、旧记录导入与完整发布验证
- Goal: 执行已确认的路线2：Qt生产主界面、原计算核心、本机SQLite、旧记录导入与完整发布验证
- Success evidence:
- none
- Stop condition: Stop when success evidence is satisfied or a blocker/risk requires pause.
- Non-goals:
- none
- Scope: 单机离线人工调档CSV、生产历史工程三页、保留算法口径和原数据
- Change kinds:
- architecture
- Risk hints:
- none

## BaselineReadSetHint

- none

## BaselineUsageDraft

- Required baseline refs:
- docs/生产工作台重构方案_20260927.md
- Delivered context refs:
- none
- Acknowledged before plan:
- docs/生产工作台重构方案_20260927.md
- Cited in plan:
- docs/aegis/work/2026-09-27-production-qt/实施计划.md
- Missing refs:
- none
- Advisory decision: continue

## ImpactStatementDraft

- Compatibility boundary: Qt-only新包；旧Tk源码重导出唯一核心供回归，旧完整包不变；
  schema1–5/full export只读迁移；新SQLite不承诺降级旧JSON。
- Affected layers:
- none
- Owners:
- none
- Invariants: A/R/G/B/UV映射、0–4095、原始点299、390–700仅显示、固定A算法、
  实测/草稿/建议分离、确认不等于合格、下一台不继承DUT数据、最后保存记录不选最好一次。
- Non-goals:
- none

These records are Method Pack drafts / hints, not authoritative runtime decisions.
