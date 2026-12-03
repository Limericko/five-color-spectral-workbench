"""CIE 1931 2° colorimetry and minimum-distance CCT in CIE 1960 uv.

Data: CIE DS.xvudnb9b (official 360–830 nm, 1 nm; MD5 verified).
CCT definition: CIE e-ILV 17-23-068, note 2 (minimum search).
The Planckian locus uses c2=0.014388 m K and the complete CMF data.
Published cross-check: Colour Ohno2013, uv=(.1978,.3122):
approximately 6507.47 K and +.00322335 Duv.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from optional_solvers import minimize_scalar

from runtime_support import resource_path

# MD5 of the official CIE CSV (360-830 nm, 1 nm). The distributed file uses
# CRLF; a Linux checkout with autocrlf unset contains the same lines with LF.
# Both variants are accepted so the checksum stays byte-exact per checkout
# instead of depending on git's line-ending conversion.
CMF_MD5 = '17cca777db64b17170f06f67ce9d3ab7'
CMF_MD5_LF = '5a60da02f27032ef3c050dfd1e913f0f'
CMF_MD5_VARIANTS = frozenset((CMF_MD5, CMF_MD5_LF))
CMF_DOI = '10.25039/CIE.DS.xvudnb9b'
CCT_MIN_K = 1000.0
CCT_MAX_K = 100000.0
# CIE applicability limit, not a product acceptance tolerance.
CCT_MAX_DISTANCE = 0.05
C2 = 0.014388


@dataclass(frozen=True)
class Chromaticity:
    x: float
    y: float
    up: float
    vp: float
    cct: float
    duv: float = math.nan
    cct_status: str = ''


def quadrature_weights(wavelengths: np.ndarray) -> np.ndarray:
    wave = np.asarray(wavelengths, dtype=float)
    if (wave.ndim != 1 or wave.size < 2 or not np.all(np.isfinite(wave))
            or np.any(np.diff(wave) <= 0)):
        raise ValueError('波长必须为至少两个严格递增的有限数值。')
    steps = np.diff(wave)
    return np.r_[steps[0] / 2, (steps[:-1] + steps[1:]) / 2, steps[-1] / 2]


@lru_cache(maxsize=1)
def load_cmf() -> np.ndarray:
    path = resource_path('data/reference/CIE_xyz_1931_2deg.csv')
    raw = path.read_bytes()
    if hashlib.md5(raw).hexdigest() not in CMF_MD5_VARIANTS:
        raise ValueError('CIE 参考数据校验失败，请重新安装完整发布包。')
    values = np.loadtxt(path, delimiter=',')
    if values.shape != (471, 4) or not np.array_equal(values[:, 0], np.arange(360, 831)):
        raise ValueError('CIE 参考数据范围或采样格式错误。')
    values.setflags(write=False)
    return values


def planckian_uv(temperature: float) -> np.ndarray:
    """Relative Planck spectrum: its scale cancels in chromaticity."""
    cmf = load_cmf()
    wavelengths_m = cmf[:, 0] * 1e-9
    spectrum = 1 / (wavelengths_m ** 5 * np.expm1(C2 / (wavelengths_m * temperature)))
    xyz = (spectrum * quadrature_weights(cmf[:, 0])) @ cmf[:, 1:]
    denominator = xyz[0] + 15 * xyz[1] + 3 * xyz[2]
    return np.array([4 * xyz[0] / denominator, 6 * xyz[1] / denominator])


@lru_cache(maxsize=1)
def _planck_grid():
    temperatures = np.geomspace(CCT_MIN_K, CCT_MAX_K, 161)
    return temperatures, np.array([planckian_uv(t) for t in temperatures])


def cct_duv(up: float, vp: float) -> tuple[float, float, str]:
    """Coarse global search + bounded refinement; signed Duv uses 1960 uv."""
    if not math.isfinite(up) or not math.isfinite(vp):
        return math.nan, math.nan, '无有效色度'
    uv = np.array([up, vp * (2 / 3)])
    temperatures, locus = _planck_grid()
    distances = np.sum((locus - uv) ** 2, axis=1)
    index = int(np.argmin(distances))
    if index in (0, len(temperatures) - 1):
        return math.nan, math.nan, '超出色温计算范围（1000–100000 K）'
    result = minimize_scalar(
        lambda log_t: float(np.sum((planckian_uv(math.exp(log_t)) - uv) ** 2)),
        bounds=(math.log(temperatures[index - 1]), math.log(temperatures[index + 1])),
        method='bounded', options={'xatol': 1e-12})
    if not result.success:
        return math.nan, math.nan, '色温搜索未收敛'
    temperature = math.exp(result.x)
    point = planckian_uv(temperature)
    tangent = planckian_uv(temperature * 1.00001) - planckian_uv(temperature / 1.00001)
    normal = np.array([tangent[1], -tangent[0]])
    difference = uv - point
    distance = float(np.linalg.norm(difference))
    duv = math.copysign(distance, float(np.dot(difference, normal)))
    if distance > CCT_MAX_DISTANCE:
        return math.nan, duv, '偏离普朗克轨迹超过 0.05，CCT 不适用'
    return temperature, duv, '最近普朗克轨迹搜索（CIE 1960 uv）'


def compute_chromaticity(wavelengths: np.ndarray, intensities: np.ndarray) -> Chromaticity:
    wave = np.asarray(wavelengths, dtype=float)
    values = np.asarray(intensities, dtype=float)
    weights = quadrature_weights(wave)
    if (values.shape != wave.shape or not np.all(np.isfinite(values))
            or np.any(values < 0)):
        raise ValueError('色度计算要求与波长等长的有限、非负光谱强度。')
    cmf = load_cmf()
    if wave[0] < cmf[0, 0] or wave[-1] > cmf[-1, 0]:
        raise ValueError('色度计算超出 CIE 参考数据 360–830 nm 范围，禁止外推。')
    # Interpolate the measured spectrum to CMF points, retaining its own points
    # and integration boundaries; never invent spectra outside the supplied band.
    grid = np.unique(np.r_[wave, cmf[(cmf[:, 0] > wave[0]) & (cmf[:, 0] < wave[-1]), 0]])
    spd = np.interp(grid, wave, values)
    # Relative scaling improves numerical stability without changing xy.
    if not np.any(spd > 0):
        return Chromaticity(*(math.nan,) * 5, duv=math.nan, cct_status='零光谱无色度')
    spd = spd / np.max(spd)
    xyz = np.array([
        np.dot(quadrature_weights(grid) * spd, np.interp(grid, cmf[:, 0], cmf[:, c]))
        for c in (1, 2, 3)])
    x, y = (xyz / xyz.sum())[:2]
    denominator = -2 * x + 12 * y + 3
    up, vp = 4 * x / denominator, 9 * y / denominator
    cct, duv, status = cct_duv(float(up), float(vp))
    if wave[0] > 380 or wave[-1] < 780:
        cct, duv, status = math.nan, math.nan, '局部波段：仅比较同波段 xy/u′v′，不报告 CCT'
    return Chromaticity(float(x), float(y), float(up), float(vp), cct, duv, status)


def chromaticity_distance(first: Chromaticity, second: Chromaticity) -> float:
    coordinates = (first.up, first.vp, second.up, second.vp)
    if not all(math.isfinite(value) for value in coordinates):
        return math.nan
    return math.hypot(first.up - second.up, first.vp - second.vp)
