"""One background calculation at a time; all Tk access stays on the UI thread."""
from pathlib import Path
from queue import Empty, Queue
import threading

from runtime_support import file_snapshot, verify_snapshots, log_exception


class StaleInputs(ValueError):
    def __init__(self, message, *, theory=False):
        super().__init__(message)
        self.theory = theory


def verify_current_files(result, validation, calibration_snapshots, missing_paths):
    try:
        verify_snapshots(result.input_files + calibration_snapshots)
        if any(Path(path).exists() for path in missing_paths):
            raise ValueError('此前缺失的标定文件现在已存在，请重新计算加载。')
    except (OSError, ValueError) as exc:
        raise StaleInputs(str(exc), theory=True) from exc
    if validation is not None:
        try:
            verify_snapshots(validation.input_files)
        except (OSError, ValueError) as exc:
            raise StaleInputs(str(exc)) from exc


def compute_configuration(api, configuration):
    """Only plain snapshots and domain objects cross the thread boundary."""
    source_path, target_path = configuration['source_file'], configuration['target_file']
    if not source_path or not target_path:
        raise ValueError('请选择五色基底与标准光谱文件。')
    text = configuration['target_column']
    if text and (not text.isascii() or not text.isdigit() or int(text) < 1):
        raise ValueError('强度列编号需为正整数。')
    sources = api.load_combined_sources(source_path)
    target = api.load_single_spectrum(target_path, '标准光谱', intensity_column=int(text) if text else None)
    result = api.solve_reconstruction(target, sources,
                                      allow_unit_mismatch=configuration['allow_unit_mismatch'])
    curves, errors, snapshots, missing = compute_calibration(api, configuration)
    verify_snapshots(result.input_files + snapshots)
    return target, sources, result, curves, errors, snapshots, missing


def compute_calibration(api, configuration):
    """Shared by standalone calibration, synchronous and background fitting."""
    curves, errors, snapshots, missing = {}, {}, [], []
    for key, path in configuration['calibration_paths'].items():
        try:
            snapshots.append(file_snapshot(path))
            mapping = configuration['calibration_mappings'][key] or configuration['common_column_levels']
            curve = api.load_calibration_csv(path, api.parse_calibration_mapping(mapping),
                                            expected_color=key, require_monotonic=False)
            if curve.input_file != snapshots[-1]:
                raise ValueError('标定文件在读取期间改变，请重新计算。')
            curves[key] = curve
            if curve.response_error:
                errors[key] = curve.response_error
        except (ValueError, OSError) as exc:
            if not Path(path).exists():
                missing.append(path)
            errors[key] = str(exc)
    verify_snapshots(tuple(snapshots))
    return curves, errors, tuple(snapshots), tuple(missing)


class BackgroundWorkflow:
    def _initialize_background(self):
        self._busy = False
        self._busy_kind = ''
        self._closing = False
        self._background_poll = None
        self._theory_revision = 0
        self._measurement_revision = 0
        self._prediction_revision = 0
        self._export_cancel = threading.Event()
        self.root.bind('<Destroy>', self._background_destroyed, add='+')

    def _background_destroyed(self, event):
        if event.widget is self.root:
            self._closing = True
            self._export_cancel.set()
            if self._background_poll is not None:
                self.root.after_cancel(self._background_poll)
                self._background_poll = None

    def _refresh_busy_controls(self):
        if getattr(self, '_session_restoring', False):
            return
        if not hasattr(self, 'report_button'):
            return
        self._schedule_session_save()
        self._refresh_session_controls()
        busy = self._busy
        self._refresh_group_save_control()
        self._refresh_transfer_controls()
        if hasattr(self, 'calibrate_button'):
            self.calibrate_button.state(['disabled'] if busy else ['!disabled'])
            self.calibrate_button.configure(text='正在标定…' if busy and self._busy_kind == 'calibrate'
                                            else '重新读取标定')
        if hasattr(self, 'group_compare_button'):
            self.group_compare_button.state(['disabled'] if busy else ['!disabled'])
            self.group_compare_button.configure(
                text='正在对比…' if busy and self._busy_kind == 'group_compare' else '与标准对比')
        self.solve_button.state(['disabled'] if busy else ['!disabled'])
        for button, available in (
                (self.validate_button, self.reconstruction is not None and bool(self.measured_path.get().strip())),
                (self.export_button, self.reconstruction is not None and not self._validation_dirty),
                (self.report_button, self.validation is not None and not self._validation_dirty),
                (self.predict_button, self.validation is not None and not self._validation_dirty)):
            button.state(['!disabled'] if available and not busy else ['disabled'])
            if button.instate(['disabled']):
                button.configure(cursor='')
        self.solve_button.configure(text='正在计算…' if busy and self._busy_kind == 'solve' else
                                    '重新计算' if self.reconstruction is not None else '计算配比')
        self.validate_button.configure(text='正在验证…' if busy and self._busy_kind == 'validate' else
                                       '重新验证' if self.validation is not None or self._validation_dirty else
                                       '验证本次测量')
        self.report_button.configure(text='正在导出…' if busy and self._busy_kind == 'export' else '导出报告 PDF')
        verified = self.validation is not None and not self._validation_dirty
        self.validate_button.configure(style='TButton' if verified else 'Primary.TButton')
        self.report_button.configure(style='Primary.TButton' if verified else 'TButton')
        if self._prediction_window is not None and self._prediction_window.winfo_exists():
            self.prediction_run_button.state(
                ['!disabled'] if self.validation is not None and not busy else ['disabled'])
            self.prediction_run_button.configure(
                text='正在预测…' if busy and self._busy_kind == 'predict' else '生成下一轮建议')
        self._present_task_state()
        activity = (busy, self.reduce_motion_var.get())
        if getattr(self, '_activity_state', None) != activity:
            self._activity_state = activity
            self._refresh_activity()

    def _submit_background(self, label, work, accept, reject, fresh, *, status=None, kind=''):
        if self._busy or self._closing or getattr(self, '_session_close_requested', False):
            return False
        self._busy = True
        self._clear_task_error()
        self._busy_kind = kind
        self.status_text.set(status or label + '… 可继续查看或编辑，修改输入将放弃本次结果。')
        self._refresh_busy_controls()
        completed = Queue(maxsize=1)
        def worker():
            try:
                completed.put((True, work()))
            except Exception as exc:
                log_exception(label + '失败')
                completed.put((False, exc))
        threading.Thread(target=worker, name='FiveColorCalculation', daemon=True).start()
        def poll():
            self._background_poll = None
            if self._closing:
                return
            try:
                ok, value = completed.get_nowait()
            except Empty:
                self._background_poll = self.root.after(20, poll)
                return
            self._busy = False
            try:
                if not fresh():
                    self.status_text.set('计算期间输入已修改，旧任务结果已丢弃；请重新执行。')
                elif ok:
                    accept(value)
                else:
                    reject(value)
            finally:
                self._busy_kind = ''
                self._refresh_busy_controls()
        self._background_poll = self.root.after(20, poll)
        return True

    def _export_async(self, parent, report_only=False):
        from export_workflow import render_in_process
        payload = {
            'parent': str(parent), 'reconstruction': self.reconstruction,
            'validation': self.validation, 'sources': dict(self.source_spectra),
            'calibration': dict(self.calibration), 'calibration_errors': dict(self.calibration_errors),
            'configuration': self._configuration(), 'prediction': self.prediction,
            'calibration_snapshots': self._calibration_snapshots,
            'missing_paths': self._missing_calibration_paths,
            'report_only': report_only,
        }
        has_measurement = payload['validation'] is not None
        def accept(output):
            self._show_export_completed(output, has_measurement)
        return self._submit_background(
            '正在导出测量结果', lambda: render_in_process(payload, self._export_cancel),
            accept, lambda exc: self._background_error(exc, '导出失败'), lambda: True,
            kind='export', status=('正在生成本次实测对比 PDF… 使用点击导出时的记录。' if report_only else
                '正在导出实测对比 PDF、数据和图形… 可继续查看。' if has_measurement else
                '正在导出数据和图形… 无有效实测，本次不生成 PDF。'))

    def _background_error(self, exc, title):
        if isinstance(exc, StaleInputs):
            if exc.theory:
                self._invalidate_all()
            else:
                self._invalidate_validation()
        self.status_text.set(f'{title}：{exc}')
        self._task_error = f'{title}：{exc}'
        self._present_task_state()
        self.domain.messagebox.showerror(title, str(exc), parent=self.root)

    def _solve_async(self):
        if self._busy:
            return False
        configuration = self._configuration()
        self._invalidate_all()
        revision = self._theory_revision
        api = self.domain
        def accept(payload):
            target, sources, result, *calibration = payload
            self._accept_calibration(calibration)
            self._accept_solve(target, sources, result, configuration)
        return self._submit_background('正在读取光谱并计算配比',
            lambda: compute_configuration(api, configuration), accept,
            lambda exc: self._background_error(exc, '无法计算配比'),
            lambda: revision == self._theory_revision and configuration == self._configuration(), kind='solve')

    def _accept_calibration(self, payload):
        self._group_comparisons = None
        self._group_comparison_error = ''
        (self.calibration, self.calibration_errors,
         self._calibration_snapshots, self._missing_calibration_paths) = payload
        for key, variable in self.calibration_status.items():
            curve = self.calibration.get(key)
            variable.set(f'{len(curve)} 档实测已读；反查不可用' if curve and curve.response_error else
                         f'{len(curve)} 档，{curve.mapping_source}' if curve else
                         '无效，详见诊断' if key in self.calibration_errors else '未标定')

    def _calibrate_async(self):
        if self._busy:
            return False
        configuration = self._configuration()
        if not configuration['calibration_paths']:
            self.status_text.set('请在“数据与标定 → 单路标定”选择五个单路标定文件。')
            return False
        self._invalidate_all()
        revision = self._theory_revision
        def accept(payload):
            self._accept_calibration(payload)
            self._refresh_workflow()
            self.status_text.set(self.calibration_groups_summary.get())
            self._show_details('calibration_groups')
        return self._submit_background('正在读取十一组实测标定',
            lambda: compute_calibration(self.domain, configuration), accept,
            lambda exc: self._background_error(exc, '无法读取标定'),
            lambda: revision == self._theory_revision and configuration == self._configuration(),
            kind='calibrate', status='正在读取各路标定文件… 逐组核对实际档位与完整实测光谱。')

    def _compare_groups_async(self):
        from calibration_groups import calibration_groups, compare_groups_to_standard
        if self._busy or self._closing:
            return False
        self.calibration_group_mode.set('与标准对比 · 五路叠加')
        if not self._verify_calibration_view(include_standard=False):
            self._draw_calibration_groups()
            return False
        self._group_comparisons = None
        self._group_comparison_error = ''
        configuration = self._configuration()
        revision = self._theory_revision
        curves, errors = self.calibration, self.calibration_errors
        groups = calibration_groups(curves, errors)
        snapshots = self._calibration_snapshots
        if not any(g.complete for g in groups):
            self._group_comparison_error = '请先完成至少一组五路实测标定，再与标准比较。'
            self._draw_calibration_groups()
            return False
        path = configuration['target_file']
        if not path:
            self._group_comparison_error = '请先通过“选择标准…”设置标准光谱。'
            self._draw_calibration_groups()
            return False
        self._draw_calibration_groups()
        def work():
            verify_snapshots(snapshots)
            text = configuration['target_column']
            if text and (not text.isascii() or not text.isdigit() or int(text) < 1):
                raise ValueError('标准强度列编号需为正整数。')
            target = self.domain.load_single_spectrum(
                path, '标准光谱', intensity_column=int(text) if text else None)
            result = compare_groups_to_standard(self.domain, groups, target,
                allow_unit_mismatch=configuration['allow_unit_mismatch'])
            verify_snapshots(snapshots + (target.input_file,))
            return result
        def accept(result):
            if self.reconstruction is not None and self.target_spectrum is not None and (
                    self.target_spectrum.input_file != result.target.input_file):
                self._invalidate_target()
            self.target_spectrum = result.target
            self._group_comparisons = result
            self._draw_calibration_groups()
            count = sum(not item.reason for item in result.groups)
            self.status_text.set(
                f'已完成 {count}/11 组数值对比；未做单位换算，不代表物理量一致。'
                if result.numeric_only else
                f'已完成 {count}/11 组与标准的叠加估计对比；结果需混光实测确认。')
        def failed(exc):
            self._group_comparison_error = str(exc)
            self._verify_calibration_view()
            self._draw_calibration_groups()
            self.status_text.set('未完成分组对比：' + str(exc))
        return self._submit_background('正在对比各组与标准光谱', work, accept, failed,
            lambda: revision == self._theory_revision and configuration == self._configuration()
            and curves is self.calibration and errors is self.calibration_errors,
            kind='group_compare', status='正在统一公共波段并比较各组… 缺测组不计算重合度。')

    def _validate_async(self):
        if self._busy or not self._validate_actual_inputs():
            return False
        if self.reconstruction is None or self.target_spectrum is None:
            self.status_text.set('请先完成配比计算。')
            return False
        path = self.measured_path.get().strip()
        if not path:
            self.status_text.set('请选择本次实测光谱。')
            return False
        try:
            column = self._column_number(self.measured_column_var)
        except ValueError as exc:
            self.status_text.set(str(exc))
            return False
        self._invalidate_validation()
        revision = (self._theory_revision, self._measurement_revision)
        result, target, api = self.reconstruction, self.target_spectrum, self.domain
        configuration = self._configuration()
        snapshots, missing = self._calibration_snapshots, self._missing_calibration_paths
        actual = {key: variable.get() for key, variable in self.actual_level_vars.items()}
        def work():
            verify_current_files(result, None, snapshots, missing)
            measured = api.load_single_spectrum(path, '配准后实测光谱', intensity_column=column, allow_zero=True)
            validation = api.validate_measured_spectrum(
                target, measured, result, actual_levels=actual, measured_source_path=str(Path(path).resolve()),
                allow_unit_mismatch=configuration['allow_unit_mismatch'])
            verify_current_files(result, validation, snapshots, missing)
            return validation
        def failed(exc):
            self._validation_dirty = True
            self._refresh_workflow()
            self._background_error(exc, '无法完成实测验证')
        return self._submit_background('正在读取并验证本次测量', work, self._accept_validation, failed,
            lambda: revision == (self._theory_revision, self._measurement_revision)
            and configuration == self._configuration(), kind='validate')

    def _predict_async(self):
        if self._busy or self.validation is None or self._validation_dirty:
            return False
        self._invalidate_prediction('正在分析本次混光…')
        result, validation, api = self.reconstruction, self.validation, self.domain
        curves, errors = dict(self.calibration), dict(self.calibration_errors)
        snapshots, missing = self._calibration_snapshots, self._missing_calibration_paths
        revision = (self._theory_revision, self._measurement_revision, self._prediction_revision)
        configuration = self._configuration()
        linear, step = self.prediction_allow_linear.get(), float(self.prediction_step.get()) / 100
        def work():
            verify_current_files(result, validation, snapshots, missing)
            prediction = api.predict_next_levels(result, validation, curves, errors=errors,
                                                 allow_linear=linear, step_fraction=step)
            verify_current_files(result, validation, snapshots, missing)
            return prediction
        def accept(prediction):
            self.prediction = prediction
            self._prediction_validation = validation
            self._display_prediction()
            self.status_text.set('下一轮档位预测完成；建议未经硬件复测。')
        def failed(exc):
            if isinstance(exc, StaleInputs):
                if exc.theory:
                    self._invalidate_all()
                else:
                    self._invalidate_validation()
            self.prediction_message.set(str(exc))
            self.status_text.set('未生成建议：' + str(exc))
        return self._submit_background('正在预测下一轮档位', work, accept, failed,
            lambda: revision == (self._theory_revision, self._measurement_revision, self._prediction_revision)
            and configuration == self._configuration(), kind='predict')
