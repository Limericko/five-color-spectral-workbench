"""Compact device workflow around immutable measurement batches."""
from copy import deepcopy
from dataclasses import replace
import tkinter as tk
from tkinter import ttk

from calibration_groups import GROUP_CHANNELS
from production_workflow import (JOB_FIELDS, TEMPLATE_FIELDS, empty_production, job_label,
                                 group_records, group_status, confirm_group, parse_level_paste)
from custom_groups_ui import CustomGroupsUI
from custom_groups import group_ids, display_number, layout_for


class ProductionUI(CustomGroupsUI):
    def _initialize_production(self):
        self.production = empty_production()
        self.production_summary = tk.StringVar(value='未绑定设备 · 先建立第3组基准')
        self._production_template_standard = None
        self._production_template_layout = ()

    def _production_job(self):
        batch = self.transfer_batch
        return self.production['jobs'].get(batch.identity, {}) if batch else self.production['draft']

    def _build_production_bar(self, window, footer):
        row = ttk.Frame(window, padding=(12, 8))
        row.pack(fill='x', before=self.transfer_notebook)
        ttk.Label(row, textvariable=self.production_summary, style='Section.TLabel').pack(side='left')
        self.production_new_button = ttk.Button(row, text='下一台…',
            command=lambda: self._show_production_job(new_device=True))
        self.production_new_button.pack(side='right')
        self.production_job_button = ttk.Button(row, text='设备 / 模板…', command=self._show_production_job)
        self.production_job_button.pack(side='right', padx=8)
        self.production_final_report_button = ttk.Button(footer, text='最终报告…',
            command=lambda: self._export_transfer_report(final_only=True), style='Primary.TButton')
        self.production_final_report_button.pack(side='left', padx=8)

    def _refresh_production(self):
        if not hasattr(self, 'production_job_button') or not self.production_job_button.winfo_exists():
            return
        batch = self.transfer_batch
        job = self._production_job()
        statuses = []
        if batch:
            grouped = group_records(batch, self.transfer_records)
            statuses = [group_status(batch, n, grouped, job) for n in group_ids(batch)]
        done = statuses.count('已确认')
        count = sum(s != '未测' for s in statuses)
        total = len(batch.groups) if batch else 11
        self.production_summary.set(f'{job_label(job)} · 已测 {count}/{total} · 已确认 {done}/{total}')
        active = batch is not None and not self._transfer_historical and not self._busy
        for button in (self.production_paste_button, self.production_next_save_button):
            button.state(['!disabled'] if active else ['disabled'])
        self.production_confirm_button.state(['!disabled'] if active else ['disabled'])
        for button in self.production_add_buttons:
            button.state(['!disabled'] if active else ['disabled'])
        self.production_next_button.state(['!disabled'] if batch and not self._busy else ['disabled'])
        for button in (self.production_new_button, self.production_job_button):
            button.state(['disabled'] if self._busy else ['!disabled'])
        self.production_final_report_button.state(
            ['!disabled'] if done == total and job.get('device') and not self._busy else ['disabled'])

    def _show_production_job(self, *, new_device=False):
        if self._busy:
            return
        window = self._new_window('下一台设备' if new_device else '设备与产品模板', 500, 430)
        body = ttk.Frame(window, padding=18)
        body.pack(fill='both', expand=True)
        original = self._production_job()
        original_batch = self.transfer_batch
        variables = {k: tk.StringVar(value='' if new_device and k == 'device' else original.get(k, ''))
                     for k in JOB_FIELDS}
        for index, (key, label) in enumerate(zip(JOB_FIELDS, ('设备编号 *', '产品', '工单', '操作员', '模板'))):
            ttk.Label(body, text=label).grid(row=index, column=0, sticky='w', pady=8)
            if key == 'template':
                entry = ttk.Combobox(body, textvariable=variables[key],
                                    values=tuple(self.production['templates']), width=32)
            else:
                entry = ttk.Entry(body, textvariable=variables[key], width=34)
                if key == 'device' and original.get('device') and not new_device and self.transfer_batch:
                    entry.state(['readonly'])
            entry.grid(row=index, column=1, sticky='ew', padx=(14, 0))
        body.columnconfigure(1, weight=1)
        message = tk.StringVar()
        ttk.Label(body, textvariable=message, wraplength=430).grid(row=5, column=0, columnspan=2, pady=10)
        def save_template():
            try:
                self._save_production_template(variables['template'].get())
                message.set('模板已保存')
            except ValueError as exc:
                message.set(str(exc))
        def apply():
            try:
                if self.transfer_batch is not original_batch:
                    raise ValueError('任务已切换，请关闭此窗口后重新打开。')
                self._apply_production_job({k: v.get().strip() for k, v in variables.items()},
                                           new_device=new_device)
            except ValueError as exc:
                message.set(str(exc))
                return
            window.destroy()
        if not new_device:
            ttk.Button(body, text='将本批次标准与参数存为模板', command=save_template).grid(
                row=6, column=0, columnspan=2, sticky='w')
        ttk.Button(body, text='开始下一台' if new_device else '保存', command=apply,
                   style='Primary.TButton').grid(row=7, column=1, sticky='e', pady=16)
        window.deiconify()

    def _save_production_template(self, name):
        name = name.strip()
        if not name or len(name) > 120:
            raise ValueError('请填写模板名称（不超过120字）。')
        if self.transfer_batch is None:
            raise ValueError('先建立第3组基准，再保存产品模板。')
        if name in self.production['templates']:
            raise ValueError('模板名已存在，请使用新名称。')
        from session_import import batch_inputs
        inputs = batch_inputs(self.transfer_batch, {})
        self.production['templates'][name] = dict(standard=self.transfer_batch.standard,
            layout=layout_for(self.transfer_batch),
            settings={key: inputs[key] for key in TEMPLATE_FIELDS})
        self._schedule_session_save()

    def _apply_production_job(self, values, *, new_device=False):
        if self._busy:
            return False
        values = {k: values.get(k, '').strip() for k in JOB_FIELDS}
        if not values['device'] or any(len(v) > 120 for v in values.values()):
            raise ValueError('设备编号必填，各字段不超过120字。')
        batch = self.transfer_batch
        old = self._production_job()
        if not new_device and old.get('device') and old['device'] != values['device']:
            raise ValueError('已有实测的设备编号不能更换，请使用“下一台”。')
        if (new_device or not batch or not old.get('device')) and any(
                j.get('device') == values['device'] for j in self.production['jobs'].values()):
            raise ValueError('设备编号已存在，请选择对应历史批次继续调测。')
        template = self.production['templates'].get(values['template'])
        if values['template'] and template is None:
            raise ValueError('模板不存在，请先保存模板或清空模板名称。')
        if batch and not new_device:
            # Binding identity does not alter the saved standard or algorithm.
            self.production['jobs'][batch.identity] = {**deepcopy(old), **values}
            self.production['draft'] = dict(values)
        elif not new_device:
            self.production['draft'] = dict(values)
            if template:
                self._transfer_loading_baseline = True
                try:
                    for key, value in template['settings'].items():
                        getattr(self, key).set(value)
                    self.transfer_confirm.set(False)
                    self._production_template_standard = template['standard']
                    self._production_template_layout = template.get('layout', ())
                    self._transfer_revision += 1
                finally:
                    self._transfer_loading_baseline = False
            self._refresh_transfer_mode_summary()
        else:
            self.production['draft'] = dict(values)
            self._transfer_loading_baseline = self._transfer_loading_draft = True
            self._suspend_invalidation = True
            try:
                self._invalidate_transfer('请导入本台标定，并建立第3组基准')
                self._transfer_historical = False
                self._transfer_calibration_token = None
                self._transfer_drafts = {}
                self._transfer_selected = None
                self.production['selected'] = ''
                self.calibration_paths = {}
                for variable in self.calibration_mapping_vars.values():
                    variable.set('')
                self.combined_path.set('')
                self.measured_path.set('')
                self.transfer_anchor_path.set('')
                self.transfer_anchor_column.set('')
                self.transfer_measurement_path.set('')
                self.transfer_measurement_column.set('')
                for variable in (*self.transfer_anchor_levels.values(),
                                 *self.transfer_actual_levels.values(), *self.actual_level_vars.values()):
                    variable.set('')
                self.transfer_confirm.set(False)
                if template:
                    for key, value in template['settings'].items():
                        getattr(self, key).set(value)
                    self.target_path.set(template['settings']['transfer_standard_path'])
                    self.target_column_var.set(template['settings']['transfer_standard_column'])
                self._production_template_standard = template['standard'] if template else None
                self._production_template_layout = template.get('layout', ()) if template else ()
            finally:
                self._suspend_invalidation = False
                self._transfer_loading_baseline = self._transfer_loading_draft = False
            self._invalidate_all()
            self.transfer_notebook.select(self.transfer_anchor_page)
        self._refresh_transfer_history()
        self._refresh_production()
        self._schedule_session_save()
        return True

    def _template_standard(self):
        if self._production_template_standard is None:
            return None
        # Explicit template snapshot. Preserve origin as metadata, without treating
        # another computer's source path as a live acquisition dependency.
        spectrum = self._production_template_standard
        origin = spectrum.input_file.path if spectrum.input_file else spectrum.name
        return replace(spectrum, input_file=None, metadata=(*spectrum.metadata, ('产品模板来源', origin)))

    def _paste_production_levels(self):
        if self._busy or self._transfer_historical:
            return False
        try:
            levels = parse_level_paste(self.root.clipboard_get())
        except (ValueError, tk.TclError) as exc:
            self.transfer_status.set(str(exc))
            return False
        for (key, _, _, _), value in zip(GROUP_CHANNELS, levels):
            self.transfer_actual_levels[key].set(str(value))
        self.transfer_status.set('已粘贴实际档位 · 选择本次混光文件后保存')
        return True

    def _next_production_group(self, *, unmeasured=False):
        batch = self.transfer_batch
        if batch is None:
            return
        grouped = group_records(batch, self.transfer_records)
        ids = group_ids(batch)
        index = ids.index(self._transfer_selected) if self._transfer_selected in ids else -1
        order = ids[index+1:] + ids[:index+1]
        def unfinished(n):
            status = group_status(batch, n, grouped, self._production_job())
            return status in ('未测', '需复测') if unmeasured else status != '已确认'
        number = next((n for n in order if unfinished(n)), None)
        if number is not None:
            self.transfer_tree.selection_set(str(number))
            self.transfer_tree.see(str(number))
            self._select_transfer_group()
        else:
            self.transfer_status.set('各组均已测量 · 请逐组确认' if unmeasured else '各组均已确认')

    def _confirm_production_group(self):
        if self._busy or self._transfer_historical or self.transfer_batch is None:
            return False
        if self.transfer_record_choice.get() != '最新已保存记录':
            self.transfer_status.set('请切回“最新已保存记录”，核对后确认。')
            return False
        try:
            job = confirm_group(self.transfer_batch, self._transfer_selected,
                group_records(self.transfer_batch, self.transfer_records), self._production_job())
        except ValueError as exc:
            self.transfer_status.set(str(exc))
            return False
        self.production['jobs'][self.transfer_batch.identity] = job
        self._populate_transfer()
        self._schedule_session_save()
        self.transfer_status.set(f'第{display_number(self.transfer_batch,self._transfer_selected)}组已确认')
        return True
