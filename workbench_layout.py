"""Task-first native layout: the graph expands; primary actions never scroll."""
import tkinter as tk
from tkinter import ttk
from desktop_experience import DesktopExperience


class WorkbenchLayout(DesktopExperience):
    def _build_ui(self):
        self.root.bind_class('TButton', '<Enter>', self._button_pointer, add='+')
        self.root.bind_class('TButton', '<Leave>', lambda e: e.widget.configure(cursor=''), add='+')
        self.root.bind_class('TButton', '<Return>', self._activate_button, add='+')
        # Retain a stable workspace while the native window border is moving.
        # Commit one child layout after the latest size has settled.
        self.workspace = ttk.Frame(self.root)
        self.workspace.place(x=0, y=0, width=self._initial_size[0], height=self._initial_size[1])
        self.workspace.columnconfigure(0, weight=1)
        self.workspace.rowconfigure(2, weight=1)
        header = ttk.Frame(self.workspace, padding=(16, 4))
        header.grid(row=0, column=0, sticky='ew')
        header.columnconfigure(2, weight=1)
        ttk.Label(header, text='五色光源', style='Title.TLabel').grid(row=0, column=0)
        self.header_context = ttk.Label(header, text='配比与实测验证', style='Context.TLabel')
        self.header_context.grid(row=0, column=1, padx=(14, 12))
        self.context_text = tk.StringVar()
        ttk.Label(header, textvariable=self.context_text, style='Context.TLabel',
                  anchor='e', width=20).grid(row=0, column=2, sticky='ew', padx=10)
        self.settings_button = ttk.Button(header, text='数据与标定…', command=self._show_settings)
        self.settings_button.grid(row=0, column=3, padx=(4, 6))
        self.transfer_entry_button = ttk.Button(header, text='生产工作台…',
            style='Primary.TButton', command=self._show_group_transfer)
        self.transfer_entry_button.grid(row=0, column=4, padx=(0, 6))
        self.theme_button = ttk.Button(header, text='外观：浅色' if self.theme == 'light' else '外观：深色',
                                       command=self._toggle_theme)
        self.theme_button.grid(row=0, column=5, padx=(0, 6))
        self.more_button = ttk.Menubutton(header, text='更多 ▾')
        self.more_button.grid(row=0, column=6)
        self.more_menu = tk.Menu(self.more_button, tearoff=False)
        for label, command in (
            ('完整评价与色度', lambda: self._show_details('metrics')),
            ('原始五色光谱', lambda: self._show_details('sources')),
            ('诊断信息', self._show_diagnostics),
            ('使用说明  F1', self._show_help)):
            self.more_menu.add_command(label=label, command=command)
        self.more_button.configure(menu=self.more_menu)
        self.more_menu.add_command(label='导出与会话恢复…', command=self._show_session_center)
        status = ttk.Frame(self.workspace, padding=(16, 0, 16, 6))
        status.grid(row=1, column=0, sticky='ew')
        status.columnconfigure(0, weight=1)
        self.notice_label = ttk.Label(status, textvariable=self.notice_text,
                                      style='Notice.TLabel', width=1, anchor='w')
        self.notice_label.grid(row=0, column=0, sticky='ew')
        self.notice_detail_button = ttk.Button(status, text='原因与详情', style='Compact.TButton',
                                               command=self._show_diagnostics)
        self.notice_detail_button.grid(row=0, column=1, padx=(8, 0))
        self.calibration_groups_button = ttk.Button(status, text='标定数据 0/11…',
            style='Compact.TButton', command=lambda: self._show_details('calibration_groups'))
        self.calibration_groups_button.grid(row=0, column=2, padx=(8, 0))
        self.session_button = ttk.Button(status, text='导出与恢复…', style='Compact.TButton',
                                         command=self._show_session_center)
        self.session_button.grid(row=0, column=3, padx=(8, 0))

        self.main_panes = tk.PanedWindow(self.workspace, orient='horizontal', bd=0,
            bg=self.colors['bg'], sashwidth=10, sashrelief='flat', opaqueresize=False,
            handlesize=6, showhandle=True)
        self.main_panes.grid(row=2, column=0, sticky='nsew', padx=14)
        self.left_holder = ttk.Frame(self.main_panes, style='Panel.TFrame',
                                     width=round(self._saved_sidebar*self.ui_scale))
        self.left_holder.pack_propagate(False)
        self.plot_panel = ttk.Frame(self.main_panes, style='Panel.TFrame', padding=(10, 6, 10, 5))
        self.main_panes.add(self.left_holder, minsize=round(260*self.ui_scale), stretch='never',
                            width=round(self._saved_sidebar*self.ui_scale))
        self.main_panes.add(self.plot_panel, minsize=round(380*self.ui_scale), stretch='always')
        # Pack the action area FIRST so insufficient height clips scrollable content, not actions.
        actions = ttk.Frame(self.left_holder, style='Surface.TFrame', padding=(10, 7))
        actions.pack(side='bottom', fill='x')
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.validate_button = ttk.Button(actions, text='验证本次测量', width=12,
            style='Primary.TButton', command=self._validate_async)
        self.validate_button.grid(row=0, column=0, sticky='ew', padx=(0, 6))
        self.predict_button = ttk.Button(actions, text='预测下一轮…', width=11, command=self._show_prediction)
        self.predict_button.grid(row=0, column=1, sticky='ew')
        self.action_hint = tk.StringVar()
        ttk.Label(actions, textvariable=self.action_hint, width=1,
                  style='Muted.TLabel').grid(row=1, column=0, columnspan=2, sticky='ew', pady=(4, 0))
        self.controls, self.controls_canvas = self._scroll_surface(self.left_holder)
        self.controls.configure(padding=(12, 8))
        self._build_channel_controls(self.controls)
        self._bind_local_wheel(self.controls, self.controls_canvas)

        self.plot_panel.columnconfigure(0, weight=1)
        self.plot_panel.rowconfigure(2, weight=1)
        self._build_summary_metrics(self.plot_panel)
        plot_header = ttk.Frame(self.plot_panel, style='Surface.TFrame')
        plot_header.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        plot_header.columnconfigure(0, weight=1)
        self.plot_heading = ttk.Label(plot_header, text='光谱对比', style='Section.TLabel')
        self.plot_heading.grid(row=0, column=0, sticky='w')
        self.show_theory_check = ttk.Checkbutton(plot_header, text='理论重建',
            variable=self.show_theory_var, cursor='hand2')
        self.show_theory_check.grid(row=0, column=1, padx=(6, 10))
        self.show_residual_check = ttk.Checkbutton(plot_header, text='差值图',
            variable=self.show_residual_var, cursor='hand2')
        self.show_residual_check.grid(row=0, column=2, padx=(0, 10))
        self.focus_plot_button = ttk.Button(plot_header, text='专注看图',
            style='Compact.TButton', width=10, command=self._toggle_focus_plot)
        self.focus_plot_button.grid(row=0, column=3)
        holder = ttk.Frame(self.plot_panel, style='Surface.TFrame')
        holder.grid(row=2, column=0, sticky='nsew')
        self._build_plot(holder)
        links = ttk.Frame(self.plot_panel, style='Surface.TFrame')
        links.grid(row=3, column=0, sticky='ew', pady=(3, 0))
        links.columnconfigure(0, weight=1)
        self.comparison_caption = tk.StringVar()
        ttk.Label(links, textvariable=self.comparison_caption, style='Muted.TLabel',
                  width=1).grid(row=0, column=0, sticky='ew')

        footer = ttk.Frame(self.workspace, padding=(16, 6, 16, 7))
        footer.grid(row=3, column=0, sticky='ew')
        footer.columnconfigure(0, weight=1)
        self.feedback_label = ttk.Label(footer, textvariable=self.status_text,
            style='Context.TLabel', width=1, anchor='w')
        self.feedback_label.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.progress_slot = ttk.Frame(footer, width=70, height=18)
        self.progress_slot.grid(row=0, column=1, padx=(0, 8))
        self.progress_slot.grid_propagate(False)
        self.activity_bar = ttk.Progressbar(self.progress_slot, mode='indeterminate', length=70)
        self.open_report_button = ttk.Button(footer, text='打开上次报告', style='FeedbackAction.TButton',
            command=lambda: self._open_export(True), state='disabled')
        self.open_report_button.grid(row=0, column=2, padx=4)
        self.open_folder_button = ttk.Button(footer, text='打开上次目录', style='FeedbackAction.TButton',
            command=self._open_export, state='disabled')
        self.open_folder_button.grid(row=0, column=3)
        self.open_report_button.grid_remove()
        self.open_folder_button.grid_remove()
        self.export_hint = tk.StringVar()
        ttk.Label(footer, textvariable=self.export_hint, style='Context.TLabel',
            width=1).grid(row=1, column=0, columnspan=2, sticky='ew', pady=(5, 0))
        self.export_button = ttk.Button(footer, text='导出数据…', width=10, command=self._export)
        self.export_button.grid(row=1, column=2, pady=(5, 0), padx=(4, 8))
        self.report_button = ttk.Button(footer, text='导出报告 PDF', width=13,
            style='Primary.TButton', command=self._export_report)
        self.report_button.grid(row=1, column=3, pady=(5, 0))
        self._build_details()
        self.show_theory_var.trace_add('write', self._on_theory_visibility_changed)
        self.show_residual_var.trace_add('write', self._on_residual_visibility_changed)
        self.root.bind('<Control-o>', lambda _e: self._show_settings())
        self.root.bind('<Control-Return>', lambda _e: self._validate_async())
        self.root.bind('<F1>', lambda _e: self._show_help())
        self.root.bind('<Control-g>', lambda _e: self._show_group_transfer())
        self.root.bind('<F11>', lambda _e: self._toggle_focus_plot())
        self.root.bind('<Configure>', self._on_window_size, add='+')
        self.root.bind('<Map>', self._mapped_experience, add='+')
        self.main_panes.bind('<ButtonRelease-1>', self._remember_sash, add='+')
        self.main_panes.bind('<Map>', lambda _e: self._later('sash', 30, self._restore_sash), add='+')
        self._later('sash', 30, self._restore_sash)
        for variable in (self.combined_path, self.target_path, self.measured_path):
            variable.trace_add('write', lambda *_: self._refresh_file_labels())
        self._refresh_file_labels()

    def _build_channel_controls(self, parent):
        heading = ttk.Frame(parent, style='Surface.TFrame')
        heading.pack(fill='x')
        ttk.Label(heading, text='本次测量', style='Section.TLabel').pack(side='left')
        self.solve_button = ttk.Button(heading, text='计算配比', width=9,
            style='Compact.TButton', command=self._solve_async)
        self.solve_button.pack(side='right')
        self.measured_name = tk.StringVar()
        self.measured_label = ttk.Label(parent, textvariable=self.measured_name,
            style='Muted.TLabel', width=1)
        self.measured_label.pack(fill='x', pady=(10, 6))
        files = ttk.Frame(parent, style='Surface.TFrame')
        files.pack(fill='x')
        self.browse_measured_button = ttk.Button(files, text='选择实测…', command=self._browse_measured)
        self.browse_measured_button.pack(side='left')
        ttk.Button(files, text='预览 / 选列…', command=lambda: self._preview_file(
            self.measured_path, self.measured_column_var, '实测光谱')).pack(side='right')
        options = ttk.Frame(parent, style='Surface.TFrame')
        options.pack(fill='x', pady=(7, 0))
        ttk.Label(options, text='强度列', style='Muted.TLabel').pack(side='left')
        self.measured_column_entry = ttk.Entry(options, textvariable=self.measured_column_var, width=4)
        self.measured_column_entry.pack(side='left', padx=7)
        ttk.Label(options, text='单列可留空', style='Muted.TLabel').pack(side='left')
        ttk.Separator(parent).pack(fill='x', pady=(9, 8))
        ttk.Label(parent, text='实际档位 · 本次采集', style='Section.TLabel').pack(anchor='w')
        grid = ttk.Frame(parent, style='Surface.TFrame')
        grid.pack(fill='x', pady=(5, 0))
        grid.columnconfigure(1, weight=1)
        specs = [spec for _, spec in self.display_specs]
        for row, spec in enumerate(specs):
            label = ttk.Frame(grid, style='Surface.TFrame')
            label.grid(row=row, column=0, sticky='w', padx=(0, 12))
            ttk.Label(label, text='●', style=f'{spec.key}.TLabel', font=('Segoe UI', 7)).pack(side='left')
            ttk.Label(label, text=f'{self.domain.LED_CHANNEL[spec.key]} {spec.display_name[0]}').pack(
                side='left', padx=5)
            entry = ttk.Entry(grid, textvariable=self.actual_level_vars[spec.key], width=7,
                justify='right', font=('Consolas', 11))
            entry.grid(row=row, column=1, sticky='ew', pady=1)
            entry.bind('<Return>', lambda _e: self._validate_async())
            entry.bind('<FocusIn>', lambda _e, k=spec.key: self._show_input_hint(k))
            self.actual_level_entries[spec.key] = entry
            self.actual_error_vars[spec.key] = tk.StringVar()
            self.actual_level_vars[spec.key].trace_add('write', lambda *_, k=spec.key: self._on_actual_edit(k))
        self.channel_grid = grid
        self.input_help_frame = ttk.Frame(parent, style='Surface.TFrame')
        self.input_help_frame.pack(fill='x', pady=(3, 0))
        self.actual_error_label = ttk.Label(self.input_help_frame, textvariable=self.actual_input_message,
            style='Error.TLabel', width=1)
        self.actual_error_label.pack(fill='x')
        self.input_help_label = ttk.Label(self.input_help_frame,
            text='0–4095 · 空白未记录', style='Muted.TLabel')
        self.input_help_label.pack(anchor='w', pady=(0, 5))
        self.theory_details_button = ttk.Button(parent, text='▸ 理论配比与标定详情',
            style='Compact.TButton', command=self._toggle_theory_details)
        self.theory_details_button.pack(fill='x', pady=(3, 0))
        self.theory_panel = ttk.Frame(parent, style='Surface.TFrame')
        for col, title in enumerate(('通道', '目标峰值', '目标档位')):
            ttk.Label(self.theory_panel, text=title, style='Muted.TLabel').grid(row=0, column=col, sticky='e')
        self.theory_panel.columnconfigure(1, weight=1)
        for row, spec in enumerate(specs, 1):
            self.target_peak_vars[spec.key] = tk.StringVar(value='—')
            self.target_pwm_vars[spec.key] = tk.StringVar(value='未计算')
            self.target_pwm_action_vars[spec.key] = tk.StringVar(value='未计算')
            self.channel_status_vars[spec.key] = tk.StringVar()
            self.target_pwm_vars[spec.key].trace_add('write', lambda *_, k=spec.key: self._sync_pwm_action(k))
            ttk.Label(self.theory_panel, text=self.domain.LED_CHANNEL[spec.key],
                style='Muted.TLabel').grid(row=row, column=0, sticky='w')
            ttk.Label(self.theory_panel, textvariable=self.target_peak_vars[spec.key],
                style='Number.TLabel').grid(row=row, column=1, sticky='e', padx=6)
            button = ttk.Button(self.theory_panel, textvariable=self.target_pwm_action_vars[spec.key],
                style='Detail.TButton', command=lambda k=spec.key: self._show_channel(k))
            button.grid(row=row, column=2, sticky='e', pady=2)
            self.target_pwm_buttons[spec.key] = button
        self._wrap(self.theory_panel, variable=self.peak_unit_text).grid(
            row=6, column=0, columnspan=3, sticky='ew', pady=4)
        ttk.Button(self.theory_panel, text='系数、峰位与标定详情…', style='Compact.TButton',
            command=lambda: self._show_details('channels')).grid(row=7, column=0, columnspan=3, sticky='ew')

    def _build_summary_metrics(self, parent):
        frame = ttk.Frame(parent, style='Surface.TFrame')
        frame.grid(row=0, column=0, sticky='ew')
        for index, (key, title) in enumerate((
                ('relative', '相对 RMSE ↓'), ('correlation', '相关系数 → 1'), ('integral', '积分偏差 → 0'))):
            frame.columnconfigure(index, weight=1, uniform='metric')
            ttk.Label(frame, text=title, style='Muted.TLabel').grid(
                row=0, column=index, sticky='w', padx=5)
            ttk.Label(frame, textvariable=self.summary_metric_vars['actual', key],
                style='HeroMetric.TLabel').grid(row=1, column=index, sticky='w', padx=5, pady=(1, 3))
