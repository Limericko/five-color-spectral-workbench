"""Task-first layout, resize lifecycle, visible validity and PDF-only output."""
import json
from pathlib import Path
import time
from types import SimpleNamespace

import numpy as np
import pytest
from matplotlib.backend_bases import MouseEvent
from matplotlib.layout_engine import ConstrainedLayoutEngine
import five_color_reconstruction_tool as m
from test_workbench_ui import workbench


def settle(app, seconds=.35):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        app.root.update()
        time.sleep(.003)


def test_measured_first_autoscale_and_explicit_preference(workbench,tmp_path):
    app=workbench
    r=app.reconstruction
    measured=tmp_path/'different.csv'
    np.savetxt(measured,np.column_stack((r.wavelengths,r.target*.98)),delimiter=',',
               header='波长(nm),mW/nm',comments='',encoding='utf-8')
    app.measured_path.set(str(measured))
    app._validate()
    assert not app.show_theory_var.get()
    assert app.ax_residual.get_ylim()[1] >= max(app.validation.residual)
    assert '已验证' in app.notice_text.get() and '不可用' not in app.notice_text.get()
    assert app.report_button.instate(['!disabled'])
    app.show_theory_check.invoke()
    app.actual_level_vars['red'].set('100')
    assert app.report_button.instate(['disabled'])
    app._validate()
    assert app.show_theory_var.get()
    assert json.loads((tmp_path/'preferences.json').read_text())['show_theory']


def test_residual_toggle_focus_and_small_window_actions(workbench):
    app=workbench
    app.measured_path.set(app.target_path.get())
    app._validate()
    app.root.deiconify()
    app.root.geometry('1120x700')
    settle(app)
    width,height=app.root.winfo_width(),app.root.winfo_height()
    for widget in (app.validate_button,app.report_button,app.actual_level_entries['violet']):
        x=widget.winfo_rootx()-app.root.winfo_rootx()
        y=widget.winfo_rooty()-app.root.winfo_rooty()
        assert widget.winfo_viewable() and 0<=x<x+widget.winfo_width()<=width
        assert 0<=y<y+widget.winfo_height()<=height
    app.ax_spectrum.set_xlim(480,650)
    app.ax_residual.set_ylim(-.1,.2)
    original=app.validation
    app.show_residual_check.invoke()
    assert not app.ax_residual.get_visible()
    app._toggle_focus_plot()
    settle(app)
    assert not app.left_holder.winfo_ismapped()
    assert app.focus_plot_button.cget('text')=='恢复输入区'
    app._toggle_focus_plot()
    app.show_residual_check.invoke()
    settle(app)
    assert app.ax_residual.get_visible() and app.left_holder.winfo_ismapped()
    assert app.ax_spectrum.get_xlim()==(480.,650.)
    assert app.ax_residual.get_ylim()==(-.1,.2)
    assert app.validation is original
    app._toggle_theory_details()
    settle(app,.05)
    assert app.target_pwm_buttons['red'].cget('takefocus') != '0'
    app.controls_canvas.yview_moveto(1)
    settle(app,.05)
    assert app.validate_button.winfo_viewable()


def test_many_resize_requests_finalize_latest_and_dispose(workbench,monkeypatch):
    app=workbench
    app.root.deiconify()
    settle(app)
    canvas=app.canvas
    canvas.settled_container=False  # The standalone source/prediction canvas resize policy.
    layout_calls=[]
    original=ConstrainedLayoutEngine.execute
    def layout(engine,figure):
        layout_calls.append(tuple(figure.bbox.size))
        return original(engine,figure)
    monkeypatch.setattr(ConstrainedLayoutEngine,'execute',layout)
    for width in range(600,680):
        canvas.resize(SimpleNamespace(width=width,height=390))
    assert canvas._pending_size==(679,390)
    assert canvas._frame_after and canvas._settle_after
    settle(app,.35)
    assert tuple(canvas.figure.bbox.size)==(679.,390.)
    assert len(layout_calls)==1
    assert canvas._frame_after is None and canvas._settle_after is None
    canvas.resize(SimpleNamespace(width=700,height=400))
    canvas.get_tk_widget().grid_remove()
    app.root.update()
    assert canvas._frame_after is None and canvas._settle_after is None
    canvas.get_tk_widget().grid()
    settle(app)
    assert canvas._layout_size==tuple(canvas.figure.bbox.size)


def test_continuous_wheel_is_one_history_step(workbench):
    app=workbench
    canvas,axis,toolbar=app.canvas,app.ax_spectrum,app.plot_toolbar
    initial=axis.get_xlim()
    for i in range(12):
        point=(sum(axis.get_xlim())/2,sum(axis.get_ylim())/2)
        x,y=axis.transData.transform(point)
        canvas.callbacks.process('scroll_event',MouseEvent('scroll_event',canvas,x,y,step=1))
    assert len(toolbar._nav_stack._elements)==2
    toolbar.back()
    assert axis.get_xlim()==initial
    assert not toolbar.can_go_back


def test_feedback_fixed_button_and_reduced_motion(workbench,tmp_path):
    app=workbench
    button=app.diagnostics_button
    text=button.cget('text')
    app.reduce_motion_var.set(True)
    app._motion_changed()
    app._copy_feedback(button,'已复制','复制诊断文本')
    assert button.cget('text')==text and app.status_text.get()=='已复制'
    assert 'feedback' not in app._experience_jobs
    assert json.loads((tmp_path/'preferences.json').read_text())['reduce_motion']


def test_pdf_only_export_contains_only_validated_report(workbench,tmp_path,monkeypatch):
    app=workbench
    assert app._export_report() is False
    app.measured_path.set(app.target_path.get())
    app.actual_level_vars['red'].set('0')
    app._validate()
    app.show_residual_var.set(False)
    app.ax_spectrum.set_xlim(500,550)
    destination=tmp_path/'reports'
    monkeypatch.setattr(m.filedialog,'askdirectory',lambda **_:str(destination))
    assert app._export_report()
    end=time.monotonic()+30
    while app._busy:
        app.root.update()
        assert time.monotonic()<end
        time.sleep(.005)
    folders=list(destination.iterdir())
    assert len(folders)==1
    assert [p.name for p in folders[0].iterdir()]==['配比报告.pdf']
    assert (folders[0]/'配比报告.pdf').read_bytes().startswith(b'%PDF-')
    assert app.open_report_button.instate(['!disabled'])
    assert not app._test_dialogs


def test_resize_waits_for_pointer_release_and_restores_after_unmap(workbench, monkeypatch):
    import native_resize
    app=workbench
    app.root.deiconify()
    settle(app)
    original=(app.workspace.winfo_width(),app.workspace.winfo_height())
    monkeypatch.setattr(native_resize, 'primary_button_down', lambda: True)
    app.root.geometry('1200x750')
    settle(app,.25)
    assert (app.workspace.winfo_width(),app.workspace.winfo_height())==original
    assert 'responsive' in app._experience_jobs
    monkeypatch.setattr(native_resize, 'primary_button_down', lambda: False)
    settle(app)
    assert (app.workspace.winfo_width(),app.workspace.winfo_height())==(
        app.root.winfo_width(),app.root.winfo_height())
    assert 'responsive' not in app._experience_jobs
    for _ in range(3):
        app.root.withdraw()
        settle(app,.05)
        assert 'responsive' not in app._experience_jobs
        app.root.deiconify()
        settle(app)
        assert (app.workspace.winfo_width(),app.workspace.winfo_height())==(
            app.root.winfo_width(),app.root.winfo_height())


def test_error_state_is_retryable_and_clears_on_input_edit(workbench):
    app=workbench
    app.measured_path.set(app.target_path.get())
    app._validate()
    app._background_error(ValueError('模拟输出目录错误'),'导出失败')
    assert '模拟输出目录错误' in app.notice_text.get()
    assert app.report_button.instate(['!disabled'])  # Valid record remains retryable.
    app.actual_level_vars['red'].set('12')
    assert app.report_button.instate(['disabled'])
    assert '重新验证' in app.notice_text.get()
