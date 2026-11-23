"""Reviewable next-round suggestions kept separate from acquisition records."""
from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog

from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from plot_presenter import WorkbenchCanvas
from spectrum_display import reset_spectrum_view

import feedback_prediction


class PredictionUI:
    def _initialize_prediction(self):
        self.prediction = None
        self._prediction_validation = None
        self._prediction_window = None
        self.prediction_allow_linear = tk.BooleanVar(value=False)
        self.prediction_step = tk.StringVar(value='20')
        self.prediction_message = tk.StringVar(value='先验证本次混光测量，再生成下一轮建议。')
        self.prediction_metrics = tk.StringVar()
        for variable in (self.prediction_allow_linear, self.prediction_step):
            variable.trace_add('write', lambda *_: self._invalidate_prediction('预测选项已修改，请重新预测。'))

    def _invalidate_prediction(self, message='测量或设置已改变，请重新验证并预测。'):
        self._prediction_revision += 1
        self.prediction = None
        self._prediction_validation = None
        self.prediction_message.set(message)
        self.prediction_metrics.set('')
        if self._prediction_window is not None and self._prediction_window.winfo_exists():
            self.prediction_tree.delete(*self.prediction_tree.get_children())
            self.prediction_copy_button.state(['disabled'])
            self.prediction_export_button.state(['disabled'])
            self._draw_prediction()

    def _refresh_prediction_state(self):
        if self.prediction is not None and self._prediction_validation is not self.validation:
            self._invalidate_prediction()
        ready = self.validation is not None and not self._validation_dirty
        self.predict_button.state(['!disabled'] if ready else ['disabled'])
        if not ready:
            self.predict_button.configure(cursor='')
        if self._prediction_window is not None and self._prediction_window.winfo_exists():
            self.prediction_run_button.state(['!disabled'] if ready else ['disabled'])

    def _show_prediction(self):
        if self.validation is None or not self._ensure_current(include_validation=True):
            return
        if self.prediction is None:
            count = sum(value is not None for value in self.validation.actual_levels)
            self.prediction_message.set(
                f'已载入本次验证，实际档位已记录 {count}/5 路。'
                + ('核对模型选项后生成建议。' if count == 5 else '请先补齐五路实际档位，再重新验证。'))
        if self._prediction_window is not None and self._prediction_window.winfo_exists():
            self._prediction_window._return_focus = self.root.focus_get()
            self._prediction_window.deiconify()
            self._prediction_window.lift()
            return
        window = self._prediction_window = self._new_window('下一轮档位预测 · 需调档复测', 1100, 850)
        outer = ttk.Frame(window)
        outer.pack(fill='both', expand=True, padx=12, pady=(12, 0))
        content, canvas = self._scroll_surface(outer)
        self.prediction_scroll_canvas = canvas
        ttk.Label(content, text='根据本次混光，预测下一轮档位', style='Section.TLabel').pack(anchor='w')
        self._wrap(content, text='先核对本次实际档位。建议值不会填写到实际记录，也不会发送到设备；'
                   '按建议调光后，请重新采集并验证。').pack(fill='x', pady=(5, 8))
        options = ttk.Frame(content, style='Surface.TFrame')
        options.pack(fill='x')
        ttk.Label(options, text='单次调整上限').pack(side='left')
        ttk.Combobox(options, textvariable=self.prediction_step, state='readonly', width=5,
                     values=('5', '10', '20', '30', '50')).pack(side='left', padx=7)
        ttk.Label(options, text='% 当前档位（最少 1 档）', style='Muted.TLabel').pack(side='left')
        self.prediction_run_button = ttk.Button(options, text='生成下一轮建议',
                                               style='Primary.TButton', command=self._predict_async)
        self.prediction_run_button.pack(side='right')
        ttk.Checkbutton(content, text='无标定通道允许线性近似（假设局部光强与 PWM 成比例）',
                        variable=self.prediction_allow_linear).pack(anchor='w', pady=(4, 0))
        self._wrap(content, text='优先使用有效标定曲线；关闭通道、弱贡献通道及无效标定通道保持当前档位。'
                   '单次混光不能证明完整调光曲线。').pack(fill='x', pady=(0, 7))
        self._wrap(content, variable=self.prediction_message).pack(fill='x', pady=(2, 7))
        self.prediction_tree = self._tree(content, (
            ('channel', '通道', 90), ('actual', '本次实际', 90), ('next', '下一轮建议', 100),
            ('delta', '调整量', 80), ('bounds', '本轮范围', 120), ('method', '依据 / 状态', 240)), 5)
        self._wrap(content, variable=self.prediction_metrics).pack(fill='x', pady=7)
        chart = ttk.Frame(content, style='Surface.TFrame', height=round(270 * self.ui_scale))
        chart.pack(fill='x')
        chart.pack_propagate(False)
        self.prediction_figure = Figure(figsize=(9, 2.7), dpi=100, constrained_layout=True)
        self.prediction_axis = self.prediction_figure.add_subplot(111)
        self.prediction_canvas = WorkbenchCanvas(self.prediction_figure, master=chart)
        self.prediction_canvas.get_tk_widget().pack(fill='both', expand=True)
        toolbar_holder = ttk.Frame(content, style='Surface.TFrame')
        toolbar_holder.pack(fill='x', pady=(4, 0))
        self.prediction_toolbar = self._toolbar(toolbar_holder, self.prediction_canvas)
        self.prediction_notes = tk.StringVar()
        self._wrap(content, variable=self.prediction_notes).pack(fill='x', pady=(8, 0))
        footer = ttk.Frame(window, padding=12)
        footer.pack(fill='x')
        self.prediction_copy_button = ttk.Button(footer, text='复制建议档位', command=self._copy_prediction)
        self.prediction_copy_button.pack(side='left')
        self.prediction_export_button = ttk.Button(footer, text='导出预测…', command=self._export_prediction)
        self.prediction_export_button.pack(side='left', padx=8)
        ttk.Button(footer, text='返回工作台', command=lambda: self._close_auxiliary(window)).pack(side='right')
        window.bind('<Escape>', lambda _e: self._close_auxiliary(window))
        window.protocol('WM_DELETE_WINDOW', lambda: self._close_auxiliary(window))
        self._bind_local_wheel(content, canvas)
        self._draw_prediction()
        self.prediction_copy_button.state(['!disabled'] if self.prediction else ['disabled'])
        self.prediction_export_button.state(['!disabled'] if self.prediction else ['disabled'])
        window.deiconify()
        if self.prediction is not None:
            self._display_prediction()

    def _run_prediction(self):
        self._invalidate_prediction('正在分析本次混光…')
        if self.validation is None or not self._ensure_current(include_validation=True):
            self.prediction_message.set('请重新验证本次测量，再预测。')
            return False
        try:
            result = self.domain.predict_next_levels(
                self.reconstruction, self.validation, self.calibration, errors=self.calibration_errors,
                allow_linear=self.prediction_allow_linear.get(),
                step_fraction=float(self.prediction_step.get()) / 100)
        except (ValueError, OSError, RuntimeError) as exc:
            self.prediction_message.set(str(exc))
            return False
        self.prediction = result
        self._prediction_validation = self.validation
        self._display_prediction()
        return True

    def _display_prediction(self):
        p = self.prediction
        if p is None:
            return
        self.prediction_tree.delete(*self.prediction_tree.get_children())
        names = {s.key: s.display_name for s in self.domain.COLOR_SPECS}
        for c in sorted(p.channels, key=lambda c: self.domain.LED_CHANNEL[c.key]):
            self.prediction_tree.insert('', 'end', iid=c.key, values=(
                f'{self.domain.LED_CHANNEL[c.key]} {names[c.key]}', c.current, c.suggested,
                f'{c.suggested - c.current:+d}', f'{c.lower}–{c.upper}', c.method))
        self.prediction_message.set(
            f'依据：{Path(p.measured_source_path).name} · {p.validated_at.replace("T", " ")}\n'
            f'以下为模型建议（未实测），比较范围 {p.wavelengths[0]:g}–{p.wavelengths[-1]:g} nm。')
        before, after = p.before_metrics, p.predicted_metrics
        def percent(value, signed=False):
            if not math.isfinite(value):
                return '—'
            return (f'{value:+.2f}' if signed else f'{value:.2f}') + '%'
        self.prediction_metrics.set(
            f'相对 RMSE：本次 {percent(before.relative_rmse_percent)} → 预计 {percent(after.relative_rmse_percent)}'
            f'     积分偏差：{percent(before.integral_error_percent, True)} → {percent(after.integral_error_percent, True)}\n'
            f'混光分解误差（加权 L2）：{p.decomposition_error:.2%}；此值不是预测置信度。')
        lines = [f'{self.domain.LED_CHANNEL[c.key]}：{c.note}' for c in
                 sorted(p.channels, key=lambda c: self.domain.LED_CHANNEL[c.key])]
        self.prediction_notes.set('\n'.join(lines + list(p.warnings)))
        self.prediction_copy_button.state(['!disabled'])
        self.prediction_export_button.state(['!disabled'])
        self._draw_prediction()

    def _draw_prediction(self):
        if self._prediction_window is None or not self._prediction_window.winfo_exists():
            return
        axis, p, colors = self.prediction_axis, self.prediction, self.colors
        changed = getattr(self, '_plotted_prediction', None) is not p
        if not hasattr(self, '_prediction_lines'):
            self._prediction_lines = [axis.plot([], [], label=label, ls=style, lw=1.5)[0]
                                      for label, style in (('标准', '-'), ('本次实测', '-.'),
                                                           ('下一轮预测（未实测）', '--'))]
            self._prediction_placeholder = axis.text(
                .5, .5, '生成建议后显示标准 / 本次实测 / 下一轮预测',
                ha='center', va='center', transform=axis.transAxes)
        self._prediction_placeholder.set_visible(p is None)
        self._prediction_placeholder.set_color(colors['muted'])
        for line in self._prediction_lines:
            line.set_visible(p is not None)
        self.prediction_figure.set_facecolor(colors['surface'])
        self._style_axes(axis)
        if p is None:
            self.prediction_notes.set('')
            reset_spectrum_view(axis)
            if axis.get_legend() is not None:
                axis.get_legend().set_visible(False)
        else:
            for line, values, color in zip(self._prediction_lines,
                                          (p.target, p.measured, p.predicted),
                                          (colors['target'], colors['measured'], colors['model'])):
                line.set_data(p.wavelengths, values)
                line.set_color(color)
            axis.set_ylabel(p.unit)
            if changed:
                axis.relim(visible_only=True)
                axis.autoscale(enable=True)
                reset_spectrum_view(axis)
            if axis.get_legend() is None:
                axis.legend(frameon=False, ncol=3, fontsize=9)
            axis.get_legend().set_visible(True)
            for handle, line in zip(axis.get_legend().get_lines(), self._prediction_lines):
                handle.set_color(line.get_color())
            for text in axis.get_legend().get_texts():
                text.set_color(colors['text'])
        axis.set_xlabel('波长 / nm')
        if changed:
            self.prediction_toolbar.update()
        self._plotted_prediction = p
        self.prediction_canvas.draw_idle()

    def _ensure_prediction_current(self):
        if self.prediction is None or not self._ensure_current(include_validation=True):
            return False
        try:
            feedback_prediction.ensure_prediction_current(
                self.prediction, self.reconstruction, self.validation,
                self.calibration, self.calibration_errors)
        except (ValueError, OSError) as exc:
            self._invalidate_prediction(str(exc))
            return False
        return True

    def _copy_prediction(self):
        if not self._ensure_prediction_current():
            return
        text = '下一轮建议（未实测，不是本次实际记录）\n' + '\n'.join(
            f'{self.domain.LED_CHANNEL[c.key]}：{c.current} → {c.suggested}'
            for c in sorted(self.prediction.channels, key=lambda c: self.domain.LED_CHANNEL[c.key]))
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._copy_feedback(self.prediction_copy_button, '已复制建议', '复制建议档位')

    def _export_prediction(self):
        if not self._ensure_prediction_current():
            return
        parent = filedialog.askdirectory(parent=self._prediction_window, title='选择预测保存位置')
        if not parent or not self._ensure_prediction_current():
            return
        output = Path(parent) / ('下一轮档位预测_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        try:
            output.mkdir(parents=True, exist_ok=False)
            marker = output / '导出状态.txt'
            marker.write_text('预测导出未完成。\n', encoding='utf-8')
            self.domain.export_prediction_files(output, self.prediction)
            marker.write_text('预测导出完成；建议未经硬件复测。\n', encoding='utf-8')
        except Exception as exc:
            self.prediction_message.set(f'导出失败：{exc}')
            return
        self.prediction_message.set(f'预测已保存：{output}\n建议未经硬件复测。')
