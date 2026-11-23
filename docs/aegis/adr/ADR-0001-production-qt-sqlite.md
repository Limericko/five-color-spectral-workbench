# ADR-0001 - 生产主界面采用Qt与本机事务记录库

Status: `recorded-from-work`
Date: `2026-09-27`

## Source Evidence

- 用户确认路线2；已运行Qt主界面、历史副本迁移和数据/界面行为测试，候选打包验收进行中
## Context

多窗口共享状态与整体JSON不适合持续逐台生产，需保持原有数值口径及历史可追溯

## Decision

spectral_core为唯一数值实现；Qt生产主入口；ProductionStore拥有任务、草稿、实测与确认；旧JSON只读导入；独立PDF进程

## Alternatives Considered

- 继续Tk重排仍需治理共享状态及整份会话
- Web桌面增加本项目不需要的前后端通信与运行时
## Consequences

- 旧GUI只保留源码回归与已交付完整包，新运行包排除Tk；新记录需SQLite备份，旧版本不能直接读取
## Compatibility Boundary

保留原始点299、390–700仅显示、0–4095、固定A、不把预测当实测；schema1–5只读兼容；候选入口独立

## Retirement Impact

旧Tk运行包保留现场回退，源码兼容模块转发到核心，不存在第二份数值算法；正式替换待外部验收

## Baseline Sync

- Needed: needed
- Target: README.md
- Action: update baseline
- Reason: README已明确新源码入口、构建依赖、候选/已交付版本及数据边界

## Evidence References

- docs/aegis/work/2026-09-27-production-qt/实施计划.md
- docs/aegis/work/2026-09-27-production-qt/evidence/final_data.xml
- docs/aegis/work/2026-09-27-production-qt/evidence/qt.xml
## Boundary

This ADR is an advisory Aegis Method Pack record. It does not grant completion authority or replace project-authoritative architecture sources.
