"""Eleven groups are 55 measured spectra, not 11 rescaled maximum spectra."""
import json
from dataclasses import replace
from pathlib import Path
import sys
import threading
import time

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import background_workflow as background
import calibration_groups as groups
import five_color_reconstruction_tool as m
from test_workbench_ui import workbench
from test_performance_workflow import pump


def write_group_files(folder, *, reverse=False, headers=True, dark=False):
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True)
    paths = {}
    wave = np.arange(380., 781.)
    peaks = dict(violet=421, blue=452, green=529, orange=603, red=635)
    for key, alias, _, requested in groups.GROUP_CHANNELS:
        levels = tuple(reversed(requested)) if reverse else requested
        # Shift/broaden shape at each level so constant-shape scaling cannot pass.
        values = []
        for level in levels:
            index = requested.index(level)
            spectrum = (level/max(requested)) * np.exp(
                -.5*((wave-peaks[key]-index*.07)/(10+index*.2))**2)
            values.append(np.zeros_like(wave) if dark else spectrum)
        path = folder/f'{alias}_合成标定测试.csv'
        names = [f'PWM={level}' for level in levels] if headers else [str(i+1) for i in range(11)]
        header = 'No,' + ','.join(names) + '\n单位,' + ','.join(['mW/nm']*11)
        np.savetxt(path, np.column_stack([wave, *values]), delimiter=',',
                   header=header, comments='', encoding='utf-8')
        paths[key] = str(path)
    return paths


def load_groups(paths):
    return {key: m.load_calibration_csv(path, expected_color=key) for key, path in paths.items()}


def settle(root, duration=.2):
    until = time.monotonic()+duration
    while time.monotonic() < until:
        root.update()
        time.sleep(.003)


def test_all_55_confirmed_screenshot_levels_are_exact():
    expected = {
        'orange': [173,500,718,1000,1245,1475,2000,2500,3000,3500,4095],
        'red': [105,250,338,437,525,597,730,825,850,862,880],
        'green': [153,390,543,722,860,990,1250,1430,1470,1485,1500],
        'blue': [18,99,151,210,255,301,390,452,470,475,480],
        'violet': [8,25,37,48,58,67,83,90,93,95,97],
    }
    assert {key:list(groups.column_mapping(key)) for key in expected} == expected
    empty = groups.calibration_groups({})
    assert len(empty) == 11 and sum(item.count for item in empty) == 0


def test_55_spectra_keep_exact_columns_even_when_file_order_reversed(tmp_path):
    paths = write_group_files(tmp_path, reverse=True)
    curves = load_groups(paths)
    result = groups.calibration_groups(curves)
    assert len(result) == 11 and all(item.complete for item in result)
    for group in result:
        for sample in group.samples:
            source = m.load_single_spectrum(paths[sample.key], intensity_column=sample.column)
            assert sample.column == 12-group.number
            assert sample.level == groups.column_mapping(sample.key)[group.number-1]
            np.testing.assert_array_equal(sample.spectrum.wavelengths, source.wavelengths)
            np.testing.assert_array_equal(sample.spectrum.intensities, source.intensities)
            assert not sample.spectrum.intensities.flags.writeable
    # Runtime arrays must not break JSON / diagnostics or grow them by 55 spectra.
    records = {key:m.calibration_record(curve) for key,curve in curves.items()}
    encoded = json.dumps(records)
    assert 'spectra' not in records['red'] and 'intensities' not in encoded
    assert records['red']['column_levels'][0] == 880


def test_missing_levels_partial_files_and_invalid_channels_not_filled(tmp_path):
    curves = load_groups(write_group_files(tmp_path))
    red = curves['red']
    curves['red'] = replace(red, column_levels=red.column_levels[:-1], spectra=red.spectra[:-1])
    result = groups.calibration_groups(curves)
    assert sum(item.complete for item in result) == 10
    assert result[-1].count == 4
    red_sample = next(item for item in result[-1].samples if item.key == 'red')
    assert red_sample.spectrum is None and '880' in red_sample.status
    invalid = groups.calibration_groups(curves, {'violet':'测试缺测'})
    assert all(item.count < 5 for item in invalid)
    assert all(next(s for s in g.samples if s.key == 'violet').spectrum is None for g in invalid)
    # Legacy peak-only calibrations must never masquerade as complete spectra.
    peak_only = groups.calibration_groups({'red':replace(red, spectra=())})
    assert sum(item.count for item in peak_only) == 0


def test_dark_measured_data_remain_data_not_missing(tmp_path):
    curves = load_groups(write_group_files(tmp_path, dark=True))
    result = groups.calibration_groups(curves)
    assert all(item.complete for item in result)
    assert all(np.all(s.spectrum.intensities == 0) for g in result for s in g.samples)


def test_preset_is_settings_draft_only_and_no_common_wrong_mapping(workbench):
    app = workbench
    previous = app._configuration()
    result = app.reconstruction
    app._open_calibration_settings()
    app.eleven_mapping_button.invoke()
    assert app.settings_draft['common_column_levels'].get() == ''
    for key, _, _, requested in groups.GROUP_CHANNELS:
        assert app.settings_draft['calibration_mappings'][key].get() == ','.join(map(str, requested))
    app._cancel_settings()
    assert app._configuration() == previous and app.reconstruction is result


def test_standalone_calibration_two_views_reuse_artists_and_keep_exact_spectra(workbench, tmp_path, monkeypatch):
    app = workbench
    paths = write_group_files(tmp_path/'inputs', headers=False)
    app._open_calibration_settings()
    app.settings_draft['source_file'].set('')
    app.settings_draft['target_file'].set('')
    app.eleven_mapping_button.invoke()
    for key,path in paths.items():
        app.settings_draft['calibration_paths'][key].set(path)
    assert app._apply_and_calibrate()
    pump(app, lambda:not app._busy)
    settle(app.root)
    assert app.reconstruction is None
    assert '11/11' in app.calibration_groups_summary.get() and '55/55' in app.calibration_groups_summary.get()
    assert len(app.calibration_group_tree.get_children()) == 11
    keys = ('red', 'orange', 'green', 'blue', 'violet')
    assert app.calibration_group_tree['displaycolumns'][1:6] == keys
    assert tuple(app.calibration_group_tree.set('1', key) for key in keys) == ('105','173','153','18','8')
    options = app.calibration_channel_combo['values']
    assert [option.split()[0] for option in options] == ['R', 'A', 'G', 'B', 'UV']
    assert app.calibration_group_channel.get() == options[0]
    assert app.calibration_group_canvas is not None
    assert sum(line.get_visible() for line in app.calibration_group_lines) == 5
    identities = tuple(map(id,app.calibration_group_lines))
    # Switching groups neither reloads files nor calls any prediction/solver.
    monkeypatch.setattr(m,'load_calibration_csv',lambda *a,**k:pytest.fail('plot reread file'))
    for n in (11,3,7,1):
        app.calibration_group_tree.selection_set(str(n))
        app._group_selection_changed()
        samples = {sample.key: sample for sample in app._calibration_groups[n-1].samples}
        for line, key in zip(app.calibration_group_lines, keys):
            sample = samples[key]
            assert line.get_label().split()[0] == sample.alias
            np.testing.assert_array_equal(line.get_ydata(),sample.spectrum.intensities)
    app.calibration_group_mode.set('按通道查看 · 十一组')
    app.calibration_group_channel.set('R 红 / LED1')
    app._draw_calibration_groups()
    assert all(line.get_visible() for line in app.calibration_group_lines)
    assert tuple(map(id,app.calibration_group_lines)) == identities
    for line,group in zip(app.calibration_group_lines,app._calibration_groups):
        sample = next(item for item in group.samples if item.key=='red')
        np.testing.assert_array_equal(line.get_ydata(),sample.spectrum.intensities)
    app.calibration_group_axis.set_xlim(600,660)
    app._toggle_theme(persist=False)
    assert app.calibration_group_axis.get_xlim() == (600.,660.)
    app.actual_level_vars['red'].set('123')
    assert '55/55' in app.calibration_groups_summary.get()
    # A metadata/file change clears all old calibration plots.
    app.calibration_mapping_vars['red'].set('1,2')
    assert '0/55' in app.calibration_groups_summary.get()
    assert not any(line.get_visible() for line in app.calibration_group_lines)
    assert not app._test_dialogs


def test_unknown_and_incompatible_units_dont_silently_overlay(workbench,tmp_path):
    app=workbench
    app._accept_calibration(background.compute_calibration(m, dict(
        calibration_paths=write_group_files(tmp_path/'units'),
        calibration_mappings={key:'' for key,_,_,_ in groups.GROUP_CHANNELS}, common_column_levels='')))
    red=app.calibration['red']
    app.calibration = dict(app.calibration,red=replace(red,
        spectra=tuple(replace(s,unit='mW/m2/nm') for s in red.spectra)))
    app._refresh_calibration_groups()
    app._show_details('calibration_groups')
    assert '单位不一致' in app.calibration_group_note.get()
    assert not any(line.get_visible() for line in app.calibration_group_lines)
    app.calibration_group_mode.set('按通道查看 · 十一组')
    app.calibration_group_channel.set('R 红 / LED1')
    app._draw_calibration_groups()
    assert all(line.get_visible() for line in app.calibration_group_lines)
    assert app.calibration_group_axis.get_ylabel()=='mW/m2/nm'


def test_changed_file_reopening_group_view_clears_stale_spectra(workbench,tmp_path):
    app=workbench
    app.calibration_paths=write_group_files(tmp_path/'change')
    assert app._calibrate_async()
    pump(app,lambda:not app._busy)
    path=Path(app.calibration_paths['red'])
    path.write_text('changed',encoding='utf-8')
    app._show_details('calibration_groups')
    assert not app.calibration and '0/55' in app.calibration_groups_summary.get()
    assert not any(line.get_visible() for line in app.calibration_group_lines)
    assert '改变' in app.status_text.get()


def test_standalone_async_revision_discard(workbench,tmp_path,monkeypatch):
    app=workbench
    app.calibration_paths=write_group_files(tmp_path/'async')
    compute=background.compute_calibration
    started, release=threading.Event(),threading.Event()
    worker=[]
    main=threading.get_ident()
    def controlled(*args):
        worker.append(threading.get_ident())
        started.set()
        assert release.wait(10)
        return compute(*args)
    monkeypatch.setattr(background,'compute_calibration',controlled)
    try:
        assert app._calibrate_async()
        pump(app,started.is_set)
        assert worker[0]!=main
        assert not app._calibrate_async()
        app.calibration_mapping_vars['red'].set('105,250')
    finally:
        release.set()
        pump(app,lambda:not app._busy)
    assert app.calibration=={} and '丢弃' in app.status_text.get()


def test_full_bundle_with_55_spectra_keeps_json_and_pdf_valid(workbench,tmp_path):
    app=workbench
    app.calibration_paths=write_group_files(tmp_path/'full_export')
    app._solve()
    app.measured_path.set(app.target_path.get())
    app._validate()
    assert app._export_async(tmp_path/'export')
    pump(app,lambda:not app._busy,timeout=45)
    output=next((tmp_path/'export').iterdir())
    record=json.loads((output/'计算记录.json').read_text(encoding='utf-8'))
    assert len(record['calibration'])==5
    assert all(len(c['column_levels'])==11 for c in record['calibration'].values())
    assert all('spectra' not in c for c in record['calibration'].values())
    assert (output/'配比报告.pdf').read_bytes().startswith(b'%PDF-')
    assert not app._test_dialogs


def test_close_during_calibration_never_delivers_to_destroyed_tk(tmp_path,monkeypatch):
    import workbench_ui as ui
    monkeypatch.setattr(ui,'preference_path',lambda:tmp_path/'preferences.json')
    root=m.tk.Tk()
    root.withdraw()
    app=m.FiveColorReconstructionApp(root)
    app.calibration_paths=write_group_files(tmp_path/'close')
    started,release,finished=threading.Event(),threading.Event(),threading.Event()
    compute=background.compute_calibration
    def controlled(*args):
        started.set()
        try:
            assert release.wait(10)
            return compute(*args)
        finally:
            finished.set()
    monkeypatch.setattr(background,'compute_calibration',controlled)
    try:
        assert app._calibrate_async()
        pump(app,started.is_set)
        root.destroy()
        assert app._closing and app._background_poll is None
    finally:
        release.set()
        assert finished.wait(10)
    assert not app.calibration
