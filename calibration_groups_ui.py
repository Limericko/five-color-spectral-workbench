"""Browse the 55 recorded single-channel spectra without changing measured mixtures."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from calibration_groups import (DISPLAY_CHANNELS, GROUP_CHANNELS, calibration_groups, column_mapping, display_channels,
                                group_spectrum_filename, save_group_spectrum_csv)
from runtime_support import verify_snapshots
from spectrum_display import DISPLAY_BAND, reset_spectrum_view


class CalibrationGroupsUI:
    def _build_calibration_groups(self, parent):
        self.calibration_groups_summary = tk.StringVar()
        self.calibration_group_note = tk.StringVar()
        self.calibration_group_mode = tk.StringVar(value='按组查看 · 五路实测')
        self.calibration_group_channel = tk.StringVar()
        self.group_comparison_scale = tk.StringVar(value='原始强度')
        self.group_comparison_metrics = tk.StringVar()
        self.group_table_note = tk.StringVar()
        self._group_comparisons = None
        self._group_comparison_error = ''
        self._group_table_state = None
        self._group_compare_mode_visible = None
        self._group_state = None
        self._calibration_groups = ()
        self.calibration_group_canvas = None
        self._group_plot_state = None
        top = ttk.Frame(parent, style='Surface.TFrame')
        top.pack(fill='x')
        ttk.Label(top, textvariable=self.calibration_groups_summary, style='Section.TLabel').pack(side='left')
        self.calibrate_button = ttk.Button(top, text='重新读取标定', command=self._calibrate_async)
        self.calibrate_button.pack(side='right')
        ttk.Button(top, text='选择标定文件…', command=self._open_calibration_settings).pack(
            side='right', padx=8)
        self.group_compare_button = ttk.Button(top, text='与标准对比',
            command=self._compare_groups_async, style='Primary.TButton')
        self.group_compare_button.pack(side='right', padx=(8, 0))
        ttk.Button(top, text='选择标准…', command=self._open_group_standard_settings).pack(
            side='right', padx=(8, 0))
        explanation = ttk.Frame(parent, style='Surface.TFrame')
        explanation.pack(fill='x', pady=(7, 10))
        self.group_transfer_button = ttk.Button(explanation, text='转到十一组预测 →',
            command=self._show_group_transfer)
        self.group_transfer_button.pack(side='left', padx=(0, 12))
        self.group_numeric_check = ttk.Checkbutton(explanation,
            text='仅比较数值（忽略单位）', variable=self.allow_unit_mismatch_var,
            command=self._group_numeric_mode_changed)
        self.group_numeric_check.pack(side='right', padx=(12, 0))
        self._wrap(explanation, text='当前为待调光源原采样谱，不是换算后的建议档位。').pack(
            side='left', fill='x', expand=True)
        body = ttk.Frame(parent, style='Surface.TFrame')
        body.pack(fill='both', expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body, style='Surface.TFrame', width=round(410*self.ui_scale))
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 12))
        left.grid_propagate(False)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        table_holder = ttk.Frame(left, style='Surface.TFrame')
        table_holder.grid(row=0, column=0, sticky='nsew')
        columns = [('name', '组', 48)] + [
            (key, alias, 52) for key, alias, _, _ in DISPLAY_CHANNELS
        ] + [('status', '已测/5路', 82), ('overlap', '重合度 % ↑', 112),
             ('error', '相对误差 % ↓', 142)]
        self.calibration_group_tree = self._tree(table_holder, columns, height=11)
        for key, _, width in columns:
            self.calibration_group_tree.column(key, width=round(width*self.ui_scale),
                minwidth=round((38 if key != 'status' else 75)*self.ui_scale), stretch=False)
        self.calibration_group_tree.configure(selectmode='browse')
        self.calibration_group_tree.bind('<<TreeviewSelect>>', self._group_selection_changed)
        self._wrap(left, variable=self.group_table_note).grid(
                       row=1, column=0, sticky='ew', pady=(8, 0))
        self.group_save_button = ttk.Button(left, text='保存本组光谱 CSV…',
            command=self._save_group_spectrum, state='disabled')
        self.group_save_button.grid(row=2, column=0, sticky='ew', pady=(10, 0))
        self.group_save_note = tk.StringVar(value='选择完整组，保存五路相加后的原始光谱及档位。')
        self._wrap(left, variable=self.group_save_note).grid(
            row=3, column=0, sticky='ew', pady=(5, 0))
        right = ttk.Frame(body, style='Surface.TFrame')
        right.grid(row=0, column=1, sticky='nsew')
        modes = ttk.Frame(right, style='Surface.TFrame')
        modes.pack(fill='x')
        chooser = ttk.Combobox(modes, textvariable=self.calibration_group_mode, state='readonly',
            values=('按组查看 · 五路实测', '按通道查看 · 十一组', '与标准对比 · 五路叠加'), width=24)
        chooser.pack(side='left')
        chooser.bind('<<ComboboxSelected>>', lambda _e: self._draw_calibration_groups())
        channel_options = tuple(f'{alias} {color} / {self.domain.LED_CHANNEL[key]}'
                                for key, alias, color, _ in DISPLAY_CHANNELS)
        self.calibration_group_channel.set(channel_options[0])
        self.calibration_channel_combo = ttk.Combobox(modes, textvariable=self.calibration_group_channel,
            state='disabled', values=channel_options, width=14)
        self.calibration_channel_combo.pack(side='left', padx=(8, 0))
        self.calibration_channel_combo.bind('<<ComboboxSelected>>',
                                           lambda _e: self._draw_calibration_groups())
        self.group_compare_controls = ttk.Frame(modes, style='Surface.TFrame')
        scale = ttk.Combobox(self.group_compare_controls, textvariable=self.group_comparison_scale,
            state='readonly', values=('原始强度', '归一化谱形'), width=16)
        scale.pack(side='left')
        scale.bind('<<ComboboxSelected>>', lambda _e: self._draw_calibration_groups())
        self._wrap(right, variable=self.calibration_group_note).pack(side='bottom', fill='x', pady=(8, 0))
        self.group_metrics_label = self._wrap(right, variable=self.group_comparison_metrics)
        self.group_metrics_label.pack(side='bottom', fill='x', pady=(6, 0))
        self.group_plot_holder = ttk.Frame(right, style='Surface.TFrame')
        self.group_plot_holder.pack(fill='both', expand=True, pady=(10, 0))
        self.details_notebook.bind('<<NotebookTabChanged>>', self._group_page_selected, add='+')
        self._refresh_calibration_groups()

    def _open_calibration_settings(self):
        self._show_settings()
        self.settings_notebook.select(self.settings_calibration_page)

    def _open_group_standard_settings(self):
        self._show_settings()
        self.settings_notebook.select(0)

    def _group_numeric_mode_changed(self):
        # Shared variable's trace has already cleared results, retaining measured spectra.
        mode = '仅比较数值' if self.allow_unit_mismatch_var.get() else '核对单位'
        self._group_comparison_error = f'已切换为“{mode}”，请点击“与标准对比”。'
        self.status_text.set(self._group_comparison_error + ' 已保留标定谱。')
        self._draw_calibration_groups()

    def _fill_eleven_group_mapping(self):
        # User explicitly applies the screenshot mapping to the settings draft.
        # Cancellation leaves the current calibration and measured records alone.
        for key, _, _, _ in GROUP_CHANNELS:
            self.settings_draft['calibration_mappings'][key].set(
                ','.join(map(str, column_mapping(key))))
        self.settings_draft['common_column_levels'].set('')
        self.settings_error.set('已填入截图的逐路十一组档位。请确认每个文件的列顺序为第1–11组，'
                                '有PWM表头时仍须一致；应用前不会改变现有结果。')

    def _apply_and_calibrate(self):
        if self._busy:
            self.settings_error.set('有任务正在处理，请完成后再标定。')
            return False
        if self._apply_settings():
            return self._calibrate_async()
        return False

    def _verify_calibration_view(self, *, include_standard=True):
        try:
            verify_snapshots(self._calibration_snapshots)
            if any(Path(path).exists() for path in self._missing_calibration_paths):
                raise ValueError('此前缺失的标定文件现在已存在，请重新读取。')
        except (OSError, ValueError) as exc:
            self._invalidate_all()
            self.status_text.set(str(exc))
            return False
        if include_standard and self._group_comparisons is not None:
            try:
                verify_snapshots((self._group_comparisons.target.input_file,))
            except (OSError, ValueError) as exc:
                self._invalidate_target()
                self._group_comparison_error = '标准文件已改变，请点击“与标准对比”重新读取。'
                self.status_text.set(str(exc))
                return False
        return True

    def _group_page_selected(self, _event=None):
        if self.details_notebook.select() == str(self.detail_pages['calibration_groups']):
            self._verify_calibration_view()
            self._draw_calibration_groups()

    def _refresh_calibration_groups(self):
        if not hasattr(self, 'calibration_group_tree'):
            return
        state = (self.calibration, self.calibration_errors)
        if self._group_state is not None and all(a is b for a, b in zip(state, self._group_state)):
            self._draw_calibration_groups()
            return
        self._group_state = state
        self._group_table_state = None
        self._calibration_groups = calibration_groups(*state)
        previous = self.calibration_group_tree.selection()
        self.calibration_group_tree.delete(*self.calibration_group_tree.get_children())
        for group in self._calibration_groups:
            self.calibration_group_tree.insert('', 'end', iid=str(group.number), values=(
                str(group.number), *(item.level for item in display_channels(group.samples)),
                '5/5 齐全' if group.complete else f'{group.count}/5 缺测'))
        selected = previous[0] if previous else '1'
        self.calibration_group_tree.selection_set(selected)
        self.calibration_group_tree.focus(selected)
        completed = sum(group.complete for group in self._calibration_groups)
        count = sum(group.count for group in self._calibration_groups)
        flagged = [alias for key, alias, _, _ in DISPLAY_CHANNELS
                   if getattr(self.calibration.get(key), 'response_error', '')]
        self.calibration_groups_summary.set(f'完整组 {completed}/11  ·  实测谱 {count}/55'
            + (' · ' + '/'.join(flagged) + '反查异常' if flagged else ''))
        if hasattr(self, 'calibration_groups_button'):
            self.calibration_groups_button.configure(text=f'标定数据 {completed}/11…')
        self._draw_calibration_groups()

    def _group_selection_changed(self, _event=None):
        self._draw_calibration_groups()

    def _refresh_group_save_control(self):
        if not hasattr(self, 'group_save_button'):
            return
        selected = self.calibration_group_tree.selection()
        group = next((g for g in self._calibration_groups if selected and
                      str(g.number) == selected[0]), None)
        self.group_save_button.configure(
            text=f'保存第 {group.number} 组光谱 CSV…' if group else '保存本组光谱 CSV…')
        self.group_save_button.state(
            ['!disabled'] if group and group.complete and not self._busy else ['disabled'])

    def _save_group_spectrum(self):
        if self._busy or not self._verify_calibration_view(include_standard=False):
            return False
        selected = self.calibration_group_tree.selection()
        group = next((g for g in self._calibration_groups if selected and
                      str(g.number) == selected[0]), None)
        if group is None or not group.complete:
            self.group_save_note.set('请先完成本组五路标定，再保存光谱。')
            return False
        # Capture before opening the modal dialog, not from a normalized plot.
        numeric = self.allow_unit_mismatch_var.get()
        units = {s.spectrum.unit for s in group.samples}
        if not numeric and (len(units) != 1 or '' in units):
            self.group_save_note.set('五路单位不同或未知：请勾选“仅比较数值”后保存。')
            return False
        revision = self._theory_revision
        protected = [self.target_path.get(), self.combined_path.get(), self.measured_path.get(),
                     *self.calibration_paths.values()]
        path = filedialog.asksaveasfilename(
            parent=self.detail_window, title=f'保存第{group.number}组叠加光谱',
            initialfile=group_spectrum_filename(group), defaultextension='.csv',
            filetypes=[('光谱 CSV', '*.csv')])
        if not path:
            return False
        if revision != self._theory_revision or not self._verify_calibration_view(include_standard=False):
            self.group_save_note.set('保存期间输入已改变，请重新选择组后保存。')
            return False
        try:
            output = save_group_spectrum_csv(self.domain, group, path,
                allow_unit_mismatch=numeric, protected_paths=protected)
        except (OSError, ValueError) as exc:
            self.group_save_note.set(f'保存失败：{exc}')
            messagebox.showerror('本组光谱保存失败', str(exc), parent=self.detail_window)
            return False
        self.group_save_note.set(f'已保存第{group.number}组：{output.name}')
        self.status_text.set(f'已保存第{group.number}组原始叠加光谱及五路档位：{output}')
        return output

    def _ensure_calibration_plot(self):
        if self.calibration_group_canvas is not None:
            return
        # Lazy creation: do not add a third initialized figure to startup.
        from matplotlib.figure import Figure
        from plot_presenter import WorkbenchCanvas
        figure = self.calibration_group_figure = Figure(figsize=(6, 4), dpi=100, constrained_layout=True)
        self.calibration_group_axis = figure.add_subplot(111)
        self.calibration_group_lines = [self.calibration_group_axis.plot([], [], lw=1.5)[0]
                                        for _ in range(11)]
        self.calibration_group_placeholder = self.calibration_group_axis.text(
            .5, .5, '', transform=self.calibration_group_axis.transAxes,
            ha='center', va='center', linespacing=1.7, fontsize=10)
        controls = ttk.Frame(self.group_plot_holder, style='Surface.TFrame')
        controls.pack(side='bottom', fill='x')
        self.calibration_group_canvas = WorkbenchCanvas(figure, master=self.group_plot_holder)
        self.calibration_group_canvas.get_tk_widget().pack(fill='both', expand=True)
        self.calibration_group_toolbar = self._toolbar(controls, self.calibration_group_canvas)

    def _draw_calibration_groups(self):
        if not hasattr(self, 'calibration_group_tree'):
            return
        self._refresh_group_save_control()
        selected = self.calibration_group_tree.selection()
        if not selected or not self._calibration_groups:
            return
        mode = self.calibration_group_mode.get()
        by_channel = mode.startswith('按通道')
        comparing = mode.startswith('与标准')
        self._update_group_comparison_table(comparing)
        if self._group_compare_mode_visible != comparing:
            self._group_compare_mode_visible = comparing
            if comparing:
                self.group_compare_controls.pack(side='left', padx=(8, 0))
                self.group_metrics_label.pack(side='bottom', fill='x', pady=(6, 0),
                                              before=self.group_plot_holder)
                self.calibration_channel_combo.pack_forget()
            else:
                self.group_compare_controls.pack_forget()
                self.group_metrics_label.pack_forget()
                self.calibration_channel_combo.pack(side='left', padx=(8, 0))
        self.calibration_channel_combo.configure(state='readonly' if by_channel else 'disabled')
        index = int(selected[0])-1
        if comparing:
            self._draw_group_comparison(index)
            return
        channel = self.calibration_group_channel.get().split()[0]
        key = next(key for key, alias, _, _ in GROUP_CHANNELS if alias == channel)
        if by_channel:
            samples = [next(item for item in g.samples if item.key == key) for g in self._calibration_groups]
            title = f'{channel} / {self.domain.LED_CHANNEL[key]} · 十一组单路实测'
            missing = [f'第{n+1}组：{item.status}' for n,item in enumerate(samples) if item.spectrum is None]
            first = next((item for item in samples if item.spectrum is not None), None)
            source = (Path(first.spectrum.input_file.path).name
                      if first and first.spectrum.input_file else '无来源文件')
            notes = [f'来源：{source}；按各组实际PWM对应原测量列'] + missing
        else:
            samples = display_channels(self._calibration_groups[index].samples)
            title = f'第 {index+1} 组 · 五路单色实测（非混光）'
            notes = [f'{item.alias} PWM {item.level}：{item.status}' for item in samples]
        units = {item.spectrum.unit for item in samples if item.spectrum is not None}
        units_conflict = len(units) > 1
        available = [item for item in samples if item.spectrum is not None]
        note = ('单位不一致，暂不叠加；请核对各文件单位。' if units_conflict else
                '原始强度；单位未知，仅展示记录。' if units == {''} else '原始强度，未归一化。')
        note += '  ' + '；'.join(notes)
        alerts = list(dict.fromkeys(f'{s.alias}：{s.warning}' for s in samples if s.warning))
        if alerts:
            note += '\n注意：实测谱保留；' + '；'.join(alerts)
        self.calibration_group_note.set(note)
        visible = self.details_notebook.select() == str(self.detail_pages['calibration_groups'])
        if not visible and self.calibration_group_canvas is None:
            return
        self._ensure_calibration_plot()
        state = (id(self.calibration), id(self.calibration_errors),
                 mode, key if by_channel else index, self.theme)
        if self._group_plot_state == state:
            return
        preserve = self._group_plot_state is not None and self._group_plot_state[:-1] == state[:-1]
        axis = self.calibration_group_axis
        limits = (axis.get_xlim(), axis.get_ylim())
        self._style_axes(axis)
        self.calibration_group_placeholder.set_color(self.colors['muted'])
        from matplotlib import colormaps
        palette = colormaps['tab20']
        handles = []
        for n, line in enumerate(self.calibration_group_lines):
            sample = samples[n] if n < len(samples) else None
            show = sample is not None and sample.spectrum is not None and not units_conflict
            line.set_visible(show)
            if not show:
                line.set_data([], [])
                continue
            spectrum = sample.spectrum
            line.set_data(spectrum.wavelengths, spectrum.intensities)
            line.set_color(palette((n*2) % 20) if by_channel else
                           self.channel_colors[self.theme][sample.key])
            line.set_linestyle('--' if by_channel and n == 10 else '-')
            line.set_linewidth(1.5)
            line.set_label(f'第{n+1}组 · {sample.level}' if by_channel else
                           f'{sample.alias} {self.domain.LED_CHANNEL[sample.key]} · {sample.level}')
            handles.append(line)
        if axis.get_legend() is not None:
            axis.get_legend().remove()
        if handles:
            legend = axis.legend(handles=handles, frameon=False, ncol=3 if by_channel else 2,
                                 fontsize=8, loc='lower left', bbox_to_anchor=(0, 1.02))
            for text in legend.get_texts():
                text.set_color(self.colors['text'])
            axis.relim(visible_only=True)
            axis.autoscale(enable=True)
            axis.margins(y=.15)
            reset_spectrum_view(axis)
        else:
            axis.set(xlim=DISPLAY_BAND, ylim=(0, 1))
            reset_spectrum_view(axis)
        self.calibration_group_figure.suptitle(title, fontsize=10, color=self.colors['text'])
        axis.set_xlabel('波长 / nm', fontsize=9)
        axis.set_ylabel(next(iter(units)) if len(units) == 1 and '' not in units else '强度', fontsize=9)
        self.calibration_group_placeholder.set_visible(not handles)
        self.calibration_group_placeholder.set_text(
            '各路单位不一致，暂不叠加\n请检查原始文件的测量量和单位' if units_conflict else
            '暂无该组完整实测谱\n选择标定文件后“应用并标定”')
        if preserve:
            axis.set_xlim(limits[0])
            axis.set_ylim(limits[1])
        else:
            self.calibration_group_toolbar.update()
        self._group_plot_state = state
        self.calibration_group_canvas.invalidate_layout()
        self.calibration_group_canvas.draw_idle()

    def _update_group_comparison_table(self, comparing):
        shape = self.group_comparison_scale.get() == '归一化谱形'
        state = (id(self.calibration), id(self.calibration_errors), comparing,
                 id(self._group_comparisons), shape)
        if self._group_table_state == state:
            return
        self._group_table_state = state
        columns = ('name', 'overlap', 'error', 'status') if comparing else (
            'name', *(key for key, _, _, _ in DISPLAY_CHANNELS), 'status')
        self.calibration_group_tree.configure(displaycolumns=columns)
        numeric = bool(self._group_comparisons and self._group_comparisons.numeric_only)
        self.calibration_group_tree.heading('overlap', text='数值重合 % ↑' if comparing and numeric else '重合度 % ↑')
        scores = self._group_comparisons.groups if self._group_comparisons else ()
        for group in self._calibration_groups:
            score = next((s for s in scores if s.number == group.number), None)
            available = score is not None and not score.reason
            overlap = (score.shape_overlap_percent if shape else score.overlap_percent) if available else None
            metrics = (score.shape_metrics if shape else score.metrics) if available else None
            self.calibration_group_tree.item(str(group.number), values=(
                str(group.number), *(s.level for s in display_channels(group.samples)),
                ('5/5 齐全' if not comparing or score is None or available else '不可比较')
                if group.complete else f'{group.count}/5 缺测',
                f'{overlap:.2f}' if overlap is not None else '—',
                f'{metrics.relative_rmse_percent:.2f}' if metrics else '—'))
        if comparing:
            valid = [s for s in scores if not s.reason]
            best = max(valid, key=lambda s: s.shape_overlap_percent if shape else s.overlap_percent) if valid else None
            self.group_table_note.set(
                (('当前数值最接近：第' if numeric else '当前模式最接近：第') +
                 str(best.number) + '组\n' if best else '') +
                '面积重合度 = ∫min / ∫max ×100%\n'
                '相对误差 = RMSE / 标准均值 ×100%\n'
                '所有可比组使用同一公共波段；重合度越高越接近，无合格阈值。')
        else:
            self.group_table_note.set('R=LED1 红　A=LED2 橙　G=LED3 绿\n'
                'B=LED4 蓝　UV=LED5 紫\n表内数字为该组要求的档位；“已测”计数来自完整实测谱。')

    def _draw_group_comparison(self, index):
        group = self._calibration_groups[index]
        batch = self._group_comparisons
        score = batch.groups[index] if batch else None
        numeric = bool(batch and batch.numeric_only)
        shape = self.group_comparison_scale.get() == '归一化谱形'
        message = self._group_comparison_error or (
            score.reason if score else '点击“与标准对比”，读取标准并比较各组。\n无需先计算配比。')
        available = score is not None and not message
        samples = display_channels(group.samples)
        levels = '  '.join(f'{s.alias}={s.level}' for s in samples)
        warnings = '；'.join(f'{s.alias}反查异常，需核对/复测' for s in samples if s.warning)
        if numeric:
            units = {s.spectrum.unit for s in samples if s.spectrum is not None}
            source_units = (next(iter(units)) or '未知') if len(units) == 1 else '、'.join(
                f'{s.alias}:{s.spectrum.unit or "未知"}' for s in samples if s.spectrum is not None)
            meaning = f'仅比较数值，未换算单位。原单位：标准 {batch.target.unit or "未知"}；五路 {source_units}。'
        else:
            meaning = '五路单路谱相加估计，非混光实测；需相同测量条件，最终请混光复测。'
        self.calibration_group_note.set(levels + '\n' + meaning
            + ('\n注意：' + warnings + '；当前按原测量值比较，未修正。' if warnings else ''))
        if available:
            metrics = score.shape_metrics if shape else score.metrics
            overlap = score.shape_overlap_percent if shape else score.overlap_percent
            mode_note = ('两谱各自峰值归一化，仅比较谱形。' if shape else
                         '保留原始数值，未做单位换算。' if numeric else '保留原始强度，含亮度差异。')
            source = Path(batch.target.input_file.path).name if batch.target.input_file else batch.target.name
            self.group_comparison_metrics.set(
                f'{"数值面积重合度" if numeric else "面积重合度"} {overlap:.2f}%  ·  相对误差 {metrics.relative_rmse_percent:.2f}%\n'
                f'{score.wavelengths[0]:g}–{score.wavelengths[-1]:g} nm · {mode_note}\n标准：{source}')
        else:
            self.group_comparison_metrics.set(message.replace('\n', ' '))
        visible = self.details_notebook.select() == str(self.detail_pages['calibration_groups'])
        if not visible and self.calibration_group_canvas is None:
            return
        self._ensure_calibration_plot()
        state = (id(batch), id(self.calibration), 'compare', index, shape, message, self.theme)
        if self._group_plot_state == state:
            return
        preserve = self._group_plot_state is not None and self._group_plot_state[:-1] == state[:-1]
        axis = self.calibration_group_axis
        limits = axis.get_xlim(), axis.get_ylim()
        self._style_axes(axis)
        handles = []
        for n, line in enumerate(self.calibration_group_lines):
            show = available and n < 2
            line.set_visible(show)
            if not show:
                line.set_data([], [])
                continue
            values = ((score.normalized_reference, score.normalized_estimated) if shape else
                      (score.reference, score.estimated))
            line.set_data(score.wavelengths, values[n])
            line.set_color(self.colors['target' if n == 0 else 'model'])
            line.set_linestyle('-' if n == 0 else '--')
            line.set_linewidth(2)
            line.set_label('标准光谱' if n == 0 else
                           f'第{group.number}组 · 五路{"数值叠加" if numeric else "叠加估计"}')
            handles.append(line)
        if axis.get_legend() is not None:
            axis.get_legend().remove()
        if handles:
            legend = axis.legend(handles=handles, frameon=False, fontsize=9, ncol=2,
                                 loc='lower left', bbox_to_anchor=(0, 1.02))
            for text in legend.get_texts():
                text.set_color(self.colors['text'])
            axis.relim(visible_only=True)
            axis.autoscale(enable=True)
            axis.margins(y=.12)
            reset_spectrum_view(axis)
        else:
            axis.set(xlim=DISPLAY_BAND, ylim=(0, 1))
            reset_spectrum_view(axis)
        self.calibration_group_figure.suptitle(
            f'第 {group.number} 组与标准 · ' + ('仅数值 · ' if numeric else '') +
            ('归一化谱形' if shape else '原始数值' if numeric else '原始强度'),
            fontsize=10, color=self.colors['text'])
        axis.set_xlabel('波长 / nm', fontsize=9)
        axis.set_ylabel('相对值 / 峰值=1' if shape else '原始数值（未换算）' if numeric else
                        batch.target.unit if batch else '强度', fontsize=9)
        self.calibration_group_placeholder.set_color(self.colors['muted'])
        self.calibration_group_placeholder.set_visible(not handles)
        self.calibration_group_placeholder.set_text(
            '暂无可用对比结果\n请查看图下说明' if not available else '')
        if preserve:
            axis.set_xlim(limits[0])
            axis.set_ylim(limits[1])
        else:
            self.calibration_group_toolbar.update()
        self._group_plot_state = state
        self.calibration_group_canvas.invalidate_layout()
        self.calibration_group_canvas.draw_idle()
