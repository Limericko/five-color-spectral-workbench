# -*- coding: utf-8 -*-
"""Historical Tk entry point and compatibility API for :mod:`spectral_core`.

Numerical functions and data types have one implementation in spectral_core.
The Tk application and self-check below are retained for source regressions.
"""
from __future__ import annotations

from types import ModuleType as _ModuleType
import spectral_core as _spectral_core

# Include private helpers and imported dependencies: existing callers use both.
# Populate this namespace too because the retained Tk methods use LOAD_GLOBAL.
_CORE_NAMES = frozenset(name for name in vars(_spectral_core) if not name.startswith('__'))
globals().update({name: getattr(_spectral_core, name) for name in _CORE_NAMES})


class _CoreForwardingModule(_ModuleType):
    """Keep legacy attribute patches effective inside canonical core functions.

    Plain imports would leave a patched loader/solver/helper only in this module,
    while numerical functions keep resolving globals in spectral_core. Forward
    reads, assignments and deletions, including monkeypatch teardown, and update
    the Tk namespace on legacy writes. GUI-only attributes remain local.
    """

    def __getattribute__(self, name):
        if name in _CORE_NAMES:
            return getattr(_spectral_core, name)
        return super().__getattribute__(name)

    def __setattr__(self, name, value):
        if name in _CORE_NAMES:
            setattr(_spectral_core, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name):
        if name in _CORE_NAMES:
            delattr(_spectral_core, name)
        super().__delattr__(name)


sys.modules[__name__].__class__ = _CoreForwardingModule


import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure
from matplotlib import rcParams

rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'WenQuanYi Micro Hei',
                               'Arial Unicode MS', 'DejaVu Sans']
rcParams['axes.unicode_minus'] = False


from workbench_ui import WorkbenchUI


class FiveColorReconstructionApp(WorkbenchUI):
    def __init__(self, root):
        self.root = root
        self.domain = sys.modules[__name__]
        self.root.title(f'五色光源重建与验证工具 · {APP_VERSION} {BUILD_LABEL}')
        self.root.report_callback_exception = self._report_callback_exception
        self.ui_scale = max(1.0, self.root.winfo_fpixels('1i') / 96.0)
        from desktop_experience import work_area
        left, top, right, bottom = work_area(root)
        width = min(round(1480 * self.ui_scale), right-left-40)
        height = min(round(900 * self.ui_scale), bottom-top-70)
        self._initial_size = (width, height)
        self.root.geometry(f'{width}x{height}+{left+20}+{top+20}')
        self.root.minsize(min(width, round(1120 * self.ui_scale)),
                          min(height, round(650 * self.ui_scale)))

        project_directory = resource_path('.')
        default_sources = project_directory / 'data' / 'base_source' / '5LED02.csv'
        default_target = project_directory / 'data' / 'Target' / 'MP400A光源950-4-104930.csv'

        self.combined_path = tk.StringVar(value=str(default_sources) if default_sources.exists() else '')
        self.target_path = tk.StringVar(value=str(default_target) if default_target.exists() else '')
        self.measured_path = tk.StringVar(value='')
        self.target_column_var = tk.StringVar(value='')
        self.measured_column_var = tk.StringVar(value='')
        self.allow_unit_mismatch_var = tk.BooleanVar(value=False)

        self.status_text = tk.StringVar(value='请选择五色光谱和标准光谱，然后计算目标系数与峰值强度。')
        self.warning_text = tk.StringVar()

        self.target_spectrum = None
        self.source_spectra = None
        self.reconstruction = None
        self.validation = None
        self.metric_value_vars = {}
        self.actual_level_vars = {
            spec.key: tk.StringVar(value='') for spec in COLOR_SPECS}
        self.validation_record_text = tk.StringVar(value='')
        self.calibration_levels: list[int] = list(DEFAULT_CALIBRATION_LEVELS)
        self.calibration_paths: dict[str, str] = {}
        self.calibration: dict[str, list[tuple[int, float]]] = {}
        self.calibration_errors: dict[str, str] = {}
        self.target_levels: list[int] = []
        self.calibration_status: dict[str, tk.StringVar] = {}
        self.calibration_mapping_vars = {spec.key: tk.StringVar(value='') for spec in COLOR_SPECS}
        self._computed_configuration = None
        self._calibration_snapshots = ()
        self._missing_calibration_paths = ()
        self._validation_dirty = False
        self.diagnostic_text = tk.StringVar(value='')
        self.color_text = tk.StringVar(value='')
        self.overview_text = tk.StringVar(value='等待配比计算')
        self.notice_text = tk.StringVar(value='从左侧“数据”开始，选择光谱并计算配比。')
        self.channel_detail_text = tk.StringVar(value='选择表格中的通道，可查看完整状态。')
        self._channel_details = {}
        self._notice_items = []
        self._scroll_pages = []

        self._initialize_workbench()
        self._configure_style()
        self._build_ui()
        self._draw_placeholder()
        self._refresh_workflow()
        self.measured_path.trace_add('write', self._invalidate_validation)
        self.measured_column_var.trace_add('write', self._invalidate_validation)
        for variable in self.actual_level_vars.values():
            variable.trace_add('write', self._invalidate_validation)
        for variable in (self.target_path, self.target_column_var, self.allow_unit_mismatch_var):
            variable.trace_add('write', self._invalidate_target)
        for variable in (self.combined_path, self.calibration_levels_var,
                         *self.calibration_mapping_vars.values()):
            variable.trace_add('write', self._invalidate_all)
        self._initialize_session()

    def _report_callback_exception(self, exc_type, exc_value, exc_traceback):
        from runtime_diagnostics import runtime_event
        runtime_event('ui_callback_exception', type=exc_type.__name__, message=str(exc_value))
        path = log_exception('界面回调异常', (exc_type, exc_value, exc_traceback))
        messagebox.showerror('操作失败', f'{exc_value}\n日志：{path or "无法写入"}', parent=self.root)

    @staticmethod
    def _column_number(variable):
        text = variable.get().strip()
        if not text:
            return None
        if re.fullmatch(r'[1-9][0-9]*', text) is None:
            raise ValueError('强度列编号需为正整数，波长后第一列填 1；单列文件可留空。')
        return int(text)

    def _configuration(self):
        return {
            'source_file': self.combined_path.get().strip(),
            'target_file': self.target_path.get().strip(),
            'target_column': self.target_column_var.get().strip(),
            'allow_unit_mismatch': self.allow_unit_mismatch_var.get(),
            'common_column_levels': self.calibration_levels_var.get().strip(),
            'calibration_paths': dict(self.calibration_paths),
            'calibration_mappings': {
                key: variable.get().strip() for key, variable in self.calibration_mapping_vars.items()},
        }

    def _invalidate_target(self, *_args):
        self._invalidate_all(preserve_calibration=True)

    def _invalidate_all(self, *_args, preserve_calibration=False):
        if self._suspend_invalidation:
            return
        self._clear_task_error()
        self._theory_revision += 1
        had_result = self.reconstruction is not None
        self.reconstruction = self.validation = self.target_spectrum = self.source_spectra = None
        self._group_comparisons = None
        self._group_comparison_error = ''
        if not preserve_calibration:
            self.calibration = {}
            self.calibration_errors = {}
        self.target_levels = []
        self._computed_configuration = None
        if not preserve_calibration:
            self._calibration_snapshots = ()
            self._missing_calibration_paths = ()
        self._validation_dirty = False
        self.result_tree.delete(*self.result_tree.get_children())
        self.color_tree.delete(*self.color_tree.get_children())
        self._channel_details.clear()
        self._notice_items = []
        self.channel_detail_text.set('选择表格中的通道，可查看完整状态。')
        for variable in self.metric_value_vars.values():
            variable.set('—')
        self.warning_text.set('')
        self.validation_record_text.set('')
        self.color_text.set('')
        self.diagnostic_text.set('')
        if not preserve_calibration:
            for key, variable in self.calibration_status.items():
                variable.set('参数已修改，待计算' if self.calibration_paths.get(key) else '未标定')
        self._draw_placeholder()
        self._refresh_workflow()
        if had_result:
            self.status_text.set('标准、基底或标定参数已修改，请重新计算配比。')

    def _ensure_current(self, include_validation=False):
        if self.reconstruction is None:
            return False
        try:
            if self._computed_configuration != self._configuration():
                raise ValueError('输入参数已改变，请重新计算配比。')
            verify_snapshots(self.reconstruction.input_files + self._calibration_snapshots)
            if any(Path(path).exists() for path in self._missing_calibration_paths):
                raise ValueError('此前缺失的标定文件现在已存在，请重新计算加载。')
        except (OSError, ValueError) as exc:
            self._invalidate_all()
            messagebox.showwarning('结果已过期', str(exc), parent=self.root)
            return False
        if include_validation:
            if self._validation_dirty:
                messagebox.showwarning('实测结果待更新', '实测输入已修改，请重新验证后导出。',
                                       parent=self.root)
                return False
            if self.validation is not None:
                try:
                    verify_snapshots(self.validation.input_files)
                except (OSError, ValueError) as exc:
                    self._invalidate_validation()
                    messagebox.showwarning('实测结果已过期', str(exc), parent=self.root)
                    return False
        return True


    def _parse_calibration_levels(self):
        return parse_calibration_mapping(self.calibration_levels_var.get())

    def _browse_calibration(self, key):
        spec = next(s for s in COLOR_SPECS if s.key == key)
        path = filedialog.askopenfilename(
            parent=self.root,
            title=f'选择 {spec.display_name} 的标定 CSV（需实际档位对应关系）',
            filetypes=(('光谱数据', '*.csv *.txt *.tsv'), ('所有文件', '*.*')))
        if not path:
            return
        self.calibration_paths[key] = path
        self.calibration_file_vars[key].set(Path(path).name)
        self._invalidate_all()
        self.calibration_status[key].set('已选择，待计算')

    def _rebuild_calibration(self):
        from background_workflow import compute_calibration
        self._accept_calibration(compute_calibration(self.domain, self._configuration()))

    def _apply_calibration(self):
        result = self.reconstruction
        if result is None:
            self.target_levels = []
            return
        self.target_levels = [
            plan.level for plan in channel_plans(result, self.calibration, self.calibration_errors)]


    def _select_csv(self, title):
        return filedialog.askopenfilename(
            parent=self.root,
            title=title,
            filetypes=(('光谱数据', '*.csv *.txt *.tsv'), ('CSV 文件', '*.csv'), ('所有文件', '*.*')),
        )

    def _browse_target(self):
        path = self._select_csv('选择标准光源光谱')
        if path:
            self.target_path.set(path)

    def _browse_combined(self):
        path = self._select_csv('选择光谱仪导出的五色光谱汇总文件')
        if path:
            self.combined_path.set(path)

    def _browse_measured(self):
        path = self._select_csv('选择硬件配准后的实测光谱')
        if path:
            self.measured_path.set(path)

    def _generate_template(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, title='保存合并模板',
            defaultextension='.csv', initialfile='五色光谱模板.csv',
            filetypes=(('CSV 文件', '*.csv'), ('所有文件', '*.*')))
        if not path:
            return
        try:
            save_combined_template(path)
        except Exception as exc:
            messagebox.showerror('生成失败', str(exc), parent=self.root)
            return
        self.status_text.set(f'已生成模板：{path}')
        messagebox.showinfo('生成完成', f'模板已保存到：\n{path}', parent=self.root)

    def _load_inputs(self):
        if not self.combined_path.get().strip():
            raise ValueError('请选择光谱仪导出的五色光谱汇总文件。')
        if not self.target_path.get().strip():
            raise ValueError('请选择标准光源光谱。')
        sources = load_combined_sources(self.combined_path.get().strip())
        target = load_single_spectrum(
            self.target_path.get().strip(), '标准光谱',
            intensity_column=self._column_number(self.target_column_var))
        return target, sources

    def _solve(self):
        self._invalidate_all()
        try:
            configuration = self._configuration()
            target, sources = self._load_inputs()
            result = solve_reconstruction(
                target, sources, allow_unit_mismatch=self.allow_unit_mismatch_var.get())
            self._rebuild_calibration()
            verify_snapshots(result.input_files + self._calibration_snapshots)
            if configuration != self._configuration():
                raise ValueError('计算期间输入参数改变，请重试。')
        except Exception as exc:
            log_exception('配比计算失败')
            self._invalidate_all()
            messagebox.showerror('无法计算配比', str(exc), parent=self.root)
            self.status_text.set('配比计算失败，请检查五色光谱和标准光谱文件。')
            return
        self._accept_solve(target, sources, result, configuration)

    def _accept_solve(self, target, sources, result, configuration):
        self.target_spectrum = target
        self.source_spectra = sources
        self.reconstruction = result
        self.validation = None
        self._computed_configuration = configuration
        self._apply_calibration()
        self._clear_actual_metrics()
        self._update_result_table()
        self._update_metric_values('theory', result.metrics)
        self._update_color_text()
        self._draw_results()
        self.diagnostic_text.set(
            _coverage_note(result.wavelengths) + f'；矩阵秩={result.matrix_rank}，'
            f'归一化条件数={result.normalized_condition:.3g}。未设置合格阈值。')
        missing = [spec.display_name for _, spec in self.display_specs if spec.key not in self.calibration]
        if missing:
            self.status_text.set(
                f'配比已计算；{"、".join(missing)}未标定，若需目标档位请加载标定。')
        else:
            self.status_text.set(
                f'配比计算完成：使用 {result.wavelengths.size} 个波长点，范围 '
                f'{result.wavelengths[0]:.1f}–{result.wavelengths[-1]:.1f} nm。')
        if not result.units_compatible:
            self.status_text.set('仅完成原始数值比较：单位不一致，目标档位不可用。')
        self._refresh_workflow()


    def _clear_actual_metrics(self):
        for label in ('RMSE', '相对RMSE(%)', '相关系数', '最优尺度', '积分偏差(%)'):
            self.metric_value_vars[('actual', label)].set('—')
        self.validation_record_text.set('')

    def _invalidate_validation(self, *_args):
        """输入变化后移除旧实测结果，避免将编辑中的档位配给上一次测量。"""
        if self._suspend_invalidation:
            return
        self._clear_task_error()
        self._measurement_revision += 1
        if self.validation is None:
            if hasattr(self, 'report_button'):
                self._refresh_busy_controls()
            return
        self.validation = None
        self._validation_dirty = True
        self._clear_actual_metrics()
        self._update_color_text()
        self._draw_results()
        message = '实测光谱或实际档位已修改，请重新计算残差与相关系数。'
        self.validation_record_text.set(message)
        self.status_text.set(message)
        self._refresh_workflow()


    def _validate(self):
        if not self._validate_actual_inputs():
            return
        if self.reconstruction is None or self.target_spectrum is None:
            messagebox.showwarning('请先计算配比', '完成理论配比计算后，再导入配准后的实测光谱。',
                                   parent=self.root)
            return
        if not self._ensure_current():
            return
        path = self.measured_path.get().strip()
        if not path:
            messagebox.showwarning('缺少实测光谱', '请选择硬件配准后的实测光谱。', parent=self.root)
            return
        self._invalidate_validation()
        try:
            actual_levels = {
                key: variable.get() for key, variable in self.actual_level_vars.items()}
            parse_actual_led_levels(actual_levels)
            measured = load_single_spectrum(
                path, '配准后实测光谱', intensity_column=self._column_number(self.measured_column_var),
                allow_zero=True)
            self.validation = validate_measured_spectrum(
                self.target_spectrum, measured, self.reconstruction,
                actual_levels=actual_levels,
                measured_source_path=str(Path(path).resolve()),
                allow_unit_mismatch=self.allow_unit_mismatch_var.get())
            verify_snapshots(self.validation.input_files + self.reconstruction.input_files)
        except Exception as exc:
            log_exception('实测验证失败')
            self.validation = None
            self._validation_dirty = True
            self._clear_actual_metrics()
            self._update_color_text()
            self._draw_results()
            self._refresh_workflow()
            messagebox.showerror('无法完成实测验证', str(exc), parent=self.root)
            return
        self._accept_validation(self.validation)

    def _accept_validation(self, validation):
        self.validation = validation
        self._validation_dirty = False
        if not self._theory_chosen:
            self._auto_theory_change = True
            try:
                self.show_theory_var.set(False)
            finally:
                self._auto_theory_change = False
        self._update_metric_values('actual', self.validation.metrics)
        self._update_color_text()
        self._draw_results()
        records = []
        for index, spec in self.display_specs:
            level = self.validation.actual_levels[index]
            records.append(f'{LED_CHANNEL[spec.key]}={level if level is not None else "未记录"}')
        self.validation_record_text.set('本次验证档位：' + '；'.join(records))
        self.status_text.set(
            f'实测验证完成：RMSE={self.validation.metrics.rmse:.6f}，'
            f'相关系数={self.validation.metrics.correlation:.6f}。未设置合格阈值。')
        self._refresh_workflow()
        self._feedback('本次测量已验证；请结合实测误差评价。未设置合格阈值。')


    def _export_report(self):
        if self.validation is None or self._validation_dirty:
            self.status_text.set('请先验证本次测量，再导出报告 PDF。')
            return False
        return self._export(report_only=True)

    def _export(self, report_only=False):
        if self._busy:
            return False
        if self.reconstruction is None:
            messagebox.showwarning('没有可导出的结果', '请先完成配比计算。', parent=self.root)
            return
        if not self._ensure_current(include_validation=True):
            return
        parent = filedialog.askdirectory(parent=self.root, title='选择结果保存位置')
        if not parent:
            return
        try:
            if not self._ensure_current(include_validation=True):
                return
            return self._export_async(parent, report_only=report_only)
        except Exception as exc:
            log_exception('导出失败')
            messagebox.showerror('导出失败', str(exc), parent=self.root)
            return


def _run_self_check() -> None:
    """Exercise packaged numerical, CIE, GUI, input-state and export semantics."""
    import tempfile
    import time
    from spectral_colorimetry import cct_duv
    project_directory = resource_path('.')
    sources_path = project_directory / 'data/base_source/5LED02.csv'
    target_path = project_directory / 'data/Target/MP400A光源950-4-104930.csv'
    sources = load_combined_sources(sources_path)
    target = load_single_spectrum(target_path, '标准光谱')
    # Bundled files have different physical units. The default must refuse them.
    try:
        solve_reconstruction(target, sources)
    except ValueError as exc:
        if '单位不一致' not in str(exc):
            raise
    else:
        raise RuntimeError('发布版单位检查失效。')
    result = solve_reconstruction(target, sources, allow_unit_mismatch=True)
    if (result.coefficients.size != len(COLOR_SPECS)
            or not np.all(np.isfinite(result.coefficients))
            or not np.all((result.coefficients >= 0) & (result.coefficients <= 1))
            or not .07 < result.metrics.rmse < .08 or result.matrix_rank != 5):
        raise RuntimeError('发布版自检失败：贡献系数无效。')
    if calibrate_level([(0, 0), (100, 5), (200, 5), (300, 10)], 7.5) != (250, False):
        raise RuntimeError('发布版平台反插值自检失败。')
    cct, duv, _ = cct_duv(.1978, .3122 * 1.5)
    if abs(cct - 6507.4738) > .2 or abs(duv - .00322335) > 5e-7:
        raise RuntimeError('发布版 CCT/Duv 独立参考自检失败。')
    validation = validate_measured_spectrum(
        target, target, result, actual_levels={'red': 0, 'blue': 4095},
        measured_source_path=str(target_path))
    if validation.metrics.rmse != 0:
        raise RuntimeError('发布版实测同源光谱自检失败。')
    from report_metadata import comparison_rows
    if comparison_rows(validation) != [
            ('光通量 (lm)', '33.56', '33.56', '0'),
            ('色温 (K)', '4750', '4750', '0'),
            ('显色指数 Ra', '89.4', '89.4', '0'),
            ('R9', '42', '42', '0')]:
        raise RuntimeError('发布版表格光通量/色温/Ra/R9读取自检失败。')
    with tempfile.TemporaryDirectory(prefix='five_color_self_check_') as folder:
        output = export_result_bundle(folder, result, validation, Figure())
        report_bytes = (output / '配比报告.pdf').read_bytes()
        if (not report_bytes.startswith(b'%PDF-') or b'/FontFile2' not in report_bytes
                or len(re.findall(rb'/Type /Page\b', report_bytes)) != 1):
            raise RuntimeError('单页实测报告 PDF 或内嵌字体自检失败。')
        with (output / '配比与目标峰值.csv').open(encoding='utf-8-sig') as handle:
            rows = list(csv.DictReader(handle))
        if any(row['目标档位(0-4095)'] for row in rows):
            raise RuntimeError('未标定档位被错误导出。')
        with (output / '实测配准档位.csv').open(encoding='utf-8-sig') as handle:
            actual = list(csv.DictReader(handle))
        if actual[0]['实际配准档位(0-4095)'] != '0' or actual[3]['实际配准档位(0-4095)'] != '4095':
            raise RuntimeError('实际档位通道映射错误。')
        wave = np.arange(380., 781.)
        sources = {spec.key: Spectrum(
            wave, np.exp(-.5 * ((wave - peak) / 13) ** 2), spec.key, 'mW/nm')
            for spec, peak in zip(COLOR_SPECS, (421, 451, 529, 603, 635))}
        matrix = np.column_stack([sources[s.key].intensities for s in COLOR_SPECS])
        desired = np.array([1800, 2200, 1900, 2100, 2000])
        synthetic_target = Spectrum(wave, matrix @ (desired / 4095), '标准', 'mW/nm')
        synthetic_measured = Spectrum(wave, matrix @ (np.full(5, 2000) / 4095), '实测', 'mW/nm')
        synthetic_result = solve_reconstruction(synthetic_target, sources)
        synthetic_validation = validate_measured_spectrum(
            synthetic_target, synthetic_measured, synthetic_result,
            actual_levels={s.key: 2000 for s in COLOR_SPECS})
        prediction = predict_next_levels(synthetic_result, synthetic_validation, allow_linear=True)
        if ([c.suggested for c in prediction.channels] != list(desired) or
                prediction.predicted_metrics.rmse > 1e-10):
            raise RuntimeError('实测反馈预测未恢复已知档位。')
        export_prediction_files(Path(folder), prediction)
    root = tk.Tk()
    root.withdraw()
    try:
        app = FiveColorReconstructionApp(root)
        def wait_calculation():
            deadline = time.perf_counter() + 20
            while app._busy:
                root.update()
                if time.perf_counter() > deadline:
                    raise RuntimeError('发布版后台任务超时。')
                time.sleep(.005)
        app.allow_unit_mismatch_var.set(True)
        app._solve_async()
        wait_calculation()
        if app.reconstruction is None:
            raise RuntimeError('发布版界面计算失败。')
        app.measured_path.set(str(target_path))
        app.actual_level_vars['red'].set('0')
        app._validate_async()
        wait_calculation()
        if app.validation is None:
            raise RuntimeError('发布版界面验证失败。')
        app._show_prediction()
        app._predict_async()
        wait_calculation()
        if app.prediction is not None or '单位' not in app.prediction_message.get():
            raise RuntimeError('发布版预测没有拦截单位不一致。')
        app._prediction_window.withdraw()
        app._toggle_theme(persist=False)
        if app.validation is None or len(app._build_export_figure().axes) != 3:
            raise RuntimeError('发布版外观切换或完整图形导出自检失败。')
        from matplotlib.backend_bases import MouseEvent
        axis = app.ax_spectrum
        original_limits = axis.get_xlim()
        position = axis.transData.transform((550, sum(axis.get_ylim()) / 2))
        app.canvas.callbacks.process('scroll_event', MouseEvent(
            'scroll_event', app.canvas, *position, step=1))
        if np.diff(axis.get_xlim())[0] >= np.diff(original_limits)[0]:
            raise RuntimeError('发布版滚轮缩放自检失败。')
        app.plot_toolbar.home()
        if axis.get_xlim() != original_limits:
            raise RuntimeError('发布版滚轮复位自检失败。')
        with tempfile.TemporaryDirectory(prefix='five_color_export_check_') as destination:
            info, error = messagebox.showinfo, messagebox.showerror
            export_errors = []
            messagebox.showinfo = lambda *args, **kwargs: None
            messagebox.showerror = lambda *args, **kwargs: export_errors.append(args)
            try:
                app._export_async(destination)
                wait_calculation()
                reports = list(Path(destination).glob('*/配比报告.pdf'))
                if export_errors or len(reports) != 1 or not reports[0].read_bytes().startswith(b'%PDF-'):
                    raise RuntimeError(f'发布版后台报告导出自检失败：{export_errors}')
            finally:
                messagebox.showinfo, messagebox.showerror = info, error
        saved_result = app.reconstruction
        app._show_settings()
        app.settings_draft['target_file'].set('draft-only.csv')
        app._cancel_settings()
        if app.reconstruction is not saved_result:
            raise RuntimeError('发布版取消设置错误清除了有效结果。')
        app.actual_level_vars['red'].set('4096')
        if not app.actual_input_message.get() or app.validation is not None:
            raise RuntimeError('发布版档位就地校验或旧实测失效检查失败。')
        app.target_path.set('changed.csv')
        if app.reconstruction is not None or app.validation is not None:
            raise RuntimeError('发布版旧结果失效检查失败。')
        # Standalone eleven-group import must work even with no valid target.
        from calibration_groups import GROUP_CHANNELS
        with tempfile.TemporaryDirectory(prefix='five_color_55_measured_check_') as group_dir:
            peaks = dict(violet=421, blue=452, green=529, orange=603, red=635)
            paths = {}
            wave = np.arange(380., 781.)
            for key, alias, _, levels in GROUP_CHANNELS:
                path = Path(group_dir) / f'{alias}_synthetic.csv'
                # Reverse input order to prove grouping follows PWM, not column.
                levels = tuple(reversed(levels))
                curves = [np.exp(-.5*((wave-peaks[key])/13)**2) * level/max(levels)
                          for level in levels]
                header = ('No,' + ','.join(f'PWM={level}' for level in levels)
                          + '\n单位,' + ','.join(['mW/nm']*11))
                np.savetxt(path, np.column_stack([wave, *curves]), delimiter=',',
                           header=header, comments='', encoding='utf-8')
                paths[key] = str(path)
            app.calibration_paths = paths
            if not app._calibrate_async():
                raise RuntimeError('发布版独立标定未启动。')
            wait_calculation()
            if len(app._calibration_groups) != 11 or not all(g.complete for g in app._calibration_groups):
                raise RuntimeError('发布版55条实测标定谱不完整。')
            if any(s.column != 12-g.number for g in app._calibration_groups for s in g.samples):
                raise RuntimeError('发布版十一组档位与原列匹配错误。')
            app.calibration_group_tree.selection_set('11')
            app._group_selection_changed()
            if sum(line.get_visible() for line in app.calibration_group_lines) != 5:
                raise RuntimeError('发布版单组五路曲线显示失败。')
            app.calibration_group_mode.set('按通道查看 · 十一组')
            app._draw_calibration_groups()
            if sum(line.get_visible() for line in app.calibration_group_lines) != 11:
                raise RuntimeError('发布版单路十一组曲线显示失败。')
            sample_group = app._calibration_groups[6]
            standard_path = Path(group_dir) / 'synthetic_group7_standard.csv'
            summed = sum(s.spectrum.intensities for s in sample_group.samples)
            np.savetxt(standard_path, np.column_stack([wave, summed]), delimiter=',',
                       header='波长(nm),mW/nm', comments='', encoding='utf-8')
            original_curves = app.calibration
            app.target_path.set(str(standard_path))
            if app.calibration is not original_curves:
                raise RuntimeError('发布版更改标准意外清除了已测标定谱。')
            if not app._compare_groups_async():
                raise RuntimeError('发布版十一组标准对比未启动。')
            wait_calculation()
            score = app._group_comparisons.groups[6]
            if not np.isclose(score.overlap_percent, 100) or not np.isclose(score.metrics.rmse, 0):
                raise RuntimeError('发布版第7组标准对比数值错误。')
            app.calibration_group_tree.selection_set('7')
            app._draw_calibration_groups()
            if sum(line.get_visible() for line in app.calibration_group_lines) != 2:
                raise RuntimeError('发布版标准与叠加估计两条曲线显示失败。')
            app.group_comparison_scale.set('归一化谱形')
            app._draw_calibration_groups()
            if not np.isclose(max(app.calibration_group_lines[1].get_ydata()), 1):
                raise RuntimeError('发布版分组归一化谱形显示失败。')
            # A response reversal must block PWM inversion, not erase measured spectra.
            blue_path = Path(paths['blue'])
            rows, _ = _read_document(blue_path)
            measured = np.loadtxt(blue_path, delimiter=',', skiprows=2)
            measured[:, -1] = measured[:, -2] * 1.0043  # reversed columns: PWM18 > PWM99
            np.savetxt(blue_path, measured, delimiter=',', comments='', encoding='utf-8',
                       header='\n'.join(','.join(row) for row in rows[:2]))
            if not app._calibrate_async():
                raise RuntimeError('发布版回退实测导入未启动。')
            wait_calculation()
            if not all(g.complete for g in app._calibration_groups) or 'blue' not in app.calibration_errors:
                raise RuntimeError('发布版应保留55条谱并提示蓝光响应异常。')
            try:
                calibrate_level(app.calibration['blue'], .1)
            except ValueError:
                pass
            else:
                raise RuntimeError('发布版错误允许回退标定的PWM反查。')
            if not app._compare_groups_async():
                raise RuntimeError('发布版回退实测仍应允许标准对比。')
            wait_calculation()
            if not all(not score.reason for score in app._group_comparisons.groups):
                raise RuntimeError('发布版响应异常错误阻断了实测谱对比。')
            # Shared numeric-mode opt-in must permit mismatched units without
            # changing arrays; changing the mode must preserve all 55 records.
            before = app._group_comparisons
            standard_path.write_text(standard_path.read_text(encoding='utf-8').replace(
                'mW/nm', 'mW/m2/nm'), encoding='utf-8')
            app.allow_unit_mismatch_var.set(False)
            if not app._compare_groups_async():
                raise RuntimeError('发布版严格单位比较未启动。')
            wait_calculation()
            if any(not score.reason for score in app._group_comparisons.groups):
                raise RuntimeError('发布版默认错误允许了异单位比较。')
            original_curves = app.calibration
            app.group_numeric_check.invoke()
            if app.calibration is not original_curves or app._group_comparisons is not None:
                raise RuntimeError('发布版数值模式未正确保留标定或清除旧比较。')
            if not app._compare_groups_async():
                raise RuntimeError('发布版仅数值比较未启动。')
            wait_calculation()
            if not app._group_comparisons.numeric_only or any(
                    score.reason for score in app._group_comparisons.groups):
                raise RuntimeError('发布版数值模式仍阻断异单位比较。')
            for old, new in zip(before.groups, app._group_comparisons.groups):
                if not np.array_equal(old.estimated, new.estimated):
                    raise RuntimeError('发布版数值比较意外改变了原叠加值。')
            if '仅数值' not in app.calibration_group_figure._suptitle.get_text():
                raise RuntimeError('发布版图形遗漏数值比较标签。')
            # The CSV stores raw selected-group values even in normalized view.
            group_csv = Path(group_dir) / 'selected_group1.csv'
            previous_save_dialog = filedialog.asksaveasfilename
            try:
                filedialog.asksaveasfilename = lambda **kwargs: str(group_csv)
                app.calibration_group_tree.selection_set('1')
                app._draw_calibration_groups()
                if not app._save_group_spectrum():
                    raise RuntimeError('发布版按组保存光谱CSV失败。')
            finally:
                filedialog.asksaveasfilename = previous_save_dialog
            saved_group = load_single_spectrum(group_csv)
            if not np.array_equal(saved_group.intensities, app._group_comparisons.groups[0].estimated):
                raise RuntimeError('发布版按组CSV改变了原始叠加数值。')
            metadata = dict(saved_group.metadata)
            if any(metadata.get(alias) != str(levels[0]) for _, alias, _, levels in GROUP_CHANNELS):
                raise RuntimeError('发布版按组CSV遗漏实际五路档位。')
            json.dumps({key: calibration_record(curve) for key, curve in app.calibration.items()})
            app._self_check_group_transfer(group_dir, wait_calculation)
    finally:
        root.update_idletasks()
        root.destroy()
    report = (
        f'SELF_CHECK_OK\n版本={APP_VERSION}\n波长点数={result.wavelengths.size}\n'
        f'相关系数={result.metrics.correlation:.9f}\nRMSE={result.metrics.rmse:.9f}\n'
        f'CCT参考={cct:.6f}\nDuv参考={duv:.9f}\n'
        '检查=单位、系数、平台反查、CIE校验、色温、实测档位、导出内容、GUI失效、主题、设置草稿、就地校验、完整三图、反馈档位预测、预测单位保护、后台配比验证预测、滚轮缩放复位、中文PDF内嵌字体、独立进程报告导出、表格光通量色温Ra和R9、十一组55条实测标定谱与原列映射、逐组标准对比与归一化谱形、响应回退保留实测与反查保护、显式数值比较与共享单位开关、按组CSV原数值与档位回读、第3组基准换算与逐组实测快照、MATLAB单点对齐与五路共同缩放、固定橙光四路优化与4095边界、固定橙光小步调优与会话v3恢复导出、十一组实测PDF与最新实际档位、跨版本记录备份导入与旧完整记录恢复、历史记录续测追加与小步调优、390–700nm图谱与PDF显示裁切、生产设备档位粘贴与确认、最终报告与可恢复备份、产品模板与下一台隔离、自定义首尾加组与稳定记录映射、13组报告与模板恢复\n')
    path = application_directory() / 'self_check_result.txt'
    if '--self-check-output' in sys.argv:
        path = Path(sys.argv[sys.argv.index('--self-check-output') + 1])
    path.write_text(report, encoding='utf-8')


def main() -> None:
    from multiprocessing import freeze_support
    freeze_support()
    if '--self-check' in sys.argv:
        _run_self_check()
        return
    root = tk.Tk()
    FiveColorReconstructionApp(root)
    root.mainloop()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        report_fatal_error('程序运行失败')
        raise SystemExit(1)
