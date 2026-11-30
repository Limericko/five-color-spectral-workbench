"""End additions are atomic; source spectra and previously saved actuals stay attached."""
import tkinter as tk
from tkinter import ttk

from custom_groups import parse_additions, extend_batch, group_ids, display_number, layout_for


class CustomGroupsUI:
    def _show_add_groups(self, position):
        if self._busy or self.transfer_batch is None or self._transfer_historical:
            return False
        batch = self.transfer_batch
        window = self._new_window('首组前加组' if position == 'before' else '末组后加组', 530, 350)
        body = ttk.Frame(window, padding=18)
        body.pack(fill='both', expand=True)
        mode = tk.StringVar(value='填写A档位并预测')
        text = tk.StringVar()
        label = tk.StringVar(value='每组固定A档位')
        note = tk.StringVar(value='0–4095，多个档位用逗号分隔；预测R/G/B/UV。')
        choice = ttk.Combobox(body, textvariable=mode, state='readonly',
            values=('填写A档位并预测', '添加空组，手动调测'))
        choice.pack(fill='x', pady=(0, 12))
        ttk.Label(body, textvariable=label).pack(anchor='w')
        entry = ttk.Entry(body, textvariable=text)
        entry.pack(fill='x', pady=8)
        ttk.Label(body, textvariable=note, wraplength=470).pack(fill='x')
        def changed(_=None):
            predict = mode.get() == '填写A档位并预测'
            label.set('每组固定A档位' if predict else '新增组数')
            note.set('0–4095，多个档位用逗号分隔；预测R/G/B/UV。' if predict else
                     '添加后填写真实档位，导入混光实测并比较。')
            text.set('' if predict else '1')
        choice.bind('<<ComboboxSelected>>', changed)
        error = tk.StringVar()
        ttk.Label(body, textvariable=error, wraplength=470).pack(fill='x', pady=8)
        def add():
            if self.transfer_batch is not batch:
                error.set('任务已切换，请重新打开添加窗口。')
                return
            try:
                values = parse_additions(text.get(), predict=mode.get() == '填写A档位并预测',
                                         existing_count=len(batch.groups))
            except ValueError as exc:
                error.set(str(exc))
                return
            if self._add_transfer_groups(position, values):
                window.destroy()
        ttk.Button(body, text='添加', style='Primary.TButton', command=add).pack(anchor='e', pady=8)
        window.deiconify()
        entry.focus_set()
        return True

    def _add_transfer_groups(self, position, values):
        if (self._busy or self.transfer_batch is None or self._transfer_historical
                or not self._ensure_transfer_current()):
            return False
        batch, revision = self.transfer_batch, self._transfer_revision
        saved = self._uses_saved_transfer_reference()
        values = tuple(values)
        def work():
            return extend_batch(self.domain, batch, position, values, use_saved_reference=saved)
        def accept(updated):
            from runtime_support import verify_snapshots
            if not saved:
                verify_snapshots(batch.snapshots)
            self.transfer_batches = [updated if b is batch else b for b in self.transfer_batches]
            self.transfer_batch = self._transfer_active_batch = updated
            self._production_template_layout = layout_for(updated)
            self._transfer_revision += 1
            new_ids = [n for n in group_ids(updated) if n not in group_ids(batch)]
            self.production['positions'][updated.identity] = new_ids[0]
            self._populate_transfer()
            if not self.transfer_measurement_panel.winfo_manager():
                self.transfer_measurement_button.invoke()
            self._schedule_session_save()
            self.transfer_status.set(f'已添加{len(values)}组 · 共{len(updated.groups)}组 · '
                                     f'基准现为第{display_number(updated, updated.anchor_group)}组')
        return self._submit_background('添加分组', work, accept,
            lambda exc:self.transfer_status.set(f'添加失败：{exc}'),
            lambda:self.transfer_batch is batch and revision == self._transfer_revision,
            kind='group_add', status='正在添加分组…')
