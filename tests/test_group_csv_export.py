"""One group -> one raw spectrum CSV, with actual PWM and safe publication."""
import csv
from dataclasses import replace
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import five_color_reconstruction_tool as m
import calibration_groups as groups
import calibration_groups_ui as gui
from test_calibration_groups import write_group_files, load_groups
from test_group_standard_comparison import measured_groups, start_calibration, group_target
from test_workbench_ui import workbench
from test_performance_workflow import pump


def test_all_groups_roundtrip_actual_levels_reversed_columns_and_raw_sum(tmp_path):
    recorded = groups.calibration_groups(load_groups(write_group_files(tmp_path/'inputs', reverse=True)))
    reference = group_target(recorded[0])
    compared = groups.compare_groups_to_standard(m, recorded, reference)
    for group, score in zip(recorded, compared.groups):
        path = groups.save_group_spectrum_csv(m, group, tmp_path/groups.group_spectrum_filename(group))
        saved = m.load_single_spectrum(path)
        np.testing.assert_array_equal(saved.intensities, score.estimated)
        np.testing.assert_array_equal(saved.wavelengths, score.wavelengths)
        assert saved.unit == 'mW/nm'
        metadata = dict(saved.metadata)
        assert metadata['组号'] == str(group.number)
        assert all(metadata[s.alias] == str(s.level) for s in group.samples)
        assert '非混光实测' in metadata['光谱类型']
        assert metadata['A来源'].endswith(f'原第{12-group.number}列')
        with path.open(encoding='utf-8-sig', newline='') as file:
            rows = list(csv.reader(file))
        assert all(len(row) == 2 for row in rows)
        aliases = ['R', 'A', 'G', 'B', 'UV']
        assert [label for label, _ in rows[1:6]] == aliases
        for suffix in ('原始量纲', '来源', '文件SHA256'):
            assert [label for label, _ in rows if label.endswith(suffix)] == [a + suffix for a in aliases]
    assert groups.group_spectrum_filename(recorded[0]) == '第01组_R105_A173_G153_B18_UV8_叠加光谱.csv'


def test_export_common_band_interpolates_without_extrapolation_or_gap_crossing(tmp_path):
    group = measured_groups(tmp_path/'inputs')[0]
    sample = group.samples[1]
    grid = np.arange(410., 741., 2)
    spectrum = replace(sample.spectrum, wavelengths=grid,
        intensities=np.interp(grid, sample.spectrum.wavelengths, sample.spectrum.intensities))
    group = replace(group, samples=(group.samples[0], replace(sample, spectrum=spectrum), *group.samples[2:]))
    path = tmp_path/'group.csv'
    groups.save_group_spectrum_csv(m, group, path)
    saved = m.load_single_spectrum(path)
    assert (saved.wavelengths[0], saved.wavelengths[-1]) == (410, 740)
    expected = sum(np.interp(saved.wavelengths, s.spectrum.wavelengths, s.spectrum.intensities)
                   for s in group.samples)
    np.testing.assert_allclose(saved.intensities, expected, rtol=1e-14, atol=0)
    before = path.read_bytes()
    mask = (grid < 550) | (grid > 600)
    spectrum = replace(spectrum, wavelengths=grid[mask], intensities=spectrum.intensities[mask])
    group = replace(group, samples=(group.samples[0], replace(sample, spectrum=spectrum), *group.samples[2:]))
    with pytest.raises(ValueError, match='缺口'):
        groups.save_group_spectrum_csv(m, group, path)
    assert path.read_bytes() == before


@pytest.mark.parametrize('unit', ['W/nm', ''])
def test_numeric_export_preserves_numbers_and_does_not_invent_common_unit(tmp_path, unit):
    group = measured_groups(tmp_path/'inputs')[0]
    first = group.samples[0]
    altered = replace(group, samples=(replace(first, spectrum=replace(first.spectrum, unit=unit)),
                                     *group.samples[1:]))
    path = tmp_path/'numeric.csv'
    with pytest.raises(ValueError, match='单位'):
        groups.save_group_spectrum_csv(m, altered, path)
    groups.save_group_spectrum_csv(m, altered, path, allow_unit_mismatch=True)
    saved = m.load_single_spectrum(path)
    assert saved.unit == ''
    assert dict(saved.metadata)['A原始量纲'] == (unit or '未知')
    np.testing.assert_allclose(saved.intensities, sum(s.spectrum.intensities for s in group.samples),
                               rtol=1e-14, atol=0)


def test_missing_and_stale_inputs_or_write_failure_never_replace_existing_output(tmp_path, monkeypatch):
    group = measured_groups(tmp_path/'inputs')[0]
    path = tmp_path/'existing.csv'
    path.write_bytes(b'previous valid result')
    missing = replace(group, samples=(replace(group.samples[0], spectrum=None), *group.samples[1:]))
    with pytest.raises(ValueError, match='缺测'):
        groups.save_group_spectrum_csv(m, missing, path, allow_unit_mismatch=True)
    import runtime_support
    verify = runtime_support.verify_snapshots
    calls = 0
    def mutate_before_publish(snapshots):
        nonlocal calls
        calls += 1
        if calls == 2:
            Path(snapshots[0].path).write_text('changed during saving', encoding='utf-8')
        verify(snapshots)
    monkeypatch.setattr(runtime_support, 'verify_snapshots', mutate_before_publish)
    with pytest.raises(ValueError, match='改变'):
        groups.save_group_spectrum_csv(m, group, path)
    assert path.read_bytes() == b'previous valid result'
    assert not list(tmp_path.glob('.group_spectrum_*'))
    with pytest.raises(ValueError, match='改变'):
        groups.save_group_spectrum_csv(m, group, path)
    fresh = measured_groups(tmp_path/'fresh')[0]
    def denied(*args, **kwargs):
        raise PermissionError('test output locked')
    monkeypatch.setattr(Path, 'replace', denied)
    with pytest.raises(PermissionError):
        groups.save_group_spectrum_csv(m, fresh, path)
    assert path.read_bytes() == b'previous valid result'
    assert not list(tmp_path.glob('.group_spectrum_*'))


def test_export_cannot_overwrite_input_or_other_active_reference(tmp_path):
    group = measured_groups(tmp_path/'inputs')[0]
    source = Path(group.samples[0].spectrum.input_file.path)
    before = source.read_bytes()
    with pytest.raises(ValueError, match='不能覆盖'):
        groups.save_group_spectrum_csv(m, group, source)
    assert source.read_bytes() == before
    reference = tmp_path/'reference.csv'
    reference.write_bytes(b'reference')
    with pytest.raises(ValueError, match='不能覆盖'):
        groups.save_group_spectrum_csv(m, group, reference, protected_paths=(reference,))
    assert reference.read_bytes() == b'reference'


def test_ui_selected_group_exports_raw_without_standard_and_ignores_normalized_view(workbench, tmp_path, monkeypatch):
    app = workbench
    start_calibration(app, tmp_path)
    app.target_path.set('')
    app.calibration_group_tree.selection_set('1')
    app._draw_calibration_groups()
    assert app.group_save_button.instate(['!disabled'])
    path = tmp_path/'selected.csv'
    requests = []
    def save_dialog(**kwargs):
        requests.append(kwargs)
        return str(path)
    monkeypatch.setattr(gui.filedialog, 'asksaveasfilename', save_dialog)
    app.group_save_button.invoke()
    assert requests[-1]['initialfile'] == '第01组_R105_A173_G153_B18_UV8_叠加光谱.csv'
    saved = m.load_single_spectrum(path)
    assert dict(saved.metadata)['A'] == '173'
    assert app._group_comparisons is None
    app.calibration_group_tree.selection_set('11')
    app.calibration_group_mode.set('与标准对比 · 五路叠加')
    app.group_comparison_scale.set('归一化谱形')
    app._draw_calibration_groups()
    assert app._save_group_spectrum()
    group = app._calibration_groups[10]
    saved = m.load_single_spectrum(path)
    assert dict(saved.metadata)['组号'] == '11'
    np.testing.assert_allclose(saved.intensities, sum(s.spectrum.intensities for s in group.samples),
                               rtol=1e-14, atol=0)
    assert '第11组' in app.group_save_note.get()
    before = path.read_bytes()
    monkeypatch.setattr(gui.filedialog, 'asksaveasfilename', lambda **kw: '')
    assert not app._save_group_spectrum()
    assert path.read_bytes() == before
    app._busy = True
    app._refresh_busy_controls()
    assert app.group_save_button.instate(['disabled'])
    assert not app._save_group_spectrum()
    app._busy = False
    app._refresh_busy_controls()
    app._invalidate_all()
    assert app.group_save_button.instate(['disabled'])
    assert not app._test_dialogs


def test_ui_file_or_parameters_changed_in_save_dialog_cannot_publish(workbench, tmp_path, monkeypatch):
    app = workbench
    start_calibration(app, tmp_path)
    destination = tmp_path/'output.csv'
    def change_settings(**kwargs):
        app.allow_unit_mismatch_var.set(True)
        return str(destination)
    monkeypatch.setattr(gui.filedialog, 'asksaveasfilename', change_settings)
    assert not app._save_group_spectrum()
    assert not destination.exists()
    assert '输入已改变' in app.group_save_note.get()
    source = Path(app._calibration_groups[0].samples[0].spectrum.input_file.path)
    def change_source(**kwargs):
        source.write_text('changed while dialog open', encoding='utf-8')
        return str(destination)
    monkeypatch.setattr(gui.filedialog, 'asksaveasfilename', change_source)
    assert not app._save_group_spectrum()
    assert not destination.exists() and not app.calibration
    assert not app._test_dialogs
