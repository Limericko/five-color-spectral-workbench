"""Small-step suggestions remain separate from measured records and group baselines."""
from dataclasses import replace
import tkinter as tk
from tkinter import ttk, messagebox

from calibration_groups import DISPLAY_CHANNELS, display_channels
import group_optimization as tuning
from runtime_support import verify_snapshots
from custom_groups import display_number


class GroupTuningUI:
    def _selected_transfer_measurement(self):
        records = self._selected_transfer_records()
        if not records:
            return None
        choice = self.transfer_record_choice.get().split(' · ')[0]
        return records[int(choice)-1] if choice.isdecimal() and 0 < int(choice) <= len(records) else records[-1]

    def _refinement_source(self):
        record = self._selected_transfer_measurement()
        if record is not None:
            return record.measured,record.actual_levels
        if self.transfer_batch is not None and self._transfer_selected == self.transfer_batch.anchor_group:
            return self.transfer_batch.anchor_measured,self.transfer_batch.anchor_levels
        return None

    def _refine_transfer(self):
        if self._busy or self._transfer_historical or not self._ensure_transfer_current():
            return False
        source = self._refinement_source()
        if source is None:
            self.transfer_status.set('请先保存本组实际档位与混光实测，再计算小步调优。')
            return False
        measured,actual = source
        batch,number = self.transfer_batch,self._transfer_selected
        revision,choice = self._transfer_revision,self.transfer_record_choice.get()
        measurement_revision = self._transfer_measurement_revision
        saved_reference = self._uses_saved_transfer_reference(batch)
        def accept(result):
            try:
                if not saved_reference:
                    verify_snapshots(batch.snapshots+((measured.input_file,) if measured.input_file else ()))
            except (ValueError,OSError) as exc:
                self.transfer_status.set(f'来源已变化，建议未保存：{exc}')
                return
            updated = replace(batch,refinements=(*batch.refinements,result))
            self.transfer_batches = [updated if b is batch else b for b in self.transfer_batches]
            self.transfer_batch = self._transfer_active_batch = updated
            self._show_refinement(updated,result)
            self._schedule_session_save()
            self.transfer_status.set('调优建议已保存 · 待实测')
        return self._submit_background('小步实测调优',
            lambda: tuning.refine_measurement(self.domain,batch,number,measured,actual,
                                              use_saved_reference=saved_reference),
            accept,lambda exc: self.transfer_status.set(f'无法调优：{exc}'),
            lambda: self.transfer_batch is batch and revision == self._transfer_revision
                    and number == self._transfer_selected and choice == self.transfer_record_choice.get()
                    and measurement_revision == self._transfer_measurement_revision,
            kind='group_refine')

    def _show_saved_refinement(self):
        if self.transfer_batch is None:
            return
        matches = [r for r in self.transfer_batch.refinements if r.group_number == self._transfer_selected]
        if matches:
            self._show_refinement(self.transfer_batch,matches[-1])

    def _show_refinement(self,batch,result):
        old = getattr(self,'_refinement_window',None)
        if old is not None and old.winfo_exists():
            old.destroy()
        window = self._refinement_window = self._new_window(
            f'第{display_number(batch,result.group_number)}组 · 小步调优建议',760,620)
        actions = ttk.Frame(window,padding=12)
        actions.pack(side='bottom',fill='x')
        suggested = display_channels(result.suggested_levels)
        def copy():
            if (self._busy or self._transfer_historical or self.transfer_batch is not batch
                    or not result.improved or not self._ensure_transfer_current()):
                self.transfer_status.set('该建议已不是当前可用批次，或没有预测改善；请重新计算。')
                return
            current = self._refinement_source()
            import numpy as np
            same = current is not None and current[1] == result.actual_levels and (
                current[0].input_file == result.measured.input_file
                and np.array_equal(current[0].wavelengths,result.measured.wavelengths)
                and np.array_equal(current[0].intensities,result.measured.intensities))
            if self._transfer_selected != result.group_number or not same:
                messagebox.showinfo('建议来源已变化','请基于当前已保存实测重新计算建议。',parent=window)
                return
            try:
                if not self._uses_saved_transfer_reference(batch):
                    verify_snapshots(batch.snapshots+((result.measured.input_file,) if result.measured.input_file else ()))
            except (OSError,ValueError) as exc:
                messagebox.showerror('来源文件已变化',str(exc),parent=window)
                return
            self.root.clipboard_clear()
            self.root.clipboard_append('小步调优建议（未实测）\n'+'\n'.join(
                f'{alias}\t{value}' for (_,alias,_,_),value in zip(DISPLAY_CHANNELS,suggested)))
            self.transfer_status.set('已复制小步建议；执行后须填写真实实际档位并重新采集。')
        self.refinement_copy_button = ttk.Button(actions,text='复制本轮建议',command=copy,style='Primary.TButton')
        self.refinement_copy_button.pack(side='left')
        if self._transfer_historical or not result.improved:
            self.refinement_copy_button.state(['disabled'])
        ttk.Button(actions,text='返回逐组实测',command=window.destroy).pack(side='right')
        body,canvas = self._scroll_surface(window)
        body.configure(padding=16)
        self._wrap(body,text=(
            f'重合度：实测 {result.before.overlap:.2f}% → 预测 {result.after.overlap:.2f}%\n'
            f'{result.before.wavelengths[0]:g}–{result.before.wavelengths[-1]:g} nm'
            f' · 谱面积变化 {result.output_change_percent:+.2f}%')).pack(fill='x',pady=(0,10))
        table = self._tree(body,(('channel','通道',100),('actual','已保存实际',130),
            ('suggested','调优建议（未实测）',160),('delta','改变量',110)),5)
        for (_,alias,color,_),old,new in zip(DISPLAY_CHANNELS,display_channels(result.actual_levels),suggested):
            table.insert('','end',values=(f'{alias} {color}',old,new,f'{new-old:+d}'))
        if not result.improved:
            self._wrap(body,text='暂无改善建议，保持当前档位。').pack(fill='x',pady=8)
        details, _ = self._disclosure(body, '计算详情')
        self._wrap(details,text=f'{result.created_at.replace("T"," ")} · 拟合误差 {result.fit_error_percent:.2f}%'
                   +'\n'+'\n'.join(result.notes)).pack(fill='x',pady=8)
        self._wrap(details,text='来源：'+(result.measured.input_file.path if result.measured.input_file else
                                        result.measured.name)).pack(fill='x',pady=5)
        self._bind_local_wheel(body,canvas)
        window.deiconify()
