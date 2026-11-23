# 阶段证据

- `python -m pytest tests/test_review_fixes.py tests/test_performance_workflow.py tests/test_experience.py -q -p no:cacheprovider`：62 passed，退出0。
- `python -m pytest tests/test_calibration_groups.py -q -p no:cacheprovider`：9 passed，退出0。
- 上述为阶段专项结果；以下为最终验证，日期2026-09-14。

## 最终实现与验证

- `build_release.py --skip-install`，发布目录
  `releases/2026.09.14.1_workbench_20260914_140750`：退出0；
  隔离全量pytest **168 passed in 85.27s**。保留build.log、tests.xml。
- 最终分组专项共11项，增加完整结果包JSON/PDF兼容与标定中关闭窗口检查，
  均纳入上述168项；不以早期9项结果替代最终结果。
- `review_20260914/eleven_groups/interaction_acceptance.py`：退出0。
  完整11/11、55/55，部分1/11、5/55；延迟建图、滚轮/复位通过，未弹出错误对话框。
  7张截图检查按组、按通道、主题、小窗口、缺测、设置。输入明确为合成测试谱。
- `review_20260914/eleven_groups/verify_release.py`：退出0。
  37项源文件/数据摘要与实际发布一致，ZIP CRC及SHA-256一致；
  从实际ZIP独立解压到中文空格路径，程序包1358文件校验`PACKAGE_OK`；
  清除PYTHONPATH/PYTHONHOME/MPLCONFIGDIR，在非项目工作目录运行EXE，
  `SELF_CHECK_OK`，检查项包含“十一组55条实测标定谱与原列映射”。
  证据：release_check.json、copied_package_check.txt、packaged_selfcheck.txt。
- `startup_probe.py --exe <独立解压EXE> --runs 1`：退出0。
  首个可见窗口1.102s、完整窗口2.584s；正常关闭，应用退出0，
  有ui_ready、close_requested、process_end事件，无异常事件，stdout/stderr为空。
  证据：startup_check.json及probe_logs。单次本机启动观察不代表其他电脑长期稳定性。
- 根目录启动脚本已核对，指向成功发布目录；旧发布版本、原用户数据保留。

## 构建中遇到的问题

- `2026.09.14.1_workbench_20260914_140143`：隔离测试收集时新测试先导入应用，
  未包含项目路径。按照既有测试模式补充测试入口sys.path，不修改应用导入机制。
- `2026.09.14.1_workbench_20260914_140458`：167 passed、1 setup error；
  既有异常日志测试创建Tk时读不到本机treeview.tcl。检查该文件存在且未修改，
  单独复测1 passed in 2.21s，随后完整构建168 passed。
  未删除失败记录，未将未复现的环境错误归因到业务代码。

## 架构与边界复核

- 继续复用原CSV读取校验、原Spectrum数组、原后台调度；
  CalibrationCurve只保留已读取Spectrum的引用，分组对象不生成或复制谱数据。
- 唯一55档位映射在calibration_groups.py；按实际PWM查找原列，
  单点、缺测、无全谱旧曲线不冒充已测齐全。
- calibration_record统一旧摘要序列化，运行时数组不进入旧JSON，
  全55谱状态下配比导出与既有PDF已验证。
- 无用户持久数据迁移或删除；修改配置使快照失效，
  异步任务的旧配置回调和关闭回调均有验证。
- 信心等级B：软件回归与本机EXE验证通过；尚无用户实际55谱和其他电脑长期运行证据。
