# -*- coding: utf-8 -*-
"""五色光源重建与实测验证桌面工具。

本模块是独立于 GUI 的数值核心；桌面入口仅转发这里的类型和函数。

模型假设：五路单色光谱均在各自最大 PWM、相同测量条件下采集，
目标光谱可以近似表示为五路单色光谱的非负线性叠加。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from runtime_support import (
    APP_VERSION, BUILD_LABEL, FileSnapshot, application_directory, build_information,
    file_snapshot, log_exception, report_fatal_error, resource_path, verify_snapshots,
)
try:
    import feedback_prediction
    import numpy as np
    from optional_solvers import lsq_linear, nnls
    from spectral_colorimetry import (
        CMF_DOI, CMF_MD5, Chromaticity, chromaticity_distance, compute_chromaticity,
        load_cmf, quadrature_weights,
    )
except Exception:
    log_exception('计算依赖加载失败')
    raise

VISIBLE_MIN_NM = 380.0
VISIBLE_MAX_NM = 780.0
# 五色峰值波长最小间距（nm）：低于此值无法可靠地按峰值升序识别紫/蓝/绿/橙/红
MIN_PEAK_SEPARATION_NM = 5.0


@dataclass(frozen=True)
class ColorSpec:
    key: str
    display_name: str
    aliases: tuple[str, ...]
    plot_color: str


COLOR_SPECS: tuple[ColorSpec, ...] = (
    ColorSpec('violet', '紫光', ('紫', '紫光', 'violet', 'purple'), '#7b2cbf'),
    ColorSpec('blue', '蓝光', ('蓝', '蓝光', 'blue'), '#1976d2'),
    ColorSpec('green', '绿光', ('绿', '绿光', 'green'), '#2e7d32'),
    ColorSpec('orange', '橙光', ('橙', '橙光', 'orange', 'amber', '琥珀'), '#ef6c00'),
    ColorSpec('red', '红光', ('红', '红光', 'red'), '#c62828'),
)

# LED 控制器通道映射：LED1=红、LED2=橙、LED3=绿、LED4=蓝、LED5=紫
LED_CHANNEL = {'red': 'LED1', 'orange': 'LED2', 'green': 'LED3', 'blue': 'LED4', 'violet': 'LED5'}
# Retain the source-matrix index while presenting channels in controller order.
ENGINEERING_DISPLAY_SPECS = tuple(sorted(enumerate(COLOR_SPECS), key=lambda pair: LED_CHANNEL[pair[1].key]))


@dataclass(frozen=True, eq=False)
class Spectrum:
    wavelengths: np.ndarray
    intensities: np.ndarray
    name: str = ''
    unit: str = ''
    metadata: tuple[tuple[str, str], ...] = ()
    warnings: tuple[str, ...] = ()
    input_file: FileSnapshot | None = None

    def __post_init__(self):
        wave = np.array(self.wavelengths, dtype=float, copy=True)
        values = np.array(self.intensities, dtype=float, copy=True)
        quadrature_weights(wave)
        if (values.shape != wave.shape or not np.all(np.isfinite(values))
                or np.any(values < 0)):
            raise ValueError('光谱强度必须与波长等长、有限且非负。')
        wave.setflags(write=False)
        values.setflags(write=False)
        object.__setattr__(self, 'wavelengths', wave)
        object.__setattr__(self, 'intensities', values)


@dataclass(frozen=True)
class BandMetric:
    lower_nm: float
    upper_nm: float
    rmse: float
    integral_difference: float


@dataclass(frozen=True)
class FitMetrics:
    rmse: float
    mae: float
    max_abs_error: float
    relative_rmse_percent: float
    correlation: float
    r_squared: float
    l2_residual: float
    optimal_scale: float = 1.0
    scaled_rmse: float = math.nan
    reference_integral: float = math.nan
    candidate_integral: float = math.nan
    integral_error_percent: float = math.nan
    weighting: str = '等采样点权重'
    bands: tuple[BandMetric, ...] = ()


@dataclass(frozen=True)
class ReconstructionResult:
    wavelengths: np.ndarray
    target: np.ndarray
    source_matrix: np.ndarray
    coefficients: np.ndarray
    diagnostic_coefficients: np.ndarray
    peak_wavelengths: np.ndarray
    maximum_peak_intensities: np.ndarray
    target_peak_intensities: np.ndarray
    energy_shares: np.ndarray
    reconstructed: np.ndarray
    residual: np.ndarray
    metrics: FitMetrics
    diagnostic_metrics: FitMetrics
    target_chromaticity: Chromaticity
    reconstructed_chromaticity: Chromaticity
    matrix_rank: int = 0
    matrix_condition: float = math.nan
    normalized_condition: float = math.nan
    peak_valid: tuple[bool, ...] = ()
    warnings: tuple[str, ...] = ()
    unit: str = ''
    input_files: tuple[FileSnapshot, ...] = ()
    input_details: tuple[dict, ...] = ()
    target_signature: str = ''
    units_compatible: bool = True


@dataclass(frozen=True)
class ValidationResult:
    wavelengths: np.ndarray
    target: np.ndarray
    measured: np.ndarray
    theoretical: np.ndarray | None
    residual: np.ndarray
    metrics: FitMetrics
    measured_chromaticity: Chromaticity
    # 按 COLOR_SPECS 顺序保存本次验证的实际档位快照；None 表示未记录。
    actual_levels: tuple[int | None, ...] = ()
    measured_source_path: str = ''
    validated_at: str = ''
    target_chromaticity: Chromaticity | None = None
    theoretical_metrics: FitMetrics | None = None
    theoretical_chromaticity: Chromaticity | None = None
    warnings: tuple[str, ...] = ()
    unit: str = ''
    input_files: tuple[FileSnapshot, ...] = ()
    input_details: tuple[dict, ...] = ()
    target_signature: str = ''
    reconstruction_signature: str = ''


def _decode_text(raw: bytes) -> str:
    encodings = ('utf-16',) if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else (
        'utf-8-sig', 'gb18030')
    for encoding in encodings:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    # Some OHSP exports append binary instrument-identification bytes to
    # the model field. Only discard that suffix; decode the rest strictly.
    header, newline, body = raw.partition(b'\n')
    model = re.fullmatch(rb'(' + '类型,OHSP'.encode('gb18030') +
                         rb'[A-Za-z0-9_-]+)[\x00-\x08][^,\r\n]*\r?', header)
    if model and newline:
        try:
            return (model[1] + newline + body).decode('gb18030')
        except UnicodeDecodeError:
            pass
    raise ValueError('无法识别文件编码，请另存为 UTF-8 或 GB18030 文本。')


def _read_text(path: str | Path) -> str:
    return _decode_text(Path(path).read_bytes())


def _read_document(path: str | Path):
    raw = Path(path).read_bytes()
    return _rows_from_text(_decode_text(raw)), file_snapshot(path, raw)


def _detect_delimiter(text: str) -> str:
    lines = [line.strip() for line in text.splitlines()[:80] if line.strip()]
    if not lines:
        return ','
    candidates = (',', '\t', ';')
    return max(candidates, key=lambda delimiter: sum(line.count(delimiter) for line in lines))


def _rows_from_text(text: str) -> list[list[str]]:
    delimiter = _detect_delimiter(text)
    return list(csv.reader(io.StringIO(text), delimiter=delimiter))


def _as_float(value: str) -> float | None:
    cleaned = value.strip().replace('\ufeff', '')
    if not cleaned:
        return None
    try:
        number = float(cleaned)
    except ValueError:
        return None
    if math.isfinite(number):
        return number
    return None


def _as_wavelength(value: str) -> float | None:
    """读取 380、380.0 或 380nm 等常见波长写法。"""
    cleaned = value.strip().replace('\ufeff', '').casefold()
    match = re.fullmatch(
        r'([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(?:nm)?', cleaned)
    if not match:
        return None
    return _as_float(match.group(1))


def _build_spectrum(
    wavelengths: Iterable[float],
    intensities: Iterable[float],
    name: str,
    *,
    unit: str = '',
    metadata: tuple[tuple[str, str], ...] = (),
    warnings: Sequence[str] = (),
    input_file: FileSnapshot | None = None,
    allow_zero: bool = False,
    visible_only: bool = True,
) -> Spectrum:
    wave = np.asarray(list(wavelengths), dtype=float)
    intensity = np.asarray(list(intensities), dtype=float)
    if wave.ndim != 1 or intensity.shape != wave.shape:
        raise ValueError('波长和强度必须为等长的一维数据。')
    notes = list(warnings)
    if not visible_only:
        # Single-point indexing must not silently shift after clipping, sorting or cleaning.
        if (len(wave) < 2 or not np.all(np.isfinite(wave))
                or not np.all(np.isfinite(intensity)) or np.any(wave <= 0)
                or np.any(np.diff(wave) <= 0) or np.any(intensity < 0)):
            raise ValueError('原始点号光谱要求波长严格递增且不重复、强度有限非负；请检查缺测或无效数据。')
        if not allow_zero and not np.any(intensity > 0):
            raise ValueError('原始光谱强度全零。')
        notes.append(f'保留原始点号与全波段 {wave[0]:g}–{wave[-1]:g} nm；{len(wave)}点')
        return Spectrum(wave, intensity, name, unit, metadata, tuple(notes), input_file)
    finite = np.isfinite(wave) & np.isfinite(intensity)
    if np.any(~finite):
        notes.append(f'已剔除 {int(np.sum(~finite))} 行缺测或非有限值')
    valid = (finite
             & (wave >= VISIBLE_MIN_NM) & (wave <= VISIBLE_MAX_NM))
    wave = wave[valid]
    # 光谱仪暗电流校正可能产生微小负值；物理光谱强度统一按非负处理。
    negatives = int(np.sum(intensity[valid] < 0))
    if negatives:
        notes.append(f'{negatives} 个负强度已裁剪为 0（原始文件未修改）')
    intensity = np.maximum(intensity[valid], 0.0)
    if wave.size < 2:
        raise ValueError(
            f"{name or '光谱'}中没有足够的 {VISIBLE_MIN_NM:.0f}–{VISIBLE_MAX_NM:.0f} nm 数据。")
    order = np.argsort(wave)
    wave = wave[order]
    intensity = intensity[order]
    unique_wave, inverse = np.unique(wave, return_inverse=True)
    if unique_wave.size != wave.size:
        notes.append(f'合并 {wave.size - unique_wave.size} 个重复波长，强度取平均')
        totals = np.zeros(unique_wave.size, dtype=float)
        counts = np.zeros(unique_wave.size, dtype=float)
        np.add.at(totals, inverse, intensity)
        np.add.at(counts, inverse, 1.0)
        wave = unique_wave
        intensity = totals / counts
    if wave.size < 2:
        raise ValueError(f'{name or "光谱"}合并重复值后不足两个独立波长。')
    if not allow_zero and not np.any(intensity > 0):
        raise ValueError(f"{name or '光谱'}的可见光波段强度全部为 0。")
    steps = np.diff(wave)
    notes.append(
        f'有效波段 {wave[0]:g}–{wave[-1]:g} nm；{wave.size} 点；'
        f'最大间隔 {np.max(steps):g} nm')
    if np.max(steps) > 5:
        notes.append('采样间隔超过 5 nm，窄带峰形和色度可能受采样分辨率限制')
    if wave[0] > VISIBLE_MIN_NM or wave[-1] < VISIBLE_MAX_NM:
        notes.append('未覆盖完整 380–780 nm，评价仅适用于公共波段')
    if not unit:
        notes.append('未识别强度单位；请确认测量条件与强度量可比')
    return Spectrum(wave, intensity, name, unit, metadata, tuple(notes), input_file)


def _numeric_spectral_rows(rows, wavelength_column=0, *, visible_only=True):
    nonempty = [row for row in rows if any(cell.strip() for cell in row)]
    if nonempty and nonempty[0][0].strip().casefold() in (
            'mode', 'level', 'pwm', '档位', '序号', 'index'):
        raise ValueError('所选文件是档位/数值表，不能作为波长光谱读取。')
    result = []
    for number, original in enumerate(rows, 1):
        row = list(original)
        while row and not row[-1].strip():
            row.pop()
        if len(row) <= wavelength_column:
            continue
        wave = _as_wavelength(row[wavelength_column])
        if wave is not None and (VISIBLE_MIN_NM <= wave <= VISIBLE_MAX_NM if visible_only else wave > 0):
            result.append((number, wave, row))
    return result


SPECTRUM_PROVENANCE_FIELDS = frozenset({
    '记录类型', '类型', '数据类型', '数据性质', '光谱类型', '数据来源', '来源', '数据说明',
    'type', 'record type', 'data type', 'spectrum type', 'data source', 'source', 'provenance',
})
SPECTRUM_ORIGIN_FLAGS = frozenset({'simulated', 'synthetic', 'predicted', '模拟', '仿真', '预测'})


def _spectrum_metadata(rows, column):
    metadata = []
    unit = ''
    for row in rows:
        if not row or not row[0].strip() or _as_wavelength(row[0]) is not None:
            continue
        key = row[0].strip()
        field = key.casefold().replace('_', ' ')
        value = row[column].strip() if column < len(row) else ''
        # A single provenance value describes the file, including later intensity columns.
        if (column > 1 and (field in SPECTRUM_PROVENANCE_FIELDS or field in SPECTRUM_ORIGIN_FLAGS)
                and len(row) > 1 and not any(cell.strip() for cell in row[2:])):
            value = row[1].strip()
        if value:
            metadata.append((key, value))
        # Only inspect spectral/explicit-unit headers, not luminous-flux metadata.
        if any(token in key.casefold() for token in (
                'spectrum data', '波长', 'wavelength', '强度', 'intensity', '单位')):
            text = (key + ' ' + value).replace('²', '2').replace('^2', '2')
            text = text.replace('μ', 'u').replace('µ', 'u').replace(' ', '')
            match = re.search(r'(?<![A-Za-z])(?:mW|uW|W)/(?:m2/|cm2/)?nm', text)
            if match:
                unit = match.group()
            elif re.search(r'counts|计数|a\.u\.', text, flags=re.I):
                unit = 'counts/a.u.'
    # Workbench OHSP exports before RC27 used the same database samples
    # but did not yet write an explicit unit row.
    if (not unit and ('来源', 'OHSP 实测') in metadata
            and not any('单位' in key for key, _ in metadata)):
        fields = dict(metadata)
        if (fields.get('波长(nm)') == '光谱值（数据库原值）'
                or fields.get('采集类型') in ('单路标定', '五色基底')):
            unit = 'counts/a.u.'
    return unit, tuple(metadata)


def _float_or_nan(text):
    value = _as_float(text)
    return math.nan if value is None else value


def load_single_spectrum(
    path: str | Path, name: str | None = None, *, intensity_column: int | None = None,
    allow_zero: bool = False,
    visible_only: bool = True,
) -> Spectrum:
    """多测量列必须显式指定强度列（从 1 开始，波长列为 0）。"""
    path = Path(path)
    rows, snapshot = _read_document(path)
    numeric = _numeric_spectral_rows(rows, visible_only=visible_only)
    max_column = max((len(row) - 1 for _, _, row in numeric), default=0)
    if intensity_column is None:
        if max_column > 1:
            raise ValueError(
                f'文件含 {max_column} 个数据列，请显式填写强度列编号（波长之后第 1 列起）。')
        intensity_column = 1
    if (isinstance(intensity_column, bool) or not isinstance(intensity_column, int)
            or not 1 <= intensity_column <= max_column):
        raise ValueError('所选强度列不存在，或文件没有有效光谱数据。')
    return _intensity_spectrum(rows, numeric, snapshot, intensity_column, name or path.stem,
                               allow_zero=allow_zero, visible_only=visible_only)


def _intensity_spectrum(rows, numeric, snapshot, intensity_column, name, *, allow_zero, visible_only):
    unit, metadata = _spectrum_metadata(rows, intensity_column)
    return _build_spectrum(
        [wave for _, wave, _ in numeric],
        [_float_or_nan(row[intensity_column]) if len(row) > intensity_column else math.nan
         for _, _, row in numeric],
        name, unit=unit, metadata=metadata + (('选择的强度列', str(intensity_column)),),
        input_file=snapshot, allow_zero=allow_zero, visible_only=visible_only)


def _normalize_header(value: str) -> str:
    return re.sub(r'[\s_\-—()（）\[\]【】/\\]+', '', value).casefold()


def _find_header_column(headers: Sequence[str], aliases: Sequence[str]) -> int | None:
    # 精确匹配优先；随后按别名长度降序做前缀匹配，降低短别名（如“紫”）误匹配风险。
    normalized_aliases = sorted(
        (_normalize_header(alias) for alias in aliases), key=len, reverse=True)
    for index, header in enumerate(headers):
        if _normalize_header(header) in normalized_aliases:
            return index
    for index, header in enumerate(headers):
        normalized = _normalize_header(header)
        if any(normalized.startswith(alias) for alias in normalized_aliases):
            return index
    return None


def load_combined_sources(path: str | Path) -> dict[str, Spectrum]:
    """读取带颜色表头的宽表，或光谱仪导出的五次测量汇总文件。"""
    path = Path(path)
    rows, snapshot = _read_document(path)
    header_row = -1
    columns: dict[str, int] = {}
    for row_index, row in enumerate(rows):
        wavelength_column = _find_header_column(
            row, ('波长', 'wavelength', 'wave', 'lambda', 'nm'))
        if wavelength_column is None:
            continue
        candidate = {'wavelength': wavelength_column}
        for spec in COLOR_SPECS:
            column = _find_header_column(row, spec.aliases)
            if column is None:
                continue
            candidate[spec.key] = column
        if len(candidate) != len(COLOR_SPECS) + 1:
            continue
        columns = candidate
        header_row = row_index
        break
    if header_row < 0:
        return _load_numbered_five_source_export(rows, path, snapshot)
    if len(set(columns.values())) != len(columns):
        raise ValueError('波长与五色表头必须对应不同列。')

    wavelengths: list[float] = []
    values: dict[str, list[float]] = {spec.key: [] for spec in COLOR_SPECS}
    max_column = max(columns.values())
    for _, wavelength, row in _numeric_spectral_rows(
            rows[header_row + 1:], columns['wavelength']):
        row_values = {
            spec.key: _float_or_nan(row[columns[spec.key]])
            if len(row) > columns[spec.key] else math.nan for spec in COLOR_SPECS}
        wavelengths.append(wavelength)
        for spec in COLOR_SPECS:
            values[spec.key].append(float(row_values[spec.key]))
    result = {}
    for spec in COLOR_SPECS:
        unit, metadata = _spectrum_metadata(rows, columns[spec.key])
        result[spec.key] = _build_spectrum(
            wavelengths, values[spec.key], f'{path.stem}-{spec.display_name}',
            unit=unit, metadata=metadata, input_file=snapshot)
    return result


def _load_numbered_five_source_export(
    rows: Sequence[Sequence[str]],
    path: Path,
    snapshot: FileSnapshot | None = None,
) -> dict[str, Spectrum]:
    """解析表头为 No,1,2,3,4,5 且波长写成 380nm 的仪器汇总文件。"""
    wavelengths: list[float] = []
    column_values: list[list[float]] = [[] for _ in COLOR_SPECS]
    for row_number, wavelength, row in _numeric_spectral_rows(rows):
        if len(row) > len(COLOR_SPECS) + 1:
            raise ValueError(f'第 {row_number} 行超过五个光谱列，请使用明确的五色表头。')
        values = [_float_or_nan(row[index + 1]) if index + 1 < len(row) else math.nan
                  for index in range(len(COLOR_SPECS))]
        wavelengths.append(wavelength)
        for index, value in enumerate(values):
            column_values[index].append(float(value))
    if len(wavelengths) < 10:
        raise ValueError(
            '无法识别五色光谱文件。请选择光谱仪导出的五次测量汇总 CSV，'
            '或使用“波长,紫光,蓝光,绿光,红光,橙光”格式。')
    unnamed_spectra = [
        _build_spectrum(wavelengths, values, f'{path.stem}-第{index + 1}列',
                        unit=_spectrum_metadata(rows, index + 1)[0],
                        metadata=_spectrum_metadata(rows, index + 1)[1],
                        input_file=snapshot)
        for index, values in enumerate(column_values)
    ]
    detected = sorted(
        unnamed_spectra,
        key=lambda spectrum: float(spectrum.wavelengths[np.argmax(spectrum.intensities)]))
    peak_wavelengths = [
        float(spectrum.wavelengths[int(np.argmax(spectrum.intensities))])
        for spectrum in detected
    ]
    # 峰值必须落在合理的五色顺序区间，避免宽谱/噪声列被静默错配。
    expected_ranges = ((380, 470), (400, 520), (480, 600), (540, 680), (580, 780))
    if any(not (low <= peak <= high)
           for (low, high), peak in zip(expected_ranges, peak_wavelengths)):
        raise ValueError('五列光谱峰值不符合紫、蓝、绿、橙、红的典型波段，请使用带颜色表头的文件。')
    if any(right - left < MIN_PEAK_SEPARATION_NM
           for left, right in zip(peak_wavelengths, peak_wavelengths[1:])):
        raise ValueError(
            f'五列光谱的峰值波长过于接近（最小间距 < {MIN_PEAK_SEPARATION_NM:.1f} nm），'
            '无法可靠判断紫、蓝、绿、橙、红的对应关系。')
    return {
        spec.key: replace(
            spectrum, name=f'{path.stem}-{spec.display_name}（峰值约 {peak:.1f} nm）',
            warnings=spectrum.warnings + ('颜色由峰位识别，请核对 LED 通道',))
        for spec, spectrum, peak in zip(COLOR_SPECS, detected, peak_wavelengths)
    }


def save_combined_template(path: str | Path) -> None:
    """生成可直接填入五路强度的 1 nm 合并模板。"""
    path = Path(path)
    with path.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('波长(nm)', *(spec.display_name for _, spec in ENGINEERING_DISPLAY_SPECS)))
        for wavelength in range(int(VISIBLE_MIN_NM), int(VISIBLE_MAX_NM) + 1):
            writer.writerow([wavelength, '', '', '', '', ''])


def _validate_source_mapping(sources: Mapping[str, Spectrum]) -> None:
    missing = [spec.display_name for _, spec in ENGINEERING_DISPLAY_SPECS if spec.key not in sources]
    if missing:
        raise ValueError(f"缺少单色光谱：{'、'.join(missing)}。")


def spectrum_signature(spectrum: Spectrum) -> str:
    digest = hashlib.sha256()
    digest.update(spectrum.wavelengths.astype('<f8').tobytes())
    digest.update(spectrum.intensities.astype('<f8').tobytes())
    digest.update(spectrum.unit.encode('utf-8'))
    return digest.hexdigest()


def reconstruction_signature(result: ReconstructionResult) -> str:
    digest = hashlib.sha256(result.target_signature.encode('ascii'))
    for values in (result.wavelengths, result.reconstructed, result.coefficients):
        digest.update(np.asarray(values, dtype='<f8').tobytes())
    return digest.hexdigest()


def _input_files(spectra) -> tuple[FileSnapshot, ...]:
    return tuple(dict.fromkeys(
        spectrum.input_file for spectrum in spectra if spectrum.input_file is not None))


def _spectrum_details(spectrum):
    return {'name': spectrum.name, 'unit': spectrum.unit,
            'metadata': dict(spectrum.metadata), 'warnings': spectrum.warnings,
            'metadata_rows': spectrum.metadata,
            'wavelength_nm': [float(spectrum.wavelengths[0]), float(spectrum.wavelengths[-1])],
            'points': int(spectrum.wavelengths.size),
            'input_file': asdict(spectrum.input_file) if spectrum.input_file else None,
            'spectrum_sha256': spectrum_signature(spectrum)}


def _check_units(spectra, allow_unit_mismatch=False):
    known = {s.unit for s in spectra if s.unit}
    if len(known) > 1:
        message = '光谱强度单位不一致：' + '、'.join(sorted(known))
        if not allow_unit_mismatch:
            raise ValueError(message + '。请统一测量量，或明确选择“仅比较原始数值”。')
        return '原始数值（单位不一致）', False, (message + '；仅比较数值，目标档位不可用',)
    unit = next(iter(known), '')
    notes = () if all(s.unit for s in spectra) else ('部分光谱单位未知，尚未验证物理量可比性',)
    return unit, True, notes


def _check_gaps(spectrum: Spectrum, lower: float, upper: float) -> None:
    steps = np.diff(spectrum.wavelengths)
    # This detects missing intervals relative to the file's own sampling.
    # Regular coarse sampling is reported, not confused with missing intervals.
    limit = max(10.0, 3 * float(np.median(steps)))
    crossing = (spectrum.wavelengths[:-1] < upper) & (spectrum.wavelengths[1:] > lower)
    if np.any(crossing & (steps > limit)):
        index = int(np.flatnonzero(crossing & (steps > limit))[0])
        raise ValueError(
            f'{spectrum.name or "光谱"}存在采样缺口 '
            f'{spectrum.wavelengths[index]:g}–{spectrum.wavelengths[index + 1]:g} nm，'
            '请补充数据或选择连续波段，禁止跨缺口插值。')


def _coverage_note(wavelengths):
    coverage = (wavelengths[-1] - wavelengths[0]) / (VISIBLE_MAX_NM - VISIBLE_MIN_NM) * 100
    return (
        f'评价波段 {wavelengths[0]:g}–{wavelengths[-1]:g} nm；'
        f'相对 380–780 nm 的波段跨度覆盖率 {coverage:.2f}%；'
        f'采样点 {len(wavelengths)}（覆盖率不代表采样分辨率）')


def align_sources_to_target(
    target: Spectrum,
    sources: Mapping[str, Spectrum],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """以目标光谱的波长点为基准，并在线性插值后对齐五路光谱。"""
    _validate_source_mapping(sources)
    spectra = [sources[spec.key] for spec in COLOR_SPECS]
    lower = max([target.wavelengths[0]] + [source.wavelengths[0] for source in spectra])
    upper = min([target.wavelengths[-1]] + [source.wavelengths[-1] for source in spectra])
    for spectrum in [target] + spectra:
        _check_gaps(spectrum, lower, upper)
    mask = (target.wavelengths >= lower) & (target.wavelengths <= upper)
    wavelengths = target.wavelengths[mask]
    target_values = target.intensities[mask]
    if wavelengths.size < 10:
        raise ValueError('目标光谱与五路单色光谱的公共波段少于 10 个采样点。')
    matrix = np.column_stack([
        np.interp(wavelengths, source.wavelengths, source.intensities)
        for source in spectra
    ])
    if np.any(matrix < 0):
        matrix = np.maximum(matrix, 0.0)
    if np.any(target_values < 0):
        target_values = np.maximum(target_values, 0.0)
    return wavelengths, target_values, matrix


def calculate_metrics(
    reference: np.ndarray, candidate: np.ndarray, wavelengths: np.ndarray | None = None,
) -> FitMetrics:
    reference = np.asarray(reference, dtype=float)
    candidate = np.asarray(candidate, dtype=float)
    if (reference.ndim != 1 or reference.shape != candidate.shape or reference.size < 2
            or not np.all(np.isfinite(reference)) or not np.all(np.isfinite(candidate))):
        raise ValueError('评价光谱必须具有相同长度，且至少包含两个点。')
    if wavelengths is None:
        q = np.ones(reference.size)
    else:
        wavelengths = np.asarray(wavelengths, dtype=float)
        if wavelengths.shape != reference.shape:
            raise ValueError('波长与评价光谱长度不一致。')
        q = quadrature_weights(wavelengths)
    weights = q / np.sum(q)
    residual = reference - candidate
    squared_error = float(np.dot(q, residual ** 2))
    rmse = float(np.sqrt(np.dot(weights, residual ** 2)))
    mae = float(np.dot(weights, np.abs(residual)))
    max_abs_error = float(np.max(np.abs(residual)))
    mean_abs_reference = float(np.dot(weights, np.abs(reference)))
    # 相对 RMSE 分母取 |reference| 的均值——这是“相对误差”的常用（非唯一）定义之一。
    relative_rmse = (
        float(rmse / mean_abs_reference * 100.0) if mean_abs_reference > 0 else math.nan)
    reference_centered = reference - np.dot(weights, reference)
    candidate_centered = candidate - np.dot(weights, candidate)
    denominator = float(
        np.sqrt(np.dot(q, reference_centered ** 2) * np.dot(q, candidate_centered ** 2)))
    correlation = (
        float(np.dot(q, reference_centered * candidate_centered) / denominator)
        if denominator > 0 else math.nan)
    total_variance = float(np.dot(q, reference_centered ** 2))
    r_squared = (
        float(1.0 - squared_error / total_variance) if total_variance > 0 else math.nan)
    # 整体最优尺度：给 candidate 乘一个最优标量后与 reference 对齐，
    # 用于把“形状误差”与“幅度误差”分离开来。
    candidate_norm = float(np.dot(q, candidate ** 2))
    optimal_scale = (
        float(np.dot(q, reference * candidate) / candidate_norm)
        if candidate_norm > 0 else 1.0)
    scaled_rmse = float(np.sqrt(np.dot(weights, (reference - optimal_scale * candidate) ** 2)))
    reference_integral = candidate_integral = integral_error = math.nan
    bands = []
    if wavelengths is not None:
        reference_integral = float(np.dot(q, reference))
        candidate_integral = float(np.dot(q, candidate))
        if reference_integral != 0:
            integral_error = (candidate_integral / reference_integral - 1) * 100
        for low, high in zip((380, 450, 500, 550, 600, 650, 700),
                             (450, 500, 550, 600, 650, 700, 780)):
            low, high = max(low, wavelengths[0]), min(high, wavelengths[-1])
            if low >= high:
                continue
            grid = np.unique(np.r_[low, wavelengths[(wavelengths > low) & (wavelengths < high)], high])
            errors = np.interp(grid, wavelengths, residual)
            band_q = quadrature_weights(grid)
            bands.append(BandMetric(
                float(low), float(high), float(np.sqrt(np.dot(band_q, errors ** 2) / band_q.sum())),
                float(-np.dot(band_q, errors))))
    return FitMetrics(
        rmse, mae, max_abs_error, relative_rmse, correlation, r_squared,
        float(np.sqrt(squared_error)), optimal_scale, scaled_rmse,
        reference_integral, candidate_integral, integral_error,
        '波长梯形积分权重' if wavelengths is not None else '等采样点权重', tuple(bands))


def _trapezoid(y: np.ndarray, x: np.ndarray) -> float:
    """梯形数值积分，兼容 NumPy 1.x/2.x。"""
    trapezoid = getattr(np, 'trapezoid', None)
    if trapezoid is not None:
        return float(trapezoid(y, x))
    return float(np.trapz(y, x))


# 色度计算使用 spectral_colorimetry 中校验过的官方 1 nm CIE 数据。


def solve_reconstruction(
    target: Spectrum,
    sources: Mapping[str, Spectrum],
    *,
    allow_unit_mismatch: bool = False,
) -> ReconstructionResult:
    """求解 0～1 目标贡献系数，并计算各颜色需要达到的峰值强度。"""
    wavelengths, target_values, matrix = align_sources_to_target(target, sources)
    spectra = [target] + [sources[spec.key] for spec in COLOR_SPECS]
    unit, units_compatible, unit_notes = _check_units(spectra, allow_unit_mismatch)

    maxima = np.max(matrix, axis=0)
    if np.any(maxima <= 0):
        bad = [
            spec.display_name for index, spec in ENGINEERING_DISPLAY_SPECS
            if maxima[index] <= 0
        ]
        raise ValueError(f"以下单色光谱没有有效强度：{'、'.join(bad)}。")

    sqrt_q = np.sqrt(quadrature_weights(wavelengths))
    numerical_scale = max(float(np.max(matrix)), float(np.max(target_values)))
    weighted_matrix = matrix / numerical_scale * sqrt_q[:, None]
    weighted_target = target_values / numerical_scale * sqrt_q
    rank = int(np.linalg.matrix_rank(weighted_matrix))
    condition = float(np.linalg.cond(weighted_matrix))
    normalized_condition = float(np.linalg.cond(
        weighted_matrix / np.linalg.norm(weighted_matrix, axis=0)))
    notes = list(unit_notes) + [_coverage_note(wavelengths)]
    if rank < len(COLOR_SPECS):
        notes.append('光谱基底秩不足，通道系数可能不唯一；无上限诊断不代表单路硬件能力')
    elif normalized_condition > 1e6:
        notes.append('光谱基底近似相关，系数对测量误差敏感')
    try:
        diagnostic_coefficients, _ = nnls(weighted_matrix, weighted_target)
    except RuntimeError:
        diagnostic = lsq_linear(weighted_matrix, weighted_target, bounds=(0, np.inf), method='bvls')
        if not diagnostic.success:
            raise RuntimeError('无上限诊断求解失败，未生成配比。')
        diagnostic_coefficients = diagnostic.x
        notes.append('NNLS 未收敛，诊断改用有非负边界的线性最小二乘')
    constrained = lsq_linear(
        weighted_matrix,
        weighted_target,
        bounds=(np.zeros(len(COLOR_SPECS)), np.ones(len(COLOR_SPECS))),
        method='bvls',
        tol=1e-12,
        max_iter=1000,
    )
    if not constrained.success:
        raise RuntimeError(f'受限最小二乘求解失败：{constrained.message}')

    coefficients = np.clip(constrained.x, 0.0, 1.0)
    reconstructed = matrix @ coefficients
    diagnostic_reconstruction = matrix @ diagnostic_coefficients
    residual = target_values - reconstructed

    peak_indices = [int(np.argmax(sources[spec.key].intensities)) for spec in COLOR_SPECS]
    peak_wavelengths = np.array([
        sources[spec.key].wavelengths[index] for spec, index in zip(COLOR_SPECS, peak_indices)])
    maximum_peak_intensities = np.array([
        sources[spec.key].intensities[index] for spec, index in zip(COLOR_SPECS, peak_indices)])
    peak_valid = tuple(bool(wavelengths[0] <= peak <= wavelengths[-1]) for peak in peak_wavelengths)
    target_peak_intensities = maximum_peak_intensities * coefficients
    for index, valid in enumerate(peak_valid):
        if not valid:
            target_peak_intensities[index] = math.nan
    for index, spec in ENGINEERING_DISPLAY_SPECS:
        if not peak_valid[index]:
            notes.append(f'{spec.display_name}原始峰位在评价波段之外，目标峰值不可用')

    component_energy = np.asarray([
        _trapezoid(matrix[:, index] * coefficients[index], wavelengths)
        for index in range(len(COLOR_SPECS))
    ])
    total_energy = float(np.sum(component_energy))
    energy_shares = (
        component_energy / total_energy if total_energy > 0
        else np.zeros_like(component_energy))

    return ReconstructionResult(
        wavelengths, target_values, matrix, coefficients, diagnostic_coefficients,
        peak_wavelengths, maximum_peak_intensities, target_peak_intensities, energy_shares,
        reconstructed, residual,
        calculate_metrics(target_values, reconstructed, wavelengths),
        calculate_metrics(target_values, diagnostic_reconstruction, wavelengths),
        compute_chromaticity(wavelengths, target_values),
        compute_chromaticity(wavelengths, reconstructed),
        rank, condition, normalized_condition, peak_valid, tuple(notes), unit,
        _input_files(spectra), tuple(_spectrum_details(s) for s in spectra),
        spectrum_signature(target), units_compatible,
    )


def parse_actual_led_levels(
    values: Mapping[str, str | int | None],
) -> tuple[int | None, ...]:
    """解析人工记录的实际档位；空值保留为未知，0 是有效的关闭档位。"""
    levels: list[int | None] = []
    for spec in COLOR_SPECS:
        value = values.get(spec.key)
        text = '' if value is None else str(value).strip()
        if not text:
            levels.append(None)
            continue
        if re.fullmatch(r'[0-9]{1,4}', text) is None or int(text) > 4095:
            raise ValueError(
                f'{LED_CHANNEL[spec.key]} {spec.display_name}的实际配准档位'
                '需为 0–4095 的整数；未知时请留空。')
        levels.append(int(text))
    return tuple(levels)


def validate_measured_spectrum(
    target: Spectrum,
    measured: Spectrum,
    reconstruction: ReconstructionResult | None = None,
    *,
    actual_levels: Mapping[str, str | int | None] | None = None,
    measured_source_path: str = '',
    allow_unit_mismatch: bool = False,
) -> ValidationResult:
    recorded_levels = parse_actual_led_levels(
        actual_levels if actual_levels is not None else {})
    lower = max(target.wavelengths[0], measured.wavelengths[0])
    upper = min(target.wavelengths[-1], measured.wavelengths[-1])
    if reconstruction is not None:
        if reconstruction.target_signature and reconstruction.target_signature != spectrum_signature(target):
            raise ValueError('理论配比与当前标准光谱不一致，请重新计算。')
        lower = max(lower, reconstruction.wavelengths[0])
        upper = min(upper, reconstruction.wavelengths[-1])
    for spectrum in (target, measured):
        _check_gaps(spectrum, lower, upper)
    unit, _, unit_notes = _check_units((target, measured), allow_unit_mismatch)
    mask = (target.wavelengths >= lower) & (target.wavelengths <= upper)
    wavelengths = target.wavelengths[mask]
    target_values = target.intensities[mask]
    if wavelengths.size < 10:
        raise ValueError('标准光谱与实测光谱的公共波段少于 10 个采样点。')
    measured_values = np.interp(wavelengths, measured.wavelengths, measured.intensities)
    theoretical = None
    if reconstruction is not None:
        theoretical = np.interp(
            wavelengths, reconstruction.wavelengths, reconstruction.reconstructed)
    return ValidationResult(
        wavelengths, target_values, measured_values, theoretical,
        target_values - measured_values,
        calculate_metrics(target_values, measured_values, wavelengths),
        compute_chromaticity(wavelengths, measured_values),
        recorded_levels,
        measured_source_path,
        datetime.now().isoformat(timespec='seconds'),
        compute_chromaticity(wavelengths, target_values),
        calculate_metrics(target_values, theoretical, wavelengths) if theoretical is not None else None,
        compute_chromaticity(wavelengths, theoretical) if theoretical is not None else None,
        tuple(unit_notes) + (_coverage_note(wavelengths),), unit,
        _input_files((target, measured)), tuple(_spectrum_details(s) for s in (target, measured)),
        spectrum_signature(target),
        reconstruction_signature(reconstruction) if reconstruction is not None else '',
    )


def _format_number(value: float, digits: int = 6) -> str:
    if not math.isfinite(value):
        return '—'
    return f'{value:.{digits}f}'


def _metric_rows(metrics: FitMetrics) -> list[tuple[str, float, str]]:
    return [
        ('RMSE', metrics.rmse, ''),
        ('相对 RMSE', metrics.relative_rmse_percent, '%'),
        ('MAE', metrics.mae, ''),
        ('最大绝对残差', metrics.max_abs_error, ''),
        ('Pearson 相关系数', metrics.correlation, ''),
        ('R²', metrics.r_squared, ''),
        ('L2 残差', metrics.l2_residual, ''),
        ('整体最优尺度', metrics.optimal_scale, ''),
        ('尺度修正后 RMSE', metrics.scaled_rmse, ''),
        ('标准光谱积分', metrics.reference_integral, '强度单位·nm'),
        ('比较光谱积分', metrics.candidate_integral, '强度单位·nm'),
        ('积分偏差(比较-标准)', metrics.integral_error_percent, '%'),
    ]


def export_result_bundle(
    parent_directory: str | Path,
    reconstruction: ReconstructionResult,
    validation: ValidationResult | None,
    figure,
    target_levels: Sequence[int | None] | None = None,
    calibration: Mapping[str, Sequence[tuple[int, float]]] | None = None,
    *,
    calibration_errors: Mapping[str, str] | None = None,
    configuration: Mapping | None = None,
    prediction=None,
) -> Path:
    """导出数据；有有效实测时附单页实测光谱对比 PDF。"""
    snapshots = list(reconstruction.input_files)
    if validation is not None:
        if (validation.target_signature != reconstruction.target_signature
                or validation.reconstruction_signature != reconstruction_signature(reconstruction)):
            raise ValueError('实测验证与当前配比不匹配，请重新验证后导出。')
        snapshots.extend(validation.input_files)
    for curve in (calibration or {}).values():
        if isinstance(curve, CalibrationCurve):
            snapshots.append(curve.input_file)
    verify_snapshots(snapshots)
    if prediction is not None:
        feedback_prediction.ensure_prediction_current(
            prediction, reconstruction, validation, calibration, calibration_errors)
    plans = channel_plans(reconstruction, calibration, calibration_errors)
    # Always derive target settings from the exported curves. Legacy target_levels
    # is accepted for API compatibility but cannot override missing calibration.
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    output = Path(parent_directory) / f'五色光源重建结果_{timestamp}'
    suffix = 1
    while output.exists():
        output = Path(parent_directory) / f'五色光源重建结果_{timestamp}_{suffix}'
        suffix += 1
    output.mkdir(parents=True, exist_ok=True)
    completion = output / '导出状态.txt'
    completion.write_text('导出未完成；请勿将此目录作为有效结果。\n', encoding='utf-8')

    with (output / '配比与目标峰值.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('颜色', 'LED通道', '峰值波长(nm)', '最大输出峰值强度', '目标贡献系数',
                         '目标档位(0-4095)', '目标峰值强度', '能量贡献占比',
                         '无上限诊断系数', '状态', '标定状态', '档位来源', '基底与标定比较',
                         '实测状态', '强度单位'))
        for index, spec in ENGINEERING_DISPLAY_SPECS:
            diagnostic = reconstruction.diagnostic_coefficients[index]
            plan = plans[index]
            level_text = '' if plan.level is None else str(plan.level)
            curve = (calibration or {}).get(spec.key)
            writer.writerow([
                spec.display_name,
                LED_CHANNEL[spec.key],
                f'{reconstruction.peak_wavelengths[index]:.6f}',
                f'{reconstruction.maximum_peak_intensities[index]:.10g}',
                f'{reconstruction.coefficients[index]:.10g}',
                level_text,
                _format_number(reconstruction.target_peak_intensities[index]),
                f'{reconstruction.energy_shares[index] * 100:.6f}',
                f'{diagnostic:.10g}',
                plan.model_status,
                plan.calibration_status,
                getattr(curve, 'mapping_source', '显式标定点' if curve is not None else '未标定'),
                plan.note,
                '已实测，未设置合格阈值' if validation is not None else '待实测',
                reconstruction.unit or '未知',
            ])

    with (output / '理论重建光谱.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('波长(nm)', '标准光谱', '理论重建光谱', '残差(标准-理论重建)'))
        writer.writerows(zip(
            reconstruction.wavelengths,
            reconstruction.target,
            reconstruction.reconstructed,
            reconstruction.residual,
        ))

    metric_stages = [('理论重建', reconstruction.wavelengths, reconstruction.metrics,
                      reconstruction.unit)]
    if validation is not None:
        metric_stages.append(('实测验证', validation.wavelengths, validation.metrics, validation.unit))
        if validation.theoretical_metrics is not None:
            metric_stages.append(('理论重建(实测公共波段)', validation.wavelengths,
                                  validation.theoretical_metrics, reconstruction.unit))
    with (output / '评价指标.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('评价阶段', '指标', '数值', '指标单位', '输入强度单位',
                         '起始波长(nm)', '终止波长(nm)', '权重', '验收状态'))
        for stage, wave, metrics, intensity_unit in metric_stages:
            for label, value, unit in _metric_rows(metrics):
                writer.writerow([stage, label, _format_number(value), unit,
                                 intensity_unit or '未知', wave[0], wave[-1],
                                 metrics.weighting, '未设置合格阈值'])
    with (output / '分波段误差.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('评价阶段', '起始波长(nm)', '终止波长(nm)', '加权RMSE',
                         '积分偏差(比较-标准)', '输入强度单位'))
        for stage, _, metrics, intensity_unit in metric_stages:
            for band in metrics.bands:
                writer.writerow([stage, band.lower_nm, band.upper_nm, band.rmse,
                                 band.integral_difference, intensity_unit or '未知'])

    if validation is not None:
        with (output / '实测验证光谱.csv').open('w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.writer(handle)
            writer.writerow(('波长(nm)', '标准光谱', '配准后实测光谱', '残差(标准-实测)'))
            writer.writerows(zip(
                validation.wavelengths,
                validation.target,
                validation.measured,
                validation.residual,
            ))
        with (output / '实测配准档位.csv').open('w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.writer(handle)
            writer.writerow(('实测光谱文件', '验证时间', 'LED通道', '颜色',
                             '实际配准档位(0-4095)', '档位记录状态'))
            for index, spec in sorted(
                    enumerate(COLOR_SPECS), key=lambda item: LED_CHANNEL[item[1].key]):
                level = (
                    validation.actual_levels[index]
                    if index < len(validation.actual_levels) else None)
                writer.writerow((
                    validation.measured_source_path,
                    validation.validated_at,
                    LED_CHANNEL[spec.key],
                    spec.display_name,
                    '' if level is None else level,
                    '未记录' if level is None else '已记录',
                ))

    with (output / '色度指标.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('光谱', 'x', 'y', "u'", "v'", 'CCT(K)', 'Duv(1960 uv)',
                         "Δu'v'(相对同波段标准)", '起始波长(nm)', '终止波长(nm)', 'CCT适用性'))
        target_chr = reconstruction.target_chromaticity
        recon_chr = reconstruction.reconstructed_chromaticity
        color_rows = [('标准光谱', target_chr, target_chr, reconstruction.wavelengths),
                      ('理论重建', recon_chr, target_chr, reconstruction.wavelengths)]
        if validation is not None:
            color_rows.extend([
                ('标准光谱(实测公共波段)', validation.target_chromaticity,
                 validation.target_chromaticity, validation.wavelengths),
                ('实测光谱', validation.measured_chromaticity,
                 validation.target_chromaticity, validation.wavelengths)])
            if validation.theoretical_chromaticity is not None:
                color_rows.append(('理论重建(实测公共波段)', validation.theoretical_chromaticity,
                                   validation.target_chromaticity, validation.wavelengths))
        for label, color, reference, wave in color_rows:
            if color is None or reference is None:
                continue
            writer.writerow([
                label, _format_number(color.x), _format_number(color.y),
                _format_number(color.up), _format_number(color.vp), _format_number(color.cct, 2),
                _format_number(color.duv), _format_number(chromaticity_distance(color, reference)),
                wave[0], wave[-1], color.cct_status])

    if calibration:
        with (output / '标定曲线.csv').open('w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.writer(handle)
            writer.writerow(('颜色', 'LED通道', '档位', '峰值强度', '映射来源', '标定文件', '单位'))
            for _, spec in ENGINEERING_DISPLAY_SPECS:
                points = calibration.get(spec.key)
                if not points:
                    continue
                for level, intensity in points:
                    writer.writerow([spec.display_name, LED_CHANNEL[spec.key],
                                      level, f'{intensity:.10g}', getattr(points, 'mapping_source', '显式标定点'),
                                      points.input_file.path if isinstance(points, CalibrationCurve) else '',
                                      getattr(points, 'unit', '')])

    manifest = {
        'program': build_information(), 'exported_at': datetime.now().isoformat(timespec='seconds'),
        'ratio_report': '配比报告.pdf' if validation is not None else None,
        'ratio_report_status': ('最后一次有效实测与标准光谱对比'
                                if validation is not None else '无有效实测，未生成 PDF'),
        'configuration': dict(configuration or {}),
        'input_files': [asdict(item) for item in dict.fromkeys(snapshots)],
        'reconstruction_inputs': reconstruction.input_details,
        'validation_inputs': validation.input_details if validation else [],
        'reconstruction_warnings': reconstruction.warnings,
        'validation_warnings': validation.warnings if validation else [],
        'feedback_prediction_record': '下一轮预测记录.json' if prediction is not None else None,
        'calibration': {
            key: calibration_record(curve) if isinstance(curve, CalibrationCurve) else list(curve)
            for key, curve in (calibration or {}).items()},
        'calibration_errors': dict(calibration_errors or {}),
        'matrix': {'rank': reconstruction.matrix_rank, 'condition': reconstruction.matrix_condition,
                   'normalized_condition': reconstruction.normalized_condition},
        'diagnostic_metrics': asdict(reconstruction.diagnostic_metrics),
        'cie': {'doi': CMF_DOI, 'md5': CMF_MD5, 'cct': 'minimum distance, CIE 1960 uv'},
        'acceptance': '未设置合格阈值',
    }
    def safe_json(value):
        if isinstance(value, dict):
            return {key: safe_json(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [safe_json(item) for item in value]
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    (output / '计算记录.json').write_text(
        json.dumps(safe_json(manifest), ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    (output / '指标说明.txt').write_text(
        '残差=标准-比较光谱。各阶段的计算波段已记录，局部波段不能视为全谱结果。\n'
        'q 为按波长计算的梯形积分权重；w=q/sum(q)。\n'
        'RMSE=sqrt(sum(w*残差²))；相对RMSE=RMSE/sum(w*abs(标准))*100%。\n'
        '相关系数使用同一 w 的加权均值和协方差；R²=1-SSE/SST。\n'
        'L2残差=sqrt(sum(q*残差²))；积分偏差为比较光谱积分减标准积分。\n'
        '整体最优尺度=sum(q*标准*比较)/sum(q*比较²)，只作诊断，不改动实际设置。\n'
        'Duv 是 CIE 1960 uv 中到普朗克轨迹的有符号距离；Δu′v′是两光源的1976坐标距离。\n'
        '没有设置应用验收阈值，计算完成和系数在范围内均不表示硬件或光谱合格。\n',
        encoding='utf-8')

    figure.savefig(output / '光谱重建与残差.png', dpi=180, bbox_inches='tight')
    if prediction is not None:
        export_prediction_files(output, prediction)
    if validation is not None:
        from ratio_report import export_ratio_report
        export_ratio_report(output / '配比报告.pdf', sys.modules[__name__],
                            reconstruction, validation, plans, manifest, prediction)
    verify_snapshots(snapshots)
    completion.write_text(
        '导出完成；输入文件摘要已复核。合格状态另见评价指标。\n'
        + ('已生成单页实测光谱对比报告：配比报告.pdf。\n' if validation is not None else
           '无有效实测，未生成 PDF；请先验证本次测量。\n'), encoding='utf-8')
    return output


# No guessed calibration settings. Blank means the measurement mapping is unknown.
DEFAULT_CALIBRATION_LEVELS = ()


@dataclass(frozen=True)
class CalibrationCurve(Sequence):
    points: tuple[tuple[int, float], ...]
    input_file: FileSnapshot
    column_levels: tuple[int, ...]
    mapping_source: str
    unit: str = ''
    warnings: tuple[str, ...] = ()
    measurements: tuple[dict, ...] = ()
    # Owned by the validated import, shared read-only with the plot page.
    spectra: tuple[Spectrum, ...] = field(default=(), repr=False, compare=False)
    # A measured spectrum can be valid even when its PWM response is not invertible.
    response_error: str = ''

    def __len__(self):
        return len(self.points)

    def __getitem__(self, index):
        return self.points[index]


def calibration_record(curve):
    """Keep the existing JSON summary compact; arrays live in the runtime snapshot."""
    return {
        'points': curve.points, 'input_file': asdict(curve.input_file),
        'column_levels': curve.column_levels, 'mapping_source': curve.mapping_source,
        'unit': curve.unit, 'warnings': curve.warnings, 'measurements': curve.measurements,
        'response_error': curve.response_error,
    }


def validate_calibration_levels(levels: Sequence[int]) -> tuple[int, ...]:
    parsed = []
    for level in levels:
        text = str(level).strip()
        if isinstance(level, bool) or re.fullmatch(r'[0-9]{1,4}', text) is None:
            raise ValueError('每个标定档位必须为 0–4095 的整数。')
        number = int(text)
        if number > 4095:
            raise ValueError('标定档位超出 0–4095 范围。')
        parsed.append(number)
    if len(parsed) < 2 or len(set(parsed)) != len(parsed):
        raise ValueError('需至少两个不同的实际标定档位，不得重复。')
    return tuple(parsed)


def parse_calibration_mapping(text: str) -> tuple[int, ...]:
    if not text.strip():
        return ()
    return validate_calibration_levels(text.replace('，', ',').split(','))


def _validated_calibration_points(points):
    points = tuple(points)
    validate_calibration_levels([p[0] for p in points])
    ordered = tuple(sorted(((int(p[0]), float(p[1])) for p in points), key=lambda p: p[0]))
    intensities = np.array([p[1] for p in ordered])
    if not np.all(np.isfinite(intensities)) or np.any(intensities < 0):
        raise ValueError('标定强度必须为有限非负值。')
    falls = np.flatnonzero(np.diff(intensities) < 0)
    if falls.size:
        i = int(falls[0])
        low, high = ordered[i], ordered[i+1]
        percent = (1 - high[1] / low[1]) * 100
        raise ValueError(
            f'标定强度随档位回退：PWM {low[0]}→{high[0]}，峰值 {low[1]:.9g}→{high[1]:.9g}'
            f'（下降 {percent:.4g}%）；请核对列对应或复测，未重排或修正强度。')
    return ordered


def load_calibration_csv(
    path: str | Path, levels: Sequence[int] | None = None, *, expected_color: str | None = None,
    require_monotonic: bool = True,
) -> CalibrationCurve:
    """Read once, preserving measured columns independently of inverse-model fitness."""
    path = Path(path)
    rows, snapshot = _read_document(path)
    header_levels = ()
    for row in rows:
        if not row or _as_wavelength(row[0]) is not None:
            continue
        cells = [cell.strip() for cell in row[1:]]
        while cells and not cells[-1]:
            cells.pop()
        matches = [re.fullmatch(r'(?:PWM|档位)\s*[=:：_ -]?\s*(\d+)', cell, re.I)
                   for cell in cells]
        if any(matches):
            if not all(matches):
                raise ValueError('标定表头中每个光谱列都必须明确标注 PWM=档位。')
            header_levels = validate_calibration_levels([match.group(1) for match in matches])
            break
    manual_levels = validate_calibration_levels(levels) if levels else ()
    if header_levels and manual_levels and header_levels != manual_levels:
        raise ValueError('手工档位与文件 PWM 表头不一致，请修正映射。')
    column_levels = header_levels or manual_levels
    if not column_levels:
        raise ValueError('文件没有实际档位标注；请逐列填写实际档位，或使用 PWM=档位 表头。')
    numeric = _numeric_spectral_rows(rows)
    n = len(column_levels)
    for number, _, row in numeric:
        if len(row) != n + 1:
            raise ValueError(f'第 {number} 行光谱列数与 {n} 个标定档位不一致。')
        if any(_as_float(value) is None for value in row[1:]):
            raise ValueError(f'第 {number} 行标定光谱存在缺测或非有限值。')
    spectra = []
    expected_ranges = {'violet': (380, 470), 'blue': (400, 520), 'green': (480, 600),
                       'orange': (540, 680), 'red': (580, 780)}
    for index, level in enumerate(column_levels, 1):
        unit, metadata = _spectrum_metadata(rows, index)
        spectrum = _build_spectrum(
            [wave for _, wave, _ in numeric], [float(row[index]) for _, _, row in numeric],
            f'{path.stem}-PWM={level}', unit=unit, metadata=metadata,
            input_file=snapshot, allow_zero=True)
        _check_gaps(spectrum, spectrum.wavelengths[0], spectrum.wavelengths[-1])
        if expected_color is not None and level > 0 and np.any(spectrum.intensities > 0):
            low, high = expected_ranges[expected_color]
            peak = spectrum.wavelengths[int(np.argmax(spectrum.intensities))]
            if not low <= peak <= high:
                raise ValueError(f'标定光谱峰位 {peak:g} nm 与所选 LED 颜色不符。')
        spectra.append(spectrum)
    points = tuple(sorted(
        (level, float(np.max(s.intensities))) for level, s in zip(column_levels, spectra)))
    response_error = ''
    try:
        _validated_calibration_points(points)
    except ValueError as exc:
        if require_monotonic:
            raise
        response_error = str(exc)
    unit, _, unit_notes = _check_units(spectra)
    warnings = [note for spectrum in spectra for note in spectrum.warnings] + list(unit_notes)
    if response_error:
        warnings.append('实测谱已保留，档位反查不可用：' + response_error)
    if 0 not in column_levels:
        warnings.append('未测零档；未自动补入 (0,0)，低于标定下限不反查')
    return CalibrationCurve(
        points, snapshot, column_levels, '文件 PWM 表头' if header_levels else '手工逐列指定',
        unit, tuple(dict.fromkeys(warnings)), tuple(_spectrum_details(s) for s in spectra),
        tuple(spectra), response_error)


def build_calibration(
    paths_by_color: Mapping[str, str],
    levels: Sequence[int],
) -> dict[str, list[tuple[int, float]]]:
    """Build explicitly mapped curves; report failures instead of swallowing them."""
    calibration: dict[str, list[tuple[int, float]]] = {}
    for key, path in paths_by_color.items():
        if not path:
            continue
        calibration[key] = load_calibration_csv(path, levels, expected_color=key)
    return calibration


def calibrate_level(
    points: Sequence[tuple[int, float]],
    target_intensity: float,
) -> tuple[int, bool]:
    """Return (nearest integer setting, outside measured range); no extrapolation."""
    ordered = _validated_calibration_points(points)
    if not math.isfinite(target_intensity) or target_intensity < 0:
        raise ValueError('目标标定强度必须为有限非负值。')
    levels = np.array([p[0] for p in ordered])
    intensities = np.array([p[1] for p in ordered])
    if target_intensity < intensities[0]:
        return int(levels[0]), True
    if target_intensity > intensities[-1]:
        return int(levels[-1]), True
    right = int(np.searchsorted(intensities, target_intensity, side='left'))
    if intensities[right] == target_intensity:
        return int(levels[right]), False
    left = right - 1  # last point of a plateau, not its first point
    fraction = (target_intensity - intensities[left]) / (intensities[right] - intensities[left])
    return int(round(levels[left] + fraction * (levels[right] - levels[left]))), False


@dataclass(frozen=True)
class ChannelPlan:
    level: int | None
    model_status: str
    calibration_status: str
    note: str = ''


def channel_plans(result, calibration=None, errors=None) -> tuple[ChannelPlan, ...]:
    calibration, errors = calibration or {}, errors or {}
    plans = []
    for index, spec in enumerate(COLOR_SPECS):
        model_status = (
            '无上限诊断系数>1（仅供诊断）' if result.diagnostic_coefficients[index] > 1.0005
            else '系数达到上限' if result.coefficients[index] >= 0.9995 else '系数在范围内')
        curve = calibration.get(spec.key)
        level, note = None, ''
        target_peak = result.target_peak_intensities[index]
        if not result.units_compatible:
            status = '单位未统一，档位不可用'
        elif not math.isfinite(target_peak):
            status = '原始峰位不在评价波段'
        elif spec.key in errors:
            status = '标定无效：' + errors[spec.key]
        elif curve is None:
            status = '未标定'
        else:
            try:
                source_unit = (result.input_details[index + 1].get('unit', '')
                               if len(result.input_details) > index + 1 else result.unit)
                curve_unit = getattr(curve, 'unit', '')
                if source_unit and curve_unit and source_unit != curve_unit:
                    raise ValueError(f'标定单位 {curve_unit} 与基底 {source_unit} 不一致')
                candidate, outside = calibrate_level(curve, target_peak)
                if outside:
                    status = ('目标低于标定下限' if target_peak < min(p[1] for p in curve)
                              else '目标超过标定上限')
                else:
                    level, status = candidate, '标定范围内（待实测）'
                full_points = [p for p in curve if p[0] == 4095]
                if full_points:
                    ratio = full_points[0][1] / result.maximum_peak_intensities[index]
                    note = f'4095 档标定峰值/基底峰值={ratio:.6g}；未设置一致性验收阈值'
            except ValueError as exc:
                status = '标定无效：' + str(exc)
        plans.append(ChannelPlan(level, model_status, status, note))
    return tuple(plans)


def predict_next_levels(reconstruction, validation, calibration=None, **options):
    return feedback_prediction.predict_next_levels(
        sys.modules[__name__], reconstruction, validation, calibration, **options)


def export_prediction_files(output, prediction):
    """Write explicitly labelled model results without changing actual records."""
    verify_snapshots(prediction.input_files)
    output = Path(output)
    with (output / '下一轮建议档位.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('LED通道', '颜色', '本次实际档位', '下一轮建议档位(未实测)',
                         '调整量', '本轮下限', '本轮上限', '估计贡献峰值', '依据', '说明',
                         '原实测文件', '原验证时间', '预测时间'))
        names = {spec.key: spec.display_name for spec in COLOR_SPECS}
        for channel in sorted(prediction.channels, key=lambda c: LED_CHANNEL[c.key]):
            writer.writerow((LED_CHANNEL[channel.key], names[channel.key], channel.current,
                             channel.suggested, channel.suggested - channel.current,
                             channel.lower, channel.upper, channel.measured_amplitude,
                             channel.method, channel.note, prediction.measured_source_path,
                             prediction.validated_at, prediction.created_at))
    with (output / '下一轮预测光谱.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.writer(handle)
        writer.writerow(('波长(nm)', '标准', '本次实测', '下一轮模型预测(未实测)', '本次混光分解',
                         '预测残差(标准-预测)', '单位'))
        writer.writerows(zip(prediction.wavelengths, prediction.target, prediction.measured,
                             prediction.predicted, prediction.decomposed,
                             prediction.target - prediction.predicted,
                             [prediction.unit] * len(prediction.wavelengths)))
    payload = asdict(prediction)
    for key in ('wavelengths', 'target', 'measured', 'predicted', 'decomposed'):
        payload.pop(key)
    payload['program'] = build_information()
    payload['model'] = '本次实测 + 单路谱形 × 本次估计幅度 × (相对响应-1)'
    payload['status'] = '模型建议，未经硬件复测'
    payload['guards'] = {
        'max_weighted_L2_decomposition_error': feedback_prediction.MAX_DECOMPOSITION_ERROR,
        'max_normalized_condition': feedback_prediction.MAX_NORMALIZED_CONDITION,
        'min_component_share': feedback_prediction.MIN_COMPONENT_SHARE,
        'meaning': '工程模型门槛，不是置信区间或产品合格阈值'}
    def finite_json(value):
        if isinstance(value, dict):
            return {k: finite_json(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [finite_json(v) for v in value]
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    (output / '下一轮预测记录.json').write_text(
        json.dumps(finite_json(payload), ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    from matplotlib.figure import Figure

    figure = Figure(figsize=(10, 5), dpi=100, constrained_layout=True)
    axis = figure.add_subplot(111)
    for values, label, color, style in (
            (prediction.target, '标准', '#434b4c', '-'),
            (prediction.measured, '本次实测', '#946426', '-.'),
            (prediction.predicted, '下一轮预测（未实测）', '#356f75', '--')):
        axis.plot(prediction.wavelengths, values, label=label, color=color, ls=style)
    axis.set(xlabel='波长 / nm', ylabel=prediction.unit, title='下一轮档位建议 · 模型预测，需调档复测')
    axis.legend(frameon=False)
    axis.grid(axis='y', alpha=.2)
    from spectrum_display import reset_spectrum_view
    reset_spectrum_view(axis)
    figure.savefig(output / '下一轮预测图.png', dpi=150)
    verify_snapshots(prediction.input_files)


