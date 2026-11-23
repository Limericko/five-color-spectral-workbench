"""Stateful UX regressions: drafts, explicit columns, same-band comparison and export."""
from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pytest

import five_color_reconstruction_tool as m
import workbench_ui as ui


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, 'preference_path', lambda: tmp_path / 'preferences.json')
    root = m.tk.Tk()
    root.withdraw()
    dialogs = []
    for name in ('showwarning', 'showerror', 'showinfo'):
        monkeypatch.setattr(m.messagebox, name, lambda *a, **kw: dialogs.append(a))
    app = m.FiveColorReconstructionApp(root)
    wave = np.arange(380., 781.)
    matrix = np.column_stack([np.exp(-.5 * ((wave - p) / 16) ** 2)
                              for p in (421, 452, 529, 603, 635)])
    values = matrix @ np.array([.2, .3, .4, .5, .6])
    source = tmp_path / 'five.csv'
    target = tmp_path / 'target.csv'
    np.savetxt(source, np.column_stack((wave, matrix)), delimiter=',',
               header='波长(mW/nm),紫光,蓝光,绿光,橙光,红光', comments='', encoding='utf-8')
    np.savetxt(target, np.column_stack((wave, values)), delimiter=',',
               header='波长(nm),mW/nm', comments='', encoding='utf-8')
    app.combined_path.set(str(source))
    app.target_path.set(str(target))
    app._solve()
    assert app.reconstruction is not None and not dialogs
    app._test_dialogs = dialogs
    try:
        yield app
    finally:
        root.update_idletasks()
        root.destroy()


def test_settings_cancel_and_noop_apply_preserve_valid_results(workbench):
    app = workbench
    result = app.reconstruction
    app._show_settings()
    app.settings_draft['target_file'].set('different.csv')
    app.settings_draft['allow_unit_mismatch'].set(True)
    assert app.reconstruction is result
    app._cancel_settings()
    assert app.reconstruction is result and not app.allow_unit_mismatch_var.get()
    app._show_settings()
    assert app._apply_settings()
    assert app.reconstruction is result


def test_settings_apply_invalidates_once_and_validates_mapping(workbench):
    app = workbench
    app._show_settings()
    app.settings_draft['calibration_mappings']['red'].set('100,100')
    assert not app._apply_settings()
    assert app.reconstruction is not None and 'LED1' in app.settings_error.get()
    app.settings_draft['calibration_mappings']['red'].set('100,200')
    assert app._apply_settings()
    assert app.reconstruction is None
    assert app.target_pwm_vars['red'].get() == '未计算'
    assert app.calibration_mapping_vars['red'].get() == '100,200'
    assert app.export_button.instate(['disabled'])


def test_benign_coverage_and_missing_optional_calibration_are_not_alarm(workbench):
    app = workbench
    assert app.notice_severity == 'info'
    assert app.target_pwm_vars['red'].get() == '不可用'
    app.measured_path.set(app.target_path.get())
    app._validate()
    assert app.validation is not None
    assert app.notice_severity == 'info', app.notices
    assert app.validation.validated_at.replace('T', ' ') in app.record_text.get()


def test_actual_entry_inline_error_and_original_measurement_snapshot(workbench):
    app = workbench
    app.measured_path.set(app.target_path.get())
    app.actual_level_vars['red'].set('0')
    app.actual_level_vars['blue'].set('4095')
    app._validate()
    snapshot = app.validation
    assert snapshot.actual_levels == (None, 4095, None, None, 0)
    app.actual_level_vars['red'].set('5000')
    assert app.validation is None and app.export_button.instate(['disabled'])
    assert 'LED1' in app.actual_input_message.get()
    app._validate()
    assert app.validation is None and not app._test_dialogs
    assert app.actual_level_entries['red'].cget('style') == 'Invalid.TEntry'
    assert snapshot.actual_levels[-1] == 0
    app.actual_level_vars['red'].set('100')
    app._validate()
    assert app.validation.actual_levels[-1] == 100
    assert app.actual_level_entries['red'].cget('style') == 'TEntry'


def test_theory_diagnostics_available_when_measured_record_dirty(workbench):
    app = workbench
    app.measured_path.set(app.target_path.get())
    app._validate()
    app.actual_level_vars['red'].set('10')
    assert app._validation_dirty
    app._show_diagnostics()
    assert not app._test_dialogs
    assert '待重新验证' in app.quality_text.get('1.0', 'end')
    assert app.metric_tree.get_children()
    assert len(app.color_tree.get_children()) == 2
    app._close_details()


def test_summary_compares_theory_on_measured_band(workbench, tmp_path):
    app = workbench
    r = app.reconstruction
    mask = (r.wavelengths >= 500) & (r.wavelengths <= 700)
    partial = tmp_path / 'partial.csv'
    np.savetxt(partial, np.column_stack((r.wavelengths[mask], r.target[mask] * .9)), delimiter=',',
               header='波长(nm),mW/nm', comments='', encoding='utf-8')
    app.measured_path.set(str(partial))
    app._validate()
    v = app.validation
    assert v is not None
    assert '500–700' in app.band_vars['theory'].get()
    assert '500–700' in app.band_vars['actual'].get()
    assert app.summary_metric_vars['theory', 'relative'].get() == (
        ui.display_number(v.theoretical_metrics.relative_rmse_percent, 2) + '%')
    assert app.notice_severity == 'warning'
    assert len(app.color_tree.get_children()) == 5
    assert any('不完整' in str(app.color_tree.item(i, 'values')) or
               '局部' in str(app.color_tree.item(i, 'values'))
               for i in app.color_tree.get_children())


def test_theme_preserves_result_inputs_zoom_and_saved_preference(workbench, tmp_path):
    app = workbench
    r = app.reconstruction
    app.actual_level_vars['red'].set('250')
    app.ax_spectrum.set_xlim(450, 650)
    app._toggle_theme()
    assert app.theme == 'dark' and app.reconstruction is r
    assert app.actual_level_vars['red'].get() == '250'
    assert app.ax_spectrum.get_xlim() == (450., 650.)
    assert json.loads((tmp_path / 'preferences.json').read_text())['theme'] == 'dark'
    assert app.figure.get_facecolor() == app.ax_spectrum.get_facecolor()
    assert app.source_figure.get_facecolor() == app.ax_sources.get_facecolor()


def test_export_figure_includes_sources_and_ignores_view_zoom_theme(workbench):
    app = workbench
    app._toggle_theme(persist=False)
    app.ax_spectrum.set_xlim(500, 600)
    figure = app._build_export_figure()
    assert len(figure.axes) == 3
    assert len(figure.axes[0].lines) == 5
    assert figure.axes[1].get_xlim() == (390., 700.)
    assert figure.get_facecolor() == (1., 1., 1., 1.)


def test_column_preview_requires_explicit_selection_and_respects_draft(workbench, tmp_path):
    app = workbench
    path = tmp_path / 'multi.csv'
    path.write_text('波长,列一,列二\n500,1,2\n501,3,4\n', encoding='utf-8')
    app._show_settings()
    app.settings_draft['target_file'].set(str(path))
    app._preview_file(app.settings_draft['target_file'], app.settings_draft['target_column'])
    window = app._preview_windows[-1]
    assert window.selected_column.get() == ''
    window.use_column_button.invoke()
    assert window.winfo_exists()
    tree = window.preview_tree
    tree.tk.call(tree.heading('2', 'command'))
    assert window.selected_column.get() == '2'
    assert tree.heading('2', 'text') == '✓ 已选列 2'
    tree.tk.call(tree.heading('1', 'command'))
    assert window.selected_column.get() == '1'
    assert tree.heading('2', 'text') == '选择列 2'
    tree.tk.call(tree.heading('2', 'command'))
    window.use_column_button.invoke()
    assert app.settings_draft['target_column'].get() == '2'
    assert app.target_column_var.get() == ''
    app._cancel_settings()
    assert app.reconstruction is not None


def test_column_preview_rejects_file_changed_after_preview(workbench, tmp_path):
    app = workbench
    path = tmp_path / 'multi.csv'
    path.write_text('波长,A,B\n500,1,2\n501,3,4\n', encoding='utf-8')
    app._show_settings()
    variable = app.settings_draft['target_file']
    variable.set(str(path))
    app._preview_file(variable, app.settings_draft['target_column'])
    window = app._preview_windows[-1]
    window.selected_column.set('2')
    path.write_text('波长,A,B\n500,2,1\n501,3,4\n', encoding='utf-8')
    window.use_column_button.invoke()
    assert app.settings_draft['target_column'].get() == ''
    assert window.winfo_exists()
    app._cancel_settings()


def test_keyboard_tab_follows_led_order(workbench):
    app = workbench
    app.root.deiconify()
    app.root.update()
    order = ('red', 'orange', 'green', 'blue', 'violet')
    for left, right in zip(order, order[1:]):
        assert str(app.actual_level_entries[left].tk_focusNext()) == str(app.actual_level_entries[right])


def test_pwm_details_remain_actionable_when_level_unavailable(workbench):
    app = workbench
    button = app.target_pwm_buttons['red']
    assert app.target_pwm_vars['red'].get() == '不可用'
    assert app.target_pwm_action_vars['red'].get() == '不可用 ›'
    assert not button.instate(['disabled'])
    button.invoke()
    assert app.result_tree.selection() == ('red',)
    assert '未标定' in app.channel_detail_text.get()
    app._close_details()
    app.target_column_var.set('1')
    assert app.reconstruction is None
    assert app.target_pwm_action_vars['red'].get() == '未计算'
    assert button.instate(['disabled'])
    assert not button.cget('cursor')


def test_plot_mode_feedback_tracks_backend_and_survives_theme_change(workbench):
    app = workbench
    result = app.reconstruction
    for toolbar, controls in app.toolbar_controls.items():
        buttons = controls['buttons']
        buttons['pan'].invoke()
        assert str(toolbar.mode) == 'pan/zoom'
        assert str(buttons['pan'].cget('text')).startswith('✓')
        assert '退出' in controls['mode'].get()
        buttons['zoom'].invoke()
        assert str(toolbar.mode) == 'zoom rect'
        assert str(buttons['pan'].cget('text')) == '平移'
        app._toggle_theme(persist=False)
        assert app.reconstruction is result
        assert str(buttons['zoom'].cget('style')) == 'Selected.Compact.TButton'
        assert str(toolbar.mode) == 'zoom rect'
        # Backend changes, as well as visible button clicks, update the UI.
        toolbar.zoom()
        assert not toolbar.mode
        assert str(buttons['zoom'].cget('text')) == '框选缩放'
        assert '拖动前' in controls['mode'].get()


def test_back_action_follows_real_plot_navigation_history(workbench):
    app = workbench
    toolbar = app.plot_toolbar
    back = app.toolbar_controls[toolbar]['buttons']['back']
    assert back.instate(['disabled'])
    original = app.ax_spectrum.get_xlim()
    toolbar.push_current()
    app.ax_spectrum.set_xlim(500, 600)
    toolbar.push_current()
    assert not back.instate(['disabled'])
    back.invoke()
    assert app.ax_spectrum.get_xlim() == original
    assert back.instate(['disabled'])
    app.ax_spectrum.set_xlim(450, 550)
    toolbar.push_current()
    toolbar.update()
    assert back.instate(['disabled'])


def test_button_enter_invokes_once_and_respects_disabled_state(workbench):
    app = workbench
    calls = []
    button = app.theme_button
    button.configure(command=lambda: calls.append('clicked'))
    app.root.deiconify()
    app.root.update()
    button.focus_force()
    app.root.update()
    button.event_generate('<Enter>')
    button.event_generate('<Return>')
    app.root.update()
    assert calls == ['clicked']
    assert str(button.cget('cursor')) == 'hand2'
    button.state(['disabled'])
    button.event_generate('<Enter>')
    button.event_generate('<Return>')
    app.root.update()
    assert calls == ['clicked']
    assert not button.cget('cursor')


def test_calibration_preview_preserves_original_column_mapping(workbench, tmp_path):
    app = workbench
    path = tmp_path / 'red_calibration.csv'
    path.write_text('波长,PWM=4095,PWM=0\n634,1,0\n635,1,0\n636,1,0\n', encoding='utf-8')
    app._show_settings()
    app.settings_draft['calibration_paths']['red'].set(str(path))
    app._preview_calibration('red')
    assert not app.settings_error.get()
    preview = app._preview_windows[-1]
    def trees(widget):
        found = [widget] if isinstance(widget, m.ttk.Treeview) else []
        return found + [tree for child in widget.winfo_children() for tree in trees(child)]
    tree = trees(preview)[0]
    assert str(tree.item(tree.get_children()[0], 'values')[1]) == '4095'
    assert str(tree.item(tree.get_children()[1], 'values')[1]) == '0'
    app._cancel_settings()
    assert 'red' not in app.calibration_paths


def test_real_bundle_export_with_theme_and_actual_records(workbench, tmp_path, monkeypatch):
    app = workbench
    app.measured_path.set(app.target_path.get())
    app.actual_level_vars['red'].set('0')
    app._validate()
    app._toggle_theme(persist=False)
    monkeypatch.setattr(m.filedialog, 'askdirectory', lambda **kw: str(tmp_path / 'exports'))
    app._export()
    import time
    deadline = time.monotonic() + 30
    while app._busy:
        app.root.update()
        assert time.monotonic() < deadline
        time.sleep(.005)
    bundles = list((tmp_path / 'exports').glob('*'))
    assert len(bundles) == 1
    folder = bundles[0]
    assert (folder / '光谱重建与残差.png').stat().st_size > 10000
    assert (folder / '配比报告.pdf').read_bytes().startswith(b'%PDF-')
    assert (folder / '导出状态.txt').read_text(encoding='utf-8').startswith('导出完成')
    assert 'LED1' in (folder / '实测配准档位.csv').read_text(encoding='utf-8-sig')
    assert app.reconstruction is not None and app.validation is not None


def test_feedback_prediction_keeps_actual_record_and_clears_when_changed(workbench, tmp_path):
    app = workbench
    wave = app.reconstruction.wavelengths
    measured = tmp_path / 'measured.csv'
    np.savetxt(measured, np.column_stack((wave, app.reconstruction.target * .9)),
               delimiter=',', header='波长(nm),mW/nm', comments='', encoding='utf-8')
    app.measured_path.set(str(measured))
    for variable in app.actual_level_vars.values():
        variable.set('2000')
    app._validate()
    record = app.validation
    assert not app.predict_button.instate(['disabled'])
    app.predict_button.invoke()
    assert not app._run_prediction()
    assert '线性近似' in app.prediction_message.get()
    app.prediction_allow_linear.set(True)
    assert app._run_prediction()
    p = app.prediction
    assert all(c.suggested == 2222 for c in p.channels)
    assert all(variable.get() == '2000' for variable in app.actual_level_vars.values())
    assert app.validation is record
    app._toggle_theme(persist=False)
    assert app.prediction is p and app.validation is record
    assert len(app.prediction_axis.lines) == 3
    app.prediction_step.set('10')
    assert app.prediction is None and not app.prediction_tree.get_children()
    assert app.prediction_copy_button.instate(['disabled'])
    assert app.validation is record
    assert app._run_prediction()
    assert all(c.suggested == 2200 for c in app.prediction.channels)
    app.actual_level_vars['red'].set('2100')
    assert app.prediction is None and app.validation is None
    assert app.predict_button.instate(['disabled'])
    assert app.prediction_export_button.instate(['disabled'])


def test_feedback_prediction_checks_file_before_copy_or_export(workbench, tmp_path, monkeypatch):
    app = workbench
    measured = tmp_path / 'measured.csv'
    np.savetxt(measured, np.column_stack((app.reconstruction.wavelengths, app.reconstruction.target)),
               delimiter=',', header='波长(nm),mW/nm', comments='', encoding='utf-8')
    app.measured_path.set(str(measured))
    for variable in app.actual_level_vars.values():
        variable.set('2000')
    app._validate()
    app._show_prediction()
    app.prediction_allow_linear.set(True)
    assert app._run_prediction()
    copied = []
    monkeypatch.setattr(app.root, 'clipboard_clear', lambda: copied.append(True))
    measured.write_text('changed', encoding='utf-8')
    app._copy_prediction()
    assert not copied
    assert app.prediction is None and app.validation is None


def test_hide_theory_keeps_measurement_prediction_zoom_and_navigation(workbench, monkeypatch):
    app = workbench
    app.show_theory_var.set(True)  # Explicit preference takes priority over measured-first default.
    app.measured_path.set(app.target_path.get())
    for variable in app.actual_level_vars.values():
        variable.set('2000')
    app._validate()
    app._show_prediction()
    app.prediction_allow_linear.set(True)
    assert app._run_prediction()
    r, v, prediction = app.reconstruction, app.validation, app.prediction
    artists = tuple(app.ax_spectrum.lines) + tuple(app.ax_residual.lines)
    app.plot_toolbar.push_current()
    app.ax_spectrum.set_xlim(470, 660)
    app.ax_spectrum.set_ylim(.1, .8)
    app.ax_residual.set_ylim(-.2, .3)
    app.plot_toolbar.push_current()
    app.plot_toolbar.pan()
    def unexpected(*args, **kwargs):
        raise AssertionError('visibility change must not compute, read files or invalidate results')
    monkeypatch.setattr(app, '_solve', unexpected)
    monkeypatch.setattr(app, '_validate', unexpected)
    monkeypatch.setattr(m, 'verify_snapshots', unexpected)
    app.show_theory_check.invoke()
    presenter = app._spectrum_presenter
    assert [line.get_visible() for line in presenter.main] == [True, False, True]
    assert [line.get_visible() for line in presenter.residual] == [False, True]
    assert [text.get_text() for text in app.ax_spectrum.get_legend().get_texts()] == ['标准', '实测']
    assert app.reconstruction is r and app.validation is v and app.prediction is prediction
    assert not app._validation_dirty and not app.export_button.instate(['disabled'])
    assert app.ax_spectrum.get_xlim() == (470, 660)
    assert app.ax_spectrum.get_ylim() == (.1, .8)
    assert app.ax_residual.get_ylim() == (-.2, .3)
    assert app.plot_toolbar.can_go_back and str(app.plot_toolbar.mode) == 'pan/zoom'
    app.show_theory_check.invoke()
    assert all(line.get_visible() for line in presenter.main + presenter.residual)
    assert tuple(app.ax_spectrum.lines) + tuple(app.ax_residual.lines) == artists


def test_hidden_theory_survives_theme_revalidation_and_recalculation(workbench):
    app = workbench
    app.show_theory_var.set(False)
    assert [text.get_text() for text in app.ax_spectrum.get_legend().get_texts()] == ['标准']
    assert not app._spectrum_presenter.zero.get_visible()
    app.measured_path.set(app.target_path.get())
    app._validate()
    app._toggle_theme(persist=False)
    assert not app._spectrum_presenter.main[1].get_visible()
    assert not app._spectrum_presenter.residual[0].get_visible()
    assert app._spectrum_presenter.main[2].get_visible()
    assert [line.get_color() for line in app.ax_spectrum.get_legend().get_lines()] == [
        app.colors['target'], app.colors['measured']]
    app.actual_level_vars['red'].set('15')
    assert app.validation is None
    assert not any(line.get_visible() for line in app._spectrum_presenter.residual)
    app._validate()
    assert app._spectrum_presenter.residual[1].get_visible()
    app._solve()
    assert not app.show_theory_var.get()
    assert app.reconstruction is not None and app.validation is None
    assert [line.get_visible() for line in app._spectrum_presenter.main] == [True, False, False]
    app._invalidate_all()
    app.show_theory_check.invoke()
    assert app.reconstruction is None and app.ax_spectrum.get_legend() is None


def test_hidden_theory_does_not_remove_complete_export_data(workbench):
    app = workbench
    app.show_theory_var.set(True)
    app.measured_path.set(app.target_path.get())
    app._validate()
    app.show_theory_check.invoke()
    assert '理论重建' not in [text.get_text() for text in app.ax_spectrum.get_legend().get_texts()]
    figure = app._build_export_figure()
    assert len(figure.axes) == 3
    assert [line.get_label() for line in figure.axes[1].lines] == ['标准', '理论重建', '实测']
    assert any(line.get_label() == '理论残差' and line.get_visible() for line in figure.axes[2].lines)
    assert not app._spectrum_presenter.main[1].get_visible()
