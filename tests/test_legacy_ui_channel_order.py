"""Legacy Tk views keep each displayed channel attached to its source or saved level."""
import numpy as np

from test_group_transfer import setup_ui
from test_workbench_ui import workbench


def test_engineering_source_legend_matches_source_data_and_theme(workbench):
    app = workbench
    keys = ('red', 'orange', 'green', 'blue', 'violet')
    for theme in ('light', 'dark'):
        if app.theme != theme:
            app._toggle_theme(persist=False)
        legend = app.ax_sources.get_legend()
        assert [text.get_text().split()[0] for text in legend.get_texts()] == [
            'LED1', 'LED2', 'LED3', 'LED4', 'LED5']
        for key, line, handle in zip(keys, app.ax_sources.lines, legend.get_lines()):
            np.testing.assert_array_equal(line.get_ydata(), app.source_spectra[key].intensities)
            assert handle.get_color() == line.get_color() == app.channel_colors[theme][key]


def test_transfer_displays_measured_and_suggested_levels_by_channel(workbench, tmp_path, monkeypatch):
    app = workbench
    setup_ui(app, tmp_path)
    keys = ('red', 'orange', 'green', 'blue', 'violet')
    assert app.transfer_tree['columns'][1:6] == keys
    assert tuple(app.transfer_tree.set('3', key) for key in keys) == ('320', '650', '510', '140', '33')
    row = app.transfer_measurement_panel.winfo_children()[0]
    for index, (key, alias) in enumerate(zip(keys, ('R', 'A', 'G', 'B', 'UV'))):
        label, = row.grid_slaves(row=0, column=index*2)
        entry, = row.grid_slaves(row=0, column=index*2+1)
        assert label.cget('text') == alias
        assert str(entry.cget('textvariable')) == str(app.transfer_actual_levels[key])

    app.transfer_tree.selection_set('4')
    app._select_transfer_group()
    channels = {c.key: c for c in app.transfer_batch.groups[3].channels}
    assert tuple(app.transfer_tree.set('4', key) for key in keys) == tuple(
        str(channels[key].suggested) for key in keys)
    copied = []
    monkeypatch.setattr(app.root, 'clipboard_clear', lambda: None)
    monkeypatch.setattr(app.root, 'clipboard_append', copied.append)
    app._copy_transfer_levels()
    assert copied[0].splitlines()[1:] == [f'{channels[key].alias}\t{channels[key].suggested}' for key in keys]

    monkeypatch.setattr(app.root, 'clipboard_get', lambda: '321 651 511 141 34')
    assert app._paste_production_levels()
    assert app._measurement_draft()[2] == ('651', '321', '511', '141', '34')
    assert app.transfer_batch.anchor_levels == (650, 320, 510, 140, 33)
