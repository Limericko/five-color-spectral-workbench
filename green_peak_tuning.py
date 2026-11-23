"""Balance two peaks of one measured mixture using only green PWM feedback."""
from dataclasses import dataclass
import math
from pathlib import Path

import numpy as np

import spectral_core as api
from production_service import _require_acquisition


@dataclass(frozen=True)
class Peaks:
    green_nm: float
    green: float
    orange_nm: float
    orange: float

    @property
    def ratio(self):
        return self.green / self.orange


def mixed_columns(path):
    """Each intensity column is a separate acquisition; keep its original column identity."""
    path = Path(path)
    rows, snapshot = api._read_document(path)
    numeric = api._numeric_spectral_rows(rows, visible_only=False)
    count = max((len(row) - 1 for _, _, row in numeric), default=0)
    if not count:
        raise ValueError('没有波长及实测强度列')
    for col in range(1, count + 1):
        try:
            spectrum = api._intensity_spectrum(rows, numeric, snapshot, col, path.stem,
                                               allow_zero=False, visible_only=False)
            _require_acquisition(spectrum, '逐组调绿峰')
        except ValueError as exc:
            yield col, count, None, str(exc)
        else:
            yield col, count, spectrum, ''


GREEN_BAND = (500, 565)
ORANGE_BAND = (575, 615)
EQUAL_TOLERANCE = 0.0


def format_peak_ratio(ratio):
    text = f'{ratio:.4f}'
    return str(ratio) if text == '1.0000' and ratio != 1 else text


def measure_peak(spectrum, band, name):
    wave, values = spectrum.wavelengths, spectrum.intensities
    lo, hi = band
    if wave[0] > lo or wave[-1] < hi:
        raise ValueError(f'未覆盖{name}取峰区间')
    api._check_gaps(spectrum, lo, hi)
    inside = np.flatnonzero((wave >= lo) & (wave <= hi))
    if len(inside) < 3:
        raise ValueError(f'{name}区间采样不足')
    segment = values[inside]
    # Rising and falling edges enclose a real local maximum, including flat tops.
    slopes = np.diff(segment)
    edges = np.flatnonzero(slopes)
    peaks = [(left + 1 + right) // 2 for left, right in zip(edges, edges[1:])
             if slopes[left] > 0 and slopes[right] < 0]
    if not peaks:
        raise ValueError(f'{name}区间未检出独立峰，请核对波段')
    index = inside[max(peaks, key=lambda i: segment[i])]
    height = float(values[index])
    if not math.isfinite(height) or height <= 0:
        raise ValueError(f'{name}高度须大于零')
    return float(wave[index]), height


def measure_peaks(spectrum, green_band=GREEN_BAND, orange_band=ORANGE_BAND):
    if not green_band[0] < green_band[1] < orange_band[0] < orange_band[1]:
        raise ValueError('两个取峰区间须递增且分开')
    return Peaks(*measure_peak(spectrum, green_band, '绿峰'), *measure_peak(spectrum, orange_band, '橙峰'))


def green_advice(ratio, current, tolerance, previous=None):
    """One reading gives a trial step; two readings of the same group give a local slope."""
    if not math.isfinite(ratio) or ratio <= 0:
        raise ValueError('峰高比无效')
    if current is not None and (type(current) is not int or not 0 <= current <= 4095):
        raise ValueError('实际 G 须为 0–4095 整数')
    if ratio == 1:
        return current, '已等高'
    if 1 - tolerance <= ratio <= 1 + tolerance:
        return current, '容差内'
    direction = 1 if ratio < 1 else -1
    if current is None:
        return None, ('升 G' if direction > 0 else '降 G') + ' · 填实际 G 可得试调档'
    limit = max(1, math.ceil(current * .05))
    change, note = 1 + int(min(1., abs(1 - ratio) / ratio) * current), '小步试调'
    if previous is not None and current != previous[0]:
        if abs(current - previous[0]) == 1 and (ratio - 1) * (previous[1] - 1) < 0:
            return None, '相邻整数档已跨过等高点，请复核'
        slope = (ratio - previous[1]) / (current - previous[0])
        if slope <= 0:
            return None, '复测响应未随 G 增大，请核对档位并复测'
        change, note = round(abs((1 - ratio) / slope)), '按两次实测估算'
    step = min(limit, max(1, change))
    suggested = min(4095, max(0, current + direction * step))
    if suggested == current:
        return None, 'G 已到边界'
    return suggested, note
