"""Packaged Qt/core/store smoke check; exclusively temporary synthetic records."""
from pathlib import Path
import time


def synthetic_batch():
    import numpy as np
    import spectral_core as api
    import group_transfer as gt
    from calibration_groups import GROUP_CHANNELS
    wave = np.arange(380., 781.)
    centers = {'orange': 600, 'red': 645, 'green': 535, 'blue': 455, 'violet': 405}
    curves = {}
    for key, alias, _, levels in GROUP_CHANNELS:
        profile = np.exp(-.5 * ((wave - centers[key]) / 19.) ** 2)
        spectra = tuple(api.Spectrum(wave, profile * level / max(levels), f'{alias}-{level}', 'W/nm')
                        for level in levels)
        curves[key] = api.CalibrationCurve(
            tuple((level, float(max(s.intensities))) for level, s in zip(levels, spectra)),
            None, levels, '自检合成数据', 'W/nm', spectra=spectra)
    actual = tuple(levels[2] for _, _, _, levels in GROUP_CHANNELS)
    anchor = gt.model_spectrum(api, curves, actual)
    return gt.predict_groups(api, curves, anchor, anchor, actual,
                             mode=gt.MATLAB_MODE, confirmed=True)


def run(app, folder):
    assert not app.windowIcon().pixmap(32, 32).isNull(), '生产图标未加载'
    from PySide6.QtGui import QIcon
    for name in ('step-up.svg', 'step-down.svg'):
        arrow = QIcon(str(Path(__file__).parent / 'data' / 'icons' / name)).pixmap(12, 8)
        assert not arrow.isNull(), f'控件箭头未加载：{name}'
    import sys
    import spectral_core as api
    from production_store import ProductionStore
    import group_transfer as gt
    from group_measurement_report import export_group_measurement_report
    from qt_workbench import ProductionWindow
    from qt_light_control import LightControl
    from production_light import read_table, level_frame
    assert level_frame(read_table(), (718, 338, 543, 151, 37)).hex() == 'fe01134e29ef1f3c0aa902a655ef0d0a'
    store = ProductionStore(Path(folder) / 'selfcheck.sqlite3')
    task = store.create_task(dict(device='SELF-CHECK'))
    batch = synthetic_batch()
    import group_optimization as optimization
    optimized = optimization.predict_optimized(
        api, dict(batch.curves), batch.standard, batch.anchor_measured, batch.anchor_levels,
        method=optimization.FIXED_A, confirmed=True)
    assert len(optimized.groups) == 11
    assert optimized.groups[-1].channels[0].suggested == 4095
    assert optimized.anchor_levels == batch.anchor_levels
    store.attach_batch(task['id'], batch, task['revision'])
    task = store.get_task(task['id'])
    record = gt.record_measurement(api, batch, 1, batch.anchor_measured, batch.anchor_levels,
                                   use_saved_reference=True)
    store.commit_measurement(task['id'], record, task['revision'],
                             dict(path='', column='', actual=list(map(str, batch.anchor_levels))))
    store.confirm(task['id'], 1, store.get_task(task['id'])['revision'])
    window = ProductionWindow(store)
    import runtime_support
    assert window.windowTitle().endswith(runtime_support.build_information()['app_version']), '窗口与构建版本不一致'
    window.resize(1100, 740)
    window.show()
    window.open_task(task['id'])
    deadline = time.monotonic() + 20
    while window.runner.workers and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    app.processEvents()
    if window.runner.workers or window.batch is None:
        raise RuntimeError('Qt设备读取自检失败：' + window.status.text())
    window.load_group(1)
    assert window.kpi_overlap.text() == '100.00%'
    assert window.levels.values() == tuple(map(str, batch.anchor_levels))
    window.levels.fill_suggestions.click()
    assert window._dirty and window.file.value() == ('', '')
    assert not window.confirm_button.isEnabled()
    assert len(store.records(task['id'])) == 1
    from types import SimpleNamespace
    canvas = window.plot.canvas
    canvas.draw()
    canvas._scroll(SimpleNamespace(inaxes=canvas.axis, xdata=550., ydata=.1,
                                   key=None, step=1, button='up'))
    assert canvas.axis.get_xlim()[1] - canvas.axis.get_xlim()[0] < 310
    canvas.reset()
    assert canvas.axis.get_xlim() == (390., 700.)
    window.plot.axes._group.button(1).click()
    assert canvas.zoom_axis == 'x'
    window.plot.axes._group.button(0).click()
    combo = window.group_combo
    combo.showPopup()
    deadline = time.monotonic()+3
    while not combo.view().isVisible() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert combo.view().isVisible(), '分组列表未展开'
    last = combo.model().index(combo.count()-1, 0)
    combo.view().scrollTo(last)
    app.processEvents()
    assert combo.view().viewport().rect().contains(combo.view().visualRect(last)), '分组末项显示不全'
    combo.hidePopup()
    canvas.draw()
    window.grab().save(str(Path(folder) / 'selfcheck.png'))
    output = export_group_measurement_report(
        folder, api, batch, (record,), job=store.job(task['id']), preserve_saved=True)
    assert tuple(output.glob('*.pdf'))
    from production_service import export_report
    spawned = export_report(folder, batch, (record,), store.job(task['id']))
    assert tuple(spawned.glob('*.pdf'))
    backup = store.backup(Path(folder) / 'backup.sqlite3')
    assert ProductionStore(backup).get_task(task['id'])['device'] == 'SELF-CHECK'
    assert not any(name == 'tkinter' or name.startswith('matplotlib.backends.backend_tk') for name in sys.modules)
    window.close()
    app.processEvents()
