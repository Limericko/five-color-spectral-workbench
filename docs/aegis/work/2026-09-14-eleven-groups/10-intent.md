# 意图与边界

父计划：[十一组标定](../../plans/2026-09-14-eleven-calibration-groups.md)。
用户已确认十一组全量实测标定及 A/R/G/B/UV 对应；目标为55条单路谱正确保存与显示。
基线读集：README.md、CalibrationCurve、load_calibration_csv、后台标定与 UI，均已读取。
影响：运行时快照、统一标定读取、分组呈现、构建及验收；算法、实际混光记录、PDF语义保持。
ArchitectureReviewRequired: yes；未引入持久状态迁移，旧 JSON 摘要排除运行时数组。
不存在实际55条用户数据；使用明确标注的合成数据做验证。无待用户审批的执行动作。
