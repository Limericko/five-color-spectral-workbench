"""Autosave and recovery UI; worker threads never read or modify Tk objects."""
from datetime import datetime
from dataclasses import replace
import os
from pathlib import Path
from queue import Empty, Queue
import threading
import sys
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import uuid

from session_store import load_session, save_session, additional_records
from session_import import load_record, session_files, has_work
from copy import deepcopy
from production_workflow import empty_production


class SessionUI:
    def _session_variables(self):
        names = ('combined_path', 'target_path', 'measured_path', 'target_column_var',
                 'measured_column_var', 'allow_unit_mismatch_var', 'calibration_levels_var',
                 'transfer_standard_path', 'transfer_standard_column', 'transfer_anchor_path',
                 'transfer_anchor_column', 'transfer_mode', 'transfer_alignment_sample',
                 'transfer_method','transfer_output_targets','transfer_allow_low','transfer_minimum_overlap')
        result = {name: getattr(self, name) for name in names}
        for name in ('actual_level_vars', 'calibration_mapping_vars', 'transfer_anchor_levels'):
            result.update({f'{name}.{key}': var for key, var in getattr(self, name).items()})
        return result

    def _initialize_session(self):
        from workbench_ui import preference_path
        folder = Path(os.environ['FIVECOLOR_SESSION_DIR']) if os.environ.get('FIVECOLOR_SESSION_DIR') else \
            preference_path().parent / 'sessions'
        self._session_path = folder / f'{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.json'
        self._session_job = self._session_poll = None
        self._session_writing = False
        self._session_pending = None
        self._session_saved_key = None
        self._session_close_requested = False
        self._session_restoring = False
        self._session_alive = '--self-check' not in sys.argv
        self._session_error = ''
        self._session_autoload_job = None
        self.session_status = tk.StringVar(value='输入与分组记录将自动保存到本机')
        self._session_results = Queue()
        for var in self._session_variables().values():
            var.trace_add('write', self._schedule_session_save)
        for var in (self.transfer_measurement_path, self.transfer_measurement_column,
                    *self.transfer_actual_levels.values()):
            var.trace_add('write', self._schedule_session_save)
        self.root.bind('<Destroy>', self._session_destroyed, add='+')
        self._session_initial_inputs = dict(self._session_snapshot()['inputs'])
        self._session_initial_key = self._session_key(self._session_snapshot())
        try:
            if any(folder.glob('*.json')):
                self.session_status.set('有历史会话可恢复')
                if self._session_alive:
                    self._session_autoload_job = self.root.after_idle(self._autoload_session)
        except OSError as exc:
            self.session_status.set(f'无法读取历史会话：{exc}')

    def _session_destroyed(self, event):
        if event.widget is self.root:
            self._session_alive = False
            for job in (self._session_job, self._session_poll,self._session_autoload_job):
                if job is not None:
                    self.root.after_cancel(job)
            self._session_job = self._session_poll = None
            self._session_autoload_job = None

    def _autoload_session(self):
        self._session_autoload_job = None
        if (not self._session_alive or self._busy or
                self._session_key(self._session_snapshot()) != self._session_initial_key):
            return False
        return self._restore_session(None,automatic=True)

    def _session_snapshot(self):
        inputs = {name: var.get() for name, var in self._session_variables().items()}
        inputs['calibration_paths'] = dict(self.calibration_paths)
        drafts = {key: dict(value) for key, value in self._transfer_batch_drafts.items()}
        if self.transfer_batch is not None:
            drafts[self.transfer_batch.identity] = dict(self._transfer_drafts)
        return dict(inputs=inputs, batches=tuple(self.transfer_batches),
                    records=tuple(self.transfer_records), drafts=drafts,
                    production={**deepcopy({k:v for k,v in self.production.items() if k != 'templates'}),
                                'templates': dict(self.production['templates'])})

    @staticmethod
    def _session_key(state):
        # Spectra/batches are immutable. Avoid serializing tens of thousands of points on Tk.
        production = state.get('production', {})
        return (repr(state['inputs']), tuple(id(b) for b in state['batches']),
                tuple(id(r) for r in state['records']), repr(state['drafts']),
                repr({k:v for k,v in production.items() if k != 'templates'}),
                tuple((k,id(v)) for k,v in production.get('templates', {}).items()))

    def _schedule_session_save(self, *_):
        if (not hasattr(self, '_session_alive') or not self._session_alive
                or self._session_restoring or self._session_close_requested):
            return
        if self._session_job is not None:
            self.root.after_cancel(self._session_job)
        self._session_job = self.root.after(800, self._save_session_now)

    def _save_session_now(self):
        if not self._session_alive:
            return
        if self._session_job is not None:
            self.root.after_cancel(self._session_job)
            self._session_job = None
        state = self._session_snapshot()
        key = self._session_key(state)
        # Opening/closing a fresh release must not become the "latest work".
        if key == self._session_initial_key and not has_work(state):
            if self._session_close_requested:
                self.root.destroy()
            return
        if key == self._session_saved_key and not self._session_writing:
            if self._session_close_requested:
                self.root.destroy()
            return
        if self._session_writing:
            self._session_pending = (state, key)
            return
        self._start_session_write(state, key)

    def _refresh_session_controls(self):
        window = getattr(self, '_session_window', None)
        if window is None or not window.winfo_exists():
            return
        available = (self.validation is not None and not self._validation_dirty,
                     self.reconstruction is not None and not self._validation_dirty,
                     bool(self.transfer_batches), self.transfer_batch is not None)
        for button, ready in zip(self.session_export_buttons, available):
            button.state(['!disabled'] if ready and not self._busy else ['disabled'])
        self.session_restore_button.state(
            ['!disabled'] if self.session_files and not self._busy else ['disabled'])
        self.session_import_button.state(['disabled'] if self._busy else ['!disabled'])
        self.session_backup_button.state(['disabled'] if self._busy else ['!disabled'])

    def _start_session_write(self, state, key):
        self._session_writing = True
        self.session_status.set('正在自动保存…')
        path, results = self._session_path, self._session_results

        def write():
            error = None
            try:
                save_session(path, state)
            except Exception as exc:
                from runtime_support import log_exception
                log_exception('会话自动保存失败')
                error = str(exc)
            results.put((key, error))

        threading.Thread(target=write, name='FiveColorSessionSave', daemon=True).start()
        self._session_poll = self.root.after(40, self._poll_session_write)

    def _poll_session_write(self):
        self._session_poll = None
        try:
            key, error = self._session_results.get_nowait()
        except Empty:
            self._session_poll = self.root.after(40, self._poll_session_write)
            return
        self._session_writing = False
        self._session_error = error or ''
        if error:
            self.session_status.set('自动保存失败；请导出记录')
            self.session_button.configure(text='自动保存失败…')
        else:
            self._session_saved_key = key
            self.session_status.set(f'已自动保存 {datetime.now():%H:%M:%S}')
            self.session_button.configure(text='导出与恢复…')
        pending, self._session_pending = self._session_pending, None
        if pending is not None and pending[1] != self._session_saved_key:
            self._start_session_write(*pending)
            return
        if self._session_close_requested:
            if not error:
                # Capture any edits made while the first write was completing.
                self._save_session_now()
            elif messagebox.askyesno('会话尚未保存',
                    f'自动保存失败：{error}\n退出会丢失未保存内容。是否仍然退出？',
                    parent=self.root, default='no'):
                self.root.destroy()
            else:
                self._session_close_requested = False

    def _close_session(self):
        if self._busy:
            self.status_text.set('任务仍在进行，请等待完成后再退出。')
            return
        self._session_close_requested = True
        self._save_session_now()

    def _show_session_center(self):
        window = getattr(self, '_session_window', None)
        if window is not None and window.winfo_exists():
            window.destroy()
        window = self._session_window = self._new_window('导出与会话恢复', 720, 670)
        body = ttk.Frame(window, padding=20)
        body.pack(fill='both', expand=True)
        exports = (
            ('实测对比报告 PDF', '单组 · 档位、光谱、光学指标',
             self._export_report, self.validation is not None and not self._validation_dirty),
            ('配比完整数据', '单组 · 全部数据',
             self._export, self.reconstruction is not None and not self._validation_dirty),
            ('分组建议与实测记录', '全部批次 · 数据与光谱',
             self._export_transfer, bool(self.transfer_batches)),
            ('分组实测报告 PDF', '所选批次 · 实测档位与对比图',
             self._export_transfer_report, self.transfer_batch is not None),
        )
        self.session_export_buttons = []
        for title, text, command, available in exports:
            row = ttk.Frame(body)
            row.pack(fill='x', pady=6)
            button = ttk.Button(row, text=title, width=26, command=command)
            button.pack(side='left', padx=(0, 12))
            button.state(['!disabled'] if available and not self._busy else ['disabled'])
            self.session_export_buttons.append(button)
            self._wrap(row, text=text).pack(fill='x', expand=True)
        ttk.Separator(body).pack(fill='x', pady=10)
        ttk.Label(body, textvariable=self.session_status).pack(anchor='w')
        if self._session_error:
            self._wrap(body, text=self._session_error).pack(fill='x')
            ttk.Button(body, text='重试保存', command=self._save_session_now).pack(anchor='w', pady=4)
        ttk.Label(body, text='恢复历史会话').pack(anchor='w', pady=8)
        self.session_files = session_files(self._session_path.parent,self._session_path)
        choices = [p.stem.replace('_', ' · ') for p in self.session_files]
        self.session_choice = ttk.Combobox(body, values=choices, state='readonly')
        self.session_choice.pack(fill='x', pady=5)
        if choices:
            self.session_choice.current(0)
        actions = ttk.Frame(body)
        actions.pack(fill='x',pady=5)
        self.session_import_button = ttk.Button(actions,text='导入记录…',command=self._import_session)
        self.session_import_button.pack(side='left')
        self.session_backup_button = ttk.Button(actions,text='备份记录…',command=self._backup_session)
        self.session_backup_button.pack(side='left',padx=8)
        self.session_restore_button = ttk.Button(actions, text='恢复所选会话',
            command=lambda: self._restore_session(self.session_files[self.session_choice.current()]))
        self.session_restore_button.pack(side='right')
        self.session_restore_button.state(['!disabled'] if choices and not self._busy else ['disabled'])
        details, _ = self._disclosure(body, '保存位置与恢复说明')
        self._wrap(details, text=f'{self._session_path.parent}\n'
                   '启动自动恢复上次记录；换电脑可导入备份或完整记录.json。\n'
                   '分组页面选择历史批次，点“继续调测”可追加实测。').pack(fill='x', pady=8)
        ttk.Button(body, text='返回工作台', command=window.destroy).pack(anchor='e')
        self._refresh_session_controls()
        window.deiconify()

    def _import_session(self):
        if self._busy:
            return False
        path = filedialog.askopenfilename(parent=self._session_window,
            title='导入会话备份或完整记录',filetypes=[('记录文件','*.json')])
        return self._restore_session(path) if path else False

    def _backup_session(self):
        if self._busy:
            return False
        path = filedialog.asksaveasfilename(parent=self._session_window,
            title='备份当前记录',defaultextension='.json',
            initialfile=f'五色光源记录_{datetime.now():%Y%m%d_%H%M%S}.json',
            filetypes=[('记录文件','*.json')])
        if not path:
            return False
        state = self._session_snapshot()
        def accept(_):
            self.session_status.set('记录已备份')
            self.status_text.set(f'记录已备份：{path}')
        return self._submit_background('备份记录',lambda:save_session(path,state),accept,
            lambda exc:self._background_error(exc,'备份失败'),lambda:True,kind='session_backup')

    def _restore_session(self, path, *, automatic=False):
        if self._busy:
            return False
        if self._session_autoload_job is not None:
            self.root.after_cancel(self._session_autoload_job)
            self._session_autoload_job = None
        previous_records = tuple(self.transfer_records)
        initial_key = self._session_key(self._session_snapshot())
        defaults = dict(self._session_initial_inputs)
        folder, own_path = self._session_path.parent, self._session_path

        def validate_inputs(state):
            from custom_groups import group_ids
            group_map = {b.identity:set(group_ids(b)) for b in state['batches']}
            expected = input_names
            if set(state['inputs']) != expected | {'calibration_paths'}:
                raise ValueError('会话输入字段不兼容。')
            for name, value in state['inputs'].items():
                if name == 'calibration_paths':
                    if (not isinstance(value, dict) or
                            not all(k in self.calibration_mapping_vars and isinstance(v, str)
                                    for k, v in value.items())):
                        raise ValueError('会话文件路径无效。')
                elif name in ('allow_unit_mismatch_var','transfer_allow_low'):
                    if type(value) is not bool:
                        raise ValueError('会话比较设置无效。')
                elif not isinstance(value, str):
                    raise ValueError('会话输入须为文本。')
            for identity, drafts in state['drafts'].items():
                for number, draft in drafts.items():
                    if (type(number) is not int or number not in group_map.get(identity, ()) or len(draft) != 3
                            or not isinstance(draft[0], str) or not isinstance(draft[1], str)
                            or len(draft[2]) != 5 or not all(isinstance(v, str) for v in draft[2])):
                        raise ValueError('会话草稿无效。')

        input_names = set(self._session_variables())
        previous_batches = {b.identity:b for b in self.transfer_batches}

        def work():
            paths = session_files(folder,own_path) if automatic else [Path(path)]
            skipped = 0
            for candidate in paths:
                try:
                    state = (load_session(candidate,self.domain) if automatic else
                             load_record(candidate,self.domain,defaults))
                    validate_inputs(state)
                    from custom_groups import merge_groups
                    merged_groups = {b.identity:merge_groups(previous_batches[b.identity],b)
                                     for b in state['batches'] if b.identity in previous_batches}
                    if automatic and not has_work(state):
                        continue
                    return state, additional_records(previous_records,state['records']), skipped, merged_groups
                except (ValueError,OSError) as exc:
                    if not automatic:
                        raise
                    skipped += 1
            return None,None,skipped,{}

        def accept(payload):
            state, new_records, skipped, merged_groups = payload
            if state is None:
                self.session_status.set('未找到可恢复记录' if skipped else '暂无历史记录')
                self.status_text.set('未找到可恢复记录' if skipped else '就绪')
                return
            self._session_restoring = True
            self._suspend_invalidation = True
            self._transfer_loading_baseline = self._transfer_loading_draft = True
            try:
                # Merge by immutable identity; never drop records already in this instance.
                existing = {b.identity for b in self.transfer_batches}
                imported = {b.identity for b in state['batches']} - existing
                self.transfer_batches.extend(b for b in state['batches'] if b.identity in imported)
                # Same batch may have newer independent tuning suggestions in another snapshot.
                incoming = {b.identity:b for b in state['batches']}
                merged = []
                for batch in self.transfer_batches:
                    other = incoming.get(batch.identity)
                    if other is not None:
                        known = {r.identity for r in batch.refinements}
                        additions = tuple(r for r in other.refinements if r.identity not in known)
                        if additions:
                            batch = replace(batch,refinements=(*batch.refinements,*additions))
                        if batch.identity in merged_groups and batch.groups != merged_groups[batch.identity]:
                            batch = replace(batch,groups=merged_groups[batch.identity])
                    merged.append(batch)
                self.transfer_batches = merged
                self.transfer_records.extend(new_records)
                for name, var in self._session_variables().items():
                    if var.get() != state['inputs'][name]:
                        var.set(state['inputs'][name])
                self.calibration_paths = dict(state['inputs']['calibration_paths'])
                for identity, drafts in state['drafts'].items():
                    previous_drafts = self._transfer_batch_drafts.setdefault(identity, {})
                    for number, draft in drafts.items():
                        previous_drafts.setdefault(number, draft)
                saved_production = state.get('production', empty_production())
                # A same-named template from another computer must not silently
                # substitute this computer's different reference spectrum.
                from session_store import record_signature
                for name, template in tuple(saved_production['templates'].items()):
                    known = self.production['templates'].get(name)
                    if known is None or (known.get('layout', ()) == template.get('layout', ())
                            and known['settings'] == template['settings'] and
                            record_signature(known['standard']) == record_signature(template['standard'])):
                        continue
                    index = 2
                    while (renamed := f'{name[:108]} (导入{index})') in (
                            self.production['templates'].keys() | saved_production['templates'].keys()):
                        index += 1
                    saved_production['templates'][renamed] = saved_production['templates'].pop(name)
                    for job in (saved_production['draft'], *saved_production['jobs'].values()):
                        if job.get('template') == name:
                            job['template'] = renamed
                for identity, job in saved_production['jobs'].items():
                    current = self.production['jobs'].setdefault(identity, {})
                    if current.get('device') and job.get('device') and current['device'] != job['device']:
                        continue
                    for key, value in job.items():
                        if key == 'finals':
                            for number, final in value.items():
                                current.setdefault('finals', {}).setdefault(number, deepcopy(final))
                        elif key == 'pending':
                            current['pending'] = sorted(set(current.get('pending', ())) | set(value))
                        elif not current.get(key):
                            current[key] = deepcopy(value)
                for name, template in saved_production['templates'].items():
                    self.production['templates'].setdefault(name, template)
                self.production['draft'] = deepcopy(saved_production['draft'])
                self.production['positions'].update(saved_production['positions'])
                pending_device = ('production' in state and not saved_production['selected']
                                  and bool(saved_production['draft'].get('device')))
                self._production_template_standard = (
                    self.production['templates'].get(self.production['draft'].get('template'), {}).get('standard')
                    if pending_device else None)
                self._production_template_layout = (
                    self.production['templates'].get(self.production['draft'].get('template'), {}).get('layout', ())
                    if pending_device else ())
                self._transfer_active_batch = None
                self._transfer_resumed_batch_id = None
                self._transfer_calibration_token = None
                self._transfer_historical = True
                self.transfer_confirm.set(False)
                self._suspend_invalidation = False
                self._invalidate_all()
                self._measurement_revision += 1
                self._transfer_revision += 1
                # Construct the secondary view only once, after all input traces are muted.
                if state['batches'] or pending_device:
                    self._show_group_transfer()
                if pending_device:
                    self.transfer_batch = None
                    self.production['selected'] = ''
                    self._transfer_drafts = {}
                    self._transfer_selected = None
                    self._transfer_historical = False
                    self.transfer_tree.delete(*self.transfer_tree.get_children())
                    self.transfer_notebook.select(self.transfer_anchor_page)
                elif state['batches']:
                    identity = saved_production['selected'] or state['batches'][-1].identity
                    self.transfer_batch = next(b for b in self.transfer_batches if b.identity == identity)
                    self.production['selected'] = identity
                    from production_workflow import JOB_FIELDS
                    self.production['draft'] = {key:self.production['jobs'].get(identity, {}).get(key, '')
                                               for key in JOB_FIELDS}
                    self._transfer_drafts = self._transfer_batch_drafts.setdefault(identity, {})
                    self._transfer_selected = None
                    self._transfer_loading_draft = False
                    self._populate_transfer()
                    self.transfer_notebook.select(self.transfer_review_page)
                if self.transfer_window is not None and self.transfer_window.winfo_exists():
                    self._refresh_transfer_history()
                    if automatic:
                        self.transfer_window.withdraw()
                self.transfer_status.set('设备任务已恢复 · 请建立本台第3组基准' if pending_device else
                                         '历史记录已恢复 · 点击“继续调测”可追加实测')
                self.status_text.set(('已自动恢复上次记录' if automatic else '记录已导入')+
                                     (' · 已跳过损坏记录' if skipped else ''))
            finally:
                self._session_restoring = False
                self._suspend_invalidation = False
                self._transfer_loading_baseline = self._transfer_loading_draft = False
            self._refresh_file_labels()
            for key in self.actual_level_vars:
                self._on_actual_edit(key)
            self._refresh_transfer_mode_summary()
            self._draw_transfer()
            self._refresh_transfer_controls()
            self._save_session_now()
            if getattr(self, '_session_window', None) is not None and self._session_window.winfo_exists():
                self._session_window.destroy()

        return self._submit_background('恢复记录', work, accept,
            lambda exc: self._background_error(exc, '无法恢复记录'),
            lambda:self._session_key(self._session_snapshot())==initial_key,
            kind='session_restore',status='正在恢复上次记录…' if automatic else '正在导入记录…')
