from types import SimpleNamespace

import numpy as np
import pytest

from green_peak_tuning import green_advice, measure_peaks
from qt_green_tuning import read_files
from green_tuning_history import import_history, relink


def make_mix():
    x = np.arange(390., 701.)
    g = np.maximum(0, 1-abs(x-540)/18)
    a = np.maximum(0, 1-abs(x-602)/16)
    red = 10*np.maximum(0, 1-abs(x-628)/15)
    return x, g, a, red


def test_eleven_columns_ignore_brighter_red_and_keep_independent_orange(tmp_path):
    wave, g, a, red = make_mix()
    data = [wave, *((i+1)*(.9*g + a + red) for i in range(11))]
    path = tmp_path/'组实测.csv'
    np.savetxt(path, np.stack(data).T, delimiter=',')
    rows = read_files([path])
    assert len(rows) == 11
    for i, row in enumerate(rows, 1):
        assert not row.error and row.name.endswith(f'列{i}')
        p = measure_peaks(row.spectrum, (500, 565), (575, 615))
        assert (p.green_nm, p.orange_nm) == (540, 602)
        assert (p.ratio, p.orange) == pytest.approx((.9, i))


def test_missing_orange_peak_cannot_use_red_tail_or_boundary():
    wave, g, _, red = make_mix()
    with pytest.raises(ValueError, match='橙峰区间未检出独立峰'):
        measure_peaks(SimpleNamespace(wavelengths=wave, intensities=g+red), (500,565), (575,615))


@pytest.mark.parametrize(('ratio','current','previous','expected'), [
    (.8, 100, None, 105), (1.2, 100, None, 95), (.99, 410, None, 410),
    (.7, None, None, None), (.8, 4095, None, None), (1.1, 0, None, None),
    (.95, 110, (100, .75), 113), (.95, 110, (100, .97), None),
    (1.05, 101, (100, .92), None),
])
def test_green_only_step(ratio, current, previous, expected):
    assert green_advice(ratio, current, .03, previous)[0] == expected


def test_zero_tolerance_distinguishes_rounded_ratio_from_equal_peaks():
    from green_peak_tuning import EQUAL_TOLERANCE, format_peak_ratio
    assert EQUAL_TOLERANCE == 0
    assert green_advice(1., 100, EQUAL_TOLERANCE) == (100, '已等高')
    for ratio, expected in ((1 - 1e-13, 101), (1 + 1e-13, 99)):
        assert green_advice(ratio, 100, EQUAL_TOLERANCE)[0] == expected
        assert float(format_peak_ratio(ratio)) == ratio


@pytest.mark.parametrize('pwm_columns,pwm_values', [('A实际,R实际,G实际','718,338,0'),
                                                    ('R实际,A实际,G实际','338,718,0')])
def test_old_report_links_by_filename_recovers_zero_and_relocates(tmp_path, pwm_columns, pwm_values):
    wave, g, a, red = make_mix()
    report_dir = tmp_path/'十一组实测报告'
    report_dir.mkdir()
    report = report_dir/'十一组实测档位.csv'
    report.write_text(f'组,{pwm_columns},实测源文件,记录来源\n3,{pwm_values},样本.csv,最后保存实测\n'
                      '4,,,,,未实测\n', encoding='utf-8-sig')
    missing, = import_history(report)
    assert missing.current == '0' and missing.missing_file and missing.spectrum is None
    folder = tmp_path/'搬迁'
    folder.mkdir()
    file = folder/'样本.csv'
    np.savetxt(file, np.stack([wave,g+a+red]).T, delimiter=',')
    restored, = relink([missing], folder)
    assert restored.name == '第3组' and restored.current == '0'
    assert restored.spectrum is not None and restored.history_key == missing.history_key
    file.rename(tmp_path/file.name)
    direct, = import_history(report)
    assert direct.spectrum is not None and direct.current == '0'


def test_rc8_export_restores_actual_g_and_explicit_column(tmp_path):
    wave, g, a, red = make_mix()
    source = tmp_path/'混光.csv'
    np.savetxt(source, np.stack([wave,g+a+red,2*g+a+red]).T, delimiter=',')
    export = tmp_path/'绿峰表.csv'
    export.write_text(f'组 / 文件,实际 G,建议 G,实测来源\n第二组,543,600,{source} [列2]\n',
                      encoding='utf-8-sig')
    row, = import_history(export)
    assert row.current == '543' and row.name == '第二组'
    assert measure_peaks(row.spectrum, (500,565), (575,615)).ratio == pytest.approx(2)


def test_complete_archive_recovers_latest_snapshot_and_anchor(tmp_path):
    from production_self_check import synthetic_batch
    import spectral_core as api
    import group_transfer as gt
    b = synthetic_batch()
    records = [gt.record_measurement(api, b, 1, b.anchor_measured, (173,105,g,18,8),
                                     use_saved_reference=True) for g in (150,153)]
    output = gt.export_transfer_session(tmp_path, (b,), records)
    rows = import_history(output/'完整记录.json')
    assert [(r.name, r.current) for r in rows] == [('第1组','153'),('第3组','543')]
    np.testing.assert_array_equal(rows[0].spectrum.intensities, records[-1].measured.intensities)
