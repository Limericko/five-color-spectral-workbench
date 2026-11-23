"""Core isolation and legacy compatibility without constructing a GUI."""
from dataclasses import fields, is_dataclass, replace
from datetime import datetime
import importlib
import math
import os
from pathlib import Path
import subprocess
import sys
import textwrap
from unittest.mock import patch

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import spectral_core as core


@pytest.fixture
def legacy():
    return importlib.import_module('five_color_reconstruction_tool')


class FrozenClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 27, 12, 0, 0, tzinfo=tz)


@pytest.fixture
def fixed_clock(monkeypatch):
    monkeypatch.setattr(core, 'datetime', FrozenClock)
    monkeypatch.setattr(core.feedback_prediction, 'datetime', FrozenClock)


def assert_exact(first, second):
    """Compare every field, including arrays, NaNs, metadata and frozen flags."""
    assert type(first) is type(second)
    if isinstance(first, np.ndarray):
        assert first.dtype == second.dtype
        assert first.flags.writeable == second.flags.writeable
        np.testing.assert_array_equal(first, second)
    elif is_dataclass(first):
        for field in fields(first):
            assert_exact(getattr(first, field.name), getattr(second, field.name))
    elif isinstance(first, dict):
        assert first.keys() == second.keys()
        for key in first:
            assert_exact(first[key], second[key])
    elif isinstance(first, (tuple, list)):
        assert len(first) == len(second)
        for a, b in zip(first, second):
            assert_exact(a, b)
    elif isinstance(first, float) and math.isnan(first):
        assert math.isnan(second)
    else:
        assert first == second


def synthetic_case(api):
    wave = np.unique(np.r_[np.arange(380., 781., 2), [421., 451., 529., 603., 635.]])
    matrix = np.column_stack([
        np.exp(-.5 * ((wave - peak) / 13) ** 2) for peak in (421, 451, 529, 603, 635)])
    wanted = np.array([1800, 2200, 1900, 2100, 2000])
    sources = {
        spec.key: api.Spectrum(wave, matrix[:, i], spec.key, 'mW/nm')
        for i, spec in enumerate(api.COLOR_SPECS)}
    target = api.Spectrum(wave, matrix @ (wanted / 4095), 'target', 'mW/nm')
    measured = api.Spectrum(
        wave, matrix @ (np.ones(5) * 2000 / 4095), 'measured', 'mW/nm')
    return target, measured, sources, wanted


def test_core_import_calculation_session_and_export_without_gui_subprocess(tmp_path):
    # A fresh process catches both eager imports and GUI dependencies reached
    # only by solving, prediction, session decoding or the lazy PNG/PDF exports.
    script = textwrap.dedent(r"""
        import importlib.abc
        import sys
        from pathlib import Path

        blocked = {
            'tkinter', '_tkinter', 'PySide2', 'PySide6', 'PyQt5', 'PyQt6',
            'qtpy', 'five_color_reconstruction_tool', 'workbench_ui',
        }
        attempted = []

        class NoGUI(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname.split('.')[0] in blocked:
                    attempted.append(fullname)
                    raise AssertionError('GUI dependency: ' + fullname)

        sys.meta_path.insert(0, NoGUI())
        import spectral_core as api
        assert 'matplotlib' not in sys.modules
        assert 'scipy.optimize' not in sys.modules
        import numpy as np

        wave = np.arange(380., 781.)
        matrix = np.column_stack([
            np.exp(-.5 * ((wave - peak) / 13) ** 2)
            for peak in (421, 451, 529, 603, 635)])
        wanted = np.array([1800, 2200, 1900, 2100, 2000])
        sources = {s.key: api.Spectrum(wave, matrix[:, i], s.key, 'mW/nm')
                   for i, s in enumerate(api.COLOR_SPECS)}
        target = api.Spectrum(wave, matrix @ (wanted / 4095), 'target', 'mW/nm')
        measured = api.Spectrum(
            wave, matrix @ (np.ones(5) * 2000 / 4095), 'measured', 'mW/nm')
        result = api.solve_reconstruction(target, sources)
        validation = api.validate_measured_spectrum(
            target, measured, result, actual_levels={s.key: 2000 for s in api.COLOR_SPECS})
        prediction = api.predict_next_levels(result, validation, allow_linear=True)
        assert [c.suggested for c in prediction.channels] == list(wanted)
        assert api.parse_actual_led_levels({'red': '0'}) == (None, None, None, None, 0)

        import session_store
        recovered = session_store.decode(session_store.encode(target), api)
        assert type(recovered) is api.Spectrum
        np.testing.assert_array_equal(recovered.intensities, target.intensities)

        # Regression for the former dependency on the Tk module's Figure global.
        destination = Path(sys.argv[1])
        api.export_prediction_files(destination, prediction)
        assert any(p.suffix == '.png' for p in destination.iterdir())
        from matplotlib.figure import Figure
        output = api.export_result_bundle(
            destination, result, validation, Figure(), prediction=prediction)
        assert len(list(output.glob('*.pdf'))) == 1
        assert not attempted, attempted
        assert not (blocked & {name.split('.')[0] for name in sys.modules})
        print('CORE_WITHOUT_GUI_OK')
    """)
    environment = dict(
        os.environ, PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1',
        MPLBACKEND='Agg', MPLCONFIGDIR=str(tmp_path / 'matplotlib'),
        FIVECOLOR_DIAGNOSTIC_DIR=str(tmp_path))
    completed = subprocess.run(
        [sys.executable, '-c', script, str(tmp_path)], cwd=ROOT,
        env=environment, capture_output=True, text=True, encoding='utf-8',
        timeout=90)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert 'CORE_WITHOUT_GUI_OK' in completed.stdout


def test_all_public_private_and_imported_names_retain_identity(legacy):
    for name, value in vars(core).items():
        if not name.startswith('__'):
            assert getattr(legacy, name) is value, name
    from five_color_reconstruction_tool import Spectrum, _as_float, solve_reconstruction
    assert Spectrum is core.Spectrum
    assert _as_float is core._as_float
    assert solve_reconstruction is core.solve_reconstruction
    assert core.Spectrum.__module__ == 'spectral_core'
    assert core.solve_reconstruction.__globals__ is vars(core)
    assert not hasattr(core, 'FiveColorReconstructionApp')
    assert not hasattr(core, '_run_self_check')
    assert callable(legacy._run_self_check)


def test_loaders_and_bundled_reconstruction_are_exactly_equivalent(legacy):
    source_path = ROOT / 'data' / 'base_source' / '5LED02.csv'
    target_path = ROOT / 'data' / 'Target' / 'MP400A光源950-4-104930.csv'
    old_sources = legacy.load_combined_sources(source_path)
    new_sources = core.load_combined_sources(source_path)
    old_target = legacy.load_single_spectrum(target_path)
    new_target = core.load_single_spectrum(target_path)
    assert_exact(old_sources, new_sources)
    assert_exact(old_target, new_target)
    assert_exact(
        legacy.solve_reconstruction(old_target, old_sources, allow_unit_mismatch=True),
        core.solve_reconstruction(new_target, new_sources, allow_unit_mismatch=True))


def test_reconstruction_validation_prediction_and_plans_are_exact(
        legacy, fixed_clock):
    results = []
    for api in (legacy, core):
        target, measured, sources, wanted = synthetic_case(api)
        reconstruction = api.solve_reconstruction(target, sources)
        validation = api.validate_measured_spectrum(
            target, measured, reconstruction,
            actual_levels={s.key: 2000 for s in api.COLOR_SPECS})
        prediction = api.predict_next_levels(reconstruction, validation, allow_linear=True)
        assert [c.suggested for c in prediction.channels] == list(wanted)
        np.testing.assert_allclose(
            reconstruction.coefficients, wanted / 4095, rtol=0, atol=1e-12)
        results.append((reconstruction, validation, prediction, api.channel_plans(reconstruction)))
    assert_exact(*results)


def test_unknown_actual_levels_remain_distinct_from_zero(legacy, fixed_clock):
    target, _, _, _ = synthetic_case(core)
    records = [
        api.validate_measured_spectrum(target, target, actual_levels={'red': '0'})
        for api in (legacy, core)]
    assert_exact(*records)
    assert records[0].actual_levels == (None, None, None, None, 0)


def test_full_raw_point299_and_display_limits_do_not_change_data(legacy, tmp_path):
    import group_transfer as transfer
    from matplotlib.figure import Figure
    from spectrum_display import reset_spectrum_view

    wave = np.arange(300., 951.)
    reference = 1 + np.sin(wave / 47) ** 2
    candidate = 2 + np.cos(wave / 59) ** 2
    paths = (tmp_path / 'reference.csv', tmp_path / 'candidate.csv')
    for path, values in zip(paths, (reference, candidate)):
        np.savetxt(path, np.column_stack((wave, values)), delimiter=',')
    comparisons = []
    for api in (legacy, core):
        spectra = [api.load_single_spectrum(path, visible_only=False) for path in paths]
        comparison = transfer.compare_spectra(
            api, *spectra, transfer.MATLAB_MODE, 'standard')
        assert comparison.alignment_sample == 299
        assert comparison.alignment_wavelength == 598
        np.testing.assert_array_equal(comparison.wavelengths, wave)
        np.testing.assert_array_equal(
            comparison.candidate, candidate * (reference[298] / candidate[298]))
        comparisons.append(comparison)
    assert_exact(*comparisons)
    axis = Figure().subplots()
    line, = axis.plot(comparisons[1].wavelengths, comparisons[1].candidate)
    reset_spectrum_view(axis)
    assert axis.get_xlim() == (390., 700.)
    np.testing.assert_array_equal(line.get_xdata(), wave)
    np.testing.assert_array_equal(line.get_ydata(), comparisons[1].candidate)


def test_session_spectrum_and_calibration_keep_types_and_wire_format(legacy, tmp_path):
    import session_store

    path = tmp_path / 'red.csv'
    path.write_text(
        'wavelength,PWM=100,PWM=200\n630,1,2\n635,2,4\n640,1,2\n',
        encoding='utf-8')
    old_curve = legacy.load_calibration_csv(path, (), expected_color='red')
    new_curve = core.load_calibration_csv(path, (), expected_color='red')
    assert_exact(old_curve, new_curve)
    assert_exact(legacy.calibration_record(old_curve), core.calibration_record(new_curve))
    document = session_store.encode({'curve': old_curve, 'spectrum': old_curve.spectra[0]})
    for api in (legacy, core):
        restored = session_store.decode(document, api)
        assert type(restored['curve']) is core.CalibrationCurve
        assert type(restored['spectrum']) is core.Spectrum
        assert not restored['spectrum'].intensities.flags.writeable
        assert session_store.encode(restored) == document
    assert session_store._types(core) == session_store._types(legacy)


def test_fixed_a_batch_and_saved_session_are_exact_across_apis(legacy, tmp_path):
    import group_optimization as optimization
    import group_transfer as transfer
    import session_store

    path = tmp_path / 'calibration-fixture.txt'
    path.write_text('Synthetic calibration provenance', encoding='utf-8')
    snapshot = core.file_snapshot(path)
    wave = np.arange(380., 781.)
    levels = (0, 1000, 2000, 3000, 4095)
    curves = {}
    for spec, peak in zip(core.COLOR_SPECS, (421, 451, 529, 603, 635)):
        shape = np.exp(-.5 * ((wave - peak) / 13) ** 2)
        spectra = tuple(
            core.Spectrum(wave, shape * level / 4095, spec.key, 'mW/nm')
            for level in levels)
        curves[spec.key] = core.CalibrationCurve(
            tuple((level, float(max(s.intensities))) for level, s in zip(levels, spectra)),
            snapshot, levels, 'synthetic', 'mW/nm', spectra=spectra)
    actual = (2000,) * 5
    measured = transfer.model_spectrum(core, curves, actual)
    batches = [
        optimization.predict_optimized(
            api, curves, measured, measured, actual,
            method=optimization.FIXED_A, confirmed=True)
        for api in (legacy, core)]
    # Creation time and random record identity intentionally differ per call.
    assert_exact(
        replace(batches[0], identity=batches[1].identity, created_at=batches[1].created_at),
        batches[1])
    batch = batches[1]
    assert batch.optimization.method == optimization.FIXED_A
    assert batch.optimization.targets == ()
    assert tuple(c.suggested for c in batch.groups[2].channels) == actual
    for group, fixed in zip(batch.groups, batch.optimization.fixed_orange):
        assert group.channels[0].suggested == fixed
        assert all(0 <= channel.suggested <= 4095 for channel in group.channels)
    session = tmp_path / 'session.json'
    session_store.save_session(
        session, dict(inputs={}, batches=(batch,), records=(), drafts={}))
    assert_exact(session_store.load_session(session, legacy),
                 session_store.load_session(session, core))


def test_legacy_loader_patch_reaches_nested_core_calls_and_restores(legacy, monkeypatch):
    original = core.load_calibration_csv
    curve = [(100, 1.), (200, 2.)]
    calls = []

    def loader(path, levels, **options):
        calls.append((path, tuple(levels), options))
        return curve

    with monkeypatch.context() as scoped:
        scoped.setattr(legacy, 'load_calibration_csv', loader)
        assert core.load_calibration_csv is loader
        assert vars(legacy)['load_calibration_csv'] is loader
        for api in (legacy, core):
            assert api.build_calibration({'red': 'virtual.csv'}, (100, 200)) == {'red': curve}
        assert calls == [('virtual.csv', (100, 200), {'expected_color': 'red'})] * 2
    assert legacy.load_calibration_csv is core.load_calibration_csv is original
    assert vars(legacy)['load_calibration_csv'] is original


def test_private_helper_mock_patch_reaches_canonical_loader_and_restores(legacy):
    original = core._read_document
    rows = core._rows_from_text('630,1\n635,2\n640,1\n')
    snapshot = core.FileSnapshot('virtual.csv', 'synthetic-digest')
    with patch.object(legacy, '_read_document', return_value=(rows, snapshot)) as reader:
        for api in (legacy, core):
            spectrum = api.load_single_spectrum('virtual.csv')
            np.testing.assert_array_equal(spectrum.intensities, [1., 2., 1.])
            assert spectrum.input_file is snapshot
        assert reader.call_count == 2
        assert core._read_document is reader
    assert legacy._read_document is core._read_document is original


def test_legacy_solver_patch_is_not_silently_ignored(legacy, monkeypatch):
    target, _, sources, _ = synthetic_case(core)

    def unavailable(*args, **kwargs):
        raise RuntimeError('patched numerical solver')

    monkeypatch.setattr(legacy, 'lsq_linear', unavailable)
    for api in (legacy, core):
        with pytest.raises(RuntimeError, match='patched numerical solver'):
            api.solve_reconstruction(target, sources)


def test_core_attribute_patches_are_visible_through_legacy_imports(legacy, monkeypatch):
    sentinel = object()
    monkeypatch.setattr(core, 'parse_actual_led_levels', lambda values: sentinel)
    from five_color_reconstruction_tool import parse_actual_led_levels
    assert legacy.parse_actual_led_levels({}) is sentinel
    assert parse_actual_led_levels is core.parse_actual_led_levels


def test_legacy_deletion_and_monkeypatch_teardown_restore_both_namespaces(legacy, monkeypatch):
    original = core._as_float
    with monkeypatch.context() as scoped:
        scoped.delattr(legacy, '_as_float')
        assert not hasattr(core, '_as_float')
        assert not hasattr(legacy, '_as_float')
        assert '_as_float' not in vars(legacy)
        with pytest.raises(NameError):
            core._as_wavelength('500nm')
    assert legacy._as_float is core._as_float is original
    assert core._as_wavelength('500nm') == 500.


def test_gui_only_attributes_stay_local(legacy, monkeypatch):
    sentinel = object()
    monkeypatch.setattr(legacy, 'Figure', sentinel)
    assert legacy.Figure is sentinel
    assert not hasattr(core, 'Figure')
