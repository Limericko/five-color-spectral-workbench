# 生产工作台Qt重构 - Checkpoint

## Current Checkpoint

后续用户授权的性能/一键填入/图形导航改进已完成，RC2已发布候选包并通过479项测试、
实际EXE自检、复制启动和ZIP校验。详细证据见`docs/performance_20260927/交付记录.md`。
以下保留初次重构的RC1历史检查点；RC1发布产物已归档，路径见`archive_records.json`。

- Current todo: 候选包本机交付完成；现场电脑、真实DPI和8小时连续调测等待实测
- Active slice: candidate-delivered
- Completed todos:
- 最终冻结源码454回归+13Qt通过，无失败/错误/跳过；当前源码摘要匹配测试记录
- 实际EXE自检通过；新中文路径复制后自检与两次启动/正常关闭通过，窗口就绪约1.595/1.543秒
- 704包内文件校验及完整ZIP CRC/摘要验证通过；独立候选入口已生成，旧默认入口保留
- Evidence refs:
- releases/2026.09.27.1-RC1_production_20260927_141106/regression.xml
- releases/2026.09.27.1-RC1_production_20260927_141106/qt.xml
- docs/aegis/work/2026-09-27-production-qt/evidence/copied_package_check.json
- docs/aegis/work/2026-09-27-production-qt/evidence/zip_integrity.json
- Blocked on: none
- Next step: 使用独立入口进行实际数据试用；真实生产机/无开发环境电脑/真实DPI/8小时验收后再评估切换默认入口

## Recent Checkpoint History

## Checkpoint Update

- Current todo: 冻结源码后最终回归与Qt-only完整候选包构建
- Active slice: final-build
- Completed todos:
- 核心抽取/本机SQLite/旧记录迁移/Qt三页生产循环/备份恢复/13项Qt与93项数据测试
- Evidence refs:
- docs/aegis/work/2026-09-27-production-qt/evidence/final_data.xml
- docs/aegis/work/2026-09-27-production-qt/evidence/qt.xml
- Blocked on: none
- Next step: 等待最终构建；检查实际包自检，再运行verify_packaged.py和截图；收整失败构建目录
