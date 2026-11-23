# 现状基线

读取版本：2026.09.09.3 表格指标报告版，Tkinter / Matplotlib 桌面程序。
依据：README.md、five_color_reconstruction_tool.py 的 CalibrationCurve /
load_calibration_csv、background_workflow.py、workbench_ui.py。

当前已支持单路多列标定、每列明确 PWM 映射、峰值反查和参数变更失效。
标定导入过程构建完整 Spectrum，返回时只保留峰值及元信息，没有分组光谱页面。
工作台提供五路最大输出谱、理论与实测对照；PDF 保持本次混光验证记录。
异步计算在后台线程，Tk 只在主线程使用；发布使用外置 PKG 和整包校验。
无本地 Git 仓库；修改前保存在 review_20260914/eleven_groups/backup_2026.09.09.3。
