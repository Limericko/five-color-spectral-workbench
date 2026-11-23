"""Single-measurement, model-assisted PWM suggestions; never a measured result.

The domain API is passed explicitly to avoid a circular import with the desktop
entry point. The forward model is anchored to the recorded mixed spectrum.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from itertools import product
import json
import math

import numpy as np
from optional_solvers import lsq_linear

from runtime_support import verify_snapshots
from spectral_colorimetry import quadrature_weights


# Engineering guards on model applicability, not hardware acceptance thresholds.
MAX_DECOMPOSITION_ERROR = .10
MAX_NORMALIZED_CONDITION = 1000.
MIN_COMPONENT_SHARE = .001


@dataclass(frozen=True)
class PredictionChannel:
    key: str
    current: int
    suggested: int
    lower: int
    upper: int
    measured_amplitude: float
    method: str
    note: str


@dataclass(frozen=True)
class PredictionResult:
    wavelengths: np.ndarray
    target: np.ndarray
    measured: np.ndarray
    predicted: np.ndarray
    decomposed: np.ndarray
    channels: tuple[PredictionChannel, ...]
    before_metrics: object
    predicted_metrics: object
    decomposition_error: float
    normalized_condition: float
    step_fraction: float
    allow_linear: bool
    unit: str
    calibration_details: dict
    warnings: tuple[str, ...]
    input_signature: str
    input_files: tuple
    measured_source_path: str
    validated_at: str
    created_at: str

    def __post_init__(self):
        for name in ('wavelengths', 'target', 'measured', 'predicted', 'decomposed'):
            array = np.array(getattr(self, name), dtype=float, copy=True)
            array.setflags(write=False)
            object.__setattr__(self, name, array)


def input_signature(reconstruction, validation, calibration, errors):
    digest = hashlib.sha256()
    for array in (reconstruction.wavelengths, reconstruction.source_matrix,
                  validation.wavelengths, validation.target, validation.measured):
        digest.update(np.asarray(array, dtype='<f8').tobytes())
    payload = {
        'target': reconstruction.target_signature,
        'reconstruction': validation.reconstruction_signature,
        'actual': validation.actual_levels, 'time': validation.validated_at,
        'path': validation.measured_source_path,
        'units': [reconstruction.unit, validation.unit, reconstruction.units_compatible],
        'input_units': [item.get('unit', '') for item in
                        (*reconstruction.input_details, *validation.input_details)],
        'calibration': {key: {'points': list(curve), 'unit': getattr(curve, 'unit', '')}
                        for key, curve in calibration.items()},
        'errors': dict(errors),
    }
    digest.update(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8'))
    return digest.hexdigest()


def ensure_prediction_current(prediction, reconstruction, validation, calibration, errors):
    if (validation is None or reconstruction is None or prediction.input_signature !=
            input_signature(reconstruction, validation, calibration or {}, errors or {})):
        raise ValueError('预测与当前光谱、实际档位或标定不一致，请重新预测。')
    verify_snapshots(prediction.input_files)


def predict_next_levels(api, reconstruction, validation, calibration=None, *,
                        errors=None, allow_linear=False, step_fraction=.20):
    if reconstruction is None or validation is None:
        raise ValueError('请先计算配比，并验证本次混光测量。')
    if (not math.isfinite(step_fraction) or not .01 <= step_fraction <= .50):
        raise ValueError('单次调整范围应为当前档位的 1%–50%。')
    r, v = reconstruction, validation
    calibration, errors = calibration or {}, errors or {}
    if (v.target_signature != r.target_signature or
            v.reconstruction_signature != api.reconstruction_signature(r)):
        raise ValueError('本次测量与当前配比不一致，请重新验证。')
    units = [item.get('unit', '') for item in (*r.input_details, *v.input_details)]
    if (not r.units_compatible or not units or any(not unit for unit in units) or
            len(set(units)) != 1 or v.unit != r.unit or v.unit != units[0]):
        raise ValueError('档位预测需要标准、五色基底和实测的单位明确且一致；原始数值比较不能生成建议档位。')
    if len(v.actual_levels) != 5 or any(level is None for level in v.actual_levels):
        raise ValueError('请完整记录 LED1–LED5 的本次实际档位（关闭填 0），重新验证后预测。')
    current = np.array(api.parse_actual_led_levels(
        {spec.key: v.actual_levels[i] for i, spec in enumerate(api.COLOR_SPECS)}), dtype=int)
    snapshots = list(r.input_files + v.input_files)
    snapshots += [curve.input_file for curve in calibration.values() if hasattr(curve, 'input_file')]
    snapshots = tuple(dict.fromkeys(snapshots))
    verify_snapshots(snapshots)
    wave = v.wavelengths
    if wave[0] < r.wavelengths[0] or wave[-1] > r.wavelengths[-1]:
        raise ValueError('实测波段超出五色基底覆盖，不能外推。')
    matrix = np.column_stack([np.interp(wave, r.wavelengths, r.source_matrix[:, i])
                              for i in range(5)])
    maxima = np.max(matrix, axis=0)
    active = np.flatnonzero(current > 0)
    if not active.size:
        raise ValueError('五路均为 0，单次测量无法识别各路调光响应；请补测非零档位。')
    if any(maxima[i] <= 0 or not wave[0] <= r.peak_wavelengths[i] <= wave[-1] for i in active):
        raise ValueError('公共波段缺少某个开启通道的主峰，无法可靠分解；请补测包含各路主峰的光谱。')
    shapes = matrix / np.where(maxima > 0, maxima, 1)
    q = quadrature_weights(wave)
    sqrt_q = np.sqrt(q / q.sum())
    weighted = shapes[:, active] * sqrt_q[:, None]
    column_norms = np.linalg.norm(weighted, axis=0)
    normalized = weighted / column_norms
    condition = float(np.linalg.cond(normalized))
    if np.linalg.matrix_rank(normalized) < active.size or condition > MAX_NORMALIZED_CONDITION:
        raise ValueError('单路光谱过于相关，无法可靠区分混光贡献；请补做单路扰动测量。')
    scale = max(float(np.max(v.measured)), float(np.max(v.target)))
    if scale <= 0 or np.max(v.measured) <= 0:
        raise ValueError('本次实测没有有效光强，无法估计调光响应。')
    measured_norm = np.linalg.norm(v.measured / scale * sqrt_q)
    fit = lsq_linear(weighted, v.measured / scale * sqrt_q,
                     bounds=(0, np.inf), method='bvls', tol=1e-12, max_iter=1000)
    if not fit.success:
        raise ValueError('本次混光贡献分解未收敛。')
    amplitudes = np.zeros(5)
    amplitudes[active] = fit.x * scale
    decomposed = shapes @ amplitudes
    decomposition_error = float(np.linalg.norm((decomposed - v.measured) / scale * sqrt_q) / measured_norm)
    if decomposition_error > MAX_DECOMPOSITION_ERROR:
        raise ValueError(
            f'单路光谱无法充分解释本次混光（加权 L2 分解误差 {decomposition_error:.1%}，'
            f'模型门槛 {MAX_DECOMPOSITION_ERROR:.0%}）。请核对通道、背景、温度和测量条件，或补测单路响应。')

    warnings = ['需保持相同仪器、光路、测量量和稳定的热状态；单次混光只能校正当前工作点。',
                '假设各路谱形和响应比例在本轮范围内近似稳定，未建模的残差在本轮保持不变。',
                '模型预测未经过硬件复测，不保证完全重合；调档后重新采集并验证。']
    if wave[0] > 380 or wave[-1] < 780:
        warnings.append(f'只在 {wave[0]:g}–{wave[-1]:g} nm 公共波段预测，不能代表波段之外。')
    bounds, response_levels, response_values, methods, notes = [], [], [], [], []
    missing = set()
    for i, spec in enumerate(api.COLOR_SPECS):
        value = int(current[i])
        delta = max(1, int(math.floor(value * step_fraction)))
        low, high = max(0, value - delta), min(4095, value + delta)
        method, note = '', ''
        levels, values = np.array([value]), np.array([1.])
        if value == 0:
            low = high = value
            method, note = '保持关闭', '零档不能识别该路响应；本轮不自动开启'
        elif amplitudes[i] / scale * column_norms[list(active).index(i)] < (
                MIN_COMPONENT_SHARE * measured_norm):
            low = high = value
            method, note = '保持当前', '分解贡献过弱（<0.1% 加权谱范数），需单路补测'
        elif spec.key in errors:
            low = high = value
            method, note = '保持当前', '标定无效：' + errors[spec.key]
        elif spec.key in calibration:
            curve = calibration[spec.key]
            try:
                points = api._validated_calibration_points(curve)
                unit = getattr(curve, 'unit', '')
                if not unit or unit != v.unit:
                    raise ValueError('标定单位未知或不一致')
                levels = np.array([p[0] for p in points], dtype=float)
                values = np.array([p[1] for p in points], dtype=float)
                if not levels[0] <= value <= levels[-1]:
                    raise ValueError('本次实际档位超出标定量程')
                present = np.interp(value, levels, values)
                if present <= 0:
                    raise ValueError('本次档位的标定响应为零')
                values = values / present
                low, high = max(low, int(levels[0])), min(high, int(levels[-1]))
                method = '标定曲线＋本次混光'
                note = '按本次分解贡献校正幅度；不外推标定量程'
            except ValueError as exc:
                low = high = value
                method, note = '保持当前', str(exc)
        elif allow_linear:
            levels, values = np.array([0, 4095]), np.array([0., 4095 / value])
            method, note = '单点线性近似', '假设局部光强随 PWM 成比例；不是实测标定曲线'
        else:
            low = high = value
            method, note = '保持当前', '缺少单路标定；未启用线性近似'
            missing.add(spec.key)
        bounds.append((low, high))
        response_levels.append(levels)
        response_values.append(values)
        methods.append(method)
        notes.append(note)

    for i, spec in api.ENGINEERING_DISPLAY_SPECS:
        if bounds[i][0] == bounds[i][1]:
            warnings.append(f'{api.LED_CHANNEL[spec.key]}：{notes[i]}。')

    lower = np.array([np.interp(bound[0], levels, values) - 1 if bound[0] != bound[1] else 0
                      for bound, levels, values in zip(bounds, response_levels, response_values)])
    upper = np.array([np.interp(bound[1], levels, values) - 1 if bound[0] != bound[1] else 0
                      for bound, levels, values in zip(bounds, response_levels, response_values)])
    free = np.flatnonzero(upper - lower > 1e-12)
    if not free.size:
        missing_leds = [api.LED_CHANNEL[spec.key] for _, spec in api.ENGINEERING_DISPLAY_SPECS
                        if spec.key in missing]
        suffix = ('；缺少标定：' + '、'.join(missing_leds) + '。可明确启用线性近似后重试' if missing else '')
        raise ValueError('没有可预测调整的通道' + suffix + '。\n' + '\n'.join(warnings[2:]))
    components = shapes * amplitudes[None, :]
    solution = lsq_linear(components[:, free] / scale * sqrt_q[:, None],
                          (v.target - v.measured) / scale * sqrt_q,
                          bounds=(lower[free], upper[free]), method='bvls',
                          tol=1e-12, max_iter=1000)
    if not solution.success:
        raise ValueError('受限档位修正未收敛。')
    change = np.zeros(5)
    change[free] = solution.x
    candidates = []
    for i in range(5):
        low, high = bounds[i]
        values, levels = response_values[i], response_levels[i]
        if i not in free:
            candidates.append([int(current[i])])
            continue
        desired = np.clip(1 + change[i], np.interp(low, levels, values), np.interp(high, levels, values))
        right = min(int(np.searchsorted(values, desired, side='left')), len(values) - 1)
        if right == 0 or values[right] == desired:
            setting = levels[right]
        else:
            left = right - 1
            setting = levels[left] + (desired - values[left]) / (values[right] - values[left]) * (
                levels[right] - levels[left])
        # Check nearby integer settings and retain the actual vector as a fallback.
        candidates.append(sorted({int(current[i]), int(np.clip(math.floor(setting), low, high)),
                                  int(np.clip(math.ceil(setting), low, high))}))
    best_levels, best_predicted = current.copy(), v.measured.copy()
    best_error = float(np.dot(q, ((v.measured - v.target) / scale) ** 2))
    best_distance = 0
    for candidate in product(*candidates):
        ratios = np.array([np.interp(value, levels, values)
                           for value, levels, values in zip(candidate, response_levels, response_values)])
        ratios[[i for i in range(5) if i not in free]] = 1
        predicted = v.measured + components @ (ratios - 1)
        # An anchored residual can make a large downward change unphysical.
        # Reject it rather than clipping the predicted spectrum to invent a fit.
        if np.min(predicted) < -scale * 1e-12:
            continue
        predicted = np.maximum(predicted, 0)  # floating-point noise only
        error = float(np.dot(q, ((predicted - v.target) / scale) ** 2))
        distance = sum(abs(int(new) - int(old)) for new, old in zip(candidate, current))
        if error < best_error - max(1e-14, best_error * 1e-12) or (
                error == best_error and distance < best_distance):
            best_error, best_distance = error, distance
            best_levels, best_predicted = np.array(candidate), predicted
    if np.array_equal(best_levels, current):
        warnings.append('本轮没有找到可用的更优整数档位，建议保持当前并核查模型或补测。')
    if any(method == '单点线性近似' for method in methods):
        warnings.append('已明确启用未标定通道的单点线性近似；本次记录不能识别完整非线性曲线。')
    channels = []
    for i, spec in enumerate(api.COLOR_SPECS):
        note = notes[i]
        if bounds[i][0] != bounds[i][1] and best_levels[i] in bounds[i]:
            note += '；触及本轮允许边界'
        channels.append(PredictionChannel(spec.key, int(current[i]), int(best_levels[i]),
                                          *bounds[i], float(amplitudes[i]), methods[i], note))
    verify_snapshots(snapshots)
    return PredictionResult(
        wave, v.target, v.measured, best_predicted, decomposed, tuple(channels),
        api.calculate_metrics(v.target, v.measured, wave),
        api.calculate_metrics(v.target, best_predicted, wave), decomposition_error, condition,
        step_fraction, bool(allow_linear), v.unit,
        {key: {'points': list(curve), 'unit': getattr(curve, 'unit', ''),
               'mapping_source': getattr(curve, 'mapping_source', ''), 'error': errors.get(key, '')}
         for key, curve in calibration.items()}, tuple(warnings),
        input_signature(r, v, calibration, errors), snapshots, v.measured_source_path,
        v.validated_at, datetime.now().isoformat(timespec='seconds'))
