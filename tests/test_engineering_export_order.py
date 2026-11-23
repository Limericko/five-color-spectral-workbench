import csv

import numpy as np
import pytest

from export_workflow import build_export_figure
import spectral_core as api
from test_core_isolation import synthetic_case


def test_engineering_exports_keep_coefficients_spectra_and_pwm_bound_to_color(tmp_path):
    target, measured, sources, _ = synthetic_case(api)
    result = api.solve_reconstruction(target, sources)
    colors = ['红光', '橙光', '绿光', '蓝光', '紫光']
    keys = ['red', 'orange', 'green', 'blue', 'violet']
    leds = ['LED1', 'LED2', 'LED3', 'LED4', 'LED5']
    original = ['violet', 'blue', 'green', 'orange', 'red']
    template = tmp_path/'template.csv'
    api.save_combined_template(template)
    with template.open(encoding='utf-8-sig') as file:
        assert next(csv.reader(file)) == ['波长(nm)', *colors]

    figure = build_export_figure(api, sources, result, None)
    for line, key, led, color in zip(figure.axes[0].lines, keys, leds, colors, strict=True):
        assert line.get_label() == f'{led} {color}'
        np.testing.assert_array_equal(line.get_ydata(), sources[key].intensities)

    calibration = {key: [(0, 0), (4095, i+1)] for i, key in enumerate(original)}
    folder = api.export_result_bundle(tmp_path, result, None, figure, calibration=calibration)
    with (folder/'配比与目标峰值.csv').open(encoding='utf-8-sig') as file:
        rows = list(csv.DictReader(file))
    for row, key, led, color in zip(rows, keys, leds, colors, strict=True):
        i = original.index(key)
        assert (row['LED通道'], row['颜色']) == (led, color)
        assert float(row['目标贡献系数']) == pytest.approx(result.coefficients[i])
        assert float(row['峰值波长(nm)']) == result.peak_wavelengths[i]
    with (folder/'标定曲线.csv').open(encoding='utf-8-sig') as file:
        peaks = [(r['颜色'], r['峰值强度']) for r in csv.DictReader(file) if r['档位'] == '4095']
    assert peaks == list(zip(colors, ['5', '4', '3', '2', '1']))

    validation = api.validate_measured_spectrum(target, measured, result, actual_levels=dict.fromkeys(keys, 2000))
    with pytest.raises(ValueError) as error:
        api.predict_next_levels(result, validation)
    assert '缺少标定：' + '、'.join(leds) in str(error.value)
    assert [line.split('：')[0] for line in str(error.value).splitlines() if line.startswith('LED')] == leds
