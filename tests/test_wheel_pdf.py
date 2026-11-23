"""Pointer zoom and report correctness, including unavailable and stale records."""
from dataclasses import replace
import json
from pathlib import Path
import threading
import time

import numpy as np
import pytest
from matplotlib.backend_bases import MouseEvent
from matplotlib.figure import Figure

import five_color_reconstruction_tool as m
import ratio_report as reports
from test_workbench_ui import workbench
from test_review_fixes import synthetic
from test_feedback_prediction import prediction_case


def pump(app, timeout=30):
    deadline = time.monotonic() + timeout
    while app._busy:
        app.root.update()
        assert time.monotonic() < deadline, 'export did not finish'
        time.sleep(.005)
    app.root.update()


def scroll(canvas, axis, step=1, point=None):
    point = point or (sum(axis.get_xlim()) / 2, sum(axis.get_ylim()) / 2)
    x, y = axis.transData.transform(point)
    event = MouseEvent('scroll_event', canvas, x, y, step=step)
    canvas.callbacks.process('scroll_event', event)
    return event


def test_wheel_anchor_shared_axis_history_and_data_preserved(workbench):
    app = workbench
    app.measured_path.set(app.target_path.get())
    app._validate()
    app.show_theory_var.set(False)
    r, v = app.reconstruction, app.validation
    a, b, toolbar = app.ax_spectrum, app.ax_residual, app.plot_toolbar
    original = (a.get_xlim(), a.get_ylim(), b.get_ylim())
    point = (510., .15)
    pixel = a.transData.transform(point)
    scroll(app.canvas, a, step=1, point=point)
    np.testing.assert_allclose(a.transData.transform(point), pixel)
    assert np.diff(a.get_xlim())[0] == pytest.approx(np.diff(original[0])[0] / 1.2)
    assert b.get_xlim() == a.get_xlim()
    assert b.get_ylim() == original[2]
    assert app.toolbar_controls[toolbar]['buttons']['back'].instate(['!disabled'])
    toolbar.back()
    assert a.get_xlim() == original[0] and a.get_ylim() == original[1]
    scroll(app.canvas, b, step=.5)
    scroll(app.canvas, b, step=.5)
    assert np.diff(a.get_xlim())[0] == pytest.approx(np.diff(original[0])[0] / 1.2)
    assert a.get_ylim() == original[1]
    toolbar.home()
    assert a.get_xlim() == original[0] and b.get_ylim() == original[2]
    assert app.reconstruction is r and app.validation is v
    assert not app._spectrum_presenter.main[1].get_visible()


def test_wheel_ignores_blank_area_drag_and_empty_graph(workbench):
    app = workbench
    axis = app.ax_spectrum
    original = axis.get_xlim()
    app.canvas.callbacks.process('scroll_event', MouseEvent('scroll_event', app.canvas, -1, -1, step=1))
    app.plot_toolbar._pan_info = object()
    try:
        scroll(app.canvas, axis)
    finally:
        app.plot_toolbar._pan_info = None
    assert axis.get_xlim() == original
    for step in (0, float('nan')):
        scroll(app.canvas, axis, step)
    assert axis.get_xlim() == original
    app._invalidate_all()
    original = axis.get_xlim()
    scroll(app.canvas, axis)
    assert axis.get_xlim() == original


def test_wheel_source_prediction_and_theme_navigation(workbench):
    app = workbench
    original = app.ax_sources.get_xlim()
    scroll(app.source_canvas, app.ax_sources)
    assert np.diff(app.ax_sources.get_xlim())[0] < np.diff(original)[0]
    app.measured_path.set(app.target_path.get())
    for variable in app.actual_level_vars.values():
        variable.set('2000')
    app._validate()
    app._show_prediction()
    app.prediction_allow_linear.set(True)
    assert app._run_prediction()
    old = app.prediction_axis.get_xlim()
    scroll(app.prediction_canvas, app.prediction_axis)
    zoomed = app.prediction_axis.get_xlim()
    assert np.diff(zoomed)[0] < np.diff(old)[0]
    assert not any(tag.startswith('WorkbenchWheel_')
                   for tag in app.prediction_canvas.get_tk_widget().bindtags())
    app._toggle_theme(persist=False)
    assert app.prediction_axis.get_xlim() == zoomed
    app.prediction_toolbar.home()
    assert app.prediction_axis.get_xlim() == old
    app._invalidate_prediction()
    assert not app.prediction_toolbar.can_go_back


def manifest():
    return {'exported_at': '2026-09-08T12:00:00', 'configuration': {}, 'input_files': []}


def page_text(report, index):
    return '\n'.join(text.get_text() for text in report.pages[index].texts)


def test_single_page_report_uses_actual_levels_and_common_band_measurement(synthetic):
    target, sources, _ = synthetic
    r = m.solve_reconstruction(target, sources)
    measured = replace(target, wavelengths=target.wavelengths[40:-50],
                       intensities=target.intensities[40:-50] * .91)
    v = m.validate_measured_spectrum(target, measured, r,
                                   actual_levels={'red': 0, 'orange': 4095, 'green': 1536})
    calibration = {'red': [(0, 0.), (4095, 1.)]}
    plans = m.channel_plans(r, calibration)
    report = reports.build_report(m, r, v, plans, manifest())
    cover = page_text(report, 0)
    assert [cover.index(name) for name in ('LED1', 'LED2', 'LED3', 'LED4', 'LED5')] == sorted(
        cover.index(name) for name in ('LED1', 'LED2', 'LED3', 'LED4', 'LED5'))
    red_row = cover.split('LED1 红光\n')[1].split('LED2 橙光')[0].splitlines()
    assert red_row == ['0']
    assert cover.count('未记录') >= 2
    assert '420–730 nm（局部波段）' in cover
    assert reports.metric_value(v.metrics.relative_rmse_percent, percent=True) in cover
    assert len(report.pages) == 1
    compare, difference = report.pages[0].axes
    assert [line.get_label() for line in compare.lines] == ['标准光谱', '本次实测']
    np.testing.assert_array_equal(compare.lines[0].get_xdata(), v.wavelengths)
    np.testing.assert_array_equal(compare.lines[0].get_ydata(), v.target)
    np.testing.assert_array_equal(compare.lines[1].get_ydata(), v.measured)
    np.testing.assert_array_equal(difference.lines[0].get_ydata(), v.residual)
    for excluded in ('理论重建', '目标峰值', '目标档位', '能量占比', 'CCT', 'SHA256'):
        assert excluded not in cover


def test_report_without_measurement_is_omitted_and_unit_mismatch_not_scored(tmp_path, synthetic):
    target, sources, _ = synthetic
    target = replace(target, unit='mW/m2/nm')
    r = m.solve_reconstruction(target, sources, allow_unit_mismatch=True)
    plans = m.channel_plans(r, {spec.key: [(0, 0.), (4095, 1.)] for spec in m.COLOR_SPECS})
    with pytest.raises(ValueError, match='有效实测'):
        reports.build_report(m, r, None, plans, manifest())
    output = m.export_result_bundle(tmp_path, r, None, Figure())
    assert not (output / '配比报告.pdf').exists()
    record = json.loads((output / '计算记录.json').read_text(encoding='utf-8'))
    assert record['ratio_report'] is None
    assert '未生成 PDF' in record['ratio_report_status']
    assert '未生成 PDF' in (output / '导出状态.txt').read_text(encoding='utf-8')
    v = m.validate_measured_spectrum(
        target, replace(target, unit='mW/nm'), r, allow_unit_mismatch=True)
    report = reports.build_report(m, r, v, plans, manifest())
    text = page_text(report, 0)
    assert '标准与实测单位不一致' in text
    assert text.splitlines().count('—') == 3
    assert len(report.pages) == 1
    assert all(plan.level is None for plan in plans)


def test_report_excludes_prediction_and_keeps_long_names_on_one_page(prediction_case):
    make, _ = prediction_case
    r, v = make()
    p = m.predict_next_levels(r, v, allow_linear=True)
    record = manifest()
    record['input_files'] = [{'path': 'G:/' + ('很长的测量路径 $ literal ' * 40) + f'{i}.csv',
                              'sha256': str(i) * 64} for i in range(12)]
    v = replace(v, measured_source_path='G:/folder/' + '很长的测量文件名 $ literal ' * 20 + 'last.csv')
    report = reports.build_report(m, r, v, m.channel_plans(r), record, p)
    content = '\n'.join(page_text(report, i) for i in range(len(report.pages)))
    assert '下一轮' not in content and '目标' not in content
    assert '…' in content and 'last.csv' in content
    assert len(report.pages) == 1
    for figure in report.pages:
        assert all(text.get_position()[1] * reports.HEIGHT >= reports.BOTTOM
                   for text in figure.texts)
    np.testing.assert_array_equal(report.pages[0].axes[0].lines[1].get_ydata(), v.measured)


def test_report_does_not_normalize_amplitude_or_call_correlation_overlap(synthetic):
    target, sources, _ = synthetic
    r = m.solve_reconstruction(target, sources)
    v = m.validate_measured_spectrum(target, replace(target, intensities=target.intensities * 1.5), r)
    report = reports.build_report(m, r, v, m.channel_plans(r), manifest())
    text = page_text(report, 0)
    assert v.metrics.correlation == pytest.approx(1.)
    assert v.metrics.relative_rmse_percent > 0
    assert '+50.00%' in text and '1.00000' in text
    assert '相关系数' in text and '100.00%' not in text
    np.testing.assert_allclose(
        report.pages[0].axes[0].lines[1].get_ydata(), target.intensities * 1.5)
    exact = m.validate_measured_spectrum(target, target, r)
    exact_report = reports.build_report(m, r, exact, [], manifest())
    assert page_text(exact_report, 0).splitlines().count('0.00%') == 2


def test_report_only_checks_units_of_standard_and_measurement(synthetic):
    target, sources, _ = synthetic
    sources = {key: replace(source, unit='mW/m2/nm') for key, source in sources.items()}
    r = m.solve_reconstruction(target, sources, allow_unit_mismatch=True)
    v = m.validate_measured_spectrum(target, target, r)
    report = reports.build_report(m, r, v, [], manifest())
    text = page_text(report, 0)
    assert not r.units_compatible
    assert '暂不评价' not in text
    assert text.splitlines().count('0.00%') == 2
    unknown = m.validate_measured_spectrum(target, replace(target, unit=''), r)
    unknown_text = page_text(reports.build_report(m, r, unknown, [], manifest()), 0)
    assert '强度单位未确认' in unknown_text
    assert unknown_text.splitlines().count('—') == 3


def test_report_uses_latest_validation_and_its_actual_records(workbench):
    app = workbench
    app.measured_path.set(app.target_path.get())
    app.actual_level_vars['red'].set('0')
    app._validate()
    old = app.validation
    app.actual_level_vars['red'].set('2345')
    assert app.validation is None
    app._validate()
    assert app.validation is not old
    report = reports.build_report(m, app.reconstruction, app.validation, [], manifest())
    text = page_text(report, 0)
    assert text.split('LED1 红光\n')[1].split('LED2 橙光')[0].splitlines() == ['2345']
    assert old.actual_levels[4] == 0


def test_pdf_failure_keeps_bundle_incomplete(tmp_path, synthetic, monkeypatch):
    target, sources, _ = synthetic
    r = m.solve_reconstruction(target, sources)
    v = m.validate_measured_spectrum(target, target, r)
    def fail(*args, **kwargs):
        raise OSError('PDF output blocked')
    monkeypatch.setattr(reports, 'export_ratio_report', fail)
    with pytest.raises(OSError, match='PDF output blocked'):
        m.export_result_bundle(tmp_path, r, v, Figure())
    output = next(tmp_path.iterdir())
    assert (output / '导出状态.txt').read_text(encoding='utf-8').startswith('导出未完成')


def test_export_snapshot_keeps_ui_responsive_and_uses_clicked_records(workbench, tmp_path, monkeypatch):
    import export_workflow
    app = workbench
    app.measured_path.set(app.target_path.get())
    app.actual_level_vars['red'].set('0')
    app._validate()
    clicked_validation = app.validation
    started, release = threading.Event(), threading.Event()
    captured = {}
    main_thread = threading.get_ident()
    def controlled(payload, cancel):
        captured.update(payload)
        captured['thread'] = threading.get_ident()
        started.set()
        assert release.wait(5)
        return str(tmp_path / 'snapshot_export')
    monkeypatch.setattr(export_workflow, 'render_in_process', controlled)
    monkeypatch.setattr(m.filedialog, 'askdirectory', lambda **kwargs: str(tmp_path))
    try:
        assert app._export()
        assert started.wait(2)
        assert app.export_button.instate(['disabled'])
        assert app._export() is False
        heartbeat = []
        app.root.after(0, lambda: heartbeat.append(True))
        app.root.update()
        assert heartbeat and captured['thread'] != main_thread
        app.actual_level_vars['red'].set('999')
        assert app.validation is None
        assert captured['validation'] is clicked_validation
        assert captured['validation'].actual_levels[4] == 0
    finally:
        release.set()
        pump(app)
    assert '已导出' in app.status_text.get()
    assert app.validation is None


def test_export_process_rejects_changed_file_and_exits(workbench, tmp_path, monkeypatch):
    import export_workflow
    app = workbench
    payload = dict(parent=str(tmp_path), reconstruction=app.reconstruction, validation=None,
                   sources=app.source_spectra, calibration={}, calibration_errors={},
                   configuration=app._configuration(), prediction=None,
                   calibration_snapshots=(), missing_paths=())
    Path(app.target_path.get()).write_text('changed', encoding='utf-8')
    with pytest.raises(RuntimeError, match='改变'):
        export_workflow.render_in_process(payload, threading.Event())
    assert not list(tmp_path.glob('五色光源重建结果_*'))
