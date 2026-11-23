"""Display-only crop: off-band peaks, navigation, history and report inputs."""
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
from matplotlib.figure import Figure

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from spectrum_display import DISPLAY_BAND, reset_spectrum_view
import five_color_reconstruction_tool as api
import group_measurement_report as group_report
from ratio_report import build_report
from test_workbench_ui import workbench
from test_group_transfer import setup_ui


def test_hidden_peaks_do_not_flatten_visible_band_or_change_line_data():
    axis = Figure().subplots()
    wave = np.arange(300., 951.)
    values = np.full(wave.size, 2.)
    values[(wave < 390) | (wave > 700)] = 10000.
    line, = axis.plot(wave, values)
    reset_spectrum_view(axis)
    assert axis.get_xlim() == DISPLAY_BAND
    assert 0 < axis.get_ylim()[0] < 2 < axis.get_ylim()[1] < 3
    np.testing.assert_array_equal(line.get_xdata(), wave)
    np.testing.assert_array_equal(line.get_ydata(), values)
    # Both cut points remain visible; only values strictly outside are hidden.
    values[wave == 390] = 5
    values[wave == 700] = 8
    line.set_ydata(values)
    reset_spectrum_view(axis)
    assert 8 < axis.get_ylim()[1] < 10


def test_shared_axes_pan_zoom_out_and_reset_cannot_reveal_hidden_wavelengths():
    main, residual = Figure().subplots(2, sharex=True)
    for axis in (main, residual):
        axis.plot([300, 500, 950], [1, 2, 1])
        reset_spectrum_view(axis)
    for source in (main, residual):
        source.set_xlim(0, 1000)
        assert main.get_xlim() == residual.get_xlim() == DISPLAY_BAND
        source.set_xlim(300, 400)
        assert main.get_xlim() == residual.get_xlim() == (390., 490.)
        source.set_xlim(650, 750)
        assert main.get_xlim() == residual.get_xlim() == (600., 700.)
        source.set_xlim(500, 600)
        assert main.get_xlim() == residual.get_xlim() == (500., 600.)
        reset_spectrum_view(source)
        assert main.get_xlim() == residual.get_xlim() == DISPLAY_BAND


def test_empty_or_partial_coverage_is_not_filled_with_invented_measurements():
    axis = Figure().subplots()
    line, = axis.plot([800, 850, 900], [1, 2, 3])
    reset_spectrum_view(axis)
    assert axis.get_xlim() == DISPLAY_BAND and axis.get_ylim() == (0., 1.)
    line.set_data([500, 600], [2, 3])
    reset_spectrum_view(axis)
    assert axis.get_xlim() == DISPLAY_BAND
    np.testing.assert_array_equal(line.get_xdata(), [500, 600])


def test_workbench_and_group_navigation_preserve_measurements_and_metrics(workbench, tmp_path):
    app = workbench
    assert app.ax_spectrum.get_xlim() == app.ax_residual.get_xlim() == DISPLAY_BAND
    assert app.ax_sources.get_xlim() == DISPLAY_BAND
    result = app.reconstruction
    app.measured_path.set(app.target_path.get())
    app._validate()
    validation = app.validation
    assert validation is not None
    before = validation.measured.copy()
    for _ in range(10):
        app.canvas._zoom_at_pointer(SimpleNamespace(
            inaxes=app.ax_spectrum, xdata=550., ydata=.5, step=-5))
    assert app.ax_spectrum.get_xlim() == app.ax_residual.get_xlim() == DISPLAY_BAND
    app.ax_spectrum.set_xlim(450, 650)
    app._toggle_theme(persist=False)
    assert app.ax_spectrum.get_xlim() == (450., 650.)
    app.plot_toolbar.home()
    assert app.ax_spectrum.get_xlim() == DISPLAY_BAND
    assert app.reconstruction is result and app.validation is validation
    np.testing.assert_array_equal(validation.measured, before)
    figure = app._build_export_figure()
    assert all(axis.get_xlim() == DISPLAY_BAND for axis in figure.axes)
    setup_ui(app, tmp_path)
    batch = app.transfer_batch
    full = batch.anchor_comparison.candidate.copy()
    for number in ('1', '3', '11'):
        app.transfer_tree.selection_set(number)
        app._select_transfer_group()
        assert app.transfer_axis.get_xlim() == DISPLAY_BAND
    np.testing.assert_array_equal(batch.anchor_comparison.candidate, full)
    assert batch.standard.wavelengths[-1] > 700


def test_both_pdf_types_crop_figures_without_recalculating_scores(workbench, tmp_path):
    app = workbench
    app.measured_path.set(app.target_path.get())
    app._validate()
    v = app.validation
    report = build_report(api, app.reconstruction, v, (), {'exported_at': '2026-09-23T12:00:00'})
    assert all(axis.get_xlim() == DISPLAY_BAND for axis in report.figure.axes)
    np.testing.assert_array_equal(report.figure.axes[0].lines[1].get_ydata(), v.measured)
    setup_ui(app, tmp_path)
    batch = app.transfer_batch
    group = group_report.build_group_report(api, batch, ())
    axes = [axis for figure in group.pages for axis in figure.axes]
    assert axes and all(axis.get_xlim() == DISPLAY_BAND for axis in axes)
    assert group.rows[2].comparison.overlap == batch.anchor_comparison.overlap
    assert group.rows[2].comparison.alignment_wavelength == batch.anchor_comparison.alignment_wavelength
