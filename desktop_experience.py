"""Native window bounds, bounded feedback and persistent presentation preferences."""
import ctypes
import json
import os
from pathlib import Path
import tkinter as tk
from tkinter import ttk


def work_area(root):
    if os.name == 'nt':
        try:
            from ctypes import wintypes
            class MonitorInfo(ctypes.Structure):
                _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                            ('work', wintypes.RECT), ('flags', wintypes.DWORD)]
            user = ctypes.windll.user32
            user.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user.MonitorFromWindow.restype = wintypes.HANDLE
            user.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
            info = MonitorInfo()
            info.size = ctypes.sizeof(info)
            if user.GetMonitorInfoW(user.MonitorFromWindow(root.winfo_id(), 2), ctypes.byref(info)):
                r = info.work
                return r.left, r.top, r.right, r.bottom
        except (OSError, AttributeError):
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def system_reduces_motion():
    if os.name == 'nt':
        enabled = ctypes.c_int(1)
        try:
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
                return not bool(enabled.value)
        except (OSError, AttributeError):
            pass
    return False


class DesktopExperience:
    def _init_experience(self, saved):
        self._experience_jobs = {}
        self._preferences = dict(saved)
        self._theory_chosen = isinstance(saved.get('show_theory'), bool)
        self._auto_theory_change = False
        self.show_theory_var.set(saved.get('show_theory', True) is not False)
        self.show_residual_var = tk.BooleanVar(value=saved.get('show_residual', True) is not False)
        self.reduce_motion_var = tk.BooleanVar(value=saved.get('reduce_motion', system_reduces_motion()))
        self._saved_sidebar = saved.get('sidebar_width', 300)
        if not isinstance(self._saved_sidebar, (int, float)) or not 260 <= self._saved_sidebar <= 600:
            self._saved_sidebar = 300
        self._focused_plot = False
        self._compact = False
        self._last_export = None
        self._feedback_generation = 0
        self._workspace_size = None
        self._task_error = ''
        self.root.bind('<Destroy>', self._dispose_experience, add='+')
        self.root.bind('<Unmap>', self._unmap_experience, add='+')

    def _later(self, name, delay, callback):
        self._cancel_job(name)
        def run():
            self._experience_jobs.pop(name, None)
            if not self._closing:
                callback()
        self._experience_jobs[name] = self.root.after(delay, run)

    def _cancel_job(self, name):
        identifier = self._experience_jobs.pop(name, None)
        if identifier is not None:
            self.root.after_cancel(identifier)

    def _unmap_experience(self, event):
        if event.widget is self.root:
            self._cancel_job('feedback')
            self._cancel_job('progress')
            self._cancel_job('responsive')
            if hasattr(self, 'activity_bar'):
                self.activity_bar.stop()
                self.activity_bar.place_forget()

    def _clear_task_error(self):
        self._task_error = ''

    def _dispose_experience(self, event):
        if event.widget is self.root:
            for name in list(self._experience_jobs):
                self._cancel_job(name)

    def _save_preferences(self):
        from workbench_ui import preference_path
        values = dict(self._preferences, theme=self.theme,
                      show_residual=self.show_residual_var.get(),
                      reduce_motion=self.reduce_motion_var.get(),
                      sidebar_width=self._saved_sidebar)
        if self._theory_chosen:
            values['show_theory'] = self.show_theory_var.get()
        try:
            path = preference_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(values, ensure_ascii=False), encoding='utf-8')
            temp.replace(path)
            self._preferences = values
        except OSError:
            self.status_text.set('显示已更新；偏好暂时无法保存。')

    def _motion_changed(self):
        self._cancel_job('feedback')
        self._reset_feedback_style()
        self._refresh_activity()
        self._save_preferences()

    def _reset_feedback_style(self):
        if hasattr(self, 'feedback_label'):
            self.feedback_label.configure(style='Context.TLabel')

    def _feedback(self, message):
        self.status_text.set(message)
        self._cancel_job('feedback')
        self._reset_feedback_style()
        if self.reduce_motion_var.get() or not self.root.winfo_ismapped():
            return
        # Local colour only: no opacity/geometry/metric animation.
        c = self.colors
        first, last = c['selected'], c['bg']
        steps = 5
        def frame(index=0):
            if self.reduce_motion_var.get():
                self._reset_feedback_style()
                return
            fraction = index / steps
            rgb = [round(int(first[i:i+2], 16)*(1-fraction) + int(last[i:i+2], 16)*fraction)
                   for i in (1, 3, 5)]
            ttk.Style(self.root).configure('Feedback.TLabel',
                background='#' + ''.join(f'{v:02x}' for v in rgb), foreground=c['text'],
                font=('Microsoft YaHei UI', 9))
            self.feedback_label.configure(style='Feedback.TLabel')
            if index < steps:
                self._later('feedback', 30, lambda: frame(index+1))
            else:
                self._reset_feedback_style()
        frame()

    def _refresh_activity(self):
        self._cancel_job('progress')
        if not hasattr(self, 'activity_bar'):
            return
        self.activity_bar.stop()
        self.activity_bar.place_forget()
        if self._busy and not self.reduce_motion_var.get() and self.root.winfo_ismapped():
            def show():
                if self._busy and self.root.winfo_ismapped():
                    self.activity_bar.place(relx=0, rely=.5, anchor='w', relwidth=1)
                    self.activity_bar.start(60)
            self._later('progress', 200, show)

    def _show_export_completed(self, output, has_measurement):
        self._last_export = Path(output)
        self.open_folder_button.state(['!disabled'])
        self.open_folder_button.grid()
        self.open_report_button.state(['!disabled'] if has_measurement else ['disabled'])
        if has_measurement:
            self.open_report_button.grid()
        else:
            self.open_report_button.grid_remove()
        self._feedback('报告已导出，可打开 PDF 或目录。' if has_measurement else
                       '数据已导出；无有效实测，未生成 PDF。')

    def _open_export(self, report=False):
        if self._last_export is None:
            return
        path = self._last_export / '配比报告.pdf' if report else self._last_export
        try:
            if not path.exists():
                raise FileNotFoundError('文件已移动或删除，请重新导出。')
            os.startfile(str(path))
        except OSError as exc:
            self.status_text.set(f'无法打开：{exc}')

    def _close_auxiliary(self, window, destroy=False):
        window.destroy() if destroy else window.withdraw()
        focus = getattr(window, '_return_focus', None)
        if focus is not None and focus.winfo_exists():
            focus.focus_set()

    def _toggle_focus_plot(self):
        self._focused_plot = not self._focused_plot
        if self._focused_plot:
            self._remember_sash()
            self.main_panes.forget(self.left_holder)
        else:
            self.main_panes.add(self.left_holder, before=self.plot_panel,
                                minsize=round(260*self.ui_scale), stretch='never')
            self._later('sash', 1, self._restore_sash)
        self.focus_plot_button.configure(text='恢复输入区' if self._focused_plot else '专注看图')

    def _restore_sash(self):
        if not self._focused_plot and self.main_panes.winfo_width() > 10:
            maximum = max(round(260*self.ui_scale), int(self.main_panes.winfo_width()*.45))
            self.main_panes.sash_place(0, min(round(self._saved_sidebar*self.ui_scale), maximum), 0)

    def _remember_sash(self, _event=None):
        if not self._focused_plot and self.main_panes.panes():
            self._saved_sidebar = max(260, min(600, self.main_panes.sash_coord(0)[0]/self.ui_scale))
            self._later('preferences', 400, self._save_preferences)

    def _on_window_size(self, event):
        if event.widget is self.root:
            size = (event.width, event.height)
            if size != self._workspace_size:
                self._workspace_size = size
                self._later('responsive', 120, self._commit_workspace)

    def _commit_workspace(self):
        if self._closing or not self.root.winfo_ismapped():
            return
        from native_resize import primary_button_down
        if primary_button_down():
            self._later('responsive', 40, self._commit_workspace)
            return
        if self._workspace_size is not None:
            width, height = self._workspace_size
            self.workspace.place_configure(width=width, height=height)
            self._adapt_layout()

    def _mapped_experience(self, event):
        if event.widget is self.root:
            self._workspace_size = (self.root.winfo_width(), self.root.winfo_height())
            self._later('responsive', 1, self._commit_workspace)
            self._refresh_activity()

    def _adapt_layout(self):
        width = self.root.winfo_width()/self.ui_scale
        compact = width < (1320 if self._compact else 1240)
        if compact != self._compact:
            self._compact = compact
            if compact:
                self.header_context.grid_remove()
            else:
                self.header_context.grid()
        # Minimum graph width is enforced independently of a remembered wide sidebar.
        if not self._focused_plot and self.main_panes.winfo_width() > 10:
            limit = max(round(260*self.ui_scale), int(self.main_panes.winfo_width()*.45))
            if self.main_panes.sash_coord(0)[0] > limit:
                self.main_panes.sash_place(0, limit, 0)

    def _toggle_theory_details(self):
        opened = not bool(self.theory_panel.winfo_manager())
        if opened:
            self.theory_panel.pack(fill='x', pady=(6, 0))
        else:
            self.theory_panel.pack_forget()
        self.theory_details_button.configure(
            text='▾ 收起理论配比与标定' if opened else '▸ 理论配比与标定详情')
