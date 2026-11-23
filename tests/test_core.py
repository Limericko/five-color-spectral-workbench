# -*- coding: utf-8 -*-
"""五色光源重建工具计算层单元测试。

运行方式：在项目根目录执行 `pytest -q`。
覆盖：数据解析、正常重建、能力不足判定、标定反查（含平台）、
色度计算与仪器表头校验、尺度指标。
"""

import csv
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import five_color_reconstruction_tool as m  # noqa: E402

DATA = ROOT / 'data'


def _sample_sources():
    return m.load_combined_sources(DATA / 'base_source' / '5LED02.csv')


def _sample_target(scale=1.0):
    target = m.load_single_spectrum(DATA / 'Target' / 'MP400A光源950-4-104930.csv')
    if scale != 1.0:
        target = replace(target, intensities=target.intensities * scale)
    return target


# --- 数据解析 ---------------------------------------------------------------

def test_load_numbered_export_identifies_five_colors():
    sources = _sample_sources()
    assert set(sources) == {spec.key for spec in m.COLOR_SPECS}
    peaks = [float(sources[spec.key].wavelengths[
                int(np.argmax(sources[spec.key].intensities))])
             for spec in m.COLOR_SPECS]
    assert peaks == sorted(peaks)  # 紫 < 蓝 < 绿 < 橙 < 红


def test_load_single_spectrum_target():
    target = _sample_target()
    assert target.wavelengths.size > 100
    assert target.wavelengths[0] >= m.VISIBLE_MIN_NM
    assert target.wavelengths[-1] <= m.VISIBLE_MAX_NM


# --- 重建求解 ---------------------------------------------------------------

def test_solve_reconstruction_normal():
    result = m.solve_reconstruction(_sample_target(), _sample_sources(), allow_unit_mismatch=True)
    assert result.coefficients.size == len(m.COLOR_SPECS)
    assert np.all((result.coefficients >= 0) & (result.coefficients <= 1))
    assert np.all(np.isfinite(result.coefficients))
    assert result.metrics.correlation > 0.9
    assert np.isfinite(result.target_chromaticity.x)
    assert np.isfinite(result.reconstructed_chromaticity.x)


def test_solve_reconstruction_insufficient():
    # 3 倍强度目标会迫使某一路超出能力，诊断系数应 > 1
    result = m.solve_reconstruction(
        _sample_target(scale=3.0), _sample_sources(), allow_unit_mismatch=True)
    assert np.any(result.diagnostic_coefficients > 1.0005)
    # 约束解仍落在 [0,1]
    assert np.all((result.coefficients >= 0) & (result.coefficients <= 1))


# --- 标定反查 ---------------------------------------------------------------

def test_calibrate_level_normal():
    points = [(0, 0.0), (1000, 10.0), (2000, 20.0)]
    level, over = m.calibrate_level(points, 15.0)
    assert not over
    assert level == 1500


def test_calibrate_level_plateau_takes_lowest_level():
    points = [(0, 0.0), (100, 5.0), (200, 5.0), (300, 10.0)]
    level, over = m.calibrate_level(points, 5.0)
    assert not over
    assert level == 100  # 平台取最低档位
    level, over = m.calibrate_level(points, 3.0)
    assert 0 < level < 100
    level, over = m.calibrate_level(points, 20.0)
    assert over and level == 300


def test_load_calibration_rejects_invalid_mapping_instead_of_dropping_columns(tmp_path):
    csv_path = tmp_path / 'cal.csv'
    csv_path.write_text('380,1,2,3\n381,2,3,4\n382,3,4,5\n', encoding='utf-8')
    with pytest.raises(ValueError, match='0–4095'):
        m.load_calibration_csv(csv_path, [0, -5, 10, 20, 30])


# --- 色度 -------------------------------------------------------------------

def test_chromaticity_matches_instrument_xy():
    sources = _sample_sources()
    expected = {
        'red': 0.7108, 'orange': 0.6282, 'green': 0.2773,
        'blue': 0.1513, 'violet': 0.1700,
    }
    for key, x_ref in expected.items():
        chromaticity = m.compute_chromaticity(
            sources[key].wavelengths, sources[key].intensities)
        assert chromaticity.x == pytest.approx(x_ref, abs=0.002)


def test_chromaticity_distance():
    first = m.Chromaticity(0.30, 0.30, 0.20, 0.40, 5000.0)
    second = m.Chromaticity(0.30, 0.30, 0.20, 0.40, 5000.0)
    assert m.chromaticity_distance(first, second) == pytest.approx(0.0)
    third = m.Chromaticity(0.30, 0.30, 0.21, 0.40, 5000.0)
    assert m.chromaticity_distance(first, third) == pytest.approx(0.01)


# --- 尺度指标 ---------------------------------------------------------------

def test_metrics_scale_invariant():
    reference = np.linspace(1.0, 2.0, 50)
    candidate = reference * 1.5  # candidate 已偏亮 1.5 倍
    metrics = m.calculate_metrics(reference, candidate)
    # 最优尺度 = 把 candidate 缩回 reference 的系数 = 1/1.5
    assert metrics.optimal_scale == pytest.approx(1.0 / 1.5)
    assert metrics.scaled_rmse == pytest.approx(0.0, abs=1e-9)
    assert metrics.rmse > 0  # 未做尺度修正前 RMSE 非零


# --- 导出 -------------------------------------------------------------------

def test_export_bundle(tmp_path):
    from matplotlib.figure import Figure
    result = m.solve_reconstruction(_sample_target(), _sample_sources(), allow_unit_mismatch=True)
    figure = Figure()
    output = m.export_result_bundle(tmp_path, result, None, figure, calibration={})
    assert (output / '配比与目标峰值.csv').exists()
    assert (output / '理论重建光谱.csv').exists()
    assert (output / '评价指标.csv').exists()
    assert (output / '色度指标.csv').exists()
    assert (output / '光谱重建与残差.png').exists()
    assert not (output / '实测配准档位.csv').exists()


def test_validation_exports_actual_levels_with_correct_channels_and_unknowns(tmp_path):
    """记录实测档位快照，保持 0 与未记录的区别，不与目标档位混用。"""
    from matplotlib.figure import Figure
    target = _sample_target()
    reconstruction = m.solve_reconstruction(target, _sample_sources(), allow_unit_mismatch=True)
    inputs = {'red': '0', 'orange': '4095', 'green': ' 558 ',
              'blue': '', 'violet': '40'}
    validation = m.validate_measured_spectrum(
        target, target, reconstruction, actual_levels=inputs,
        measured_source_path='D:/测量/混合光谱.csv')
    inputs['red'] = '999'  # 后续编辑不能改变已记录的验证。
    output = m.export_result_bundle(
        tmp_path, reconstruction, validation, Figure(),
        target_levels=[1, 2, 3, 4, 5])
    with (output / '实测配准档位.csv').open(encoding='utf-8-sig', newline='') as handle:
        rows = list(csv.DictReader(handle))
    assert [row['LED通道'] for row in rows] == ['LED1', 'LED2', 'LED3', 'LED4', 'LED5']
    assert [row['颜色'] for row in rows] == ['红光', '橙光', '绿光', '蓝光', '紫光']
    assert [row['实际配准档位(0-4095)'] for row in rows] == ['0', '4095', '558', '', '40']
    assert rows[0]['档位记录状态'] == '已记录'
    assert rows[3]['档位记录状态'] == '未记录'
    assert all(row['实测光谱文件'] == 'D:/测量/混合光谱.csv' for row in rows)
    assert validation.validated_at
    assert all(row['验证时间'] == validation.validated_at for row in rows)
    assert validation.metrics.rmse == pytest.approx(0)


@pytest.mark.parametrize('invalid_level', ['-1', '4096', '1.5', 'NaN', '0x1A', True])
def test_validation_rejects_invalid_actual_levels(invalid_level):
    target = _sample_target()
    with pytest.raises(ValueError, match='LED1 红光'):
        m.validate_measured_spectrum(
            target, target, actual_levels={'red': invalid_level})


def test_validation_without_known_levels_keeps_them_unknown():
    target = _sample_target()
    validation = m.validate_measured_spectrum(target, target)
    assert validation.actual_levels == (None,) * 5
    assert validation.metrics.rmse == pytest.approx(0)


def test_gui_actual_level_record_is_invalidated_when_inputs_change(monkeypatch):
    """实际 Tk 界面集成检查：档位编辑后清掉实测评价，重新验证才绑定新值。"""
    root = m.tk.Tk()
    root.withdraw()
    try:
        def unexpected_dialog(*args, **kwargs):
            pytest.fail(f'Unexpected dialog: {args}')
        monkeypatch.setattr(m.messagebox, 'showwarning', unexpected_dialog)
        monkeypatch.setattr(m.messagebox, 'showerror', unexpected_dialog)
        app = m.FiveColorReconstructionApp(root)
        app.allow_unit_mismatch_var.set(True)
        app._solve()
        app.measured_path.set(str(DATA / 'Target' / 'MP400A光源950-4-104930.csv'))
        app.actual_level_vars['red'].set('100')
        app.actual_level_vars['blue'].set('0')
        app._validate()
        recorded = app.validation
        assert recorded.actual_levels == (None, 0, None, None, 100)
        assert 'LED1=100' in app.validation_record_text.get()
        assert 'LED5=未记录' in app.validation_record_text.get()

        app.actual_level_vars['red'].set('200')
        assert app.validation is None
        assert recorded.actual_levels[-1] == 100
        assert app.metric_value_vars[('actual', 'RMSE')].get() == '—'
        assert '重新计算' in app.validation_record_text.get()
        app._validate()
        assert app.validation.actual_levels[-1] == 200
        app.measured_path.set('另一份混合光谱.csv')
        assert app.validation is None
        assert app.metric_value_vars[('actual', '相关系数')].get() == '—'
    finally:
        root.update_idletasks()
        root.destroy()
