"""Independent group-transfer workspace; suggestions never become actual records."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from calibration_groups import DISPLAY_CHANNELS, GROUP_CHANNELS, display_channels
import group_transfer as transfer
from runtime_support import verify_snapshots
import group_optimization as tuning
from group_tuning_ui import GroupTuningUI
from spectrum_display import DISPLAY_BAND, reset_spectrum_view
from production_ui import ProductionUI
from production_workflow import group_records, current_measurement, group_status, job_label
from custom_groups import get_group, group_ids, display_number, comparison_mode, apply_layout, layout_for


_STANDARD_ANCHOR_TEXT = '标准第3组：' + ' / '.join(
    f'{alias}{levels[2]}' for _, alias, _, levels in DISPLAY_CHANNELS)


class GroupTransferUI(ProductionUI, GroupTuningUI):
    def _initialize_group_transfer(self):
        self._initialize_production()
        self.transfer_window = None
        self.transfer_batch = None
        self.transfer_batches = []
        self.transfer_records = []
        self._transfer_revision = 0
        self._transfer_calibration_token = None
        self._transfer_selected = None
        self._transfer_drafts = {}
        self._transfer_batch_drafts = {}
        self._transfer_active_batch = None
        self._transfer_resumed_batch_id = None
        self._transfer_loading_baseline = False
        self._transfer_historical = False
        self._transfer_loading_draft = False
        self._transfer_measurement_revision = 0
        self._transfer_exported_counts = (0, 0)
        self.root.protocol('WM_DELETE_WINDOW', self._close_with_transfer_records)
        self.transfer_standard_path = tk.StringVar()
        self.transfer_standard_column = tk.StringVar()
        self.transfer_anchor_path = tk.StringVar()
        self.transfer_anchor_column = tk.StringVar()
        self.transfer_anchor_levels = {key: tk.StringVar() for key, _, _, _ in GROUP_CHANNELS}
        self.transfer_mode = tk.StringVar(value=transfer.MATLAB_MODE)
        self.transfer_alignment_sample = tk.StringVar(value='299')
        self.transfer_method = tk.StringVar(value=tuning.FIXED_A)
        self.transfer_method_description = tk.StringVar()
        self.transfer_output_targets = tk.StringVar(value=tuning.DEFAULT_TARGETS)
        self.transfer_allow_low = tk.BooleanVar(value=False)
        self.transfer_minimum_overlap = tk.StringVar(value='90')
        self.transfer_assumption_text = tk.StringVar()
        self.transfer_confirm = tk.BooleanVar(value=False)
        self.transfer_status = tk.StringVar(value='尚未建立第3组匹配基准。')
        self.transfer_anchor_info = tk.StringVar(value=_STANDARD_ANCHOR_TEXT)
        self.transfer_detail = tk.StringVar()
        self.transfer_measurement_info = tk.StringVar()
        self.transfer_measurement_path = tk.StringVar()
        self.transfer_measurement_column = tk.StringVar()
        self.transfer_actual_levels = {key: tk.StringVar() for key, _, _, _ in GROUP_CHANNELS}
        self.transfer_record_choice = tk.StringVar(value='最新已保存记录')
        self.transfer_mode_summary = tk.StringVar()
        for variable in (self.transfer_standard_path, self.transfer_standard_column,
                         self.transfer_anchor_path, self.transfer_anchor_column, self.transfer_mode,
                         self.transfer_alignment_sample,
                         self.transfer_method,self.transfer_output_targets,self.transfer_allow_low,
                         self.transfer_minimum_overlap,
                         *self.transfer_anchor_levels.values()):
            variable.trace_add('write', self._transfer_anchor_edited)
        for variable in (self.transfer_mode, self.transfer_alignment_sample,self.transfer_method):
            variable.trace_add('write', self._refresh_transfer_mode_summary)
        self.transfer_anchor_levels['orange'].trace_add('write', self._refresh_transfer_mode_summary)
        self._refresh_transfer_mode_summary()
        for variable in (self.transfer_measurement_path, self.transfer_measurement_column,
                         *self.transfer_actual_levels.values()):
            variable.trace_add('write', self._transfer_save_draft)
        self.transfer_record_choice.trace_add('write', lambda *_: self._draw_transfer())
        self.transfer_confirm.trace_add('write', self._transfer_confirmation_changed)

    def _transfer_confirmation_changed(self, *_):
        if self._transfer_loading_baseline:
            return
        if not self.transfer_confirm.get():
            self._invalidate_transfer('已撤销基准确认；旧批次保留为历史记录，请重新确认后生成。')

    def _refresh_transfer_mode_summary(self, *_):
        self.transfer_mode_summary.set(
            f'谱形对比 · 第{self.transfer_alignment_sample.get()}点对齐'
            if self.transfer_mode.get() == transfer.MATLAB_MODE else
            f'当前比较：{self.transfer_mode.get()}')
        method = self.transfer_method.get()
        if method == tuning.FIXED_A:
            self.transfer_assumption_text.set('确认第3组基准')
            anchor = self.transfer_anchor_levels['orange'].get() or '实际A'
            self.transfer_method_description.set(
                f'固定A：173 / 500 / {anchor} / 1000 / 1245 / 1475 / 2000 / 2500 / 3000 / 3500 / 4095')
        elif method == tuning.OPTIMIZED:
            self.transfer_assumption_text.set('确认基准与输出目标')
            self.transfer_method_description.set(
                '五路优化 · 第3组保持实际档位')
        else:
            self.transfer_assumption_text.set('确认基准与比例假设')
            self.transfer_method_description.set('按标准档位比例换算')
        panel = getattr(self,'transfer_output_panel',None)
        if panel is not None and panel.winfo_exists():
            if method == tuning.OPTIMIZED:
                panel.pack(fill='x')
            else:
                panel.pack_forget()

    def _close_with_transfer_records(self):
        if hasattr(self, '_session_alive'):
            self._close_session()
            return
        if (len(self.transfer_batches), len(self.transfer_records)) != self._transfer_exported_counts:
            if not messagebox.askyesno('存在尚未导出的分组记录',
                    '尚有未导出的建议或实测记录。直接退出会丢失这些会话记录。\n'
                    '是否仍然退出？选择“否”返回并导出。',
                    parent=self.root, default='no'):
                return
        self.root.destroy()

    def _transfer_token(self):
        return tuple((key, id(self.calibration.get(key)), self.calibration_paths.get(key, ''),
                      self.calibration_mapping_vars[key].get())
                     for key, _, _, _ in GROUP_CHANNELS) + (self.calibration_levels_var.get(),)

    def _transfer_anchor_edited(self, *_):
        if self._transfer_loading_baseline:
            return
        if self._production_template_standard is not None:
            template = self.production['templates'].get(self.production['draft'].get('template'), {})
            settings = template.get('settings', {})
            if any(getattr(self, k).get() != settings.get(k) for k in
                   ('transfer_standard_path', 'transfer_standard_column')):
                self._production_template_standard = None
        self.transfer_confirm.set(False)
        self._invalidate_transfer('基准输入已修改，请重新确认并生成；旧批次实测记录仍可导出。')

    def _invalidate_transfer(self, reason):
        self._transfer_revision += 1
        self._transfer_active_batch = None
        self._transfer_resumed_batch_id = None
        self.transfer_batch = None
        self.transfer_status.set(reason)
        self.transfer_anchor_info.set(_STANDARD_ANCHOR_TEXT)
        if self.transfer_window is not None and self.transfer_window.winfo_exists():
            self.transfer_tree.delete(*self.transfer_tree.get_children())
            self.transfer_detail.set('')
            self.transfer_measurement_info.set('')
            self._set_text(self.transfer_detail_text, '')
            self._transfer_selected = None
            self._draw_transfer()
            self._refresh_transfer_controls()

    def _refresh_transfer_controls(self):
        if not hasattr(self, 'transfer_window') or getattr(self, '_session_restoring', False):
            return
        if (not self._transfer_historical and self._transfer_calibration_token is not None
                and self._transfer_calibration_token != self._transfer_token()):
            self._transfer_calibration_token = None
            self.transfer_confirm.set(False)
            self._invalidate_transfer('待调光源标定已改变，请重新确认基准；旧记录保留为历史批次。')
        if self.transfer_window is None or not self.transfer_window.winfo_exists():
            return
        self.transfer_generate_button.state(['disabled'] if self._busy else ['!disabled'])
        count = len(self._production_template_layout) or 11
        self.transfer_generate_button.configure(text=(
            '正在生成…' if self._busy and self._busy_kind == 'group_transfer' else
            '生成十一组 →' if count == 11 else f'生成{count}组 →'))
        self.transfer_record_button.state(
            ['!disabled'] if self.transfer_batch is not None and not self._busy
            and not self._transfer_historical else ['disabled'])
        can_resume = self.transfer_batch is not None and self._transfer_historical
        self.transfer_continue_button.state(['!disabled'] if can_resume and not self._busy else ['disabled'])
        self.transfer_continue_button.configure(
            text='正在准备…' if self._busy and self._busy_kind == 'group_resume' else '继续调测')
        if can_resume:
            self.transfer_continue_button.pack(side='right', padx=(8, 0))
        else:
            self.transfer_continue_button.pack_forget()
        self.transfer_export_button.state(
            ['!disabled'] if self.transfer_batches and not self._busy else ['disabled'])
        self.transfer_report_button.state(
            ['!disabled'] if self.transfer_batch is not None and not self._busy else ['disabled'])
        self.transfer_report_button.configure(text='正在生成报告…'
            if self._busy and self._busy_kind == 'group_report' else '导出实测报告 PDF…')
        self.transfer_copy_button.state(
            ['!disabled'] if self.transfer_batch is not None and not self._busy
            and not self._transfer_historical else ['disabled'])
        has_source = self._refinement_source() is not None
        self.transfer_refine_button.state(['!disabled'] if has_source and not self._busy
            and not self._transfer_historical
            and comparison_mode(self.transfer_batch,self._transfer_selected) == transfer.MATLAB_MODE else ['disabled'])
        history = self.transfer_batch is not None and any(
            r.group_number == self._transfer_selected for r in self.transfer_batch.refinements)
        self.transfer_refinement_history_button.state(['!disabled'] if history else ['disabled'])
        self._refresh_transfer_history()
        self._refresh_production()

    def _show_group_transfer(self):
        if self.transfer_window is not None and self.transfer_window.winfo_exists():
            if not getattr(self, '_session_restoring', False):
                self._ensure_transfer_current()
            self.transfer_window.deiconify()
            self.transfer_window.lift()
            return
        if not self.transfer_standard_path.get():
            self.transfer_standard_path.set(self.target_path.get())
            self.transfer_standard_column.set(self.target_column_var.get())
        window = self.transfer_window = self._new_window('生产工作台 · 分组调测', 1160, 830)
        window.minsize(900, 650)
        window.protocol('WM_DELETE_WINDOW', lambda: self._close_auxiliary(window))
        window.bind('<Escape>', lambda _: self._close_auxiliary(window))
        footer = ttk.Frame(window, padding=10)
        footer.pack(side='bottom', fill='x')
        self.transfer_export_button = ttk.Button(footer, text='导出全部数据…',
                                                  command=self._export_transfer)
        self.transfer_export_button.pack(side='left')
        self.transfer_report_button = ttk.Button(footer, text='导出实测报告 PDF…',
            command=self._export_transfer_report)
        self.transfer_report_button.pack(side='left', padx=(8,0))
        ttk.Button(footer, text='返回工作台', command=lambda: self._close_auxiliary(window)).pack(side='right')
        self._wrap(window, variable=self.transfer_status).pack(side='bottom', fill='x', padx=12, pady=5)
        book = self.transfer_notebook = ttk.Notebook(window)
        book.pack(fill='both', expand=True, padx=10, pady=(10, 0))
        self._build_production_bar(window, footer)
        anchor = ttk.Frame(book, style='Surface.TFrame', padding=12)
        review = ttk.Frame(book, style='Surface.TFrame', padding=10)
        book.add(anchor, text='1  第3组基准')
        book.add(review, text='2  分组与验证')
        self.transfer_anchor_page = anchor
        self.transfer_review_page = review
        anchor_actions = ttk.Frame(anchor, style='Surface.TFrame')
        anchor_actions.pack(side='bottom', fill='x', pady=(8, 0))
        ttk.Checkbutton(anchor_actions, textvariable=self.transfer_assumption_text,
                        variable=self.transfer_confirm).pack(side='left')
        self.transfer_generate_button = ttk.Button(anchor_actions, text='生成十一组 →',
            command=self._generate_transfer, style='Primary.TButton')
        self.transfer_generate_button.pack(side='right')
        content, canvas = self._scroll_surface(anchor)
        setup_row = ttk.Frame(content, style='Surface.TFrame')
        setup_row.pack(fill='x', pady=(0, 10))
        ttk.Label(setup_row, text='第3组基准', style='Section.TLabel').pack(side='left')
        self.transfer_calibration_button = ttk.Button(setup_row, text='导入 / 检查标定…',
            command=self._open_calibration_settings)
        self.transfer_calibration_button.pack(side='right')
        self._wrap(content, text=_STANDARD_ANCHOR_TEXT).pack(fill='x', pady=5)
        self._transfer_file_row(content, '标准第3组光谱', self.transfer_standard_path, self.transfer_standard_column)
        self._transfer_file_row(content, '匹配后的混光实测', self.transfer_anchor_path, self.transfer_anchor_column)
        ttk.Label(content, text='调好时的实际档位', style='Section.TLabel').pack(anchor='w', pady=(16, 8))
        self._transfer_levels_row(content, self.transfer_anchor_levels)
        ttk.Button(content, text='使用工作台本次测量',
                   command=self._transfer_use_current_measurement).pack(anchor='w', pady=10)
        self._wrap(content, variable=self.transfer_mode_summary).pack(fill='x', pady=(6, 2))
        method_row = ttk.Frame(content,style='Surface.TFrame')
        method_row.pack(fill='x',pady=6)
        ttk.Label(method_row,text='预测方法').pack(side='left')
        ttk.Combobox(method_row,textvariable=self.transfer_method,values=tuning.METHODS,
                     state='readonly',width=30).pack(side='left',padx=12)
        self._wrap(content,variable=self.transfer_method_description).pack(fill='x',pady=4)
        target_container = ttk.Frame(content,style='Surface.TFrame')
        target_container.pack(fill='x')
        self.transfer_output_panel = ttk.Frame(target_container,style='Surface.TFrame')
        self._wrap(self.transfer_output_panel,text='相对谱面积目标 · 第3组=1').pack(fill='x')
        ttk.Entry(self.transfer_output_panel,textvariable=self.transfer_output_targets).pack(fill='x',pady=5)
        self._refresh_transfer_mode_summary()
        advanced, self.transfer_advanced_button = self._disclosure(content, '高级设置')
        self.transfer_advanced_panel = advanced
        row = ttk.Frame(advanced,style='Surface.TFrame')
        row.pack(fill='x',pady=5)
        ttk.Checkbutton(row,text='允许低档估算',
                        variable=self.transfer_allow_low).pack(side='left')
        ttk.Label(row,text='预测谱形参考线 %').pack(side='left',padx=(12,5))
        ttk.Entry(row,textvariable=self.transfer_minimum_overlap,width=5).pack(side='left')
        self._wrap(advanced,text='固定橙光模式只优化谱形；相对输出模式另有面积目标容差±2%。'
                   '参考线只是预测筛选，不是设备合格线。'
                   '未达目标/参考线的组会明确标记，不能复制为有效建议。'
                   '实测校正需五路标定与混光实测同单位，标准允许异单位。').pack(fill='x',pady=5)
        row = ttk.Frame(advanced, style='Surface.TFrame')
        row.pack(fill='x', pady=8)
        ttk.Label(row, text='匹配口径').pack(side='left')
        ttk.Combobox(row, textvariable=self.transfer_mode, values=transfer.MATCH_MODES,
                     state='readonly', width=25).pack(side='left', padx=12)
        ttk.Label(row, text='标准对齐点').pack(side='left')
        ttk.Entry(row, textvariable=self.transfer_alignment_sample, width=6).pack(side='left', padx=6)
        self._wrap(advanced, text='默认按MATLAB算法：参考点 ÷ 实测同波长强度得到增益，'
                   '整条实测谱乘增益后只比较谱形。点号可改；不按各自峰值归一化、不改原始数据。'
                   '所有组可对照第3组标准谱形；其余十组没有真实标准亮度。').pack(fill='x', pady=8)
        self._wrap(advanced, text='仅旧比例算法：标准各通道输出按其PWM比例变化；待调光源按实测峰值响应反查。'
                   '单点谱形模式下五路一起换算，必要时共同降低输出，档位限制0–4095；'
                   '低于最低标定档按0档关闭线性估算，回退曲线逐段求解，均须实测验证。'
                   '预测谱是建议档位下的单路叠加模型，不是新的标准或混光实测。').pack(fill='x', pady=8)
        self._wrap(advanced, variable=self.transfer_anchor_info).pack(fill='x', pady=10)
        self._bind_local_wheel(content, canvas)
        self._build_transfer_review(review)
        self._refresh_transfer_controls()
        window.deiconify()

    def _transfer_file_row(self, parent, title, path, column, *, compact=False):
        row = ttk.Frame(parent, style='Surface.TFrame')
        row.pack(fill='x', pady=5)
        row.columnconfigure(1, weight=1)
        ttk.Label(row, text=title, width=5 if compact else 18).grid(row=0, column=0, sticky='w')
        entry = ttk.Entry(row, textvariable=path)
        entry.grid(row=0, column=1, sticky='ew', padx=5)
        # Long paths should expose the selected filename, not only the drive/folders.
        def show_filename(*_):
            if entry.winfo_exists():
                entry.xview_moveto(1)
        trace_id = path.trace_add('write', show_filename)
        entry.bind('<Configure>', show_filename)
        entry.bind('<Destroy>', lambda event: path.trace_remove('write', trace_id)
                   if event.widget is entry else None)
        def choose():
            value = filedialog.askopenfilename(parent=self.transfer_window, title=title,
                filetypes=[('光谱文件', '*.csv *.txt *.tsv'), ('所有文件', '*.*')])
            if value:
                path.set(value)
        ttk.Button(row, text='选择…', command=choose).grid(row=0, column=2)
        ttk.Label(row, text='列' if compact else '强度列').grid(row=0, column=3, padx=(10, 3))
        ttk.Entry(row, textvariable=column, width=5).grid(row=0, column=4)

    def _transfer_levels_row(self, parent, variables, *, compact=False):
        row = ttk.Frame(parent, style='Surface.TFrame')
        row.pack(fill='x', pady=5)
        for index, (key, alias, color, _) in enumerate(DISPLAY_CHANNELS):
            row.columnconfigure(index*2+1, weight=1)
            ttk.Label(row, text=alias if compact else f'{alias} {color}').grid(
                row=0, column=index*2, padx=(0, 3 if compact else 5))
            ttk.Entry(row, textvariable=variables[key], width=5 if compact else 6).grid(
                row=0, column=index*2+1, sticky='ew',
                padx=(0, (6 if compact else 14) if index < 4 else 0))

    def _build_transfer_measurement(self, parent):
        lower = ttk.Frame(parent, style='Surface.TFrame')
        lower.pack(side='bottom', fill='x')
        self._wrap(lower, variable=self.transfer_measurement_info).pack(fill='x', pady=(3, 2))
        container = ttk.Frame(lower, style='Surface.TFrame')
        container.pack(fill='x', pady=(4, 0))
        header = ttk.Frame(container, style='Surface.TFrame')
        header.pack(fill='x')
        measurement = ttk.Frame(container, style='Surface.TFrame', padding=(0, 4, 0, 4))
        self.transfer_measurement_panel = measurement
        opened = False
        def toggle():
            nonlocal opened
            opened = not opened
            if opened:
                measurement.pack(fill='x')
            else:
                measurement.pack_forget()
            self.transfer_measurement_button.configure(text=('▾ ' if opened else '▸ ')+'本组实测')
        self.transfer_measurement_button = ttk.Button(header, text='▸ 本组实测',
            style='Compact.TButton', command=toggle)
        self.transfer_measurement_button.pack(side='left')
        self.transfer_record_combo = ttk.Combobox(header,
            textvariable=self.transfer_record_choice, values=('最新已保存记录',),
            state='readonly', width=22)
        # Keep the history selector reachable without adding a full-height row.
        self.transfer_record_combo.pack(side='right', padx=(8, 0))
        self._transfer_levels_row(measurement, self.transfer_actual_levels, compact=True)
        self._transfer_file_row(measurement, '混光', self.transfer_measurement_path,
                                self.transfer_measurement_column, compact=True)
        commands = ttk.Frame(measurement, style='Surface.TFrame')
        commands.pack(fill='x', pady=4)
        self.transfer_record_button = ttk.Button(commands, text='保存并比较',
            command=self._record_transfer_measurement, style='Primary.TButton')
        self.transfer_record_button.pack(side='left')
        self.production_next_save_button = ttk.Button(commands, text='保存并下一组',
            command=lambda: self._record_transfer_measurement(advance=True))
        self.production_next_save_button.pack(side='left', padx=6)
        self.production_paste_button = ttk.Button(commands, text='粘贴五路档位',
            command=self._paste_production_levels)
        self.production_paste_button.pack(side='left')

    def _build_transfer_review(self, parent):
        history = ttk.Frame(parent, style='Surface.TFrame')
        history.pack(fill='x', pady=(0, 5))
        ttk.Label(history, text='批次').pack(side='left', padx=(0, 6))
        self.transfer_batch_choice = ttk.Combobox(history, state='readonly', width=48)
        self.transfer_batch_choice.pack(side='left', fill='x', expand=True)
        self.transfer_batch_choice.bind('<<ComboboxSelected>>', self._select_transfer_batch)
        self.transfer_history_label = ttk.Label(history, text='第3组共用标准', style='Muted.TLabel')
        self.transfer_history_label.pack(side='right', padx=(10, 0))
        self.transfer_continue_button = ttk.Button(history, text='继续调测',
            command=self._continue_transfer, style='Primary.TButton')
        body = ttk.Frame(parent, style='Surface.TFrame')
        body.pack(fill='both', expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body, style='Surface.TFrame', width=round(410*self.ui_scale))
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 10))
        left.pack_propagate(False)
        add_row = ttk.Frame(left, style='Surface.TFrame')
        add_row.pack(side='bottom', fill='x', pady=(4, 0))
        self.production_add_buttons = []
        for text, position in (('首组前加组…', 'before'), ('末组后加组…', 'after')):
            button = ttk.Button(add_row, text=text, command=lambda p=position:self._show_add_groups(p))
            button.pack(side='left', fill='x', expand=True)
            self.production_add_buttons.append(button)
        progress = ttk.Frame(left, style='Surface.TFrame')
        progress.pack(side='bottom', fill='x', pady=4)
        self.production_confirm_button = ttk.Button(progress, text='确认本组实测',
            command=self._confirm_production_group)
        self.production_confirm_button.pack(side='left', fill='x', expand=True)
        self.production_next_button = ttk.Button(progress, text='下一未完成组',
            command=self._next_production_group)
        self.production_next_button.pack(side='left', padx=(4, 0))
        refine_row = ttk.Frame(left,style='Surface.TFrame')
        refine_row.pack(side='bottom',fill='x')
        self.transfer_copy_button = ttk.Button(refine_row, text='复制建议档位', command=self._copy_transfer_levels)
        self.transfer_copy_button.pack(side='left', fill='x', expand=True, padx=(0,4))
        self.transfer_refine_button = ttk.Button(refine_row,text='小步调优…',command=self._refine_transfer)
        self.transfer_refine_button.pack(side='left',fill='x',expand=True)
        self.transfer_refinement_history_button = ttk.Button(refine_row,text='上次建议…',
                                                            command=self._show_saved_refinement)
        self.transfer_refinement_history_button.pack(side='right',padx=(4,0))
        ttk.Label(left, text='已测显示实际档位 · 未测显示建议', style='Muted.TLabel').pack(anchor='w')
        self.transfer_tree = self._tree(left, [('name', '组', 30),
            *((key, alias, 40) for key, alias, _, _ in DISPLAY_CHANNELS),
            ('overlap', '重合%', 60), ('status', '状态', 80)], 11)
        for key in self.transfer_tree['columns']:
            self.transfer_tree.column(key, minwidth=32, stretch=False)
        ttk.Style().configure('Production.Treeview', rowheight=round(25*self.ui_scale))
        self.transfer_tree.configure(selectmode='browse', style='Production.Treeview')
        self.transfer_tree.bind('<<TreeviewSelect>>', self._select_transfer_group)
        right = ttk.Frame(body, style='Surface.TFrame')
        right.grid(row=0, column=1, sticky='nsew')
        self._build_transfer_measurement(right)
        details_bottom = ttk.Frame(right, style='Surface.TFrame')
        details_bottom.pack(side='bottom', fill='x')
        detail_holder, self.transfer_details_button = self._disclosure(details_bottom, '本组计算依据')
        self.transfer_details_panel = detail_holder
        detail = tk.Text(detail_holder, height=5, wrap='word', relief='flat', state='disabled',
                         font='TkDefaultFont', spacing1=2)
        detail.pack(side='left', fill='both', expand=True)
        bar = ttk.Scrollbar(detail_holder, command=detail.yview)
        bar.pack(side='right', fill='y')
        detail.configure(yscrollcommand=bar.set, bg=self.colors['surface'], fg=self.colors['text'])
        self.transfer_detail_text = detail
        self._text_widgets.append(detail)
        chart = ttk.Frame(right, style='Surface.TFrame')
        chart.pack(fill='both', expand=True)
        from matplotlib.figure import Figure
        from plot_presenter import WorkbenchCanvas
        self.transfer_figure = Figure(figsize=(6, 3), dpi=100, constrained_layout=True)
        self.transfer_axis = self.transfer_figure.add_subplot(111)
        self.transfer_lines = [self.transfer_axis.plot([], [], lw=1.5)[0] for _ in range(3)]
        self.transfer_placeholder = self.transfer_axis.text(.5, .5, '尚无已确认的档位建议',
            transform=self.transfer_axis.transAxes, ha='center', va='center', fontsize=10)
        self.transfer_canvas = WorkbenchCanvas(self.transfer_figure, master=chart)
        controls = ttk.Frame(chart, style='Surface.TFrame')
        controls.pack(side='bottom', fill='x')
        self.transfer_canvas.get_tk_widget().pack(fill='both', expand=True)
        self.transfer_toolbar = self._toolbar(controls, self.transfer_canvas, compact=True)
        self._draw_transfer()

    def _transfer_use_current_measurement(self):
        self.transfer_anchor_path.set(self.measured_path.get())
        self.transfer_anchor_column.set(self.measured_column_var.get())
        for key, _, _, _ in GROUP_CHANNELS:
            self.transfer_anchor_levels[key].set(self.actual_level_vars[key].get())
        self.transfer_status.set('已读取本次测量，请确认基准。')

    def _transfer_input(self):
        return (self.transfer_standard_path.get().strip(), self.transfer_standard_column.get().strip(),
                self.transfer_anchor_path.get().strip(), self.transfer_anchor_column.get().strip(),
                tuple(self.transfer_anchor_levels[k].get() for k, _, _, _ in GROUP_CHANNELS),
                self.transfer_mode.get(), self.transfer_confirm.get(), self.transfer_alignment_sample.get(),
                   self.transfer_method.get(),self.transfer_output_targets.get(),
                   self.transfer_allow_low.get(),self.transfer_minimum_overlap.get())

    def _transfer_load(self, path, column, name, *, mode=None):
        if not path:
            raise ValueError(f'请选择{name}。')
        if column and (not column.isascii() or not column.isdecimal() or int(column) < 1):
            raise ValueError('强度列须为正整数；多列文件必须明确填写。')
        return self.domain.load_single_spectrum(path, name, intensity_column=int(column) if column else None,
                                               visible_only=mode != transfer.MATLAB_MODE)

    def _generate_transfer(self):
        if self._busy:
            return False
        if not self._verify_calibration_view(include_standard=False):
            self.transfer_status.set('标定文件已变化，请重新读取标定。')
            return False
        values = self._transfer_input()
        if not values[6]:
            self.transfer_status.set('请先确认第3组基准。')
            return False
        try:
            transfer.parse_levels(values[4])
            if values[5] == transfer.MATLAB_MODE:
                transfer.parse_alignment_sample(values[7])
        except ValueError as exc:
            self.transfer_status.set(str(exc))
            return False
        revision, token = self._transfer_revision, self._transfer_token()
        calibration = dict(self.calibration)
        template_standard = self._template_standard()
        layout = self._production_template_layout
        job = dict(self.production['draft'])
        def work():
            standard = template_standard or self._transfer_load(values[0], values[1], '标准第3组', mode=values[5])
            measured = self._transfer_load(values[2], values[3], '第3组匹配混光实测', mode=values[5])
            if values[8] in (tuning.FIXED_A,tuning.OPTIMIZED):
                if values[5] != transfer.MATLAB_MODE:
                    raise ValueError('全谱优化使用MATLAB单点谱形模式；其他比较口径请选旧比例算法。')
                batch = tuning.predict_optimized(self.domain,calibration,standard,measured,values[4],
                    targets=values[9],allow_low=values[10],minimum_overlap=values[11],
                    alignment_sample=values[7],confirmed=values[6],method=values[8])
            elif values[8] != tuning.LEGACY:
                raise ValueError('请选择有效的预测方法。')
            else:
                batch = transfer.predict_groups(self.domain, calibration, standard, measured, values[4],
                    mode=values[5], confirmed=values[6], alignment_sample=values[7])
            return apply_layout(self.domain, batch, layout)
        def accept(batch):
            verify_snapshots(batch.snapshots)
            self.transfer_batch = batch
            self.transfer_batches.append(batch)
            self.production['jobs'][batch.identity] = {**job, 'finals': {}, 'pending': []}
            self.production['selected'] = batch.identity
            self._transfer_active_batch = batch
            self._transfer_resumed_batch_id = None
            self._transfer_historical = False
            self._transfer_calibration_token = token
            self._transfer_drafts = {}
            self._transfer_batch_drafts[batch.identity] = self._transfer_drafts
            self._transfer_selected = None
            self._populate_transfer()
            comp = batch.anchor_comparison
            self.transfer_anchor_info.set(
                f'第{batch.anchor_group}组基准 · {batch.mode} · 面积重合 {comp.overlap:.2f}% · 相对RMSE {comp.relative_rmse:.2f}%\n'
                + self._transfer_alignment_info(comp) +
                '人工确认匹配，非软件自动判定合格。原始标定光谱未修改。')
            complete = sum(g.complete for g in batch.groups)
            self.transfer_status.set(f'已生成{len(batch.groups)}组 · {complete}组可试调')
            self.transfer_notebook.select(self.transfer_review_page)
            if not self.transfer_measurement_panel.winfo_manager():
                self.transfer_measurement_button.invoke()
        def guarded_accept(batch):
            try:
                accept(batch)
            except (ValueError, OSError) as exc:
                self.transfer_status.set(str(exc))
        return self._submit_background('分组档位换算', work, guarded_accept,
            lambda exc: self.transfer_status.set(f'无法生成：{exc}'),
            lambda: revision == self._transfer_revision and token == self._transfer_token() and values == self._transfer_input(),
            kind='group_transfer')

    def _ensure_transfer_current(self):
        if self.transfer_batch is None:
            return False
        if self._transfer_historical:
            return True  # Inspection/export uses stored snapshots, never authorizes acquisition.
        if self._transfer_calibration_token != self._transfer_token():
            self._invalidate_transfer('标定已改变，旧建议失效；历史记录仍可导出。')
            return False
        if self._uses_saved_transfer_reference():
            return True
        try:
            verify_snapshots(self.transfer_batch.snapshots)
        except (ValueError, OSError) as exc:
            self._invalidate_transfer(str(exc) + '；历史记录仍可导出。')
            return False
        return True

    def _uses_saved_transfer_reference(self, batch=None):
        batch = self.transfer_batch if batch is None else batch
        return batch is not None and batch.identity == self._transfer_resumed_batch_id

    def _continue_transfer(self):
        if self._busy or self.transfer_batch is None or not self._transfer_historical:
            return False
        batch = self.transfer_batch
        if not messagebox.askyesno('继续调测',
                f'批次：{batch.created_at.replace("T", " ")} · {batch.identity[:8]}\n'
                '沿用此批次保存的标准与标定，新实测追加到原记录。\n'
                '请确认仍为同一台光源、相同测量条件。',
                parent=self.transfer_window, default='no'):
            return False
        revision, token = self._transfer_revision, self._transfer_token()
        def accept(_):
            from session_import import batch_inputs
            inputs = batch_inputs(batch, {})
            self._transfer_loading_baseline = True
            try:
                for name, var in self._session_variables().items():
                    if name.startswith('transfer_'):
                        var.set(inputs[name])
                self.transfer_confirm.set(True)
            finally:
                self._transfer_loading_baseline = False
            self._transfer_active_batch = batch
            self._transfer_resumed_batch_id = batch.identity
            self._production_template_layout = layout_for(batch)
            self._production_template_standard = (
                batch.standard if dict(batch.standard.metadata).get('产品模板来源') else None)
            self._transfer_historical = False
            self._transfer_calibration_token = token
            self._transfer_revision += 1
            self._transfer_drafts = self._transfer_batch_drafts.setdefault(batch.identity, {})
            self.transfer_anchor_info.set('沿用本批次已保存基准 · 修改基准后需重新生成')
            self._populate_transfer()
            self.transfer_notebook.select(self.transfer_review_page)
            if not self.transfer_measurement_panel.winfo_manager():
                self.transfer_measurement_button.invoke()
            self.transfer_status.set('可继续调测 · 选择本次混光文件，核对实际档位后保存')
            self._schedule_session_save()
        return self._submit_background('准备继续调测',
            lambda: transfer.validate_saved_reference(self.domain, batch), accept,
            lambda exc: self.transfer_status.set(f'无法继续调测：{exc}'),
            lambda: self.transfer_batch is batch and revision == self._transfer_revision
                    and token == self._transfer_token() and self._transfer_historical,
            kind='group_resume', status='正在核对已保存基准…')

    def _refresh_transfer_history(self):
        if not hasattr(self, 'transfer_batch_choice') or not self.transfer_batch_choice.winfo_exists():
            return
        self.transfer_batch_choice.configure(values=tuple(
            f'{job_label(self.production["jobs"].get(b.identity, {}))} · {b.created_at.replace("T", " ")} · '
            + (('续测中' if self._uses_saved_transfer_reference(b) else '当前批次')
               if b is self._transfer_active_batch else '历史快照')
            for i, b in enumerate(self.transfer_batches)))
        if self.transfer_batch is not None:
            for i, batch in enumerate(self.transfer_batches):
                if batch is self.transfer_batch:
                    self.transfer_batch_choice.current(i)
                    break
        self.transfer_history_label.configure(text='历史记录 · 可续测' if self._transfer_historical
            else '沿用已保存基准' if self._uses_saved_transfer_reference() else '第3组共用标准')
        if self.transfer_batch and len(self.transfer_batch.groups) != 11:
            self.transfer_history_label.configure(text=f'基准：第{display_number(self.transfer_batch,self.transfer_batch.anchor_group)}组（原{self.transfer_batch.anchor_group}）')

    def _select_transfer_batch(self, _event=None):
        if self._busy:
            self._refresh_transfer_history()
            return
        index = self.transfer_batch_choice.current()
        if not 0 <= index < len(self.transfer_batches):
            return
        self.transfer_batch = self.transfer_batches[index]
        self._production_template_standard = None
        self._production_template_layout = (
            layout_for(self.transfer_batch) if self.transfer_batch is self._transfer_active_batch else ())
        self.production['selected'] = self.transfer_batch.identity
        from production_workflow import JOB_FIELDS
        self.production['draft'] = {key:self._production_job().get(key, '') for key in JOB_FIELDS}
        self._transfer_historical = self.transfer_batch is not self._transfer_active_batch
        self._transfer_drafts = self._transfer_batch_drafts.setdefault(self.transfer_batch.identity, {})
        self._transfer_selected = None
        self._transfer_revision += 1
        self._populate_transfer()
        self._refresh_transfer_controls()
        self.transfer_status.set('历史记录 · 点击“继续调测”可追加实测'
            if self._transfer_historical else '续测中 · 沿用已保存基准'
            if self._uses_saved_transfer_reference() else '已切换到当前批次。')

    def _populate_transfer(self):
        selection = str(self.production['positions'].get(self.transfer_batch.identity, self.transfer_batch.anchor_group))
        self.transfer_tree.delete(*self.transfer_tree.get_children())
        grouped = group_records(self.transfer_batch, self.transfer_records)
        job = self._production_job()
        for group in self.transfer_batch.groups:
            measured, actual, comp, _ = current_measurement(self.transfer_batch, group.number, grouped)
            status = group_status(self.transfer_batch, group.number, grouped, job)
            if measured is None and not group.complete:
                status = '待录入' if group.number > 11 and group.predicted is None else '建议待改善'
            levels = actual if measured is not None else tuple(
                c.suggested if c.suggested is not None else '—' for c in group.channels)
            self.transfer_tree.insert('', 'end', iid=str(group.number),
                values=(display_number(self.transfer_batch,group.number), *display_channels(levels),
                        f'{comp.overlap:.2f}' if comp else '—', status))
        if int(selection) not in group_ids(self.transfer_batch):
            selection = '3'
        self.transfer_tree.selection_set(selection)
        self.transfer_tree.see(selection)
        self._select_transfer_group()

    def _measurement_draft(self):
        return (self.transfer_measurement_path.get().strip(), self.transfer_measurement_column.get().strip(),
                tuple(self.transfer_actual_levels[k].get() for k, _, _, _ in GROUP_CHANNELS))

    def _transfer_save_draft(self, *_):
        if not self._transfer_loading_draft and self._transfer_selected is not None:
            self._transfer_measurement_revision += 1
            self._transfer_drafts[self._transfer_selected] = self._measurement_draft()
            if self.transfer_batch:
                job = self.production['jobs'].setdefault(self.transfer_batch.identity, {})
                pending = job.setdefault('pending', [])
                number = str(self._transfer_selected)
                if number not in pending:
                    pending.append(number)
                self._refresh_production()
                if number in job.get('finals', {}) and self.transfer_tree.exists(number):
                    self.transfer_tree.set(number, 'status', '待复核')

    def _select_transfer_group(self, _event=None):
        # Browsing immutable snapshots does not need to re-read/hash five CSV files.
        # Freshness is checked at generate, record, copy and export boundaries.
        if self.transfer_batch is None:
            return
        selected = self.transfer_tree.selection()
        if not selected:
            return
        number = int(selected[0])
        self.production['positions'][self.transfer_batch.identity] = number
        self.production['selected'] = self.transfer_batch.identity
        if self._transfer_selected != number:
            self._transfer_measurement_revision += 1
            self._transfer_selected = number
            path, column, actual = self._transfer_drafts.get(number, ('', '', ('',)*5))
            self._transfer_loading_draft = True
            try:
                self.transfer_measurement_path.set(path)
                self.transfer_measurement_column.set(column)
                for (key, _, _, _), value in zip(GROUP_CHANNELS, actual):
                    self.transfer_actual_levels[key].set(value)
            finally:
                self._transfer_loading_draft = False
            self.transfer_record_choice.set('最新已保存记录')
        records = self._selected_transfer_records()
        self.transfer_record_combo.configure(values=('最新已保存记录',
            *(f'{i+1} · {r.created_at}' for i, r in enumerate(records))))
        self._draw_transfer()
        self._refresh_transfer_controls()
        self._schedule_session_save()

    def _selected_transfer_records(self):
        if self.transfer_batch is None:
            return []
        return [r for r in self.transfer_records if r.batch_id == self.transfer_batch.identity
                and r.group_number == self._transfer_selected]

    def _record_transfer_measurement(self, *, advance=False):
        if (self._busy or self._transfer_historical or not self._ensure_transfer_current()
                or self._transfer_selected is None):
            return False
        batch, number = self.transfer_batch, self._transfer_selected
        draft = self._measurement_draft()
        try:
            transfer.parse_levels(draft[2])
        except ValueError as exc:
            self.transfer_status.set(str(exc))
            return False
        revision = self._transfer_revision
        measurement_revision = self._transfer_measurement_revision
        saved_reference = self._uses_saved_transfer_reference(batch)
        def work():
            measured = self._transfer_load(draft[0], draft[1],
                f'第{display_number(batch,number)}组混光实测', mode=comparison_mode(batch,number))
            return transfer.record_measurement(self.domain, batch, number, measured, draft[2],
                                               use_saved_reference=saved_reference)
        def accept(record):
            try:
                verify_snapshots(transfer.measurement_sources(batch, record.measured,
                                                             use_saved_reference=saved_reference))
            except (ValueError, OSError) as exc:
                self.transfer_status.set(str(exc))
                return
            self.transfer_records.append(record)
            job = self.production['jobs'].setdefault(batch.identity, {})
            job['pending'] = [n for n in job.get('pending', []) if n != str(number)]
            self.transfer_record_choice.set('最新已保存记录')
            self._populate_transfer()
            self.transfer_status.set(f'第{display_number(batch,number)}组实测已保存。')
            if advance:
                self._next_production_group(unmeasured=True)
        return self._submit_background('逐组混光实测记录', work, accept,
            lambda exc: self.transfer_status.set(f'记录失败：{exc}'),
            lambda: revision == self._transfer_revision and self.transfer_batch is batch
                    and measurement_revision == self._transfer_measurement_revision
                    and number == self._transfer_selected and draft == self._measurement_draft(),
            kind='group_measurement')

    def _draw_transfer(self):
        if getattr(self, '_session_restoring', False):
            return
        if not hasattr(self, 'transfer_axis') or self.transfer_window is None or not self.transfer_window.winfo_exists():
            return
        batch, number = self.transfer_batch, self._transfer_selected
        plot_key = (id(batch), number, self.transfer_record_choice.get(), len(self.transfer_records), self.theme)
        if getattr(self, '_transfer_plot_key', None) == plot_key:
            return
        previous = getattr(self, '_transfer_plot_key', None)
        preserve_view = previous is not None and previous[:-1] == plot_key[:-1]
        limits = self.transfer_axis.get_xlim(), self.transfer_axis.get_ylim()
        mode = batch.mode if batch else None
        curves, title = [], '尚无已确认的档位建议'
        self._style_axes(self.transfer_axis)
        self.transfer_figure.set_facecolor(self.colors['surface'])
        if batch is not None and number is not None:
            group = get_group(batch, number)
            mode = comparison_mode(batch, number)
            records = self._selected_transfer_records()
            record = records[-1] if records else None
            choice = self.transfer_record_choice.get().split(' · ')[0]
            if choice.isdecimal() and 0 < int(choice) <= len(records):
                record = records[int(choice)-1]
            title = f'第 {display_number(batch,number)} 组 · ' + (
                f'基准标准谱形对照（原第{batch.anchor_group}组）' if mode == transfer.MATLAB_MODE else
                '真实标准与实测' if number == batch.anchor_group else '预测与实测（无本组标准）')
            if number == batch.anchor_group:
                curves.append((batch.standard, f'真实标准第{batch.anchor_group}组', self.colors['target'], '-'))
            if group.predicted is not None:
                curves.append((group.predicted, '单路叠加预测（未实测）', self.colors['model'], '--'))
            measured = record.measured if record else batch.anchor_measured if number == batch.anchor_group else None
            if measured is not None:
                curves.append((measured, '已保存实测' if record else '基准混光实测', self.colors['measured'], '-.'))
            units = {s.unit for s, *_ in curves}
            if mode == '原始强度' and (len(units) > 1 or '' in units):
                # A model using different measurement units must not masquerade as comparable.
                curves = [c for c in curves if c[0].unit == batch.standard.unit] if number == batch.anchor_group else []
            comp = record.comparison if record else batch.anchor_comparison if number == batch.anchor_group else (
                group.shape_comparison if mode == transfer.MATLAB_MODE else None)
            if mode == transfer.MATLAB_MODE and comp is None:
                # Never show raw curves under a single-point-aligned axis if alignment failed.
                curves = []
            if comp is not None:
                # Use exactly the scored common grid and normalization for the two compared curves.
                curves = [
                    (self.domain.Spectrum(comp.wavelengths, comp.reference, unit=(
                        batch.standard.unit if number == batch.anchor_group or mode == transfer.MATLAB_MODE else group.predicted.unit)),
                     comp.reference_name, self.colors['target' if number == batch.anchor_group or mode == transfer.MATLAB_MODE else 'model'], '-'),
                    (self.domain.Spectrum(comp.wavelengths, comp.candidate),
                     '已保存实测' if record else '基准混光实测' if number == batch.anchor_group else '预测谱（未实测）',
                     self.colors['measured' if measured is not None else 'model'], '-.'),
                ]
            source = '实测' if record else '基准实测' if number == batch.anchor_group else '预测 · 未实测'
            info = (f'{source} · 重合 {comp.overlap:.2f}% · 相对RMSE {comp.relative_rmse:.2f}%'
                    if comp else f'{source} · 无法比较')
            self.transfer_measurement_info.set(info)
            if group.optimization is not None and not record:
                fit = group.optimization
                if not group.complete:
                    boundary_notes = [note for note in fit.notes if '触及已测' in note]
                    self.transfer_measurement_info.set(info+' · 未达参考线'
                        + ('\n'+'；'.join(boundary_notes) if boundary_notes else ''))
            details = [f'{c.alias}：标准{c.reference if c.reference is not None else "—"} / 基准实际{c.anchor} / 建议'
                       f'{c.suggested if c.suggested is not None else "不可用"}；{c.note}'
                       for c in display_channels(group.channels)]
            if comp is not None:
                details.insert(0, self._transfer_alignment_info(comp).strip())
                details.insert(0, comp.reference_name+' · '+comp.mode)
            if record and record.note:
                details.append(record.note)
            if group.optimization is not None:
                fit = group.optimization
                details.append((f'固定橙光A{fit.fixed_orange}' if fit.fixed_orange is not None else
                               f'相对谱面积目标{fit.target_output:g}×')+
                               f'；模型相对谱面积{fit.predicted_output:.3f}×')
            if group.model_note:
                details.append(group.model_note)
            if batch.optimization is not None:
                details.append(f'基准混光拟合误差 {batch.optimization.fit_error_percent:.2f}%（拟合内，非验证成绩）')
                details.extend(batch.optimization.notes)
            self._set_text(self.transfer_detail_text, '\n'.join(details))
        axis = self.transfer_axis
        for index, line in enumerate(self.transfer_lines):
            line.set_visible(index < len(curves))
            if index >= len(curves):
                line.set_data([], [])
                continue
            spectrum, label, color, style = curves[index]
            intensity = spectrum.intensities
            if mode == '归一化谱形' and comp is None and max(intensity) > 0:
                intensity = intensity / max(intensity)
            line.set_data(spectrum.wavelengths, intensity)
            line.set_label(label)
            line.set_color(color)
            line.set_linestyle(style)
        if axis.get_legend() is not None:
            axis.get_legend().remove()
        if curves:
            legend = axis.legend(handles=self.transfer_lines[:len(curves)], fontsize=8, frameon=False)
            for text in legend.get_texts():
                text.set_color(self.colors['text'])
            axis.relim(visible_only=True)
            axis.autoscale(enable=True)
            axis.margins(y=.15)
            reset_spectrum_view(axis)
        else:
            axis.set(xlim=DISPLAY_BAND, ylim=(0, 1))
            reset_spectrum_view(axis)
        self.transfer_placeholder.set_visible(not curves)
        self.transfer_placeholder.set_color(self.colors['muted'])
        self.transfer_placeholder.set_text('尚无可显示的预测或实测谱')
        axis.set_title(title, fontsize=10)
        axis.set_xlabel('波长 / nm', fontsize=9)
        axis.set_ylabel('单点对齐数值（仅谱形）' if batch and mode == transfer.MATLAB_MODE else
                        '相对值 / 峰值=1' if batch and mode == '归一化谱形' else
                        '原始数值（未换算）' if batch and mode == '仅数值' else
                        curves[0][0].unit if curves else '强度', fontsize=9)
        if preserve_view:
            axis.set_xlim(limits[0])
            axis.set_ylim(limits[1])
        else:
            self.transfer_toolbar.update()
        self._transfer_plot_key = plot_key
        # A new title/legend/unit label also needs layout, even at the same canvas size.
        self.transfer_canvas.invalidate_layout()
        self.transfer_canvas.draw_idle()

    @staticmethod
    def _transfer_alignment_info(comp):
        if comp.alignment_sample is None:
            return ''
        return (f'参考第{comp.alignment_sample}点 · {comp.alignment_wavelength:g} nm · '
                f'候选谱 × {comp.gain:.6g}（仅谱形，非单位换算）\n')

    def _copy_transfer_levels(self):
        if self._transfer_historical or not self._ensure_transfer_current() or self._transfer_selected is None:
            return
        group = get_group(self.transfer_batch,self._transfer_selected)
        if not group.complete:
            self.transfer_status.set('本组建议不可用，请查看计算依据。')
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(f'第{display_number(self.transfer_batch,group.number)}组建议档位（未实测）\n' +
            '\n'.join(f'{c.alias}\t{c.suggested}' for c in display_channels(group.channels)))
        self.transfer_status.set('已复制预测档位。')

    def _export_transfer(self):
        if self._busy or not self.transfer_batches:
            return False
        parent = filedialog.askdirectory(parent=self.transfer_window or self.root, title='保存分组建议与全部实测记录')
        if not parent:
            return False
        batches, records = tuple(self.transfer_batches), tuple(self.transfer_records)
        active_id = self._transfer_active_batch.identity if self._transfer_active_batch else None
        from copy import deepcopy
        production = deepcopy(self.production)
        def accept(path):
            self._transfer_exported_counts = (len(batches), len(records))
            self.transfer_status.set(f'全部批次与实测记录已保存：{path}')
        return self._submit_background('导出分组记录',
            lambda: transfer.export_transfer_session(parent, batches, records, active_id=active_id,
                                                       production=production),
            accept,
            lambda exc: self.transfer_status.set(f'导出失败：{exc}'), lambda: True, kind='group_export')

    def _export_transfer_report(self, *, final_only=False):
        if self._busy or self.transfer_batch is None:
            self.transfer_status.set('请先选择批次。')
            return False
        from copy import deepcopy
        job = deepcopy(self._production_job())
        if final_only:
            from production_workflow import final_selection
            try:
                final_selection(self.transfer_batch, self.transfer_records, job)
            except ValueError as exc:
                self.transfer_status.set(str(exc))
                return False
        parent = filedialog.askdirectory(parent=self.transfer_window or self.root,
                title='保存当前批次实测报告（各组最后保存实测）')
        if not parent:
            return False
        from export_workflow import render_in_process
        batch = self.transfer_batch
        payload = dict(group_report=True,parent=str(parent),batch=batch,
                       records=tuple(r for r in self.transfer_records if r.batch_id == batch.identity),
                       job=job, final_only=final_only,
                       session=self._session_snapshot() if final_only else None)
        def accept(path):
            message = f'批次 {batch.identity[:12]} 实测报告已导出：{path}'
            self.transfer_status.set(message)
            self.status_text.set(message)
        return self._submit_background('导出分组实测报告',
            lambda: render_in_process(payload,self._export_cancel),accept,
            lambda exc: self._background_error(exc,'分组实测报告导出失败'),
            lambda: True,kind='group_report',
            status='正在导出实测报告…')

    def _self_check_group_transfer(self, directory, wait):
        """Exercise the packaged GUI with synthetic inputs, never production measurements."""
        import numpy as np
        actual = (650, 320, 510, 140, 33)
        spectrum = transfer.model_spectrum(self.domain, self.calibration, actual)
        path = Path(directory)/'synthetic_transfer_anchor.csv'
        np.savetxt(path, np.column_stack((spectrum.wavelengths, spectrum.intensities)),
                   delimiter=',', header='波长(nm),mW/nm', comments='', encoding='utf-8')
        self._show_group_transfer()
        self.transfer_method.set(tuning.LEGACY)
        self.transfer_standard_path.set(str(path))
        self.transfer_standard_column.set('')
        self.transfer_anchor_path.set(str(path))
        self.transfer_anchor_column.set('')
        for (key, _, _, _), level in zip(GROUP_CHANNELS, actual):
            self.transfer_anchor_levels[key].set(str(level))
        self.transfer_confirm.set(True)
        if not self._generate_transfer():
            raise RuntimeError('发布版十一组档位换算未启动。')
        wait()
        batch = self.transfer_batch
        if batch is None or tuple(c.suggested for c in batch.groups[2].channels) != actual:
            raise RuntimeError('发布版第3组未保留实际档位。')
        if self.transfer_axis.get_xlim() != DISPLAY_BAND:
            raise RuntimeError('发布版十一组显示范围未限制为390–700nm。')
        self.transfer_axis.set_xlim(300, 950)
        if self.transfer_axis.get_xlim() != DISPLAY_BAND:
            raise RuntimeError('发布版平移缩放越出了390–700nm显示范围。')
        if (batch.mode != transfer.MATLAB_MODE or batch.anchor_comparison.alignment_sample != 299
                or not all(g.complete for g in batch.groups)):
            raise RuntimeError('发布版MATLAB单点谱形或五路共同换算异常。')
        scaled = self.domain.Spectrum(spectrum.wavelengths, spectrum.intensities*3)
        checked = transfer.compare_spectra(self.domain, spectrum, scaled, transfer.MATLAB_MODE, '合成自检')
        if (not np.isclose(checked.gain, 1/3) or not np.isclose(checked.overlap, 100)
                or not np.allclose(checked.candidate, checked.reference)):
            raise RuntimeError('发布版MATLAB增益计算异常。')
        if any(v.get() for v in self.transfer_actual_levels.values()):
            raise RuntimeError('发布版建议值错误填入实测档位。')
        self.transfer_measurement_path.set(str(path))
        for (key, _, _, _), level in zip(GROUP_CHANNELS, actual):
            self.transfer_actual_levels[key].set(str(level))
        if not self._record_transfer_measurement():
            raise RuntimeError('发布版逐组实测记录未启动。')
        wait()
        if len(self.transfer_records) != 1 or self.transfer_records[0].actual_levels != actual:
            raise RuntimeError('发布版实际档位记录丢失。')
        output = transfer.export_transfer_session(directory, self.transfer_batches,
            self.transfer_records, active_id=batch.identity)
        if not (output/'完整记录.json').is_file() or not (output/'批次01'/'十一组建议汇总.csv').is_file():
            raise RuntimeError('发布版十一组快照导出不完整。')
        self.transfer_anchor_levels['orange'].set('651')
        if self.transfer_batch is not None or len(self.transfer_records) != 1:
            raise RuntimeError('发布版基准失效未保留历史实测记录。')
        self._self_check_tuning(directory,wait)
        self.transfer_window.withdraw()

    def _self_check_tuning(self,directory,wait):
        import json
        from session_store import save_session,load_session
        self.transfer_anchor_levels['orange'].set('650')
        self.transfer_method.set(tuning.FIXED_A)
        self.transfer_output_targets.set(tuning.DEFAULT_TARGETS)
        self.transfer_allow_low.set(False)
        self.transfer_confirm.set(True)
        if not self._generate_transfer():
            raise RuntimeError('发布版全谱优化未启动。')
        wait()
        batch=self.transfer_batch
        if batch is None or batch.optimization is None:
            raise RuntimeError('发布版缺少全谱优化结果。')
        from group_measurement_report import build_group_report
        display_report = build_group_report(self.domain, batch, ())
        if any(axis.get_xlim() != DISPLAY_BAND for figure in display_report.pages for axis in figure.axes):
            raise RuntimeError('发布版PDF光谱范围未限制为390–700nm。')
        if any(g.optimization is None for g in batch.groups):
            raise RuntimeError('发布版缺少组输出目标。')
        if tuple(g.channels[0].suggested for g in batch.groups) != tuning.orange_ladder(batch.anchor_levels):
            raise RuntimeError('发布版固定橙光失效。')
        if not self._refine_transfer():
            raise RuntimeError('发布版小步调优未启动。')
        wait()
        batch=self.transfer_batch
        if not batch.refinements or batch.anchor_levels != (650,320,510,140,33):
            raise RuntimeError('发布版调优历史或基准保护失败。')
        if batch.refinements[-1].suggested_levels[0] != 650:
            raise RuntimeError('发布版小步调优改变了橙光。')
        state=self._session_snapshot()
        path=Path(directory)/'selfcheck_session_v3.json'
        save_session(path,state)
        restored=load_session(path,self.domain)
        if not restored['batches'][-1].refinements:
            raise RuntimeError('发布版调优会话恢复失败。')
        output=transfer.export_transfer_session(directory,(batch,),())
        doc=json.loads((output/'完整记录.json').read_text(encoding='utf-8'))
        if not doc['batches'][0]['optimization'] or not doc['batches'][0]['refinements']:
            raise RuntimeError('发布版优化导出缺失。')
        self._refinement_window.destroy()
        # Exercise the real subprocess export with all eleven synthetic measurements.
        import csv
        import re
        from dataclasses import replace
        for number in range(1,12):
            record = transfer.record_measurement(self.domain,batch,number,
                batch.anchor_measured,batch.anchor_levels)
            self.transfer_records.append(record)
        self.transfer_records.append(replace(self.transfer_records[-1],
            actual_levels=(651,321,511,141,34)))
        original_dialog = filedialog.askdirectory
        try:
            filedialog.askdirectory = lambda **kwargs: str(directory)
            if not self._export_transfer_report():
                raise RuntimeError('发布版十一组实测PDF导出未启动。')
            wait()
        finally:
            filedialog.askdirectory = original_dialog
        outputs = list(Path(directory).glob('十一组实测报告_*'))
        if len(outputs) != 1:
            raise RuntimeError('发布版十一组实测报告未生成。')
        raw = (outputs[0]/'十一组实测对比报告.pdf').read_bytes()
        if (not raw.startswith(b'%PDF-') or b'/FontFile2' not in raw or
                len(re.findall(rb'/Type\s*/Page\b',raw)) != 7):
            raise RuntimeError('发布版十一组报告页数或中文字体错误。')
        with (outputs[0]/'十一组实测档位.csv').open(encoding='utf-8-sig') as handle:
            rows = list(csv.DictReader(handle))
        if len(rows)!=11 or rows[-1]['A实际']!='651' or rows[-1]['记录来源']!='最后保存实测':
            raise RuntimeError('发布版实测报告遗漏最新实际档位。')
        self._show_session_center()
        backup = Path(directory)/'portable_session.json'
        previous_save, previous_open = filedialog.asksaveasfilename, filedialog.askopenfilename
        count = len(self.transfer_records)
        try:
            filedialog.asksaveasfilename = lambda **kwargs: str(backup)
            if not self._backup_session():
                raise RuntimeError('发布版备份记录未启动。')
            wait()
            self.transfer_anchor_levels['orange'].set('123')
            filedialog.askopenfilename = lambda **kwargs: str(backup)
            if not self._import_session():
                raise RuntimeError('发布版导入记录未启动。')
            wait()
        finally:
            filedialog.asksaveasfilename, filedialog.askopenfilename = previous_save, previous_open
        if self.transfer_anchor_levels['orange'].get()!='650' or len(self.transfer_records)!=count:
            raise RuntimeError('发布版备份恢复字段或记录重复。')
        if not self._restore_session(output/'完整记录.json'):
            raise RuntimeError('发布版旧完整记录导入未启动。')
        wait()
        if self.transfer_batch.identity != batch.identity or not self._transfer_historical:
            raise RuntimeError('发布版完整记录导入失败。')
        # Continue the original batch using embedded sources after the old anchor
        # has been moved; a newly acquired CSV is still checked before appending.
        old_count = len(self.transfer_records)
        new_path = Path(directory)/'synthetic_resumed_measurement.csv'
        new_path.write_bytes(Path(self.transfer_anchor_path.get()).read_bytes())
        old_source = Path(self.transfer_anchor_path.get())
        old_source.rename(old_source.with_suffix('.moved'))
        ask = messagebox.askyesno
        try:
            messagebox.askyesno = lambda *args, **kwargs: True
            if not self._continue_transfer():
                raise RuntimeError('发布版历史续测未启动。')
            wait()
        finally:
            messagebox.askyesno = ask
        if self._transfer_historical or self.transfer_record_button.instate(['disabled']):
            raise RuntimeError('发布版历史续测未解锁保存比较。')
        self.transfer_tree.selection_set('3')
        self._select_transfer_group()
        self.transfer_measurement_path.set(str(new_path))
        for (key, _, _, _), value in zip(GROUP_CHANNELS, batch.anchor_levels):
            self.transfer_actual_levels[key].set(str(value))
        if not self._record_transfer_measurement():
            raise RuntimeError('发布版续测保存未启动。')
        wait()
        if len(self.transfer_records) != old_count+1 or self.transfer_records[-1].batch_id != batch.identity:
            raise RuntimeError('发布版续测未追加到原批次。')
        if not self._refine_transfer():
            raise RuntimeError('发布版续测小步调优未启动。')
        wait()
        if not self.transfer_batch.refinements or not self._uses_saved_transfer_reference():
            raise RuntimeError('发布版续测调优状态丢失。')
        self._refinement_window.destroy()
        # Production actions operate only on this synthetic self-check batch.
        self._apply_production_job(dict(device='SELF-CHECK-001'))
        self.root.clipboard_clear()
        self.root.clipboard_append('A 650\nR 320\nG 510\nB 140\nUV 33')
        if not self._paste_production_levels() or self._measurement_draft()[2] != (
                '650','320','510','140','33'):
            raise RuntimeError('发布版生产档位粘贴失败。')
        if self._confirm_production_group():
            raise RuntimeError('发布版错误地确认了未保存输入。')
        if not self._record_transfer_measurement(advance=True):
            raise RuntimeError('发布版保存并下一组未启动。')
        wait()
        # All groups already measured; next measurement action stays on group3.
        if not self._confirm_production_group():
            raise RuntimeError('发布版实测最终确认失败。')
        for number in range(1, 12):
            self.transfer_tree.selection_set(str(number))
            self._select_transfer_group()
            if not self._confirm_production_group():
                raise RuntimeError('发布版十一组最终确认失败。')
        original_dialog = filedialog.askdirectory
        try:
            filedialog.askdirectory = lambda **kwargs: str(directory)
            if not self._export_transfer_report(final_only=True):
                raise RuntimeError('发布版最终报告未启动。')
            wait()
        finally:
            filedialog.askdirectory = original_dialog
        final_backups = list(Path(directory).glob('十一组实测报告_*/记录备份.json'))
        if len(final_backups) != 1:
            raise RuntimeError('发布版最终报告缺少可恢复备份。')
        final_state = load_session(final_backups[0], self.domain)
        if len(final_state['production']['jobs'][self.transfer_batch.identity]['finals']) != 11:
            raise RuntimeError('发布版最终报告丢失十一组确认状态。')
        if not self._add_transfer_groups('before', (None,)):
            raise RuntimeError('发布版首组前加组未启动。')
        wait()
        if self.transfer_tree.set('3','name') != '4' or self.transfer_tree.set('3','status') != '已确认':
            raise RuntimeError('发布版前插错移了基准或确认记录。')
        if not self._add_transfer_groups('after', (1000,)):
            raise RuntimeError('发布版末组后预测未启动。')
        wait()
        if len(self.transfer_batch.groups) != 13 or get_group(self.transfer_batch,13).channels[0].suggested != 1000:
            raise RuntimeError('发布版新增组固定A预测失败。')
        for number in (12,13):
            self.transfer_tree.selection_set(str(number))
            self._select_transfer_group()
            if any(v.get() for v in self.transfer_actual_levels.values()):
                raise RuntimeError('发布版把预测填入新增组实测。')
            self.transfer_measurement_path.set(str(new_path))
            for (key,_,_,_),value in zip(GROUP_CHANNELS,batch.anchor_levels):
                self.transfer_actual_levels[key].set(str(value))
            if not self._record_transfer_measurement():
                raise RuntimeError('发布版新增组无法保存比较。')
            wait()
            if not self._confirm_production_group():
                raise RuntimeError('发布版新增组无法确认。')
        original_dialog = filedialog.askdirectory
        try:
            filedialog.askdirectory = lambda **kwargs: str(directory)
            if not self._export_transfer_report(final_only=True):
                raise RuntimeError('发布版13组报告未启动。')
            wait()
        finally:
            filedialog.askdirectory = original_dialog
        custom_outputs = list(Path(directory).glob('13组实测报告_*'))
        if len(custom_outputs) != 1:
            raise RuntimeError('发布版13组报告未生成。')
        custom_pdf = (custom_outputs[0]/'13组实测对比报告.pdf').read_bytes()
        if len(re.findall(rb'/Type\s*/Page\b',custom_pdf)) != 9:
            raise RuntimeError('发布版自定义组报告分页错误。')
        custom_state = load_session(custom_outputs[0]/'记录备份.json', self.domain)
        if len(custom_state['batches'][-1].groups) != 13:
            raise RuntimeError('发布版自定义分组恢复失败。')
        self._save_production_template('SELF-CHECK-TEMPLATE')
        production_backup = Path(directory)/'production_session.json'
        save_session(production_backup, self._session_snapshot())
        production_restored = load_session(production_backup, self.domain)
        if production_restored['production']['jobs'][self.transfer_batch.identity]['device'] != 'SELF-CHECK-001':
            raise RuntimeError('发布版设备记录恢复失败。')
        self._apply_production_job(dict(device='SELF-CHECK-002',template='SELF-CHECK-TEMPLATE'),new_device=True)
        if (self.transfer_batch is not None or self.calibration or self.transfer_anchor_path.get()
                or len(self._production_template_layout) != 13):
            raise RuntimeError('发布版下一台隔离失败。')
