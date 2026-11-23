"""A visible, cancellable staged startup; all Tk and imports stay on main thread."""
from __future__ import annotations

import importlib
import sys
import time

from runtime_support import APP_VERSION, report_fatal_error


def run_desktop(session):
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title(f'五色光源重建工具 · {APP_VERSION} · 正在启动')
    root.geometry('480x220')
    root.minsize(420, 200)
    shell = ttk.Frame(root, padding=24)
    shell.pack(fill='both', expand=True)
    ttk.Label(shell, text='五色光源重建与实测验证', font=('Microsoft YaHei UI', 15)).pack(anchor='w')
    stage = tk.StringVar(value='正在准备启动…')
    ttk.Label(shell, textvariable=stage, padding=(0, 16, 0, 8)).pack(anchor='w')
    ttk.Label(shell, text='首次启动需要加载计算与图表组件，请稍候。',
              wraplength=410).pack(anchor='w')
    session.event('startup_window_created')
    failed = False
    closed_by_user = False
    jobs = set()
    steps = iter((
        ('加载数值计算组件', 'numpy'),
        ('加载图表与字体', 'matplotlib.backends.backend_tkagg'),
        ('准备工作台', 'five_color_reconstruction_tool'),
    ))

    def later(delay, callback):
        def invoke():
            jobs.discard(identifier)
            callback()
        identifier = root.after(delay, invoke)
        jobs.add(identifier)

    def close():
        nonlocal closed_by_user
        closed_by_user = True
        session.event('close_requested')
        root.destroy()

    root.protocol('WM_DELETE_WINDOW', close)

    def destroyed(event):
        if event.widget is root:
            for identifier in list(jobs):
                root.after_cancel(identifier)
            jobs.clear()
    root.bind('<Destroy>', destroyed, add='+')

    def heartbeat():
        session.event('heartbeat', state=root.state())
        later(60000, heartbeat)

    def ready():
        root.update_idletasks()
        session.event('ui_ready')
        heartbeat()

    def load_step(label, module_name):
        nonlocal failed
        started = time.perf_counter()
        session.event('loading', stage=module_name)
        try:
            importlib.import_module(module_name)
        except BaseException:
            failed = True
            info = sys.exc_info()
            session.exception('启动组件加载失败', info)
            root.destroy()
            report_fatal_error('启动组件加载失败；请完整解压新版程序包并运行“检查程序包”', info)
            return
        session.event('loaded', stage=module_name, duration_s=round(time.perf_counter()-started, 3))
        later(1, next_step)

    def next_step():
        nonlocal failed
        try:
            label, module_name = next(steps)
        except StopIteration:
            try:
                shell.destroy()
                module = sys.modules['five_color_reconstruction_tool']
                app = module.FiveColorReconstructionApp(root)
                root._five_color_app = app  # keep the application explicitly owned by its root
                later(1, ready)
            except BaseException:
                failed = True
                info = sys.exc_info()
                session.exception('工作台初始化失败', info)
                root.destroy()
                report_fatal_error('工作台初始化失败', info)
            return
        stage.set(label + '…')
        # Paint the stage and process close requests before synchronous imports.
        later(25, lambda: load_step(label, module_name))

    later(50, next_step)
    try:
        root.mainloop()
    finally:
        try:
            if root.winfo_exists():
                root.destroy()
        except tk.TclError:
            pass
    session.finish('startup_failed' if failed else
                   'user_closed' if closed_by_user else 'mainloop_returned')
    return 1 if failed else 0
