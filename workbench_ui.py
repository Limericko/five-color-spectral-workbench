"""Desktop workbench presentation. Numerical models remain in the domain module."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import re
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from prediction_ui import PredictionUI
from plot_presenter import SpectrumPresenter, WorkbenchCanvas
from background_workflow import BackgroundWorkflow
from workbench_layout import WorkbenchLayout
from desktop_experience import work_area
from calibration_groups import DISPLAY_CHANNELS
from calibration_groups_ui import CalibrationGroupsUI
from group_transfer_ui import GroupTransferUI
from session_ui import SessionUI


PALETTES = {
    'light': dict(bg='#f0f3f4', surface='#fafbfc', text='#263640', muted='#53626c',
                  line='#d6dde1', input='#81919a', accent='#28635c', onaccent='#ffffff',
                  hover='#e6e8e1', warning='#78551d', error='#a12d30', target='#434b4c',
                  model='#356f75', measured='#946426', selected='#dce7de'),
    'dark': dict(bg='#202425', surface='#272c2d', text='#eceeea', muted='#b9c0bc',
                 line='#424b47', input='#84918b', accent='#a6c3ad', onaccent='#1f2e24',
                 hover='#343d38', warning='#dfbd80', error='#f5b0ad', target='#dddcd4',
                 model='#82b5b7', measured='#d5ae72', selected='#3b5046'),
}
CHANNEL_COLORS = {
    'light': dict(red='#b45b55', orange='#a47b39', green='#66846d', blue='#628394', violet='#8d789d'),
    'dark': dict(red='#df8b83', orange='#cdaa6d', green='#9cb6a3', blue='#9bbcca', violet='#bca9cc'),
}
METRICS = ('RMSE', '相对RMSE(%)', '相关系数', '最优尺度', '积分偏差(%)')


def preference_path():
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'FiveColorTool' / 'preferences.json'


def display_number(value, digits=4):
    if value is None or not math.isfinite(value):
        return '—'
    if value != 0 and (abs(value) < 10 ** -digits or abs(value) >= 1e6):
        return f'{value:.3e}'
    return f'{value:.{digits}f}'


@dataclass(frozen=True)
class Notice:
    severity: str
    title: str
    detail: str
    scope: str = 'measurement'


class WorkbenchToolbar(NavigationToolbar2Tk):
    """Keep visible controls in sync after navigation and mouse-driven changes."""

    on_state_changed = None
    # Visible themed buttons already exist; avoid loading a second hidden icon toolbar.
    toolitems = ()

    def home(self, *args):
        self.canvas.end_wheel_gesture()
        super().home(*args)

    def back(self, *args):
        self.canvas.end_wheel_gesture()
        super().back(*args)

    def update(self):
        self.canvas.end_wheel_gesture()
        super().update()

    def _notify_controls(self):
        if self.on_state_changed is not None:
            self.on_state_changed(self)

    def pan(self, *args):
        self.canvas.end_wheel_gesture()
        super().pan(*args)
        self._notify_controls()

    def zoom(self, *args):
        self.canvas.end_wheel_gesture()
        super().zoom(*args)
        self._notify_controls()

    def set_history_buttons(self):
        super().set_history_buttons()
        self.can_go_back = self._nav_stack._pos > 0
        self._notify_controls()


class WorkbenchUI(WorkbenchLayout, PredictionUI, BackgroundWorkflow, CalibrationGroupsUI, GroupTransferUI, SessionUI):
    channel_colors = CHANNEL_COLORS
    def _initialize_workbench(self):
        # Keep each solver index attached to its channel in operator-facing views.
        indexed_specs = {spec.key: (index, spec) for index, spec in enumerate(self.domain.COLOR_SPECS)}
        self.display_specs = tuple(indexed_specs[key] for key, _, _, _ in DISPLAY_CHANNELS)
        self._initialize_background()
        self._initialize_prediction()
        self._initialize_group_transfer()
        self.theme = 'light'
        saved = {}
        try:
            saved = json.loads(preference_path().read_text(encoding='utf-8'))
            if not isinstance(saved, dict):
                saved = {}
            if saved.get('theme') in PALETTES:
                self.theme = saved['theme']
        except (OSError, ValueError, AttributeError):
            pass
        self._suspend_invalidation = False
        self._settings_window = None
        self._preview_windows = []
        self._text_widgets = []
        self._plain_canvases = []
        self._wheel_tags = []
        self.target_peak_vars = {}
        self.target_pwm_vars = {}
        self.target_pwm_action_vars = {}
        self.target_pwm_buttons = {}
        self.toolbar_controls = {}
        self.channel_status_vars = {}
        self.actual_level_entries = {}
        self.actual_error_vars = {}
        self.actual_input_message = tk.StringVar()
        self.show_theory_var = tk.BooleanVar(value=True)
        self._init_experience(saved)
        self.residual_caption = tk.StringVar(value='残差 = 标准 − 理论 / 实测；正值表示不足。')
        self.peak_unit_text = tk.StringVar(value='单位随数据')
        self.summary_metric_vars = {(stage, key): tk.StringVar(value='—')
                                    for stage in ('theory', 'actual')
                                    for key in ('relative', 'correlation', 'integral')}
        self.band_vars = {stage: tk.StringVar(value='未计算') for stage in ('theory', 'actual')}
        self.record_text = tk.StringVar(value='尚无已验证的测量记录')
        self.notice_severity = 'info'
        self.notices = []
        self.calibration_file_vars = {spec.key: tk.StringVar(value='未选择标定文件')
                                      for spec in self.domain.COLOR_SPECS}
        self.calibration_status = {spec.key: tk.StringVar(value='未标定')
                                   for spec in self.domain.COLOR_SPECS}
        self.calibration_levels_var = tk.StringVar(
            value=','.join(str(level) for level in self.calibration_levels))
        for stage in ('theory', 'actual'):
            for label in METRICS:
                self.metric_value_vars[stage, label] = tk.StringVar(value='—')

    def _configure_style(self):
        c = self.colors = PALETTES[self.theme]
        style = ttk.Style(self.root)
        if style.theme_use() != 'clam':
            style.theme_use('clam')
        for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont'):
            self.root.tk.call('font', 'configure', name, '-family', 'Microsoft YaHei UI', '-size', 10)
        self.root.configure(bg=c['bg'])
        style.configure('.', font=('Microsoft YaHei UI', 10), background=c['bg'],
                        foreground=c['text'], bordercolor=c['line'], lightcolor=c['surface'],
                        darkcolor=c['line'], focuscolor=c['accent'])
        style.configure('TFrame', background=c['bg'])
        style.configure('Surface.TFrame', background=c['surface'])
        style.configure('Panel.TFrame', background=c['surface'], borderwidth=1,
                        relief='solid', bordercolor=c['line'])
        style.configure('TLabel', background=c['surface'], foreground=c['text'])
        style.configure('Title.TLabel', background=c['bg'], font=('Microsoft YaHei UI', 16, 'bold'))
        style.configure('Section.TLabel', font=('Microsoft YaHei UI', 11, 'bold'))
        style.configure('Muted.TLabel', foreground=c['muted'], font=('Microsoft YaHei UI', 9))
        style.configure('Context.TLabel', background=c['bg'], foreground=c['muted'],
                        font=('Microsoft YaHei UI', 9))
        style.configure('Notice.TLabel', background=c['bg'], foreground=c['muted'])
        style.configure('Warning.TLabel', background=c['bg'], foreground=c['warning'])
        style.configure('Error.TLabel', foreground=c['error'], font=('Microsoft YaHei UI', 9))
        style.configure('Number.TLabel', font=('Consolas', 11))
        style.configure('Metric.TLabel', font=('Consolas', 12, 'bold'))
        style.configure('HeroMetric.TLabel', font=('Consolas', 19, 'bold'))
        style.configure('FeedbackAction.TButton', padding=(6, 1), font=('Microsoft YaHei UI', 9))
        style.configure('TButton', background=c['surface'], borderwidth=1, padding=(9, 6), width=0,
                        bordercolor=c['input'], lightcolor=c['input'], darkcolor=c['input'],
                        relief='solid', focusthickness=2, focuscolor=c['accent'])
        style.map('TButton',
                  background=[('disabled', c['bg']), ('pressed', c['selected']), ('active', c['hover'])],
                  foreground=[('disabled', c['muted'])],
                  bordercolor=[('disabled', c['line']), ('focus', c['accent']), ('active', c['accent'])],
                  lightcolor=[('disabled', c['line']), ('focus', c['accent']), ('active', c['accent'])],
                  darkcolor=[('disabled', c['line']), ('focus', c['accent']), ('active', c['accent'])])
        style.configure('Primary.TButton', background=c['accent'], foreground=c['onaccent'],
                        font=('Microsoft YaHei UI', 10, 'bold'), padding=(9, 6))
        style.map('Primary.TButton',
                  background=[('disabled', c['hover']), ('pressed', c['selected']), ('active', c['accent'])],
                  bordercolor=[('disabled', c['line']), ('!disabled', c['accent'])],
                  foreground=[('disabled', c['muted']), ('pressed', c['text']),
                              ('!disabled', c['onaccent'])])
        # Secondary actions remain quiet, but have a visible boundary even without hover.
        style.configure('Compact.TButton', background=c['surface'], foreground=c['text'],
                        padding=(7, 4), font=('Microsoft YaHei UI', 9))
        style.configure('Detail.TButton', background=c['surface'], foreground=c['accent'],
                        padding=(4, 3), font=('Microsoft YaHei UI', 9))
        style.configure('Selected.Compact.TButton', background=c['selected'],
                        foreground=c['accent'], bordercolor=c['accent'],
                        lightcolor=c['accent'], darkcolor=c['accent'])
        style.map('Selected.Compact.TButton',
                  background=[('pressed', c['selected']), ('active', c['selected'])],
                  foreground=[('!disabled', c['accent'])])
        style.configure('TEntry', fieldbackground=c['surface'], foreground=c['text'],
                        insertcolor=c['text'], padding=(6, 5), bordercolor=c['input'])
        style.map('TEntry', bordercolor=[('focus', c['accent'])],
                  selectbackground=[('!disabled', c['selected'])],
                  selectforeground=[('!disabled', c['text'])])
        style.configure('Invalid.TEntry', bordercolor=c['error'])
        style.map('Invalid.TEntry', bordercolor=[('focus', c['error'])])
        style.configure('TCombobox', fieldbackground=c['surface'], background=c['surface'],
                        foreground=c['text'], arrowcolor=c['text'], padding=(6, 5))
        style.map('TCombobox', fieldbackground=[('readonly', c['surface'])],
                  foreground=[('readonly', c['text'])])
        style.configure('TCheckbutton', background=c['surface'], padding=(0, 5))
        style.map('TCheckbutton', background=[('active', c['surface'])])
        style.configure('TNotebook', background=c['bg'], borderwidth=0)
        style.configure('TNotebook.Tab', background=c['bg'], padding=(12, 8))
        style.map('TNotebook.Tab', background=[('selected', c['surface'])],
                  foreground=[('selected', c['text']), ('!selected', c['muted'])])
        style.configure('Treeview', background=c['surface'], fieldbackground=c['surface'],
                        foreground=c['text'], rowheight=round(32 * self.ui_scale),
                        font=('Microsoft YaHei UI', 9), borderwidth=0)
        style.configure('Treeview.Heading', background=c['hover'], foreground=c['text'],
                        padding=(7, 7), font=('Microsoft YaHei UI', 9))
        style.map('Treeview', background=[('selected', c['selected'])],
                  foreground=[('selected', c['text'])])
        style.configure('TScrollbar', background=c['hover'], troughcolor=c['bg'],
                        arrowcolor=c['muted'], bordercolor=c['line'])
        style.configure('TSeparator', background=c['line'])
        for key, color in CHANNEL_COLORS[self.theme].items():
            style.configure(f'{key}.TLabel', foreground=color, background=c['surface'])
        self.root.option_add('*TCombobox*Listbox.background', c['surface'])
        self.root.option_add('*TCombobox*Listbox.foreground', c['text'])
        self._plain_canvases[:] = [canvas for canvas in self._plain_canvases if canvas.winfo_exists()]
        self._text_widgets[:] = [text for text in self._text_widgets if text.winfo_exists()]
        for canvas in self._plain_canvases:
            canvas.configure(bg=c['surface'])
        for text in self._text_widgets:
            text.configure(bg=c['surface'], fg=c['text'], insertbackground=c['text'],
                           selectbackground=c['selected'], selectforeground=c['text'])
        if hasattr(self, 'main_panes'):
            self.main_panes.configure(bg=c['bg'])
        self._reset_feedback_style()

    @staticmethod
    def _wrap(parent, text=None, variable=None, style='Muted.TLabel'):
        label = ttk.Label(parent, text=text, textvariable=variable, style=style,
                          wraplength=300, justify='left')
        def wrap(event):
            width = max(60, event.width - 2)
            if int(label.cget('wraplength')) != width:
                label.configure(wraplength=width)
        label.bind('<Configure>', wrap)
        return label

    def _disclosure(self, parent, title):
        """Presentation-only folding; children and their input state are never recreated."""
        container = ttk.Frame(parent, style='Surface.TFrame')
        container.pack(fill='x', pady=(4, 0))
        body = ttk.Frame(container, style='Surface.TFrame', padding=(0, 4, 0, 4))
        button = ttk.Button(container, text='▸ ' + title, style='Compact.TButton')
        button.pack(anchor='w')
        opened = False
        def toggle():
            nonlocal opened
            opened = not opened
            if opened:
                body.pack(fill='x')
            else:
                body.pack_forget()
            button.configure(text=('▾ ' if opened else '▸ ') + title)
        button.configure(command=toggle)
        return body, button

    def _scroll_surface(self, parent):
        holder = ttk.Frame(parent, style='Surface.TFrame')
        holder.pack(fill='both', expand=True)
        canvas = tk.Canvas(holder, bg=self.colors['surface'], highlightthickness=0, width=1, height=1)
        self._plain_canvases.append(canvas)
        bar = ttk.Scrollbar(holder, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        canvas.grid(row=0, column=0, sticky='nsew')
        bar.grid(row=0, column=1, sticky='ns')
        content = ttk.Frame(canvas, style='Surface.TFrame', padding=16)
        item = canvas.create_window(0, 0, window=content, anchor='nw')
        pending = None
        bounds = None
        def measure():
            nonlocal pending, bounds
            pending = None
            current = canvas.bbox('all')
            if current != bounds:
                canvas.configure(scrollregion=current)
                bounds = current
            if content.winfo_reqheight() <= canvas.winfo_height():
                canvas.yview_moveto(0)
        def size_content(_event=None):
            nonlocal pending
            if pending is None:
                pending = canvas.after_idle(measure)
        def size_canvas(event):
            if int(float(canvas.itemcget(item, 'width'))) != event.width:
                canvas.itemconfigure(item, width=event.width)
            size_content()
        def dispose(event):
            nonlocal pending
            if event.widget is canvas and pending is not None:
                canvas.after_cancel(pending)
                pending = None
        canvas.bind('<Destroy>', dispose, add='+')
        content.bind('<Configure>', size_content)
        canvas.bind('<Configure>', size_canvas)
        return content, canvas

    def _bind_local_wheel(self, content, canvas):
        tag = f'WorkbenchWheel_{id(canvas)}'
        self._wheel_tags.append(tag)
        def wheel(event):
            hovered = canvas.winfo_containing(event.x_root, event.y_root)
            plot = getattr(hovered, '_workbench_plot_canvas', None)
            if plot is not None:
                return plot.scroll_event_windows(event)
            bounds = canvas.bbox('all')
            if bounds and bounds[3] > canvas.winfo_height() and event.delta:
                canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
                return 'break'
        command = self.root.bind_class(tag, '<MouseWheel>', wheel)
        def cleanup(event):
            if event.widget is canvas:
                self.root.unbind_class(tag, '<MouseWheel>')
                self.root.deletecommand(command)
                if tag in self._wheel_tags:
                    self._wheel_tags.remove(tag)
                if canvas in self._plain_canvases:
                    self._plain_canvases.remove(canvas)
        canvas.bind('<Destroy>', cleanup, add='+')
        def attach(widget):
            # Trees and their scrollbars handle their own scrolling.
            if (isinstance(widget, (ttk.Treeview, tk.Text, ttk.Scrollbar))
                    or hasattr(widget, '_workbench_plot_canvas')):
                return
            widget.bindtags((tag,) + widget.bindtags())
            for child in widget.winfo_children():
                attach(child)
        attach(content)
        canvas.bindtags((tag,) + canvas.bindtags())

    def _new_window(self, title, width=1000, height=700):
        self._preview_windows[:] = [window for window in self._preview_windows if window.winfo_exists()]
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.title(title)
        window.configure(bg=self.colors['bg'])
        left, top, right, bottom = work_area(self.root)
        w = min(round(width * self.ui_scale), right-left-40)
        h = min(round(height * self.ui_scale), bottom-top-70)
        x = max(left+10, min(self.root.winfo_rootx()+30, right-w-20))
        y = max(top+10, min(self.root.winfo_rooty()+25, bottom-h-45))
        window.geometry(f'{w}x{h}+{x}+{y}')
        window.minsize(min(w, 720), min(h, 450))
        window.transient(self.root)
        window._return_focus = self.root.focus_get()
        window.protocol('WM_DELETE_WINDOW', lambda: self._close_auxiliary(window, True))
        window.bind('<Escape>', lambda _e: self._close_auxiliary(window, True))
        return window

    def _tree(self, parent, columns, height=6):
        holder = ttk.Frame(parent, style='Surface.TFrame')
        holder.pack(fill='both', expand=True, pady=(5, 8))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        tree = ttk.Treeview(holder, columns=[c[0] for c in columns], show='headings', height=height)
        for key, text, width in columns:
            tree.heading(key, text=text)
            tree.column(key, width=round(width * self.ui_scale), minwidth=round(65 * self.ui_scale),
                        anchor='w' if key in ('name', 'status', 'band') else 'e')
        vertical = ttk.Scrollbar(holder, command=tree.yview)
        horizontal = ttk.Scrollbar(holder, orient='horizontal', command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky='nsew')
        vertical.grid(row=0, column=1, sticky='ns')
        horizontal.grid(row=1, column=0, sticky='ew')
        return tree

    def _build_details(self):
        self.detail_window = self._new_window('结果详情', 1100, 740)
        self.detail_window.protocol('WM_DELETE_WINDOW', self._close_details)
        self.detail_window.bind('<Escape>', lambda _e: self._close_details())
        self.details_return_button = ttk.Button(self.detail_window, text='返回工作台', command=self._close_details)
        self.details_return_button.pack(side='bottom', anchor='e', padx=14, pady=(0, 10))
        self.details_notebook = ttk.Notebook(self.detail_window)
        self.details_notebook.pack(fill='both', expand=True, padx=12, pady=10)
        self.detail_pages = {}
        for key, title in (('channels', '各路与标定'), ('metrics', '完整评价与色度'),
                           ('sources', '原始五色光谱'), ('calibration_groups', '十一组标定谱'),
                           ('quality', '提示与诊断')):
            page = ttk.Frame(self.details_notebook, style='Surface.TFrame', padding=12)
            self.details_notebook.add(page, text=title)
            self.detail_pages[key] = page
        self.details_notebook.enable_traversal()
        page = self.detail_pages['channels']
        self._wrap(page, text='目标值只在有效标定范围内反查。选择一行查看完整原因；'
                   '所有数值保持完整计算精度导出。').pack(fill='x')
        self.result_tree = self._tree(page, (
            ('name', '通道', 95), ('peak', '峰位 / nm', 90), ('max', '最大峰值', 110),
            ('coefficient', '贡献系数', 100), ('target', '目标峰值', 110),
            ('pwm', '目标档位', 90), ('status', '状态', 250)), 5)
        self.result_tree.bind('<<TreeviewSelect>>', self._select_channel_detail)
        self._wrap(page, variable=self.channel_detail_text).pack(fill='x', pady=(3, 12))
        self.calibration_tree = self._tree(page, (
            ('name', '通道 / 标定文件', 260), ('pwm', '实际档位范围', 130),
            ('peak', '实测峰值范围', 160), ('status', '映射来源 / 单位', 220)), 5)
        page = self.detail_pages['metrics']
        self.metric_tree = self._tree(page, (
            ('name', '指标', 190), ('theory', '理论原波段', 180),
            ('matched', '理论（验证公共波段）', 200), ('actual', '实测公共波段', 180)), 9)
        self.color_tree = self._tree(page, (
            ('name', '光谱', 110), ('band', '比较波段 / nm', 140), ('x', 'x', 85), ('y', 'y', 85),
            ('cct', 'CCT / K', 90), ('duv', 'Duv', 90), ('delta', 'Δu′v′', 95),
            ('status', 'CCT 适用性', 260)), 5)
        self._wrap(page, text='色差只对照同波段标准；“—”表示不适用或尚无结果。'
                   '分波段误差、采样说明和原始诊断见“提示与诊断”。').pack(fill='x')
        page = self.detail_pages['sources']
        self.source_figure = Figure(figsize=(9, 4), dpi=100, constrained_layout=True)
        self.ax_sources = self.source_figure.add_subplot(111)
        self.source_canvas = WorkbenchCanvas(self.source_figure, master=page)
        self.source_canvas.get_tk_widget().pack(fill='both', expand=True)
        self._toolbar(page, self.source_canvas)
        self._build_calibration_groups(self.detail_pages['calibration_groups'])
        page = self.detail_pages['quality']
        self.quality_text = self._text_area(page)
        self.diagnostics_button = ttk.Button(page, text='复制诊断文本', command=self._copy_diagnostics)
        self.diagnostics_button.pack(anchor='e', pady=(8, 0))
        self._update_detail_views()

    def _text_area(self, parent):
        holder = ttk.Frame(parent, style='Surface.TFrame')
        holder.pack(fill='both', expand=True)
        text = tk.Text(holder, wrap='word', relief='flat', borderwidth=0,
                       font=('Microsoft YaHei UI', 10), padx=12, pady=10,
                       bg=self.colors['surface'], fg=self.colors['text'], height=5)
        text.pack(side='left', fill='both', expand=True)
        bar = ttk.Scrollbar(holder, command=text.yview)
        bar.pack(side='right', fill='y')
        text.configure(yscrollcommand=bar.set, state='disabled')
        self._text_widgets.append(text)
        return text

    def _set_text(self, widget, content):
        old_view = widget.yview()
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        widget.insert('1.0', content)
        widget.configure(state='disabled')
        if old_view:
            widget.yview_moveto(old_view[0])

    def _show_details(self, page='metrics'):
        if page == 'calibration_groups':
            self._verify_calibration_view()
        # Dirty measured inputs must not prevent inspecting valid theory.
        if self.reconstruction is not None:
            if not self._ensure_current():
                return
            if self.validation is not None and not self._ensure_current(include_validation=True):
                self._update_detail_views()
        self._details_return_focus = self.root.focus_get()
        self._update_detail_views()
        self.details_notebook.select(self.detail_pages[page])
        self.detail_window.deiconify()
        self.detail_window.lift()
        self.details_notebook.focus_set()
        if page == 'calibration_groups':
            self._draw_calibration_groups()

    def _close_details(self):
        self.detail_window.withdraw()
        widget = getattr(self, '_details_return_focus', None)
        if widget is not None and widget.winfo_exists():
            widget.focus_set()

    def _show_diagnostics(self):
        self._show_details('quality')

    def _show_channel(self, key):
        self._show_details('channels')
        if self.result_tree.exists(key):
            self.result_tree.selection_set(key)
            self.result_tree.see(key)
            self._select_channel_detail()
        else:
            self.channel_detail_text.set(self.channel_status_vars[key].get())

    def _select_channel_detail(self, _event=None):
        selected = self.result_tree.selection()
        if selected:
            self.channel_detail_text.set(self._channel_details.get(selected[0], ''))

    def _copy_diagnostics(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.quality_text.get('1.0', 'end-1c'))
        self.status_text.set('已复制诊断文本。')
        self._copy_feedback(self.diagnostics_button, '已复制诊断文本', '复制诊断文本')

    def _copy_feedback(self, button, message, original):
        self._feedback(message)

    @staticmethod
    def _button_pointer(event):
        event.widget.configure(cursor='' if event.widget.instate(['disabled']) else 'hand2')

    @staticmethod
    def _activate_button(event):
        if not event.widget.instate(['disabled']):
            event.widget.invoke()
        return 'break'

    def _sync_pwm_action(self, key):
        value = self.target_pwm_vars[key].get()
        self.target_pwm_action_vars[key].set(value if value == '未计算' else value + ' ›')

    def _toolbar(self, parent, canvas, compact=False):
        frame = ttk.Frame(parent, style='Surface.TFrame')
        frame.pack(fill='x')
        # Use Matplotlib's navigation state with accessible, themed text controls.
        toolbar = WorkbenchToolbar(canvas, frame, pack_toolbar=False)
        buttons = {}
        mode = tk.StringVar()
        for key, text, callback in (('home', '复位', toolbar.home), ('back', '后退', toolbar.back),
                                   ('pan', '平移', toolbar.pan), ('zoom', '框选缩放', toolbar.zoom),
                                   ('save', '保存图形…', toolbar.save_figure)):
            button = ttk.Button(frame, text=text, style='Compact.TButton', command=callback,
                                width=9 if key in ('zoom', 'save') else 5)
            button.pack(side='left', padx=(0, 5))
            buttons[key] = button
        # A second row avoids hiding the save button on narrow windows.
        if not compact:
            ttk.Label(parent, textvariable=mode, style='Muted.TLabel').pack(anchor='w', pady=(3, 0))
        self.toolbar_controls[toolbar] = {'buttons': buttons, 'mode': mode, 'frame': frame}
        toolbar.on_state_changed = self._refresh_toolbar_mode
        self._refresh_toolbar_mode(toolbar)
        return toolbar

    def _refresh_toolbar_mode(self, toolbar):
        controls = self.toolbar_controls[toolbar]
        # The backend updates history after mouse-driven navigation as well.
        back = controls['buttons']['back']
        disabled = not toolbar.can_go_back
        back.state(['disabled'] if disabled else ['!disabled'])
        if disabled:
            back.configure(cursor='')
        current = str(toolbar.mode)
        for key, expected, label in (('pan', 'pan/zoom', '平移'), ('zoom', 'zoom rect', '框选缩放')):
            selected = current == expected
            controls['buttons'][key].configure(
                text=('✓ ' if selected else '') + label,
                style='Selected.Compact.TButton' if selected else 'Compact.TButton')
        controls['mode'].set('平移中 · 再点“平移”退出' if current == 'pan/zoom' else
                             '框选缩放中 · 再点“框选缩放”退出' if current == 'zoom rect' else
                             '滚轮缩放 · 拖动前选择“平移”或“框选缩放”')

    def _build_plot(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)
        self.figure = Figure(figsize=(8, 4.8), dpi=100, constrained_layout=True)
        grid = self.plot_grid = self.figure.add_gridspec(2, 1, height_ratios=(3.5, 1))
        self.ax_spectrum = self.figure.add_subplot(grid[0])
        self.ax_residual = self.figure.add_subplot(grid[1], sharex=self.ax_spectrum)
        self.canvas = WorkbenchCanvas(self.figure, master=parent)
        self.canvas.settled_container = True
        self.canvas.get_tk_widget().grid(row=0, column=0, sticky='nsew')
        toolbar_holder = ttk.Frame(parent, style='Surface.TFrame')
        toolbar_holder.grid(row=1, column=0, sticky='ew')
        self.plot_toolbar = self._toolbar(toolbar_holder, self.canvas, compact=True)

    def _style_axes(self, axis):
        c = self.colors
        axis.set_facecolor(c['surface'])
        axis.figure.set_facecolor(c['surface'])
        for name in ('top', 'right', 'left'):
            axis.spines[name].set_visible(False)
        axis.spines['bottom'].set_color(c['line'])
        axis.tick_params(colors=c['muted'], labelsize=9, length=0, pad=6)
        axis.xaxis.label.set_color(c['muted'])
        axis.yaxis.label.set_color(c['muted'])
        axis.title.set_color(c['text'])
        axis.grid(axis='y', color=c['line'], linewidth=.65)
        axis.set_axisbelow(True)

    def _draw_placeholder(self):
        self._draw_results()

    def _draw_results(self, preserve_view=False):
        if not hasattr(self, '_spectrum_presenter'):
            self._spectrum_presenter = SpectrumPresenter(self)
        self._spectrum_presenter.update(preserve_view=preserve_view)

    def _on_theory_visibility_changed(self, *_args):
        # Presentation only: no invalidation, disk access, calculation or navigation reset.
        self.residual_caption.set(
            '残差 = 标准 − 理论 / 实测；正值表示不足。' if self.show_theory_var.get() else
            '残差 = 标准 − 实测；理论曲线及理论残差已隐藏。')
        self._draw_results(preserve_view=not self._auto_theory_change)
        if not self._auto_theory_change:
            self._theory_chosen = True
            self._save_preferences()

    def _on_residual_visibility_changed(self, *_args):
        self._draw_results(preserve_view=True)
        self._save_preferences()

    def _toggle_theme(self, persist=True):
        self.theme = 'dark' if self.theme == 'light' else 'light'
        self._configure_style()
        self.theme_button.configure(text='外观：浅色' if self.theme == 'light' else '外观：深色')
        self._draw_results(preserve_view=True)
        self._draw_prediction()
        self._draw_calibration_groups()
        self._draw_transfer()
        self._refresh_workflow()
        for window in (self.detail_window, self._settings_window, self._prediction_window,
                       self.transfer_window, *self._preview_windows):
            if window is not None and window.winfo_exists():
                window.configure(bg=self.colors['bg'])
        if persist:
            self._save_preferences()

    def _show_input_hint(self, key):
        if not any(v.get() for v in self.actual_error_vars.values()):
            self.actual_input_message.set('')

    def _on_actual_edit(self, key):
        if getattr(self, '_session_restoring', False):
            return True
        text = self.actual_level_vars[key].get().strip()
        valid = not text or (re.fullmatch(r'[0-9]{1,4}', text) is not None and int(text) <= 4095)
        self.actual_level_entries[key].configure(style='TEntry' if valid else 'Invalid.TEntry')
        self.actual_error_vars[key].set('' if valid else
            f'{self.domain.LED_CHANNEL[key]}：请输入 0–4095 整数，未知留空。')
        self.actual_input_message.set(next((v.get() for v in self.actual_error_vars.values() if v.get()), ''))
        self._refresh_busy_controls()
        return valid

    def _validate_actual_inputs(self):
        invalid = [spec.key for _, spec in self.display_specs
                   if not self._on_actual_edit(spec.key)]
        if invalid:
            entry = self.actual_level_entries[invalid[0]]
            self.controls_canvas.yview_moveto(0)
            entry.focus_set()
            entry.selection_range(0, 'end')
            self.status_text.set('请修正标记的实际档位，再验证本次测量。')
            return False
        return True

    def _refresh_file_labels(self):
        if getattr(self, '_session_restoring', False):
            return
        source = Path(self.combined_path.get()).name if self.combined_path.get() else '未选择'
        target = Path(self.target_path.get()).name if self.target_path.get() else '未选择'
        shortened = target if len(target) <= 28 else target[:14] + '…' + target[-10:]
        self.context_text.set(f'标准：{shortened}')
        measured = Path(self.measured_path.get()).name if self.measured_path.get() else '未选择实测光谱'
        self.measured_name.set(measured if len(measured) <= 30 else measured[:15] + '…' + measured[-10:])
        if hasattr(self, 'report_button'):
            self._refresh_busy_controls()

    def _present_task_state(self):
        r, v = self.reconstruction, self.validation
        busy, dirty = self._busy, self._validation_dirty
        measured = bool(self.measured_path.get().strip())
        if r is None:
            if self.calibration:
                record = '标定已就绪 · 点击顶部“生产工作台”继续。'
            else:
                record = '数据已就绪，请计算配比。' if self.combined_path.get() and self.target_path.get() else \
                         '请选择标准光谱与五色基底。'
        elif dirty:
            record = '实测输入已修改，请重新验证；旧实测评价已移除。'
        elif v is not None:
            count = sum(level is not None for level in v.actual_levels)
            record = f'已验证 · {v.validated_at.replace("T", " ")} · 实际档位 {count}/5 已记录'
        else:
            record = '实测已选择，可验证本次测量。' if measured else '配比已计算，请选择本次实测并记录实际档位。'
        self.record_text.set(record)
        relevant = [n for n in self.notices if n.scope != 'calibration' and n.severity != 'info']
        issue = min(relevant, key=lambda n: 0 if n.severity == 'error' else 1) if relevant else None
        invalid = self.actual_input_message.get()
        if busy:
            title = {'solve': '正在计算配比…', 'validate': '正在验证本次测量…',
                     'predict': '正在预测下一轮档位…', 'export': '正在导出已捕获的测量记录…',
                     'calibrate': '正在读取十一组标定光谱…',
                     'group_transfer': '正在生成分组建议…',
                     'group_refine': '正在计算本轮小步调优…',
                     'group_measurement': '正在保存并比较本组实测…',
                     'group_export': '正在导出分组记录…',
                     'session_restore': '正在恢复历史会话…',
                     'group_compare': '正在对比十一组与标准光谱…'}.get(
                         self._busy_kind, '正在处理…')
            severity = 'info'
        elif invalid:
            title, severity = invalid, 'error'
        elif self._task_error:
            title, severity = self._task_error, 'error'
        elif dirty:
            title, severity = record, 'warning'
        elif issue:
            title, severity = issue.title, issue.severity
        else:
            title, severity = record, 'info'
        self.notice_text.set(('! ' if severity != 'info' else '') + title)
        self.notice_severity = severity
        self.notice_label.configure(style='Warning.TLabel' if severity != 'info' else 'Notice.TLabel')
        if severity == 'info':
            self.notice_detail_button.grid_remove()
        else:
            self.notice_detail_button.grid()
        self.action_hint.set('处理中；可继续查看' if busy else
                             '先计算配比，再验证实测' if r is None else
                             '请先选择实测文件' if not measured else
                             '请修正标记的实际档位' if invalid else
                             '输入已修改，需重新验证' if dirty else
                             '可导出报告或预测下一轮' if v else '留空档位将记录为未知')
        self.export_hint.set(
            f'本次报告：{Path(v.measured_source_path).name[:32]} · 未设置合格阈值' if v is not None else
            '实测待重新验证，暂不可导出' if dirty else
            '无有效实测：可导出理论数据，PDF 需先验证' if r else '先完成配比计算')
        self.plot_heading.configure(text='实测对比' if v else '光谱对比')

    def _refresh_workflow(self):
        self._refresh_calibration_groups()
        self._refresh_prediction_state()
        result = self.reconstruction
        has_result = result is not None
        for button in self.target_pwm_buttons.values():
            button.state(['!disabled'] if has_result else ['disabled'])
        for button in self.target_pwm_buttons.values():
            if button.instate(['disabled']):
                button.configure(cursor='')
        self.solve_button.configure(style='Compact.TButton' if has_result else 'Primary.TButton')
        self._refresh_file_labels()
        self.notices = self._collect_notices()
        if not has_result:
            for variable in self.target_peak_vars.values():
                variable.set('—')
            for variable in self.target_pwm_vars.values():
                variable.set('未计算')
            for variable in self.channel_status_vars.values():
                variable.set('结果已清除，请重新计算配比。')
            self.peak_unit_text.set('目标峰值单位随数据；先选择数据并计算。')
        self._refresh_summary()
        self._update_detail_views()
        self._refresh_busy_controls()

    def _collect_notices(self):
        result = self.reconstruction
        if result is None:
            return [Notice('info', '选择光谱后计算配比；有目标档位需求时加载单路标定。',
                           '在“数据与标定”检查文件、列和单位。更改输入后旧结果会失效。')]
        notices = []
        if self._validation_dirty:
            notices.append(Notice('warning', '实测输入已修改，请重新验证；旧实测评价已移除。',
                                  '理论仍然有效；重新验证后再导出当前测量记录。'))
        if not result.units_compatible:
            units = ', '.join(sorted({d.get('unit', '') for d in result.input_details if d.get('unit')}))
            notices.append(Notice('warning', '单位不一致：仅比较原始数值，目标档位不可用。',
                                  f'输入单位：{units}。请核实测量量与条件，不要只修改表头。'))
        plans = self.domain.channel_plans(result, self.calibration, self.calibration_errors)
        if result.units_compatible and any(plan.level is None for plan in plans):
            missing = sum(plan.level is None for plan in plans)
            invalid = bool(self.calibration_errors) or any(
                plan.level is None and plan.calibration_status != '未标定' for plan in plans)
            notices.append(Notice('warning' if invalid else 'info',
                f'{missing} 路目标档位不可用；点击对应档位查看原因。',
                '\n'.join(f'{self.domain.LED_CHANNEL[s.key]}：{plans[i].calibration_status}'
                          for i, s in self.display_specs if plans[i].level is None),
                scope='calibration'))
        if result.matrix_rank < 5 or result.normalized_condition > 1e6:
            notices.append(Notice('warning', '五色基底相关性较强，系数需要谨慎解释。',
                                  f'矩阵秩 {result.matrix_rank}；归一化条件数 {result.normalized_condition:g}'))
        for name, wave in [('理论', result.wavelengths)] + (
                [('实测', self.validation.wavelengths)] if self.validation else []):
            if wave[0] > 380 or wave[-1] < 780:
                notices.append(Notice('warning', f'{name}只覆盖局部波段，不能代表完整可见光。',
                                      self.domain._coverage_note(wave)))
        details = list(result.input_details) + (list(self.validation.input_details) if self.validation else [])
        quality = []
        for item in details:
            quality.extend(note for note in item.get('warnings', ()) if any(
                token in note for token in ('负强度', '非有限', '重复波长', '未识别强度单位', '采样间隔超过')))
        if quality:
            notices.append(Notice('warning', '输入存在数据质量或单位提示，请核查诊断。',
                                  '\n'.join(dict.fromkeys(quality))))
        if self.validation and any('单位不一致' in s or '单位未知' in s for s in self.validation.warnings):
            notices.append(Notice('warning', '实测单位尚未确认可比，请核查诊断。',
                                  '\n'.join(self.validation.warnings)))
        notices.append(Notice('info', '理论与实测按公共波段评价；未设置合格阈值。',
                              '计算完成、相关系数较高或系数在范围内都不表示硬件合格。'))
        return notices

    def _refresh_summary(self):
        r, v = self.reconstruction, self.validation
        # When measured coverage narrows, compare theory and measured on exactly the same band.
        metrics = {'theory': v.theoretical_metrics if v is not None else (r.metrics if r else None),
                   'actual': v.metrics if v else None}
        for stage in ('theory', 'actual'):
            metric = metrics[stage]
            wave = v.wavelengths if v else (r.wavelengths if r and stage == 'theory' else None)
            label = '理论' if stage == 'theory' else '实测'
            state = ('待重新验证' if stage == 'actual' and self._validation_dirty else
                     '未验证' if stage == 'actual' else '未计算')
            self.band_vars[stage].set(f'{label} {wave[0]:g}–{wave[-1]:g} nm' if wave is not None else
                                      f'{label} · {state}')
            if metric is None:
                values = ('—', '—', '—')
            else:
                percent = lambda value: display_number(value, 2) + '%' if math.isfinite(value) else '不适用'
                values = (percent(metric.relative_rmse_percent),
                          display_number(metric.correlation, 4),
                          percent(metric.integral_error_percent))
            for key, value in zip(('relative', 'correlation', 'integral'), values):
                self.summary_metric_vars[stage, key].set(value)
        if v is not None:
            from ratio_report import _comparison_status
            comparable, _ = _comparison_status(v)
            if not comparable:
                for key in ('relative', 'correlation', 'integral'):
                    self.summary_metric_vars['actual', key].set('—')
        self.comparison_caption.set(
            self.band_vars['actual'].get() + (f' · 差值单位：{v.unit or "未确认"}' if v else '') +
            ' · 正值表示实测偏低')

    def _update_result_table(self):
        r = self.reconstruction
        if r is None:
            return
        self.result_tree.delete(*self.result_tree.get_children())
        plans = self.domain.channel_plans(r, self.calibration, self.calibration_errors)
        self._channel_details.clear()
        for index, spec in self.display_specs:
            plan = plans[index]
            pwm = str(plan.level) if plan.level is not None else '不可用'
            detail = f'{self.domain.LED_CHANNEL[spec.key]} {spec.display_name}：{plan.model_status}；{plan.calibration_status}'
            if plan.note:
                detail += '\n' + plan.note
            self._channel_details[spec.key] = detail
            self.channel_status_vars[spec.key].set(detail)
            self.target_peak_vars[spec.key].set(display_number(r.target_peak_intensities[index], 4))
            self.target_pwm_vars[spec.key].set(pwm)
            self.result_tree.insert('', 'end', iid=spec.key, values=(
                f'{self.domain.LED_CHANNEL[spec.key]} {spec.display_name}',
                display_number(r.peak_wavelengths[index], 1), display_number(r.maximum_peak_intensities[index], 6),
                display_number(r.coefficients[index], 6), display_number(r.target_peak_intensities[index], 6),
                pwm, plan.calibration_status))
        self.peak_unit_text.set('目标峰值单位：' + (r.unit or '未知，需核实测量量'))
        self.warning_text.set('\n'.join(r.warnings))
        self._notice_items = list(r.warnings)

    def _update_metric_values(self, stage, metrics):
        values = (metrics.rmse, metrics.relative_rmse_percent, metrics.correlation,
                  metrics.optimal_scale, metrics.integral_error_percent)
        for label, value in zip(METRICS, values):
            self.metric_value_vars[stage, label].set(display_number(value, 6))

    def _update_color_text(self):
        self._update_detail_views()

    def _update_detail_views(self):
        if not hasattr(self, 'metric_tree'):
            return
        state = (self.reconstruction, self.validation, self.calibration, self.calibration_errors,
                 self._validation_dirty)
        previous = getattr(self, '_detail_state', None)
        if previous is not None and all(a is b for a, b in zip(state, previous)):
            return
        self._detail_state = state
        for tree in (self.metric_tree, self.color_tree, self.calibration_tree):
            tree.delete(*tree.get_children())
        r, v, api = self.reconstruction, self.validation, self.domain
        if r is None:
            self.color_text.set('')
            self._set_text(self.quality_text, '尚无配比结果。\n请选择数据并计算；单位、采样、标定和评价说明会在这里显示。')
            return
        metrics = [r.metrics, v.theoretical_metrics if v else None, v.metrics if v else None]
        self.metric_tree.insert('', 'end', values=('波段 / nm', f'{r.wavelengths[0]:g}–{r.wavelengths[-1]:g}',
            f'{v.wavelengths[0]:g}–{v.wavelengths[-1]:g}' if v else '未验证',
            f'{v.wavelengths[0]:g}–{v.wavelengths[-1]:g}' if v else '未验证'))
        for attr, title in (('rmse', 'RMSE'), ('relative_rmse_percent', '相对 RMSE / %'),
                            ('correlation', '相关系数'), ('integral_error_percent', '积分偏差 / %'),
                            ('optimal_scale', '最优尺度'), ('mae', 'MAE'), ('max_abs_error', '最大绝对误差'),
                            ('r_squared', 'R²'), ('scaled_rmse', '尺度修正 RMSE'),
                            ('reference_integral', '标准积分'), ('candidate_integral', '候选积分')):
            self.metric_tree.insert('', 'end', values=(title,) + tuple(
                display_number(getattr(m, attr), 6) if m else '未验证' for m in metrics))
        colors = [('标准', r.target_chromaticity, None, r.wavelengths),
                  ('理论', r.reconstructed_chromaticity, r.target_chromaticity, r.wavelengths)]
        if v:
            colors += [('验证标准', v.target_chromaticity, None, v.wavelengths),
                       ('同波段理论', v.theoretical_chromaticity, v.target_chromaticity, v.wavelengths),
                       ('实测', v.measured_chromaticity, v.target_chromaticity, v.wavelengths)]
        descriptions = []
        for name, color, reference, wave in colors:
            if color is None:
                continue
            self.color_tree.insert('', 'end', values=(
                name, f'{wave[0]:g}–{wave[-1]:g}', display_number(color.x, 6), display_number(color.y, 6),
                display_number(color.cct, 1), display_number(color.duv, 6),
                display_number(api.chromaticity_distance(color, reference), 6) if reference else '参考',
                color.cct_status))
            descriptions.append(f'{name}：{color.cct_status}')
        self.color_text.set('\n'.join(descriptions))
        for _, spec in self.display_specs:
            curve = self.calibration.get(spec.key)
            path = self.calibration_paths.get(spec.key, '')
            self.calibration_tree.insert('', 'end', values=(
                f'{api.LED_CHANNEL[spec.key]} · {Path(path).name if path else "未选择"}',
                f'{min(p[0] for p in curve)}–{max(p[0] for p in curve)}' if curve else '—',
                f'{min(p[1] for p in curve):.6g}–{max(p[1] for p in curve):.6g}' if curve else '—',
                f'{curve.mapping_source} / {curve.unit or "单位未知"}' if curve else
                self.calibration_errors.get(spec.key, '未标定')))
        notices = self._collect_notices()
        if not hasattr(self, '_program_information'):
            # UI diagnostics describe this running build; export still verifies provenance afresh.
            self._program_information = api.build_information()
        plans = api.channel_plans(r, self.calibration, self.calibration_errors)
        payload = {
            '程序': self._program_information,
            '理论说明': r.warnings,
            '矩阵': {'秩': r.matrix_rank, '条件数': r.matrix_condition,
                      '归一化条件数': r.normalized_condition,
                      '无上限诊断RMSE': r.diagnostic_metrics.rmse},
            '输入质量与单位': r.input_details,
            '标定状态': [{'通道': api.LED_CHANNEL[s.key], **asdict(plans[i])} for i, s in self.display_specs],
            '标定测量': {s.key: api.calibration_record(self.calibration[s.key])
                         for _, s in self.display_specs if s.key in self.calibration},
            '理论分波段误差': [asdict(b) for b in r.metrics.bands],
            '实测状态': '待重新验证' if self._validation_dirty else ('已验证' if v else '未验证'),
            '实测输入': v.input_details if v else [],
            '实测说明': v.warnings if v else [],
            '实测记录时间': v.validated_at if v else '',
            '实际档位记录': {api.LED_CHANNEL[s.key]: v.actual_levels[i] for i, s in self.display_specs} if v else {},
            '实测分波段误差': [asdict(b) for b in v.metrics.bands] if v else [],
            '理论验证公共波段误差': [asdict(b) for b in v.theoretical_metrics.bands]
            if v and v.theoretical_metrics else [],
            '色度适用性': descriptions,
        }
        introduction = '\n\n'.join(
            f'【{"需核查" if n.severity != "info" else "说明"}】{n.title}\n{n.detail}' for n in notices)
        self._set_text(self.quality_text, introduction + '\n\n完整记录\n' +
                       json.dumps(payload, ensure_ascii=False, indent=2))

    def _show_help(self):
        if getattr(self, '_help_window', None) is not None and self._help_window.winfo_exists():
            self._help_window.deiconify()
            self._help_window.lift()
            return
        window = self._new_window('使用说明', 780, 620)
        self._help_window = window
        text = self._text_area(window)
        self._set_text(text,
            '开始使用\n\n'
            '1. “数据与标定”选择五色最大输出谱与标准谱。多列文件点“列预览”明确选择。'
            '有目标档位需求时加载各路标定 CSV，核对每列 PWM。\n\n'
            '十一组标定：在“单路标定”选择五个单路文件，每路11个实测列。按截图列顺序可填入预设映射；'
            '点“应用并标定”，不必先选择标准谱。工作台“十一组标定谱”可看每组五路或单路十一组，'
            '点“与标准对比”查看逐组五路叠加估计和标准的差异，可切原始强度或归一化谱形；'
            '若单位不同只想比较数字，勾选“仅比较数值（忽略单位）”后重新对比，不换算原单位。'
            '叠加估计需混光实测确认。'
            '显示完整组数/11和实测谱数/55；缺测不补曲线。\n\n'
            '2. 应用设置后点击“计算配比”。在左侧展开“理论配比与标定详情”查看目标峰值和档位；'
            '目标档位不能用时，点击该项查看具体原因。\n\n'
            '3. 根据设备条件调节光源，记录采集本次混光时的实际档位，选择实测文件并验证。'
            '0 是关闭，空白是未知；程序不控制硬件。\n\n'
            '4. 光谱、残差、同波段主要指标在原位置更新。完整评价、色度、原始五色曲线和诊断'
            '均有独立入口。没有应用阈值时不做合格判定。\n\n'
            '5. 改实际输入后，旧实测失效；改标准会清除旧对比、配比与验证并保留标定谱；'
            '改基底或标定参数会清除全部结果。'
            '验证与导出还会核对同一路径的文件内容。导出包含完整精度数据与图形。\n\n'
            '单位与示例\n\n'
            '随包 5LED02.csv 标注 mW/m²/nm，标准示例标注 mW/nm。默认拒绝直接拟合。'
            '仅比较原始数值需在设置中显式启用，该模式禁用硬件目标档位。不要只改表头绕过检查。\n\n'
            '键盘与外观\n\n'
            '计算、验证和预测在后台运行，底部显示进度。期间可以查看和编辑；'
            '修改相关输入会丢弃旧任务结果，需重新执行。一次只运行一个计算任务。\n\n'
            'Tab 依次输入 LED1–LED5；实际档位输入处 Enter 验证；Ctrl+Enter 验证；'
            '焦点落在按钮时 Enter / 空格执行该操作。Ctrl+O 打开数据设置；F1 打开说明；'
            'Esc 返回。明暗外观可随时切换并保存偏好。\n\n'
            '按钮与图形工具\n\n'
            '有边框的按钮可操作；灰色禁用按钮须先完成前置步骤。目标档位后的 › 可打开通道详情，'
            '“不可用 ›”也可点击查看原因。平移 / 框选缩放选中后显示 ✓；再点同一工具退出。'
            '后退仅在有可回退视图时启用。复制完成后在状态栏提示，不移动按钮。\n\n'
            '鼠标放在曲线坐标区，滚轮向上放大、向下缩小，以鼠标位置为中心。'
            '主光谱和残差同步缩放波长轴，纵轴只缩放鼠标所在子图；'
            '原始五色图与预测图同样支持。“后退”回到上一视图，“复位”恢复范围。\n\n'
            '取消图表上方“理论重建”，可同时隐藏理论曲线、理论残差及其图例，'
            '只看标准与实测；重新勾选恢复。切换不重算，保留缩放和实际记录。'
            '“保存图形”保存当前可见曲线，“导出数据”保留完整理论图形与数据。'
            '第一次验证后默认专注实测；主动选择的显示偏好跨次启动保留。'
            '“差值图”可独立收起；“专注看图”或 F11 收起输入栏，再次操作恢复。'
            '拖动中间分隔条可调整左右宽度。\n\n'
            '配比报告 PDF\n\n'
            '有有效实测时，“导出报告 PDF”只生成一页配比报告.pdf，标题为“实测光谱对比报告”。'
            '只记录最后一次有效实测与标准的对比、差异曲线、LED1–LED5 实际档位，'
            '以及相对 RMSE、积分偏差、相关系数。误差越小、积分偏差越接近 0 越好；'
            '相关系数只反映形状。报告按共同波段的原始强度比较，不做归一化，'
            '不受屏幕缩放或理论隐藏开关影响。单位不一致或未知时暂不评价重合程度。'
            '无有效实测时不生成 PDF，详细数据仍导出为原有文件。\n\n'
            '导出在后台生成，期间可继续查看。报告使用点击导出时的有效结果，'
            '导出期间编辑不会改变该记录；输入文件前后会再次核查。'
            '成功后在底部点击“打开报告”或“打开目录”。“导出数据”继续生成完整数据包。'
            '在“数据与标定 → 显示与交互”可关闭轻量动态效果；显示设置立即生效。\n\n'
            '下一轮档位预测\n\n'
            '完整记录五路实际档位并验证本次混光后，点击左侧底部“预测下一轮…”。'
            '标准、五色基底与实测的单位须明确且一致；有效标定优先，无标定可明确启用局部线性近似。'
            '默认每路最多调整当前档位的 20%，关闭通道保持关闭。建议单独显示，不覆盖实际记录。'
            '保持测量条件与稳定热状态，手动调档后重新采集、更新实际记录，再验证预测。'
            '预计误差不是硬件实测结果，不保证完全重合；不满足模型条件时提示补测。\n\n'
            f'版本 {self.domain.APP_VERSION} · {self.domain.BUILD_LABEL}')
        ttk.Button(window, text='关闭', command=lambda: self._close_auxiliary(window, True)).pack(
            anchor='e', padx=12, pady=12)
        self._preview_windows.append(window)
        window.deiconify()

    def _show_settings(self):
        if self._settings_window is not None and self._settings_window.winfo_exists():
            self._settings_window.deiconify()
            self._settings_window.lift()
            return
        self._settings_return_focus = self.root.focus_get()
        window = self._settings_window = self._new_window('数据与单路标定', 920, 720)
        # Draft variables are intentionally independent from computed configuration.
        config = self._configuration()
        self.settings_draft = {
            key: tk.StringVar(value=config[key]) for key in
            ('source_file', 'target_file', 'target_column', 'common_column_levels')}
        self.settings_draft['allow_unit_mismatch'] = tk.BooleanVar(value=config['allow_unit_mismatch'])
        self.settings_draft['calibration_paths'] = {
            spec.key: tk.StringVar(value=config['calibration_paths'].get(spec.key, ''))
            for spec in self.domain.COLOR_SPECS}
        self.settings_draft['calibration_mappings'] = {
            key: tk.StringVar(value=value) for key, value in config['calibration_mappings'].items()}
        self.settings_error = tk.StringVar()
        notebook = self.settings_notebook = ttk.Notebook(window)
        notebook.pack(fill='both', expand=True, padx=12, pady=12)
        notebook.enable_traversal()
        data_page = ttk.Frame(notebook, style='Surface.TFrame')
        cal_page = self.settings_calibration_page = ttk.Frame(notebook, style='Surface.TFrame')
        notebook.add(data_page, text='光谱数据')
        notebook.add(cal_page, text='五路标定 · 十一组')
        display_page = ttk.Frame(notebook, style='Surface.TFrame', padding=18)
        notebook.add(display_page, text='显示与交互')
        ttk.Label(display_page, text='显示偏好', style='Section.TLabel').pack(anchor='w')
        ttk.Checkbutton(display_page, text='减少动态效果', variable=self.reduce_motion_var,
                        command=self._motion_changed).pack(anchor='w', pady=(12, 4))
        self._wrap(display_page, text='关闭短暂强调和循环进度动效，保留完整状态文字。'
            '首次使用参考系统动画偏好。显示设置立即生效并保存，不改变计算参数。').pack(fill='x')
        ttk.Button(display_page, text='切换浅色 / 深色', command=self._toggle_theme).pack(anchor='w', pady=12)
        self._wrap(display_page, text='滚轮缩放 · 连续滚动合并为一次后退\n'
            'F11：专注看图 / 恢复输入区\nCtrl+Enter：验证本次测量\n'
            '左右分隔条可拖动；小窗口中验证与报告操作保持固定。').pack(fill='x')
        content, canvas = self._scroll_surface(data_page)
        self._settings_file_row(content, '五色最大输出光谱', self.settings_draft['source_file'])
        self._settings_file_row(content, '标准光谱', self.settings_draft['target_file'],
                                self.settings_draft['target_column'])
        ttk.Separator(content).pack(fill='x', pady=(8, 14))
        ttk.Label(content, text='单位与比较方式', style='Section.TLabel').pack(anchor='w')
        ttk.Checkbutton(content, text='仅比较原始数值（单位不一致时禁用目标档位）',
                        variable=self.settings_draft['allow_unit_mismatch']).pack(anchor='w', pady=(7, 3))
        self._wrap(content, text='默认核对单位。物理量不同的光谱不能直接比较；启用数值比较后，'
                   '十一组对比也只使用原数值，不换算单位；可另选归一化谱形。'
                   '未知档位不会自动估算。').pack(fill='x', pady=(3, 16))
        ttk.Button(content, text='生成合并模板 CSV…', command=self._generate_template).pack(anchor='w')
        self._wrap(content, text='设置在点击“应用”后生效。取消会保留工作台当前结果；应用修改后需重新计算。').pack(
            fill='x', pady=(14, 0))
        self._bind_local_wheel(content, canvas)
        content, canvas = self._scroll_surface(cal_page)
        ttk.Label(content, text='十一组 × 五路实测标定', style='Section.TLabel').pack(anchor='w')
        self._wrap(content, text='选择R、A、G、B、UV五份CSV，并核对各列档位。').pack(
                       fill='x', pady=(6, 8))
        self.eleven_mapping_button = ttk.Button(content, text='填入十一组列档位（按截图顺序）',
                                                command=self._fill_eleven_group_mapping)
        self.eleven_mapping_button.pack(anchor='w', pady=(0, 12))
        common, self.settings_common_button = self._disclosure(content, '高级：共用列档位')
        ttk.Entry(common, textvariable=self.settings_draft['common_column_levels']).pack(fill='x')
        self._wrap(common, text='可留空；逐路映射优先，不按强度重排。').pack(fill='x')
        for _, spec in self.display_specs:
            ttk.Separator(content).pack(fill='x', pady=(3, 6))
            row = ttk.Frame(content, style='Surface.TFrame')
            row.pack(fill='x', pady=(0, 5))
            ttk.Label(row, text=f'{self.domain.LED_CHANNEL[spec.key]}  {spec.display_name}',
                      style='Section.TLabel').pack(side='left')
            key = spec.key
            ttk.Button(row, text='清除此路', style='Compact.TButton',
                       command=lambda k=key: self._clear_draft_calibration(k)).pack(side='right')
            ttk.Button(row, text='检查列→PWM 对应…', style='Compact.TButton',
                       command=lambda k=key: self._preview_calibration(k)).pack(side='right', padx=6)
            path_row = ttk.Frame(content, style='Surface.TFrame')
            path_row.pack(fill='x')
            path_row.columnconfigure(0, weight=1)
            variable = self.settings_draft['calibration_paths'][key]
            ttk.Entry(path_row, textvariable=variable).grid(row=0, column=0, sticky='ew')
            ttk.Button(path_row, text='浏览…', command=lambda v=variable: self._choose_draft_file(v)).grid(
                row=0, column=1, padx=(7, 0))
            mapping_row = ttk.Frame(content, style='Surface.TFrame')
            mapping_row.pack(fill='x', pady=(4, 6))
            ttk.Label(mapping_row, text='该路列档位', style='Muted.TLabel').pack(side='left')
            ttk.Entry(mapping_row, textvariable=self.settings_draft['calibration_mappings'][key]).pack(
                side='left', fill='x', expand=True, padx=(10, 0))
        self._bind_local_wheel(content, canvas)
        self._wrap(window, variable=self.settings_error, style='Error.TLabel').pack(fill='x', padx=18)
        actions = ttk.Frame(window, padding=(12, 10, 12, 12))
        actions.pack(fill='x')
        ttk.Button(actions, text='取消', command=self._cancel_settings).pack(side='left')
        self.settings_apply_button = ttk.Button(actions, text='应用设置',
                                                command=self._apply_settings)
        self.settings_apply_button.pack(side='right', padx=(8, 0))
        ttk.Button(actions, text='应用并计算配比', style='Primary.TButton',
                   command=lambda: self._apply_settings(solve=True, background=True)).pack(side='right')
        self.settings_calibrate_button = ttk.Button(actions, text='应用并标定',
            command=self._apply_and_calibrate)
        self.settings_calibrate_button.pack(side='right', padx=(8, 8))
        window.protocol('WM_DELETE_WINDOW', self._cancel_settings)
        window.bind('<Escape>', lambda _e: self._cancel_settings())
        window.deiconify()
        window.grab_set()

    def _settings_file_row(self, parent, title, variable, column_variable=None):
        ttk.Label(parent, text=title, style='Section.TLabel').pack(anchor='w', pady=(5, 8))
        row = ttk.Frame(parent, style='Surface.TFrame')
        row.pack(fill='x')
        row.columnconfigure(0, weight=1)
        ttk.Entry(row, textvariable=variable).grid(row=0, column=0, sticky='ew')
        ttk.Button(row, text='浏览…', command=lambda: self._choose_draft_file(variable)).grid(
            row=0, column=1, padx=(8, 0))
        options = ttk.Frame(parent, style='Surface.TFrame')
        options.pack(fill='x', pady=(8, 12))
        if column_variable is not None:
            ttk.Label(options, text='强度列（单列可空）', style='Muted.TLabel').pack(side='left')
            ttk.Entry(options, textvariable=column_variable, width=5).pack(side='left', padx=8)
        ttk.Button(options, text='查看原始列与数据…', style='Compact.TButton', command=lambda: self._preview_file(
            variable, column_variable, title)).pack(side='left')
        copy_button = ttk.Button(options, text='复制完整路径', style='Compact.TButton',
                                 command=lambda: self._copy_path(variable, copy_button))
        copy_button.pack(side='right')

    def _choose_draft_file(self, variable):
        parent = self._settings_window if self._settings_window and self._settings_window.winfo_exists() else self.root
        path = filedialog.askopenfilename(parent=parent, title='选择光谱数据',
            filetypes=(('光谱数据', '*.csv *.txt *.tsv'), ('所有文件', '*.*')))
        if path:
            variable.set(path)

    def _copy_path(self, variable, button=None):
        self.root.clipboard_clear()
        self.root.clipboard_append(variable.get())
        if button is not None:
            self._copy_feedback(button, '已复制路径', '复制完整路径')

    def _clear_draft_calibration(self, key):
        self.settings_draft['calibration_paths'][key].set('')
        self.settings_draft['calibration_mappings'][key].set('')

    def _clear_calibration(self, key):
        self.calibration_paths.pop(key, None)
        self.calibration_file_vars[key].set('未选择标定文件')
        self.calibration_mapping_vars[key].set('')
        self._invalidate_all()

    def _cancel_settings(self):
        window = self._settings_window
        if window is not None and window.winfo_exists():
            window.grab_release()
            # Close previews connected to this draft before dropping its variables.
            for preview in self._preview_windows:
                if preview.winfo_exists() and getattr(preview, '_settings_preview', False):
                    preview.destroy()
            window.destroy()
        self._settings_window = None
        widget = getattr(self, '_settings_return_focus', None)
        if widget is not None and widget.winfo_exists():
            widget.focus_set()

    def _apply_settings(self, solve=False, background=False):
        draft = self.settings_draft
        try:
            self._column_number(draft['target_column'])
            self.domain.parse_calibration_mapping(draft['common_column_levels'].get())
            for _, spec in self.display_specs:
                try:
                    self.domain.parse_calibration_mapping(draft['calibration_mappings'][spec.key].get())
                except ValueError as exc:
                    raise ValueError(f'{self.domain.LED_CHANNEL[spec.key]}：{exc}') from exc
        except ValueError as exc:
            self.settings_error.set(str(exc))
            return False
        before = self._configuration()
        self._suspend_invalidation = True
        try:
            for key, variable in (('source_file', self.combined_path), ('target_file', self.target_path),
                                  ('target_column', self.target_column_var),
                                  ('common_column_levels', self.calibration_levels_var)):
                variable.set(draft[key].get().strip())
            self.allow_unit_mismatch_var.set(draft['allow_unit_mismatch'].get())
            self.calibration_paths = {key: variable.get().strip() for key, variable in
                                       draft['calibration_paths'].items() if variable.get().strip()}
            for key, variable in self.calibration_mapping_vars.items():
                variable.set(draft['calibration_mappings'][key].get().strip())
            for key, variable in self.calibration_file_vars.items():
                variable.set(Path(self.calibration_paths[key]).name if key in self.calibration_paths
                             else '未选择标定文件')
        finally:
            self._suspend_invalidation = False
        after = self._configuration()
        if before != after:
            keep_calibration = all(before[k] == after[k] for k in before
                              if k not in ('target_file', 'target_column', 'allow_unit_mismatch'))
            self._invalidate_all(preserve_calibration=keep_calibration)
            self.status_text.set('标准或比较方式已更新，已保留标定谱；请重新对比或计算配比。' if keep_calibration else
                                 '设置已应用，请重新计算配比。')
        self._cancel_settings()
        if solve:
            self._solve_async() if background else self._solve()
        return True

    def _preview_file(self, path_variable, column_variable=None, title='光谱数据'):
        path = path_variable.get().strip()
        try:
            if not path:
                raise ValueError('请先选择文件。')
            rows, snapshot = self.domain._read_document(path)
            wave_column = 0
            if column_variable is None:
                for row in rows:
                    candidate = self.domain._find_header_column(row, ('波长', 'wavelength', 'wave', 'lambda', 'nm'))
                    if candidate is not None:
                        wave_column = candidate
                        break
            numeric = self.domain._numeric_spectral_rows(rows, wave_column)
            if not numeric:
                raise ValueError('没有可识别的可见光波长行；请检查文件类型。')
            columns = max(len(row) for _, _, row in numeric)
        except (ValueError, OSError) as exc:
            messagebox.showwarning('无法预览', str(exc), parent=self._settings_window or self.root)
            return
        window = self._new_window(title + ' · 原始列预览', 1050, 650)
        window._settings_preview = self._settings_window is not None
        self._preview_windows.append(window)
        outer = ttk.Frame(window, style='Surface.TFrame', padding=14)
        outer.pack(fill='both', expand=True)
        self._wrap(outer, text=Path(path).name + '\n' + str(Path(path).resolve())).pack(fill='x')
        self._wrap(outer, text='显示原文件列与前 8 个有效波长行。点击列标题选择强度列；'
                   '多列文件必须明确指定，程序不猜测。').pack(fill='x', pady=(7, 6))
        tree = self._tree(outer, [(str(index), '波长列' if index == wave_column else f'数据列 {index}', 125)
                                   for index in range(columns)], 9)
        header_rows = [row for row in rows[:numeric[0][0] - 1]
                       if len(row) >= 2 and any(cell.strip() for cell in row[1:])]
        for row in header_rows[-4:]:
            tree.insert('', 'end', values=row[:columns])
        for _, _, row in numeric[:8]:
            tree.insert('', 'end', values=row[:columns])
        selected = tk.StringVar(value=(column_variable.get() if column_variable else ''))
        selected_info = tk.StringVar(value='尚未选择强度列' if not selected.get() else '当前强度列：' + selected.get())
        self._wrap(outer, variable=selected_info).pack(fill='x', pady=(3, 5))
        window.preview_tree = tree
        window.selected_column = selected
        def select(index):
            if column_variable is None:
                return
            selected.set(str(index))
            for candidate in range(1, columns):
                tree.heading(str(candidate), text=f'✓ 已选列 {candidate}' if candidate == index
                             else f'选择列 {candidate}')
            unit, metadata = self.domain._spectrum_metadata(rows, index)
            selected_info.set(f'选中强度列 {index} · 单位：{unit or "未知"}'
                              + (' · ' + '；'.join(f'{k}: {v}' for k, v in metadata[-2:]) if metadata else ''))
        if column_variable is not None:
            for index in range(1, columns):
                tree.heading(str(index), text=f'选择列 {index}', command=lambda i=index: select(i))
            if selected.get().isdigit() and 1 <= int(selected.get()) < columns:
                select(int(selected.get()))
            def header_pointer(event):
                region = tree.identify_region(event.x, event.y)
                column = tree.identify_column(event.x)
                tree.configure(cursor='hand2' if region == 'heading' and column != '#1' else '')
            tree.bind('<Motion>', header_pointer)
            tree.bind('<Leave>', lambda _e: tree.configure(cursor=''))
            row = ttk.Frame(outer, style='Surface.TFrame')
            row.pack(fill='x', pady=8)
            ttk.Label(row, text='强度列').pack(side='left')
            combo = ttk.Combobox(row, textvariable=selected, state='readonly', width=8,
                                  values=[str(i) for i in range(1, columns)])
            combo.pack(side='left', padx=8)
            combo.bind('<<ComboboxSelected>>', lambda _e: select(int(selected.get())))
            def use_column():
                if not selected.get():
                    selected_info.set('请先选择强度列；不会自动替你选择多列数据。')
                    return
                try:
                    self.domain.verify_snapshots((snapshot,))
                except (ValueError, OSError) as exc:
                    selected_info.set(str(exc) + '；请重新打开预览。')
                    return
                column_variable.set(selected.get())
                close()
            window.use_column_button = ttk.Button(row, text='使用此列', command=use_column, style='Primary.TButton')
            window.use_column_button.pack(side='right')
        def close():
            window.destroy()
            if self._settings_window is not None and self._settings_window.winfo_exists():
                self._settings_window.grab_set()
        ttk.Button(outer, text='关闭', command=close).pack(anchor='e', pady=(5, 0))
        window.protocol('WM_DELETE_WINDOW', close)
        window.bind('<Escape>', lambda _e: close())
        window.deiconify()
        window.grab_set()

    def _preview_calibration(self, key):
        api = self.domain
        path = self.settings_draft['calibration_paths'][key].get().strip()
        text = (self.settings_draft['calibration_mappings'][key].get().strip()
                or self.settings_draft['common_column_levels'].get().strip())
        try:
            if not path:
                raise ValueError('请先选择该路标定 CSV。')
            curve = api.load_calibration_csv(path, api.parse_calibration_mapping(text),
                                             expected_color=key, require_monotonic=False)
        except (OSError, ValueError) as exc:
            self.settings_error.set(f'{api.LED_CHANNEL[key]}：{exc}')
            return
        self.settings_error.set('')
        window = self._new_window(f'{api.LED_CHANNEL[key]} · 列与实际档位', 900, 570)
        window._settings_preview = True
        self._preview_windows.append(window)
        parent = ttk.Frame(window, style='Surface.TFrame', padding=14)
        parent.pack(fill='both', expand=True)
        self._wrap(parent, text=f'{Path(path).name}\n映射来源：{curve.mapping_source} · '
                   f'单位：{curve.unit or "未知"}。按原测量列顺序展示。').pack(fill='x', pady=(0, 8))
        tree = self._tree(parent, [('column', '原强度列', 110), ('pwm', '实际 PWM', 110),
                                  ('peak', '该档实测峰值', 160), ('band', '波段 / nm', 150)], 8)
        points = dict(curve.points)
        for index, level in enumerate(curve.column_levels, 1):
            detail = curve.measurements[index - 1]
            tree.insert('', 'end', values=(index, level, display_number(points[level], 6),
                                           '–'.join(f'{x:g}' for x in detail['wavelength_nm'])))
        self._wrap(parent, text='预览成功只表示映射与数据结构有效；实际目标是否在量程内，'
                   '需应用设置并计算后核对。未测零档不会补造数据。').pack(fill='x')
        if curve.response_error:
            self._wrap(parent, text='实测谱已读取，档位反查不可用：' + curve.response_error).pack(fill='x', pady=6)
        def close():
            window.destroy()
            if self._settings_window and self._settings_window.winfo_exists():
                self._settings_window.grab_set()
        ttk.Button(parent, text='关闭', command=close).pack(anchor='e', pady=(9, 0))
        window.protocol('WM_DELETE_WINDOW', close)
        window.bind('<Escape>', lambda _e: close())
        window.deiconify()
        window.grab_set()

    def _build_export_figure(self):
        """Full three-panel light figure, independent of screen theme and current zoom."""
        from export_workflow import build_export_figure
        return build_export_figure(self.domain, self.source_spectra,
                                   self.reconstruction, self.validation)
