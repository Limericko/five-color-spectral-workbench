"""Qt user outcomes; run in a separate process from the historical Tk suite."""
from dataclasses import replace
from pathlib import Path
import sys
import time
import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtTest import QTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spectral_core as api
import group_transfer as gt
from production_store import ProductionStore
from production_self_check import synthetic_batch
from qt_components import STYLE
from qt_workbench import ProductionWindow


@pytest.fixture(scope='module')
def qapp():
    app = QApplication.instance() or QApplication([])
    # Match the shipped application, especially popup list sizing.
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    yield app


def pump(app, predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    app.processEvents()
    assert predicate()


def test_preparation_selects_standard_group_and_restores_it(qapp):
    from qt_preparation import PreparationForm
    from group_optimization import parse_targets
    form = PreparationForm()
    form.load()
    assert form.anchor_group.value() == 3
    form.targets.setText('0.4,0.7,1,1.25,1.5,1.8,2,2.2,2.4,2.6,3')
    form.confirm.setChecked(True)
    form.anchor_group.setValue(4)
    assert not form.confirm.isChecked()
    assert parse_targets(form.targets.text(), 4)[0] == pytest.approx(0.4 / 1.25)
    settings = form.values()['settings']
    form.load(template={'settings': settings})
    assert form.anchor_group.value() == 4 and not form.anchor_group.isEnabled()
    assert form.values()['settings'] == settings
    form.close()


def test_release_version_matches_window_and_build_information():
    from build_production_release import VERSION as release_version
    from qt_workbench import VERSION as window_version
    from runtime_support import APP_VERSION, build_information
    assert release_version == window_version == build_information()['app_version'] == APP_VERSION


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr('production_usb.usb_ports', lambda: [])
    store = ProductionStore(tmp_path / 'db.sqlite3')
    task = store.create_task(dict(device='TEST-001'))
    batch = synthetic_batch()
    store.attach_batch(task['id'], batch, task['revision'])
    w = ProductionWindow(store)
    w.resize(1280, 820)
    w.show()
    w.open_task(task['id'])
    pump(qapp, lambda: not w.runner.workers)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: QMessageBox.StandardButton.Yes)
    yield w
    pump(qapp, lambda: not w.runner.workers)
    w.close()
    qapp.processEvents()


def measurement_file(tmp_path, batch):
    path = tmp_path / 'mix.csv'
    path.write_text('nm,Intensity\n' + '\n'.join(f'{x},{y}' for x, y in zip(
        batch.anchor_measured.wavelengths, batch.anchor_measured.intensities)), encoding='utf-8')
    return path


def test_new_task_reads_live_sn_retries_and_keeps_chassis_separate(window, qapp, monkeypatch):
    from collections import namedtuple
    import serial
    import qt_preparation
    from test_production_light import FakePort, QUERY_SN

    port_info = namedtuple('PortInfo', 'device description')
    monkeypatch.setattr(qt_preparation, 'comports', lambda: [
        port_info('COM3', '光谱仪'), port_info('COM4', '光源')])
    replies = iter([b'SN202605070061', b'', b'SN202605070062', b'SN202605070063'])
    opened = []

    def open_port(**_):
        port = FakePort(next(replies))
        opened.append(port)
        return port

    monkeypatch.setattr(serial, 'Serial', open_port)
    window.task['product'] = '旧产品名称'
    window.new_task()
    dialog = window._tools['开始一台']
    assert not opened and not dialog.start.isEnabled() and dialog.fields['device'].isReadOnly()
    assert not dialog.fields['chassis'].text()
    dialog.ports.setCurrentIndex(dialog.ports.findData('COM4'))
    pump(qapp, lambda: not dialog.runner.workers)
    assert dialog.fields['device'].text() == 'SN202605070061'
    dialog.retry.click()
    pump(qapp, lambda: not dialog.runner.workers)
    assert not dialog.fields['device'].text() and not dialog.start.isEnabled()
    dialog.fields['chassis'].setText('0075')
    dialog.retry.click()
    pump(qapp, lambda: not dialog.runner.workers)
    dialog.start.click()
    pump(qapp, lambda: not window.runner.workers)
    task = window.task
    assert (task['device'], task['chassis'], task['product']) == ('SN202605070062', '0075', '')
    assert window.store.list_tasks(search='0075')[0]['id'] == task['id']
    assert window.store.job(task['id'])['chassis'] == '0075'
    folder, metadata = window.ohsp.acquisition_target(task['device'], task['device'], ())
    assert folder == window.ohsp.csv_folder() / task['device'] / '0075'
    assert ('机箱编号', '0075') in metadata
    with pytest.raises(ValueError, match='核对连接'):
        window.ohsp.acquisition_target('SN202605070061', task['device'], ())
    window.new_task()
    dialog = window._tools['开始一台']
    pump(qapp, lambda: not dialog.runner.workers)
    assert dialog.fields['device'].text() == 'SN202605070063' and not dialog.fields['chassis'].text()
    assert all(p.closed and p.frames == [QUERY_SN] for p in opened)
    dialog.reject()


def test_preparation_capture_isolates_pwm_and_fills_only_its_input(qapp, window, tmp_path, monkeypatch):
    import sqlite3
    import struct
    from datetime import datetime
    import production_calibration_capture as capture
    from production_light import read_table, level_frame
    from production_ohsp import COLUMNS
    from PySide6.QtWidgets import QPushButton

    task = window.store.create_task(dict(device='PREP'))
    window.open_task(task['id'])
    pump(qapp, lambda: not window.runner.workers)
    form = window.preparation
    file, mapping = form.calibration['green']
    mapping.setText('153,390')
    window.ohsp.set_mode(False)
    window.ohsp.path = db_path = tmp_path / 'capture.db'
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE hpcs_test_data (' + ','.join(COLUMNS) + ')')
    frames = []
    class Port:
        port = 'COM_TEST'
        def write(self, frame):
            frames.append(frame)
            return len(frame)
        def close(self):
            pass
    def single_test(path):
        stamp = datetime.now()
        wave = [0.] * 901
        wave[230] = len(frames)
        with sqlite3.connect(path) as db:
            db.execute('INSERT INTO hpcs_test_data VALUES (?,?,?,?,?,?,?,?,?,?,?)', (
                len(frames), stamp.date().isoformat(), stamp.strftime('%H:%M:%S'), 300, 950,
                struct.pack('<901f', *wave), 1, 2, 3, None, 4))
    monkeypatch.setattr(capture, 'start_single_test', single_test)
    form.calibration_buttons['green'].click()
    dialog = window._tools['光源控制']
    dialog.light.port, dialog.light.table, dialog.light.sn = Port(), read_table(), 'SN202501150004'
    dialog.sync()
    dialog.send.click()
    pump(qapp, lambda: not dialog.runner.workers)
    assert frames == [level_frame(dialog.light.table, (0, 0, pwm, 0, 0)) for pwm in (153, 390)]
    curve = api.load_calibration_csv(file.value()[0], expected_color='green')
    assert curve.column_levels == (153, 390)
    assert {s.unit for s in curve.spectra} == {'counts/a.u.'}
    assert Path(file.value()[0]).parent == window.ohsp.csv_folder() / dialog.light.sn / 'PREP'
    assert not form.anchor_file.value()[0]
    levels = (718, 338, 543, 151, 37)
    form.levels.set_values(levels)
    form.confirm.setChecked(True)
    form.capture_requested.emit('anchor')
    dialog.send.click()
    pump(qapp, lambda: not dialog.runner.workers)
    assert frames[-1] == level_frame(dialog.light.table, levels)
    assert Path(form.anchor_file.value()[0]).is_file() and not form.confirm.isChecked()
    assert api.load_single_spectrum(form.anchor_file.value()[0]).unit == curve.unit
    previous = file.value()
    form.capture_requested.emit('green')
    dialog.send.click()
    mapping.setText('153,400')
    pump(qapp, lambda: not dialog.runner.workers)
    assert previous == file.value()


def test_locates_live_virtualstore_db_with_one_manual_measurement(qapp, window, tmp_path, monkeypatch):
    from datetime import datetime
    import sqlite3
    import struct
    import production_ohsp as ohsp
    from PySide6.QtWidgets import QFileDialog
    local = tmp_path / '用户'
    monkeypatch.setenv('LOCALAPPDATA', str(local))
    folder = tmp_path / 'Program Files (x86)' / 'HopooColor' / 'OHSP' / 'profiles'
    folder.mkdir(parents=True)
    virtual = ohsp.profile_folders(folder)[-1]
    virtual.mkdir(parents=True)
    target = virtual / '仪器记录.db'
    assert ohsp.install_path(target) == folder / target.name
    for path in (target, folder / '历史.db'):
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE hpcs_test_data (' + ','.join(ohsp.COLUMNS) + ')')
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(folder))
    def measure(*_):
        stamp = datetime.now()
        with sqlite3.connect(target) as db:
            db.execute('INSERT INTO hpcs_test_data VALUES (?,?,?,?,?,?,?,?,?,?,?)', (
                1, stamp.date().isoformat(), stamp.strftime('%H:%M:%S'), 300, 950,
                struct.pack('<901f', *([1.] * 901)), 0, 0, 0, None, 0))
        return QMessageBox.StandardButton.Ok
    monkeypatch.setattr(QMessageBox, 'question', measure)
    window.ohsp.detect_database()
    pump(qapp, lambda: window.store.preference('ohsp_path') == str(target))
    assert window.ohsp.database_for_capture() == target and not window.ohsp.context


def test_light_control_uses_visible_group_draft(qapp, window, monkeypatch, tmp_path):
    import qt_light_control as light
    from types import SimpleNamespace
    from test_production_light import FakePort
    port = FakePort(b'')
    port.port = 'COM_TEST'
    monkeypatch.setattr(light, 'comports', lambda: [SimpleNamespace(device=port.port, description='test')])
    monkeypatch.setattr(light, 'connect_light', lambda *_: (port, 'SN202501150004'))
    window.light_control()
    dlg = window._tools['光源控制']
    captures = []
    monkeypatch.setattr(window.ohsp, 'arm', lambda *args: captures.append(args))
    dlg.link.click()
    pump(qapp, lambda: not dlg.runner.workers)
    assert window.store.preference('light_port') == port.port
    assert port.port in window.hardware_chip.text()
    window.levels.set_values((718, 527, 543, 151, 37))
    assert not dlg.send.isEnabled() and 'R 527档' in dlg.preview.text()
    window.levels.set_values((718, 338, 543, 151, 37))
    window.file.set_value(str(tmp_path / 'previous.csv'))
    assert dlg.send.isEnabled() and not port.frames
    dlg.send.click()
    pump(qapp, lambda: not dlg.runner.workers)
    assert port.frames == [bytes.fromhex('FE01 134E 29EF 1F3C 0AA9 02A6 55EF0D0A')]
    assert window.file.value() == ('', '') and not window.save_button.isEnabled()
    assert '串口已写入' in dlg.status.text()
    assert not captures
    dlg.close()
    assert not port.closed and port.port in window.hardware_chip.text()
    window.light_control()
    reopened = window._tools['光源控制']
    assert reopened.send.isEnabled() and reopened.link.text() == '断开串口'
    reopened.link.click()
    assert port.closed
    assert '光源未连接' in window.hardware_chip.text()


def test_manual_table_follows_light_sn_across_tools_and_reconnect(window, qapp, monkeypatch, tmp_path):
    from types import SimpleNamespace
    import qt_light_control as light
    from test_production_light import FakePort
    path = tmp_path / '厂家命令表.csv'
    path.write_bytes(light.DEFAULT_TABLE.read_bytes())
    sn = 'SN202605070061'
    opened = []

    def connect(*_):
        port = FakePort(sn.encode())
        opened.append(port)
        return port, sn

    monkeypatch.setattr(light, 'comports', lambda: [SimpleNamespace(device='COM_TEST', description='test')])
    monkeypatch.setattr(light, 'connect_light', connect)
    monkeypatch.setattr(light.QFileDialog, 'getOpenFileName', lambda *args: (str(path), ''))
    window.light_control()
    dlg = window._tools['光源控制']

    def toggle():
        dlg.link.click()
        pump(qapp, lambda: not dlg.runner.workers)

    toggle()
    assert not window.light.table
    dlg.select_table.click()
    table = window.light.table
    assert len(table) == 4096
    dlg.close()
    window.new_task()
    create = window._tools['开始一台']
    pump(qapp, lambda: not window.light.runner.workers)
    assert create.fields['device'].text() == sn and not opened[0].closed
    create.reject()
    window.capture_for(window, '试调采集', lambda *_: None)
    dlg = window._tools['光源控制']
    assert dlg.light.table is table and path.name in dlg.device.text()
    toggle()
    assert opened[0].closed
    toggle()
    assert window.light.table == table and len(opened) == 2
    dlg.device_id.setText('SN202605070062')
    assert not dlg.on.isEnabled() and not dlg.collect.isEnabled()
    dlg.device_id.clear()
    toggle()
    path.unlink()
    toggle()
    assert not window.light.table and dlg.select_table.isVisible()
    toggle()
    path.write_bytes(light.DEFAULT_TABLE.read_bytes())
    sn = 'SN202605070062'
    toggle()
    assert not window.light.table and path.name not in dlg.device.text()
    dlg.close()
    window.close()
    assert all(port.closed for port in opened)


def test_confirmed_group_trial_changes_only_current_draft(window):
    from test_production_store import commit, measurement, revision
    batch, store, task_id = window.batch, window.store, window.task['id']
    for number, actual in ((5, (1300, 610, 890, 240, 70)), (6, (1490, 725, 1010, 296, 92))):
        commit(store, task_id, measurement(batch, number, actual_levels=actual))
        store.confirm(task_id, number, revision(store, task_id))
    window.refresh_groups()
    window.load_group(7)
    assert '5、6' in window.hint.text() and window.levels.fill_suggestions.isEnabled()
    shown = tuple(v.text() for v in window.levels.suggestions)
    window.levels.fill_suggestions.click()
    assert window.levels.values() == shown
    assert store.latest_record(task_id, 7) is None
    store.save_draft(task_id, 5, {'actual': ['4095'] * 5}, pending=True)
    window.refresh_groups()
    window.load_group(7)
    assert window._level_advice.source == '模型建议'


def test_default_usb_single_saves_current_group(qapp, window, monkeypatch):
    from contextlib import contextmanager
    from datetime import datetime
    from production_usb import parse_result
    from test_production_usb import payload

    class Device:
        def measure(self):
            return parse_result(payload(), 'OHSP350MU', 352112717, datetime.now())

    @contextmanager
    def connect(port, stop):
        assert port == '' and not stop.is_set()
        yield Device()

    monkeypatch.setattr('qt_ohsp.open_instrument', connect)
    capture = window.ohsp
    assert capture.capture_source() == (None, '')
    window.levels.set_values((718, 338, 543, 151, 37))
    capture.arm('SN202501150004')
    pump(qapp, lambda: not capture.runner.workers and not window.runner.workers)
    record, = window.store.records(window.task['id'])
    path = Path(record.measured.input_file.path)
    assert path.is_file() and '_USB_' in path.name
    assert record.actual_levels == (718, 338, 543, 151, 37)
    capture.set_mode(False)
    assert capture.capture.text() == '接收 OHSP 实测'


def test_engineering_capture_uses_target_fields_and_shared_archive(qapp, window, monkeypatch, tmp_path):
    from datetime import datetime
    import struct
    from PySide6.QtWidgets import QPushButton
    import production_calibration_capture as module
    from production_light import read_table, level_frame
    from test_production_light import FakePort
    sn = 'SN202501150004'
    root = tmp_path / '实测'
    root.mkdir()
    window.ohsp.set_mode(False)
    window.ohsp.set_csv_directory(str(root))
    frames = FakePort(b'')
    rows = [None]
    def test(_):
        stamp = datetime.now()
        values = [0.] * 901
        for peak in (400, 455, 525, 600, 630):
            values[peak-300] = float(len(frames.frames))
        rows.append(dict(TestDate=stamp.date().isoformat(), TestTime=stamp.strftime('%H:%M:%S'),
                         Spect1nmData=struct.pack('<901f', *values), WaveStart=300, WaveEnd=950,
                         Flux=10, CCT=6500, Ra=70, Ri=None, IntegTime=30))
    monkeypatch.setattr(module, 'start_single_test', test)
    monkeypatch.setattr(module.ohsp, 'latest', lambda db: rows[-1])
    window.single_analysis()
    owner = window._tools['单组分析']
    table = read_table()
    levels = (718, 338, 543, 151, 37)
    def connect(dialog):
        dialog.light.port, dialog.light.table, dialog.light.sn = frames, table, sn
        dialog.sync()
    for field, basis in ((owner.measured, False), (owner.sources, True)):
        next(b for b in field.findChildren(QPushButton) if b.text() == '下发采集…').click()
        dialog = window._tools['光源控制']
        connect(dialog)
        dialog.inputs.set_values(levels)
        dialog.collect.click()
        pump(qapp, lambda: not dialog.runner.workers)
        path = Path(field.value()[0])
        assert path.parent == root / sn / 'TEST-001'
        if basis:
            assert len(api.load_combined_sources(path)) == 5
            assert frames.frames[-5:] == [level_frame(table, tuple(v if i == j else 0 for j, v in enumerate(levels)))
                                          for i in range(5)]
        else:
            meta = dict(api.load_single_spectrum(path).metadata)
            assert meta['光源SN'] == sn and meta['G实际档位'] == '543'
    assert not window.store.records(window.task['id'])
    window.light_control()
    group = window._tools['光源控制']
    connect(group)
    window.levels.set_values(levels)
    group.collect.click()
    pump(qapp, lambda: not group.runner.workers and not window.runner.workers)
    record, = window.store.records(window.task['id'])
    assert record.actual_levels == levels and Path(record.measured.input_file.path).parent == root / sn / 'TEST-001'


def test_green_retest_and_batch_capture_route_to_selected_row(qapp, window, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QPushButton
    from green_tuning_history import Reading
    from production_light import read_table
    from test_production_light import FakePort
    from test_green_peak_tuning import make_mix
    import numpy as np
    x, g, a, red = make_mix()
    path = tmp_path / '新谱.csv'
    np.savetxt(path, np.stack([x, .95*g+a+red]).T, delimiter=',')
    monkeypatch.setattr('production_calibration_capture.acquire', lambda *args, **opts: path)
    source = FakePort(b'')
    def run(dialog):
        dialog.light.port, dialog.light.table, dialog.light.sn = source, read_table(), 'SN202511230036'
        dialog.sync()
        assert dialog.collect.isEnabled()
        dialog.collect.click()
        pump(qapp, lambda: not dialog.runner.workers)
    window.green_tuning()
    owner = next(value for key, value in window._tools.items() if isinstance(key, tuple) and key[0] == '逐组调绿峰')
    old = Reading('旧组', None, 'old', '153', levels=(173, 105, 153, 18, ''))
    owner.loaded('读取', [old], None)
    owner.collect_selected.trigger()
    dlg = window._tools['光源控制']
    assert dlg.inputs.values() == ('173', '105', '153', '18', '')
    assert not dlg.device_id.text()
    dlg.device_id.setText('历史机')
    dlg.inputs.edits[4].setText('0')
    dlg.inputs.edits[2].setText('160')
    run(dlg)
    assert old.spectrum is not None and old.current == '160'
    assert '光源控制' not in window._tools
    owner.collect_selected.trigger()
    assert all(window._tools['光源控制'].inputs.edits[i].isReadOnly() for i in (0, 1, 3, 4))
    window.batch_analysis()
    owner = window._tools['批次对比']
    next(b for b in owner.findChildren(QPushButton) if b.text() == '下发采集批次…').click()
    dlg = window._tools['光源控制']
    dlg.inputs.set_values((173,105,153,18,8))
    run(dlg)
    assert owner.table.rowCount() == 1 and owner.table.item(0,3).text() == str(path)


@pytest.mark.parametrize('custom_folder', [False, True])
def test_ohsp_wait_captures_next_commit_and_cancels_on_changes(qapp, window, tmp_path, monkeypatch, custom_folder):
    from datetime import datetime
    import sqlite3
    import struct
    from production_ohsp import COLUMNS
    capture = window.ohsp
    capture.set_mode(False)
    monkeypatch.setattr('qt_ohsp.QInputDialog.getText', lambda *args: ('SN202501150004', True))
    if custom_folder:
        from PySide6.QtWidgets import QFileDialog
        folder = tmp_path / '实测 CSV'
        folder.mkdir()
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(folder))
        capture.choose_csv_directory()
        assert capture.csv_folder() == folder
        assert ProductionStore(window.store.path).preference('ohsp_csv_directory') == str(folder)
        monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: '')
        capture.choose_csv_directory()
        capture.set_csv_directory(str(tmp_path / '不存在'))
        assert capture.csv_folder() == folder
    capture.path = tmp_path / 'HPCS_tmp.db'
    with sqlite3.connect(capture.path) as db:
        db.execute('CREATE TABLE hpcs_test_data (' + ','.join(COLUMNS) + ')')
        wave = struct.pack('<901f', *([1.0] * 651 + [0.0] * 250))
        db.execute('INSERT INTO hpcs_test_data VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (1, '2020-01-02', '03:04:05', 300, 950, wave, 19.2, 7300, 86,
                    struct.pack('<15f', *range(15)), 1240))
    window.levels.set_values((718, 338, 543, 151, 37))
    capture.capture.click()
    pump(qapp, lambda: capture.base_ready)
    requests = []
    monkeypatch.setattr('production_ohsp_menu.start_single_test', requests.append)
    assert capture.trigger.isVisible()
    capture.trigger.click()
    assert requests == [capture.path] and not capture.trigger.isVisible()
    capture.poll()
    pump(qapp, lambda: not capture.runner.workers)
    assert capture.context and not window.store.records(window.task['id'])
    window.levels.set_values((718, 337, 543, 151, 37))
    assert capture.context is None
    capture.capture.click()
    pump(qapp, lambda: not capture.runner.workers)
    assert not capture.base_ready
    with sqlite3.connect(capture.path) as db:
        stamp = datetime.now()
        db.execute('UPDATE hpcs_test_data SET TestDate=?,TestTime=?',
                   (stamp.strftime('%Y-%m-%d'), stamp.strftime('%H:%M:%S')))
    capture.poll()
    pump(qapp, lambda: capture.base_ready)
    assert not window.store.records(window.task['id'])
    capture.trigger.click()
    with sqlite3.connect(capture.path) as db:
        stamp = datetime.now()
        db.execute('UPDATE hpcs_test_data SET ID=2, TestDate=?, TestTime=?',
                   (stamp.date().isoformat(), stamp.strftime('%H:%M:%S')))
    capture.poll()
    pump(qapp, lambda: bool(window.store.records(window.task['id'])) and not window.runner.workers)
    files = list((capture.csv_folder() / 'SN202501150004' / 'TEST-001').glob('*.csv'))
    assert len(files) == 1 and 'R9,8' in files[0].read_text(encoding='utf-8-sig')
    record, = window.store.records(window.task['id'])
    assert record.actual_levels == (718, 337, 543, 151, 37) and len(record.measured.wavelengths) == 651
    assert capture.context is None
    if custom_folder:
        assert Path(record.measured.input_file.path) == folder / 'SN202501150004' / 'TEST-001' / files[0].name
        capture.reset_directory.trigger()
        assert capture.csv_folder() == tmp_path / 'OHSP实测'
        assert files[0].is_file() and window.store.records(window.task['id'])[0].measured.input_file.path == str(files[0])


def test_green_only_without_standard_and_retest_selected_group(qapp, tmp_path, monkeypatch):
    import csv
    import numpy as np
    from PySide6.QtWidgets import QFileDialog, QDialog, QCheckBox, QSpinBox
    from qt_components import FileInput
    from qt_green_tuning import GreenTuningDialog
    from test_green_peak_tuning import make_mix
    x, g, a, red = make_mix()
    file, new = tmp_path/'混光.csv', tmp_path/'复测.csv'
    np.savetxt(file, np.stack([x, .75*g+a+red, 2*(g+a+red)]).T, delimiter=',')
    np.savetxt(new, np.stack([x, .95*g+a+red]).T, delimiter=',')
    dlg = GreenTuningDialog()
    dlg.show()
    monkeypatch.setattr(QFileDialog, 'getOpenFileNames', lambda *args: ([str(file)], ''))
    dlg.add.click()
    pump(qapp, lambda: not dlg.runner.workers)
    assert len(dlg.rows) == 2 and dlg.rows[0].peaks.ratio == pytest.approx(.75)
    dlg.table.item(0, 1).setText('100')
    assert dlg.rows[0].suggestion == 105
    def retest(popup):
        popup.findChild(FileInput).set_value(str(new))
        popup.findChild(QSpinBox).setValue(110)
        popup.findChild(QCheckBox).setChecked(True)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(QDialog, 'exec', retest)
    dlg.retest.click()
    assert dlg.rows[0].suggestion == 113 and dlg.rows[0].current == '110'
    assert dlg.rows[1].peaks.ratio == pytest.approx(1) and dlg.rows[1].current == ''
    dest = tmp_path/'result.csv'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *args: (str(dest), ''))
    dlg.export.click()
    with dest.open(encoding='utf-8-sig') as handle:
        assert [row['建议 G'] for row in csv.DictReader(handle)] == ['113', '']
    dlg.close()


def test_import_previous_groups_into_green_tuning_and_relink(qapp, tmp_path, monkeypatch):
    import numpy as np
    from PySide6.QtWidgets import QFileDialog
    from qt_green_tuning import GreenTuningDialog
    from test_green_peak_tuning import make_mix
    report = tmp_path/'十一组实测档位.csv'
    report.write_text('组,R实际,A实际,G实际,实测源文件\n3,443,722,524,第三组.csv\n', encoding='utf-8-sig')
    directory = tmp_path/'原始光谱'
    directory.mkdir()
    x,g,a,red = make_mix()
    np.savetxt(directory/'第三组.csv', np.stack([x,.9*g+a+red]).T, delimiter=',')
    dialog = GreenTuningDialog()
    dialog.show()
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(report), ''))
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(directory))
    action = dialog.history_button.menu().actions()[0]
    action.trigger()
    pump(qapp, lambda: not dialog.runner.workers)
    assert dialog.rows[0].current == '524' and dialog.locate.isEnabled()
    dialog.locate.trigger()
    pump(qapp, lambda: not dialog.runner.workers)
    assert dialog.rows[0].peaks.ratio == pytest.approx(.9) and dialog.rows[0].suggestion == 551
    action.trigger()
    pump(qapp, lambda: not dialog.runner.workers)
    assert len(dialog.rows) == 1 and not dialog.locate.isEnabled()
    dialog.close()


def test_red_first_table_and_saved_legend_keep_anchor_pwm(window, qapp, monkeypatch):
    w = window
    w.load_group(3)
    assert w.batch.anchor_levels[:2] == (718, 338)
    dialogs = []
    monkeypatch.setattr(w, 'show_text', lambda title, text: dialogs.append(text))
    w.show_levels()
    pump(qapp, lambda: not w.runner.workers)
    assert dialogs[0].startswith('组\t类型\tR\tA\tG\tB\tUV\n')
    assert '3\t实际\t338\t718\t543\t151\t37' in dialogs[0].splitlines()
    w.levels.edits[0].setText('722')
    assert 'R 338  A 718' in w.saved_actual.text()
    assert w.current_values()['actual'][:2] == ['722', '338']


def test_failed_group_read_keeps_inputs_and_both_selectors_on_original_group(window, monkeypatch):
    w = window
    w.levels.edits[0].setText('722')
    original = w.store.get_draft
    def read(task, group):
        if group == 2:
            raise OSError('模拟分组读取失败')
        return original(task, group)
    monkeypatch.setattr(w.store, 'get_draft', read)
    w.group_combo.setCurrentIndex(1)
    assert w.group == w.group_combo.currentData() == 1
    assert w.group_table.currentIndex().row() == 0
    assert w.levels.values()[0] == '722'
    assert not original(w.task['id'], 2)[1]


def test_backup_captures_just_typed_draft(window, qapp, monkeypatch, tmp_path):
    target = tmp_path / 'backup.sqlite3'
    monkeypatch.setattr('qt_workbench.QFileDialog.getSaveFileName', lambda *a: (str(target), ''))
    window.levels.edits[0].setText('722')
    window.backup()
    pump(qapp, lambda: not window.runner.workers)
    draft, pending = ProductionStore(target).get_draft(window.task['id'], 1)
    assert pending and draft['actual'][0] == '722'


def test_cancel_engineering_export_skips_reading_measurements(window, monkeypatch):
    monkeypatch.setattr('qt_workbench.QFileDialog.getExistingDirectory', lambda *a: '')
    monkeypatch.setattr(window.store, 'records', lambda *_: pytest.fail('取消导出仍读取全部光谱'))
    window.export_engineering_records()


def test_engineering_export_resumes_at_pending_input_in_a_new_store(window, qapp, tmp_path, monkeypatch):
    from production_migration import preview_record, import_preview
    w = window
    w.load_group(4)
    w.levels.edits[0].setText('722')
    w.file.set_value('pending.csv', '2')
    monkeypatch.setattr('qt_workbench.QFileDialog.getExistingDirectory', lambda *a: str(tmp_path))
    w.export_engineering_records()
    pump(qapp, lambda: not w.runner.workers)
    archive, = tmp_path.glob('*/完整记录.json')
    destination = ProductionStore(tmp_path / 'new.sqlite3')
    import_preview(destination, preview_record(archive, destination))
    task, = destination.list_tasks()
    assert task['selected_group'] == 4
    assert destination.get_draft(task['id'], 4) == (w.current_values(), True)
    assert not destination.records(task['id'])


def test_failed_restore_unlocks_editor_and_keeps_current_store(window, qapp, monkeypatch):
    monkeypatch.setattr('qt_workbench.QFileDialog.getOpenFileName', lambda *a: ('missing.sqlite3', ''))
    window.restore_backup()
    assert not window.centralWidget().isEnabled()
    pump(qapp, lambda: not window.runner.workers)
    assert window.centralWidget().isEnabled()
    assert '恢复备份失败' in window.status.text()
    assert window.levels.isEnabled()


def test_return_to_preparation_preserves_draft_and_group(window, qapp, monkeypatch):
    from qt_preparation import RevisitPreparation
    w = window
    w.load_group(4)
    w.levels.edits[0].setText('321')
    task = w.task['id']
    w.previous_button.click()
    dialog = w._tools['本台准备', task]
    assert not dialog.isModal() and dialog.form.levels.values() == tuple(map(str, w.batch.anchor_levels))
    assert w.store.get_draft(task, 4)[0]['actual'][0] == '321'
    dialog.reject()
    assert w.group == 4 and w.task['id'] == task and w.levels.values()[0] == '321'


def test_revised_preparation_creates_linked_round(window, qapp, monkeypatch):
    from qt_preparation import RevisitPreparation
    original, batch = window.task, window.batch
    def generate(values, template, *, layout):
        assert len(layout) == 11 and values['confirmed']
        return replace(batch, identity='revised-' + batch.identity)
    monkeypatch.setattr('production_service.prepare_batch', generate)
    window.previous_button.click()
    dialog = window._tools['本台准备', original['id']]
    dialog.form.confirm.setChecked(True)
    dialog.form.start.click()
    pump(qapp, lambda: ('本台准备', original['id']) not in window._tools)
    pump(qapp, lambda: not window.runner.workers)
    assert window.task['parent_id'] == original['id']
    assert window.task['run_number'] == original['run_number'] + 1
    assert window.store.get_batch(original['id']).identity == batch.identity


def test_single_comparison_without_basis(qapp, tmp_path):
    from qt_engineering import AnalysisDialog
    dialog = AnalysisDialog()
    path = measurement_file(tmp_path, synthetic_batch())
    dialog.standard.set_value(path)
    dialog.measured.set_value(path)
    assert not dialog.solve_button.isEnabled()
    dialog.compare_button.click()
    pump(qapp, lambda: not dialog.runner.workers)
    assert dialog.validation.metrics.relative_rmse_percent == pytest.approx(0)
    assert dialog.validation.theoretical is None
    dialog.measured.set_value(tmp_path / 'missing.csv')
    dialog.compare_button.click()
    pump(qapp, lambda: not dialog.runner.workers)
    assert dialog.validation is None and dialog.compare_button.isEnabled()
    dialog.close()


def test_batch_comparison_shared_band_and_input_changes(qapp, tmp_path):
    from qt_batch_compare import BatchComparisonDialog
    dialog = BatchComparisonDialog()
    for name, start, scale, tilt in (('ref', 380, 1, 0), ('same', 400, 2, 0), ('changed', 390, 1, .2)):
        (tmp_path / (name + '.csv')).write_text('nm,Intensity\n' + '\n'.join(
            f'{x},{scale * (1 + tilt * (x - 400) / 300)}' for x in range(start, 781)), encoding='utf8')
    dialog.reference.set_value(tmp_path / 'ref.csv')
    dialog.add_paths([tmp_path / 'same.csv', tmp_path / 'changed.csv'])
    dialog.show()
    dialog.run.click()
    pump(qapp, lambda: not dialog.runner.workers)
    assert dialog.table.item(0, 2).text() == '100.00%'
    assert float(dialog.table.item(1, 2).text()[:-1]) < 100
    assert '400–780' in dialog.status.text()
    assert len(dialog.plot.canvas._series) == 3
    dialog.point.setValue(2)
    assert not dialog.table.item(0, 2).text()
    dialog.run.click()
    pump(qapp, lambda: not dialog.runner.workers)
    assert '公共波段' in dialog.status.text()
    dialog.close()


def fill(w, path):
    w.file.set_value(path)
    w.levels.set_values(w.batch.anchor_levels)


def test_predictions_never_fill_actuals_and_draft_survives_navigation(window, qapp):
    w = window
    assert w.levels.values() == ('',) * 5
    assert not w.save_button.isEnabled()
    assert not w.confirm_button.isEnabled()
    w.levels.edits[0].setText('0')
    w.file.set_value('unfinished.csv')
    w.load_group(2)
    assert w.levels.values() == ('',) * 5
    w.load_group(1)
    assert w.levels.values() == ('0', '', '', '', '')
    assert w.file.path.text() == 'unfinished.csv'
    assert w._dirty
    assert not w.confirm_button.isEnabled()
    assert not w.store.records(w.task['id'])


def test_save_then_separate_confirm_and_double_activation_does_not_skip(window, qapp, tmp_path):
    w = window
    w.levels.set_values(w.batch.anchor_levels)
    assert w.group_capture.property('primary')
    fill(w, measurement_file(tmp_path, w.batch))
    assert w.save_button.property('primary')
    w.save_measurement()
    pump(qapp, lambda: not w.runner.workers)
    assert len(w.store.records(w.task['id'], 1)) == 1
    assert not w.store.job(w.task['id'])['finals']
    assert w.kpi_overlap.text() == '100.00%'
    pump(qapp, lambda: w.confirm_button.isEnabled())
    assert w.confirm_button.property('primary') and not w.save_button.property('primary')
    w.confirm_next()
    assert w.group == 2
    assert not w.confirm_button.isEnabled()
    w.confirm_next()
    assert set(w.store.job(w.task['id'])['finals']) == {'1'}


def test_history_keeps_device_after_reload_and_clears_filtered_actions(window, qapp):
    w = window
    w.tabs.setCurrentWidget(w.history)
    page = w.history
    page.table.selectRow(0)
    identity = page.selected()
    w.store.create_task(dict(device='SECOND'))
    page.refresh()
    assert identity == w.task['id'] == page.selected()
    assert all(b.isEnabled() for b in page.record_actions)
    page.search.setText('SECOND')
    assert not any(b.isEnabled() for b in page.record_actions)
    pump(qapp, lambda: not page.debounce.isActive())
    assert len(page.model.rows) == 1 and page.selected() is None
    assert not any(b.isEnabled() for b in page.record_actions)


def test_publish_requires_selected_draft(window):
    from production_service import template_for
    template = window.store.save_template_draft('测试模板', template_for(window.batch))
    page = window.engineering
    window.tabs.setCurrentWidget(page)
    assert not page.publish_button.isEnabled()
    page.table.selectRow(0)
    assert page.publish_button.isEnabled()
    page.publish_button.click()
    assert window.store.templates()[0]['id'] == template
    assert not page.publish_button.isEnabled()


def test_import_eleven_in_production_then_retest(window, qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from production_group_import import prepare_groups
    w = window
    original = measurement_file(tmp_path, w.batch)
    directory = tmp_path / '旧报告'
    directory.mkdir()
    report = directory / '十一组实测档位.csv'
    header = '组,R实际,A实际,G实际,B实际,UV实际,实测源文件,设备编号\n'
    report.write_text(header + ''.join(f'{i},330,700,{500+i},145,0,mix.csv,旧台\n' for i in range(1,12)),
                      encoding='gb18030')
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(tmp_path))
    def run_import():
        w.group_import_menu.actions()[1].trigger()
        pump(qapp, lambda: not w.runner.workers)
    run_import()
    assert len(w.store.records(w.task['id'])) == 11
    w.load_group(4)
    assert w._displayed_actual == (700,330,504,145,0)
    assert w.refine_button.isEnabled() and w.file.value()[0] == str(original)
    run_import()
    assert len(w.store.records(w.task['id'])) == 11 and '跳过 11 组' in w.status.text()
    w.levels.set_values((700,330,505,145,0))
    w.save_button.click()
    pump(qapp, lambda: not w.runner.workers)
    assert w.store.latest_record(w.task['id'],4).actual_levels[2] == 505
    report.write_text(header + '1,330,700,500,145,0,mix.csv,旧台\n2,330,700,500,145,0,missing.csv,旧台\n',
                      encoding='utf-8-sig')
    with pytest.raises(ValueError, match='第2组'):
        prepare_groups(report,w.batch)


def test_import_raw_groups_preserves_pending_and_leaves_levels_blank(window, qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    w = window
    mix = measurement_file(tmp_path,w.batch)
    for name in ('第一组.csv', '第十一组.csv'):
        (tmp_path/name).write_bytes(mix.read_bytes())
    w.file.set_value('本组已有草稿.csv')
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: str(tmp_path))
    w.group_import_menu.actions()[1].trigger()
    pump(qapp, lambda: not w.runner.workers)
    assert not w.store.records(w.task['id'])
    assert w.group == 11 and w._dirty and w.levels.values() == ('',)*5
    assert w.file.value() == (str(tmp_path/'第十一组.csv'), '1')
    w.load_group(1)
    assert w.file.value()[0] == '本组已有草稿.csv'


def test_close_during_save_commits_before_exit(window, qapp, tmp_path, monkeypatch):
    w = window
    fill(w, measurement_file(tmp_path, w.batch))
    entered, release = threading.Event(), threading.Event()
    original = __import__('production_service').compare_measurement
    def delayed(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr('production_service.compare_measurement', delayed)
    w.save_measurement()
    pump(qapp, entered.is_set)
    w.close()
    assert w.isVisible()
    release.set()
    pump(qapp, lambda: not w.runner.workers)
    assert len(w.store.records(w.task['id'], 1)) == 1
    assert not w.isVisible()


def test_switch_device_protects_inputs_while_loading(window, qapp, monkeypatch):
    w = window
    w.levels.edits[0].setText('123')
    old_id = w.task['id']
    task2 = w.store.create_task(dict(device='TEST-002'))
    entered, release = threading.Event(), threading.Event()
    original = w.store.get_task
    def delayed(identity):
        if identity == task2['id']:
            entered.set()
            assert release.wait(5)
        return original(identity)
    monkeypatch.setattr(w.store, 'get_task', delayed)
    w.open_task(task2['id'])
    pump(qapp, entered.is_set)
    assert not w.tuning.isEnabled()
    assert not w.preparation.isEnabled()
    release.set()
    pump(qapp, lambda: not w.runner.workers)
    assert w.task['id'] == task2['id']
    assert w.preparation.levels.values() == ('',) * 5
    draft, pending = w.store.get_draft(old_id, 1)
    assert draft['actual'][0] == '123' and pending


def test_stale_measurement_after_group_switch_is_not_saved(window, qapp, tmp_path, monkeypatch):
    w = window
    fill(w, measurement_file(tmp_path, w.batch))
    entered, release = threading.Event(), threading.Event()
    original = __import__('production_service').compare_measurement
    def delayed(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr('production_service.compare_measurement', delayed)
    w.save_measurement()
    pump(qapp, entered.is_set)
    w.load_group(2)
    release.set()
    pump(qapp, lambda: not w.runner.workers)
    assert w.group == 2
    assert not w.store.records(w.task['id'])
    assert w.levels.values() == ('',) * 5


def test_missing_file_keeps_levels_and_draft(window, qapp):
    w = window
    fill(w, 'does-not-exist.csv')
    w.save_measurement()
    pump(qapp, lambda: not w.runner.workers)
    assert '失败' in w.status.text()
    assert w.levels.values() == tuple(map(str, w.batch.anchor_levels))
    assert w.store.get_draft(w.task['id'], 1)[1]
    assert not w.store.records(w.task['id'])


def test_single_suggestion_requires_fresh_measurement(window, tmp_path):
    w = window
    path = measurement_file(tmp_path, w.batch)
    w.levels.set_values(w.batch.anchor_levels)
    w.file.set_value(path, '2')
    suggestion = w.levels._suggestion_by_key['red']
    assert suggestion.text().isdecimal() and suggestion.text() != w.levels._edit_by_key['red'].text()
    QTest.mouseClick(suggestion, Qt.MouseButton.LeftButton)
    assert w.file.value() == ('', '') and not w.save_button.isEnabled()
    w.save_measurement()
    assert not w.store.records(w.task['id'])
    w.file.set_value(path, '2')
    QTest.mouseClick(suggestion, Qt.MouseButton.LeftButton)
    assert w.file.value() == (str(path), '2') and w.save_button.isEnabled()


def test_capture_mode_is_immediately_visible(window):
    for usb in (False, True):
        window.ohsp.modes.actions()[0 if usb else 1].trigger()
        mode = 'USB' if usb else 'OHSP'
        assert mode in window.hardware_chip.text() and mode in window.ohsp.capture.text()


def test_narrow_window_keeps_actions_and_chart_band(window, qapp):
    w = window
    w.load_group(w.batch.anchor_group)
    w.resize(760, 550)
    qapp.processEvents()
    assert not w.group_table.isVisible()
    for widget in (w.save_button, w.confirm_button, w.group_combo, w.previous_button,
                   w.round_operations, w.complete_button):
        assert widget.isVisible()
        rectangle = widget.rect()
        assert w.rect().contains(widget.mapTo(w, rectangle.topLeft()))
        assert w.rect().contains(widget.mapTo(w, rectangle.bottomRight()))
    assert w.plot.canvas.axis.get_xlim() == (390., 700.)
    assert not next(a for a in w.plot.visibility.menu().actions() if a.text() == '预测谱形').isChecked()
    assert not w.plot.canvas.theory.get_visible()
    assert w.group_title.width() >= w.group_title.sizeHint().width()
    assert w.group_import_menu.menuAction() in w.round_operations.menu().actions()
    assert w.configure_groups_action in w.round_operations.menu().actions()
    w.previous_button.click()
    assert w._tools['本台准备', w.task['id']].isVisible()


def test_consistency_uses_saved_groups_and_jumps_to_selected(window, qapp, tmp_path):
    w = window
    w.consistency_button.click()
    pump(qapp, lambda: not w.runner.workers)
    dialog = w._tools['各路峰高']
    assert dialog.isVisible() and QApplication.activeModalWidget() is None
    assert dialog.standard[0].spectrum is w.batch.standard
    assert dialog.table.rowCount() == 11
    assert dialog.table.item(0, 0).text() == '— · 待判定'
    assert float(dialog.table.item(2, 0).text().split()[0]) == pytest.approx(dialog.mixes[3][0].height)
    assert '峰高差 +0' in dialog.detail.text()
    dialog.mode.setCurrentIndex(1)
    assert float(dialog.table.item(2, 1).text().split()[0]) == pytest.approx(718 / 4095)
    dialog.table.setCurrentCell(10, 1)
    assert dialog.selected_group == 11 and 'A 4095' in dialog.detail.text()
    layers = dialog.plot.canvas.layers
    assert ('series', '标准', 0) in layers
    assert tuple(layers['series', '实测峰高', 0].get_ydata()) == (1., 1.)
    assert dialog.table.item(10, 1).text().endswith('不合格') or dialog.standard[1].height is None
    dialog.open_group.click()
    assert w.group == 11 and not w.store.records(w.task['id'])
    assert dialog.isVisible()
    w.consistency_button.click()
    assert w._tools['各路峰高'] is dialog
    dialog.mode.setCurrentIndex(0)
    dialog.table.setCurrentCell(0, 2)
    w.group_combo.setCurrentIndex(w.group_combo.findData(1))
    w.levels.set_values(w.batch.anchor_levels)
    w.file.set_value(str(measurement_file(tmp_path, w.batch)))
    QTest.mouseClick(w.save_button, Qt.MouseButton.LeftButton)
    pump(qapp, lambda: not w.runner.workers)
    assert w.store.latest_record(w.task['id'], 1).actual_levels == w.batch.anchor_levels
    assert dialog.selected_group == 1
    assert dialog.table.currentColumn() == 2
    assert not dialog.numeric_only.isVisible()
    for role, main in [('实测', w.plot.canvas.measured), ('标准', w.plot.canvas.reference)]:
        line = dialog.plot.canvas.layers['series', role, 0]
        assert tuple(line.get_xdata()) == tuple(main.get_xdata())
        assert tuple(line.get_ydata()) == tuple(main.get_ydata())
    assert dialog.table.item(0, 2).text().endswith(' · 合格')
    assert float(dialog.table.item(0, 2).text().split()[0]) == pytest.approx(dialog.mixes[3][2].height)
    w.open_task(w.task['id'])
    assert '各路峰高' not in w._tools


def test_engineering_windows_stay_editable_and_busy_child_finishes_before_exit(window, qapp):
    w = window
    w.single_analysis()
    analysis = w._tools['单组分析']
    analysis.standard.set_value('retained.csv')
    w.batch_analysis()
    w.green_tuning()
    w.show_calibration()
    w.single_analysis()
    assert len(w._tools) == 4 and analysis.standard.value()[0] == 'retained.csv'
    assert all(tool.isVisible() and not tool.isModal() for tool in w._tools.values())
    assert QApplication.activeModalWidget() is None
    w.group_combo.setCurrentIndex(w.group_combo.findData(4))
    assert w.group == 4
    w._tools['批次对比'].close()
    assert '批次对比' not in w._tools
    gate = threading.Event()
    analysis.runner.submit('测试等待', lambda: gate.wait(5))
    try:
        w.close()
        assert w.isVisible() and w._close_pending
    finally:
        gate.set()
    pump(qapp, lambda: not w.isVisible())
    assert not w._tools


def test_peak_preview_rereads_current_csv_and_never_commits_it(window, qapp, tmp_path):
    w = window
    w.load_group(1)
    w.show_consistency()
    pump(qapp, lambda: not w.runner.workers)
    dialog = w._tools['各路峰高']
    header = dialog.table.verticalHeader()
    assert header.sectionSize(0) >= header.fontMetrics().height() + 4
    path = measurement_file(tmp_path, w.batch)
    w.file.set_value(str(path))
    dialog.refresh.click()
    pump(qapp, lambda: not w.runner.workers)
    assert dialog.selected_group == dialog.preview_group == 1
    assert dialog.source_note.isVisible() and '未保存' in dialog.source_note.text()
    assert dialog.table.item(0, 2).text().endswith(' · 合格')
    lines = path.read_text().splitlines()
    for i in range(1, len(lines)):
        x, y = lines[i].split(',')
        if 500 < float(x) < 565:
            lines[i] = f'{x},{float(y)*1.2}'
    path.write_text('\n'.join(lines))
    dialog.refresh.click()
    pump(qapp, lambda: not w.runner.workers)
    assert dialog.table.item(0, 2).text().endswith(' · 不合格')
    assert not w.store.records(w.task['id'])
    w.file.set_value(str(tmp_path / 'missing.csv'))
    assert dialog.preview_group is None
    dialog.refresh.click()
    pump(qapp, lambda: not w.runner.workers)
    assert '刷新失败' in dialog.source_note.text()
    assert dialog.table.item(0, 2).text() == '— · 待判定'



def test_actuals_are_restored_on_reopen_and_completed_tasks_readonly(window, qapp):
    w = window
    w.load_group(3)
    pump(qapp, lambda: w.confirm_button.isEnabled())
    w.confirm_next()
    identity = w.task['id']
    for group in w.batch.groups:
        if group.number == 3:
            continue
        record = gt.record_measurement(api, w.batch, group.number, w.batch.anchor_measured,
                                       w.batch.anchor_levels, use_saved_reference=True)
        w.store.commit_measurement(identity, record, w.store.get_task(identity)['revision'],
                                    dict(path='', column='', actual=list(map(str, w.batch.anchor_levels))))
        w.store.confirm(identity, group.number, w.store.get_task(identity)['revision'])
    w.refresh_groups()
    w.load_group(w.group)
    w.resize(760, 550)
    qapp.processEvents()
    assert w.complete_button.isVisible() and w.complete_button.isEnabled()
    QTest.mouseClick(w.complete_button, Qt.MouseButton.LeftButton)
    assert w.store.get_task(identity)['status'] == '已完成'
    w.open_task(identity)
    pump(qapp, lambda: not w.runner.workers)
    assert w.task['status'] == '已完成'
    assert not w.save_button.isEnabled()
    assert not w.confirm_button.isEnabled()
    assert not w.levels.isEnabled()


def test_discard_draft_recovers_saved_actuals_without_new_measurement(window, qapp):
    w = window
    w.load_group(3)
    actual = tuple(map(str, w.batch.anchor_levels))
    w.levels.edits[0].setText('0')
    assert w._dirty
    w.discard_draft()
    assert w.levels.values() == actual
    assert not w._dirty
    assert not w.store.records(w.task['id'], 3)
    assert not w.store.get_draft(w.task['id'], 3)[1]


def test_import_cancel_handle_remains_active_after_preview(window, qapp, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    import production_migration
    w = window
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a, **k: ('synthetic.json', ''))
    monkeypatch.setattr(production_migration, 'preview_record',
                        lambda *a: dict(summary={}, conflicts=[]))
    def commit(store, preview, cancel):
        entered.set()
        assert release.wait(5)
        assert cancel()
        raise production_migration.ImportCancelled('已取消')
    monkeypatch.setattr(production_migration, 'import_preview', commit)
    w.import_records()
    pump(qapp, entered.is_set)
    assert w.cancel_import.isVisible()
    assert w._import_cancel is not None
    w.cancel_import_job()
    release.set()
    pump(qapp, lambda: not w.runner.workers)
    assert w._import_cancel is None
    assert not w.cancel_import.isVisible()


def test_failed_preparation_autosave_still_blocks_close_until_retry(window, qapp, monkeypatch):
    w = window
    task = w.store.create_task(dict(device='PREP-FAIL'))
    w.open_task(task['id'])
    pump(qapp, lambda: not w.runner.workers)
    w.preparation.anchor_file.path.setText('unsaved.csv')
    original = w.store.save_preparation
    calls = []
    def fail(*args):
        calls.append(args)
        raise OSError('disk unavailable')
    monkeypatch.setattr(w.store, 'save_preparation', fail)
    assert not w.persist_preparation()
    assert w._preparation_dirty
    assert not w.flush()
    assert len(calls) == 2
    w.close()
    assert w.isVisible()
    monkeypatch.setattr(w.store, 'save_preparation', original)
    assert w.flush()
    assert not w._preparation_dirty
    assert w.store.get_task(task['id'])['preparation']['anchor'][0] == 'unsaved.csv'


def test_external_measurement_cannot_confirm_without_viewing_it(window, qapp):
    w = window
    w.load_group(3)
    pump(qapp, lambda: w.confirm_button.isEnabled())
    unseen = gt.record_measurement(api, w.batch, 3, w.batch.anchor_measured, (100, 200, 300, 400, 500),
                                   use_saved_reference=True)
    w.store.commit_measurement(w.task['id'], unseen, w.task['revision'],
                              dict(path='', column='', actual=['100', '200', '300', '400', '500']))
    w.confirm_next()
    assert not w.store.job(w.task['id'])['finals']
    assert '改变' in w.status.text() or '更新' in w.status.text()


def test_close_defers_until_result_callback_and_modal_decision_finish(window, qapp):
    w = window
    callbacks = []
    def apply(value):
        assert w._callback_depth == 1
        w.close()
        assert w.isVisible()
        # A nested modal event loop can deliver another completed callback.
        w._callbacks['nested'] = (lambda value: callbacks.append('nested'), None)
        w._task_finished('nested', None, None)
        qapp.processEvents()
        assert w.isVisible()
        callbacks.append('outer')
    w._callbacks['outer'] = (apply, None)
    w._task_finished('outer', None, None)
    assert callbacks == ['nested', 'outer']
    qapp.processEvents()
    assert not w.isVisible()


def test_fill_prediction_is_explicit_draft_clears_old_file_and_survives_reopen(window, qapp):
    from custom_groups import get_group
    w = window
    w.file.set_value('old-measurement.csv', '2')
    w.load_group(3)
    original = tuple(map(str, w.batch.anchor_levels))
    pump(qapp, lambda: w.confirm_button.isEnabled())
    w.store.confirm(w.task['id'], 3, w.task['revision'], expected_token='anchor')
    w.refresh_groups()
    w.load_group(3)
    expected = tuple(str(c.suggested) for c in get_group(w.batch, 3).channels)
    QTest.mouseClick(w.levels.fill_suggestions, Qt.MouseButton.LeftButton)
    assert w.levels.values() == expected
    assert w.file.value() == ('', '')
    assert w._dirty
    assert not w.save_button.isEnabled() and not w.confirm_button.isEnabled()
    assert '已保存实际' in w.saved_actual.text()
    assert w.group_model.rows[2]['status'] == '输入未保存'
    assert not w.store.records(w.task['id'])
    assert tuple(map(str, w.batch.anchor_levels)) == original
    identity = w.task['id']
    w.open_task(identity)
    pump(qapp, lambda: not w.runner.workers)
    assert w.group == 3 and w._dirty
    assert w.levels.values() == expected
    assert w.file.value() == ('', '')
    assert w.store.summaries(identity)[2]['status'] == '输入未保存'


def test_invalid_or_stale_prediction_does_not_partially_fill(window):
    w = window
    w.levels.set_values((1, 2, 3, 4, 5))
    w.file.set_value('current.csv', '1')
    before = w.current_values()
    assert not w.apply_prediction((0, 4096, 12, 13, 14))
    assert w.current_values() == before
    context = w.context_key()
    w.load_group(2)
    assert not w.apply_prediction((10, 11, 12, 13, 14), context=context)
    assert w.levels.values() == ('',) * 5
    assert w.apply_prediction((0, 4095, 12, 13, 14))
    assert w.levels.values() == ('0', '4095', '12', '13', '14')


def test_no_prediction_button_for_incomplete_group_or_readonly_task(window, qapp):
    w = window
    group = w.batch.groups[0]
    bad = replace(group, channels=tuple(replace(c, suggested=None) for c in group.channels))
    w.batch = replace(w.batch, groups=(bad, *w.batch.groups[1:]))
    w.load_group(1)
    assert not w.levels.fill_suggestions.isEnabled()
    w.fill_prediction()
    assert w.levels.values() == ('',) * 5
    w.task['status'] = '已完成'
    w.refresh_actions()
    assert not w.apply_prediction((1, 2, 3, 4, 5))
    assert not w.levels.fill_suggestions.isEnabled()
    w.task['status'] = '调测中'


def test_saved_peak_guides_and_green_only_retest(window, qapp, tmp_path):
    import numpy as np
    from test_green_peak_tuning import make_mix
    w = window
    x, g, a, red = make_mix()
    first, second = tmp_path/'first.csv', tmp_path/'second.csv'
    for path, ratio in ((first, .8), (second, .95)):
        np.savetxt(path, np.stack((x, ratio*g+a+red+.01)).T, delimiter=',')
    fill(w, first)
    w.save_button.click()
    pump(qapp, lambda: not w.runner.workers)
    canvas = w.plot.canvas
    measured_x, measured_y = canvas.measured.get_data()
    for guide, nm in zip(canvas._peak_guides, (602, 540), strict=True):
        assert guide.get_ydata() == pytest.approx([np.interp(nm, measured_x, measured_y)] * 2)
    assert w.green_button.isEnabled()
    assert w.tolerance.value() == 0
    w.tolerance.setValue(25)
    assert '容差内' in w.metrics.text() and not w.green_button.isEnabled()
    w.tolerance.setValue(0)
    assert w.green_button.isEnabled() and not w._dirty
    actions = w.plot.visibility.menu().actions()
    next(a for a in actions if a.text().startswith('橙峰')).trigger()
    assert not canvas._peak_guides[0].get_visible() and canvas._peak_guides[1].get_visible()
    actual = w._displayed_actual
    w.green_button.click()
    trial = tuple(map(int, w.levels.values()))
    assert trial[2] > actual[2] and trial[:2] + trial[3:] == actual[:2] + actual[3:]
    assert w._dirty and w.file.value() == ('', '') and not w.refine_button.isEnabled()
    w.file.set_value(str(second))
    w.save_button.click()
    pump(qapp, lambda: not w.runner.workers)
    assert w.store.latest_record(w.task['id'], 1).actual_levels == trial
    assert w.refine_button.isEnabled() and '按两次实测估算' in w.metrics.text()
    w.load_group(2)
    assert not canvas._peak_guides and not w.green_button.isEnabled()


@pytest.mark.parametrize('choice,fixed', [(0, True), (1, False), (2, True)])
def test_small_step_advice_can_be_filled_from_anchor_without_reading_all_history(window, qapp, monkeypatch, choice, fixed):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QDialog, QPushButton
    w = window
    w.load_group(3)
    monkeypatch.setattr(w.store, 'records', lambda *a: pytest.fail('full history decoded'))
    received = []
    def refine(batch, group, record, *, fixed_orange, fixed_green):
        received.append((record.actual_levels, fixed_orange, fixed_green))
        return SimpleNamespace(actual_levels=record.actual_levels,
                               improved=True, suggested_levels=(record.actual_levels[0] if fixed_orange else 700,
                                                               330, record.actual_levels[2] if fixed_green else 530, 145, 36),
                               before=batch.anchor_comparison, after=batch.anchor_comparison, notes=())
    monkeypatch.setattr('production_service.refinement', refine)
    w.refine_button.menu().actions()[choice].trigger()
    pump(qapp, lambda: not w.runner.workers)
    dialog = w._tools['小步调优']
    assert dialog.isVisible() and QApplication.activeModalWidget() is None
    apply = next(b for b in dialog.findChildren(QPushButton) if b.text() == '填入建议档位')
    apply.click()
    assert received == [(w.batch.anchor_levels, fixed, choice == 2)]
    assert w.levels.values() == (str(w.batch.anchor_levels[0]) if fixed else '700', '330',
                                 str(w.batch.anchor_levels[2]) if choice == 2 else '530', '145', '36')
    assert w._dirty and w.file.value() == ('', '')


def test_navigation_writes_are_coalesced_and_flushed_on_exit(window, qapp, monkeypatch):
    w = window
    calls = []
    original = w.store.select_group
    def tracked(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(w.store, 'select_group', tracked)
    for group in (2, 4, 5, 6, 7):
        w.load_group(group)
    assert calls == []
    pump(qapp, lambda: bool(calls))
    assert calls == [(w.task['id'], 7)]
    w.load_group(9)
    assert w.flush()
    assert calls[-1] == (w.task['id'], 9)
    assert w.store.get_task(w.task['id'])['selected_group'] == 9


def scroll_event(canvas, *, step=1, key=None):
    from types import SimpleNamespace
    xlim, ylim = canvas.axis.get_xlim(), canvas.axis.get_ylim()
    return SimpleNamespace(inaxes=canvas.axis, xdata=sum(xlim)/2, ydata=sum(ylim)/2,
                           key=key, step=step, button='up' if step > 0 else 'down')


def mouse_event(canvas, x, y, **kwargs):
    from types import SimpleNamespace
    dx, dy = canvas.axis.transData.inverted().transform((x, y))
    return SimpleNamespace(inaxes=canvas.axis, x=x, y=y, xdata=dx, ydata=dy,
                           button=1, dblclick=False, key=None, **kwargs)


def test_plot_zoom_axes_history_and_pan_restore_without_changing_scores(window, qapp):
    import numpy as np
    w = window
    w.load_group(3)
    canvas = w.plot.canvas
    canvas.draw()
    before = canvas._view()
    metrics = w.metrics.text()
    reference = canvas.reference.get_ydata().copy()
    canvas._scroll(scroll_event(canvas, key='shift'))
    assert canvas.axis.get_ylim() == before[1]
    assert canvas.axis.get_xlim()[1]-canvas.axis.get_xlim()[0] < 310
    canvas._flush_wheel()
    x_only = canvas._view()
    bar = w.plot.color_bar
    low, high = x_only[0]
    wave = low + .25 * (high - low)
    bar.set_wavelength(wave)
    assert bar._cursor_fraction == pytest.approx(.25)
    canvas._scroll(scroll_event(canvas, key='control'))
    assert canvas.axis.get_xlim() == x_only[0]
    assert canvas.axis.get_ylim() != x_only[1]
    canvas._flush_wheel()
    canvas.navigate(-1)
    np.testing.assert_allclose(canvas._view(), x_only)
    canvas.navigate(1)
    zoomed = canvas._view()
    center = canvas.axis.bbox.get_points().mean(axis=0)
    canvas._press(mouse_event(canvas, *center))
    canvas._move(mouse_event(canvas, center[0]+15, center[1]+12))
    assert canvas.axis.get_xlim() != zoomed[0] and canvas.axis.get_ylim() != zoomed[1]
    np.testing.assert_allclose(bar._view, canvas.axis.get_xlim())
    canvas._release(mouse_event(canvas, center[0]+15, center[1]+12))
    canvas.navigate(-1)
    np.testing.assert_allclose(canvas._view(), zoomed)
    np.testing.assert_allclose(bar._view, zoomed[0])
    canvas.reset()
    np.testing.assert_allclose(canvas._view(), before)
    np.testing.assert_allclose(bar._view, before[0])
    assert w.metrics.text() == metrics
    np.testing.assert_array_equal(canvas.reference.get_ydata(), reference)


def test_plot_box_zoom_lock_toggle_and_legend_reuse(window, qapp):
    w = window
    w.load_group(3)
    canvas = w.plot.canvas
    canvas.draw()
    w.plot.mode.setCurrentIndex(1)
    assert '拖框放大' in w.plot.position.text()
    p1 = canvas.axis.transData.transform((450, .1))
    p2 = canvas.axis.transData.transform((600, .2))
    canvas._press(mouse_event(canvas, *p1))
    canvas._move(mouse_event(canvas, *p2))
    canvas._release(mouse_event(canvas, *p2))
    assert canvas.axis.get_xlim() == pytest.approx((450, 600))
    assert canvas.axis.get_ylim() == pytest.approx((.1, .2))
    view = canvas._view()
    next(a for a in w.plot.visibility.menu().actions() if a.text() == '预测谱形').trigger()
    next(a for a in w.plot.visibility.menu().actions() if a.text() == '标准谱形').trigger()
    assert not canvas.reference.get_visible()
    assert canvas._view() == view
    w.plot.lock.setChecked(True)
    w.load_group(1)
    assert canvas._view() == view
    legend = canvas.legend
    w.load_group(2)
    assert canvas.legend is legend
    assert canvas.theory.get_visible()
    next(a for a in w.plot.visibility.menu().actions() if a.text() == '预测谱形').trigger()
    assert not canvas.theory.get_visible()
    assert not canvas.reference.get_visible()
    next(a for a in w.plot.visibility.menu().actions() if a.text() == '标准谱形').trigger()
    assert canvas._view() == view
    canvas.fit_y()
    assert canvas.axis.get_xlim() == view[0]
    assert canvas.axis.get_ylim() != view[1]
    w.plot.lock.setChecked(False)
    w.load_group(4)
    assert canvas.axis.get_xlim() == (390, 700)


def test_wheel_burst_coalesces_raster_and_final_view_is_drawn(window, qapp):
    canvas = window.plot.canvas
    canvas.draw()
    draws = []
    canvas.mpl_connect('draw_event', lambda _: draws.append(canvas._view()))
    for i in range(120):
        canvas._scroll(scroll_event(canvas, step=1 if i % 2 == 0 else -1))
    assert draws == []
    expected = canvas._view()
    pump(qapp, lambda: bool(draws))
    assert draws[-1] == expected
    assert len(draws) < 5


def test_unmeasured_prediction_uses_its_aligned_reference_and_labels_fit(window, qapp):
    import numpy as np
    from custom_groups import get_group
    w = window
    group = get_group(w.batch, 1)
    w.batch = replace(w.batch, standard=replace(w.batch.standard,
                                               intensities=w.batch.standard.intensities*100))
    w.load_group(1)
    np.testing.assert_array_equal(w.plot.canvas.reference.get_ydata(), group.shape_comparison.reference)
    w.resize(760, 550)
    qapp.processEvents()
    canvas = w.plot.canvas
    canvas.draw()
    box = canvas.axis.xaxis.label.get_window_extent(canvas.get_renderer())
    assert box.y0 >= 0
    assert canvas.figure.bbox.contains(box.x0, box.y0)
    w.plot.focus.setChecked(True)
    assert not w.group_table.isVisible()
    assert not w.levels.isVisible()
    w.resize(1300, 820)
    qapp.processEvents()
    assert not w.group_table.isVisible()
    w.plot.focus.setChecked(False)
    assert w.group_table.isVisible()


def test_calibration_view_reuses_lines_and_supports_navigation(window, qapp):
    from qt_engineering import CalibrationDialog
    dialog = CalibrationDialog(window.batch, window)
    dialog.show()
    qapp.processEvents()
    canvas = dialog.canvas
    canvas.draw()
    assert sum(bool(len(line.get_xdata())) for line in canvas.axis.lines) == 5
    first_lines = tuple(canvas._series)
    dialog.selector.setCurrentIndex(1)
    assert tuple(canvas._series) == first_lines
    canvas._scroll(scroll_event(canvas))
    canvas._flush_wheel()
    assert canvas.axis.get_xlim()[1]-canvas.axis.get_xlim()[0] < 310
    dialog.plot.lock.setChecked(True)
    view = canvas._view()
    dialog.mode.setCurrentIndex(1)
    assert canvas._view() == view
    assert sum(bool(len(line.get_xdata())) for line in canvas.axis.lines) == 11
    assert len(canvas._series) == 11
    dialog.reset()
    assert canvas.axis.get_xlim() == (390, 700)
    dialog.close()


def test_open_file_shortcut_respects_current_page_and_readonly_state(window, monkeypatch):
    w = window
    calls = []
    monkeypatch.setattr(w.file, 'choose', lambda: calls.append(True))
    w.tabs.setCurrentIndex(1)
    w.choose_measurement()
    assert not calls
    w.tabs.setCurrentIndex(0)
    w.choose_measurement()
    assert len(calls) == 1
    w.task['status'] = '已完成'
    w.refresh_actions()
    w.choose_measurement()
    assert len(calls) == 1
    w.task['status'] = '调测中'


@pytest.mark.parametrize('count', (3, 11, 128))
def test_popup_first_and_last_rows_are_fully_visible_and_clickable(qapp, count):
    from PySide6.QtWidgets import QWidget, QVBoxLayout
    from qt_components import ComboBox
    host = QWidget()
    layout = QVBoxLayout(host)
    combo = ComboBox()
    layout.addWidget(combo)
    for index in range(count):
        combo.addItem(f'第{index+1}组 · 输入未保存', index)
    combo.setCurrentIndex(count//2)
    host.show()
    qapp.processEvents()
    try:
        combo.showPopup()
        pump(qapp, lambda: combo.view().isVisible())
        view = combo.view()
        for row in (0, count-1):
            index = combo.model().index(row, 0)
            view.scrollTo(index)
            qapp.processEvents()
            rectangle = view.visualRect(index)
            assert view.viewport().rect().contains(rectangle)
            assert rectangle.height() >= combo.fontMetrics().height()+12
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=rectangle.center())
        assert combo.currentData() == count-1
        assert not view.isVisible()
        # Keyboard navigation remains available after eliminating accidental wheel changes.
        combo.setFocus()
        QTest.keyClick(combo, Qt.Key.Key_Up)
        assert combo.currentData() == count-2
    finally:
        combo.hidePopup()
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_plot_choice_buttons_switch_without_popup_and_preserve_selected_state(window, qapp):
    w = window
    canvas = w.plot.canvas
    canvas.draw()
    for index in (1, 2, 0):
        control = w.plot.axes._group.button(index)
        QTest.mouseClick(control, Qt.MouseButton.LeftButton)
        assert control.isChecked()
        assert canvas.zoom_axis == ('both', 'x', 'y')[index]
        assert sum(b.isChecked() for b in w.plot.axes._group.buttons()) == 1
        assert QApplication.activePopupWidget() is None
    QTest.mouseClick(w.plot.mode._group.button(1), Qt.MouseButton.LeftButton)
    assert canvas.navigation_mode == 'box'
    assert QApplication.activePopupWidget() is None


def test_plot_toolbar_wraps_control_groups_without_occluding_chart(qapp):
    from qt_plot import SpectrumPlot
    from PySide6.QtWidgets import QPushButton
    plot = SpectrumPlot()
    plot.resize(440, 520)
    plot.show()
    qapp.processEvents()
    try:
        controls = plot.tools.findChildren(QPushButton)
        rectangles = []
        for control in controls:
            rectangle = control.rect().translated(control.mapTo(plot, control.rect().topLeft()))
            assert plot.rect().contains(rectangle)
            assert rectangle.bottom() < plot.canvas.y()
            assert control.width() >= control.minimumSizeHint().width()
            for previous in rectangles:
                assert not rectangle.intersects(previous)
            rectangles.append(rectangle)
        assert plot.back.mapTo(plot.tools, plot.back.rect().topLeft()).y() > 0
        assert plot.tools.height() >= 2*plot.back.height()
    finally:
        plot.close()
        plot.deleteLater()
        qapp.processEvents()


def test_combo_mouse_wheel_does_not_silently_change_group(window, qapp):
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent
    combo = window.group_combo
    original = window.group
    position = combo.rect().center()
    event = QWheelEvent(QPointF(position), QPointF(combo.mapToGlobal(position)),
                        QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(combo, event)
    assert window.group == original
    assert not event.isAccepted()


def test_window_size_restore_keeps_buttons_inside_screen(window, qapp):
    from qt_components import fit_window
    w = window
    fit_window(w, 5000, 4000)
    qapp.processEvents()
    assert w.screen().availableGeometry().contains(w.frameGeometry())
    for control in (w.save_button, w.confirm_button, w.complete_button):
        assert w.screen().availableGeometry().contains(
            control.mapToGlobal(control.rect().bottomRight()))


def test_theme_switch_updates_canvas_and_persists(window, qapp):
    from qt_components import theme_tokens
    w = window
    assert w.store.preference('theme', 'light') == 'light'
    w.engineering.theme_choice.setCurrentIndex(w.engineering.theme_choice.findData('dark'))
    qapp.processEvents()
    assert w.store.preference('theme') == 'dark'
    assert w.plot.canvas.figure.get_facecolor()[:3] != (1.0, 1.0, 1.0)
    w.single_analysis()
    child = w._tools['单组分析'].plot.canvas.figure
    assert child.get_facecolor() == w.plot.canvas.figure.get_facecolor()
    w.engineering.theme_choice.setCurrentIndex(w.engineering.theme_choice.findData('light'))
    qapp.processEvents()
    assert w.store.preference('theme') == 'light'
    assert child.get_facecolor() == w.plot.canvas.figure.get_facecolor()
    assert theme_tokens('light')['plot_bg'] == '#FFFFFF'
