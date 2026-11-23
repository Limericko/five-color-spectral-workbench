# 验证证据

- 专项pytest：26 passed in 17.64s，退出0；新增按组CSV8例。
- 真实UI导出/回读：interaction_acceptance.py退出0，无错误弹窗，11份×401点。
  元数据档位/量纲/来源正确，独立原列求和相对差不超过1e-14，源文件摘要未变。
- 真实数据包11文件CRC和内容核对通过，摘要见real_export_check.json。
- 选中组第1/11、无标准、归一化视图、明暗主题、980×650与滚动检查通过。
- 全量build_release.py --skip-install退出0：202 passed in 110.48s，EXE自检通过。
- verify_release.py退出0：41项源码/数据摘要、ZIP CRC/SHA256、1362文件PACKAGE_OK。
  EXE标记SELF_CHECK_OK包含“按组CSV原数值与档位回读”。
- startup_probe一次首窗1.113s、完整2.593s，正常关闭退出0，stdout/stderr为空，无异常事件。
- 启动脚本读回指向2026.09.16.2_workbench_20260916_132307。
- 详细验收：review_20260916/group_csv/验收记录.md。
  生产差异、实际文件、截图、自检/启动结果均同目录保存。
