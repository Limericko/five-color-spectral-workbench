"""Instrument table values stay attached to the selected, validated measurement."""
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import five_color_reconstruction_tool as m
import report_metadata as metadata
import ratio_report
from test_review_fixes import synthetic
from test_workbench_ui import workbench


def test_bundled_instrument_table_values_are_not_recomputed():
    target = m.load_single_spectrum(
        Path(m.__file__).parent/'data/Target/MP400A光源950-4-104930.csv')
    values = metadata.read_table_metrics(m._spectrum_details(target))
    assert [values[d.key].display for d in metadata.DEFINITIONS] == ['33.56', '4750', '89.4', '42']
    # Instrument table CCT and internal recomputation are distinct records.
    validation = m.validate_measured_spectrum(target, target)
    assert abs(validation.target_chromaticity.cct - 4750) > .01
    rows = metadata.comparison_rows(validation)
    assert rows == [
        ('光通量 (lm)', '33.56', '33.56', '0'),
        ('色温 (K)', '4750', '4750', '0'),
        ('显色指数 Ra', '89.4', '89.4', '0'),
        ('R9', '42', '42', '0'),
    ]


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'gb18030', 'utf-16'])
def test_selected_column_metadata_follows_spectrum_and_validation_snapshot(tmp_path, encoding):
    path = tmp_path/'多次测量.csv'
    path.write_text(
        'No,1,2\n光通量(lm),33.56,31.22\n相关色温(K),4750,4712\n'
        '显色指数Ra,89.4,90.1\nR9,42,-12\n波长(nm),mW/nm,mW/nm\n'
        + ''.join(f'{wave},{1+(wave-380)/400},{.9*(1+(wave-380)/400)}\n'
                  for wave in range(380, 781)),
        encoding=encoding)
    a = m.load_single_spectrum(path, intensity_column=1)
    b = m.load_single_spectrum(path, intensity_column=2)
    v = m.validate_measured_spectrum(a, b)
    assert metadata.comparison_rows(v) == [
        ('光通量 (lm)', '33.56', '31.22', '+2.34'),
        ('色温 (K)', '4750', '4712', '+38'),
        ('显色指数 Ra', '89.4', '90.1', '-0.7'),
        ('R9', '42', '-12', '+54'),
    ]
    path.write_text('changed later', encoding='utf-8')
    # Report presentation uses only the validated snapshot, never reopens inputs.
    assert metadata.comparison_rows(v)[0][2] == '31.22'
    with pytest.raises(ValueError, match='改变'):
        m.verify_snapshots(v.input_files)


def test_zero_negative_missing_invalid_and_conflicting_records():
    values = metadata.read_table_metrics({'metadata_rows': (
        ('光通量（lm）', '0'), ('色温(K)', 'NaN'),
        ('显色指数Ra', '-3.3'), ('R9', '−100'), ('R90', '99'),
    )})
    assert values['flux'].display == '0'
    assert values['cct'].display == '无效记录'
    assert values['ra'].display == '-3.3'
    assert values['r9'].display == '-100'
    for definition in metadata.DEFINITIONS:
        assert metadata.read_table_metrics({})[definition.key].display == '未提供'
    conflicting = metadata.read_table_metrics({'metadata_rows': (
        ('相关色温(K)', '4750'), ('CCT(K)', '5000'), ('R9','42'), ('R9','45'),
    )})
    assert conflicting['cct'].display == conflicting['r9'].display == '字段冲突'
    equal = metadata.read_table_metrics({'metadata_rows': (('R9','42'), ('R9','42.0'))})
    assert equal['r9'].value == Decimal('42')


def test_aliases_numeric_units_and_other_photometric_fields_do_not_get_confused():
    metrics = metadata.read_table_metrics({'metadata': {
        'Luminous Flux [lm]': '1,234.50 lm', 'CCT(K)': '4.750e3 K',
        'CRI(Ra)': '89.4', 'R9': '-12',
        '辐射通量(mW)': '999', '光效(lm/W)': '888', 'Rf': '777', 'Rg': '666', 'R90': '555',
    }})
    assert [metrics[d.key].display for d in metadata.DEFINITIONS] == ['1234.50', '4750', '89.4', '-12']
    wrong = metadata.read_table_metrics({'metadata': {
        '光通量(lx)': '200', '色温(℃)': '25', '显色指数Ra': '90%', 'R9': 'Infinity',
    }})
    assert [wrong[d.key].display for d in metadata.DEFINITIONS] == [
        '单位不符', '单位不符', '无效记录', '无效记录']
    only_other_fields = metadata.read_table_metrics({'metadata': {
        '辐射通量(mW)': '999', '光效(lm/W)': '888', 'Rf': '777', 'Rg': '666', 'R90': '555',
    }})
    assert all(item.value is None for item in only_other_fields.values())


def test_duplicate_rows_survive_real_file_import(tmp_path):
    path = tmp_path/'duplicates.csv'
    path.write_text('R9,42\nR9,47\n波长(nm),mW/nm\n380,1\n780,2\n', encoding='utf-8')
    value = m.load_single_spectrum(path)
    detail = m._spectrum_details(value)
    assert metadata.read_table_metrics(detail)['r9'].display == '字段冲突'


def test_report_keeps_table_values_separate_from_common_band_calculations(synthetic):
    target, sources, _ = synthetic
    target = replace(target, metadata=(('光通量(lm)','33.56'), ('相关色温(K)','4750'),
                                      ('显色指数Ra','89.4'), ('R9','42')))
    measured = replace(target, metadata=(('光通量(lm)','30.00'), ('相关色温(K)','4700'),
                                         ('显色指数Ra','90.4'), ('R9','0')),
                       wavelengths=target.wavelengths[50:-50],
                       intensities=target.intensities[50:-50]*.97)
    r = m.solve_reconstruction(target, sources)
    v = m.validate_measured_spectrum(target, measured, r)
    report = ratio_report.build_report(m, r, v, [], {'exported_at':'2026-09-09T15:00:00'})
    text = '\n'.join(item.get_text() for item in report.figure.texts)
    assert '33.56' in text and '30.00' in text and '+3.56' in text
    assert '4750' in text and '4700' in text
    assert '表格指标对比' in text and '局部波段' in text
    assert len(report.pages) == 1 and len(report.figure.axes) == 2
    # Neither table values nor stored spectrum are rescaled for this layout.
    np.testing.assert_array_equal(report.figure.axes[0].lines[1].get_ydata(), v.measured)
    unknown = metadata.comparison_rows(SimpleNamespace(input_details=({}, {})))
    assert all(row[1:] == ('未提供', '未提供', '不可比较') for row in unknown)


def test_report_only_subprocess_exports_table_values(workbench, tmp_path):
    from export_workflow import render_in_process
    import threading
    app = workbench
    path = Path(app.target_path.get())
    text = path.read_text(encoding='utf-8')
    prefix = '光通量(lm),33.56\n相关色温(K),4750\n显色指数Ra,89.4\nR9,42\n'
    path.write_text(prefix+text, encoding='utf-8')
    app._solve()
    app.measured_path.set(str(path))
    app._validate()
    assert metadata.comparison_rows(app.validation)[-1] == ('R9', '42', '42', '0')
    payload = dict(parent=str(tmp_path/'report'), reconstruction=app.reconstruction,
        validation=app.validation, calibration_snapshots=(), missing_paths=(),
        configuration=app._configuration(), report_only=True)
    output = Path(render_in_process(payload, threading.Event()))
    raw = (output/'配比报告.pdf').read_bytes()
    assert raw.startswith(b'%PDF-') and b'/FontFile2' in raw
    assert list(output.iterdir()) == [output/'配比报告.pdf']
