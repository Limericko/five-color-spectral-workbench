# 验证证据

- 专项测试：tests/test_group_numeric_comparison.py、
  tests/test_group_standard_comparison.py、tests/test_calibration_response_warning.py，
  26 passed in 21.13s，退出0。
- 首轮专项3 failed/23 passed：独立加法顺序差约6.94e-18。
  同算法结果改为精确断言，独立求和以1e-14相对容差验证。生产算法未变。
- 实际交互：review_20260916/numeric_comparison/interaction_acceptance.py退出0。
  用户五路55条实测谱、11组完整；标准mW/nm、实测mW/m2/nm，
  默认严格拒绝、主动勾选后全部可比、取消恢复严格。
  图表原值/归一化、共享设置、保留标定、暗色、小窗口、滚轮复位和保存均通过。
- 原始数值最接近第3组86.94192786797569%；谱形最接近第2组94.04163529100974%。
  仅为与软件自带标准的数值检查，不作为物理量或实际混光合格结论。
- 实际5CSV和标准文件SHA256核对未变，详见real_ui_check.json。
- 全量构建退出0：194 passed in 114.88s；PyInstaller发布版SELF_CHECK_OK。
- 独立包验证退出0：40源文件/数据摘要一致，ZIP CRC/SHA256通过；
  中文与空格目录1361文件PACKAGE_OK，EXE SELF_CHECK_OK，
  标记含显式数值比较与共享单位开关、55条谱、逐组标准对比、响应回退与反查保护。
- 普通启动首窗1.066s、完整2.519s，正常关闭退出0，stdout/stderr空，无异常运行事件。
- 发布目录releases/2026.09.16.1_workbench_20260916_095010，
  ZIP SHA256为630dc9e066d9b2a0b7c124700b202a9bd11a28fe071282ba5ce3a408bee3ed9a。
- 启动工作台版.ps1读回确认指向新版本。原数据未混入通用发行包。
- 源码与前版备份差异记录在review_20260916/numeric_comparison/source_review.diff，
  未新增依赖，单位模式仍使用唯一allow_unit_mismatch配置。
