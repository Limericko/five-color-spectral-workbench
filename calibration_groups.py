"""The user's eleven measurement groups; match actual PWM, never synthesize spectra."""
from dataclasses import dataclass


# Stored five-channel tuples and the fixed-orange solver use A/R/G/B/UV.
GROUP_CHANNELS = (
    ('orange', 'A', '橙', (173, 500, 718, 1000, 1245, 1475, 2000, 2500, 3000, 3500, 4095)),
    ('red', 'R', '红', (105, 250, 338, 437, 525, 597, 730, 825, 850, 862, 880)),
    ('green', 'G', '绿', (153, 390, 543, 722, 860, 990, 1250, 1430, 1470, 1485, 1500)),
    ('blue', 'B', '蓝', (18, 99, 151, 210, 255, 301, 390, 452, 470, 475, 480)),
    ('violet', 'UV', '紫', (8, 25, 37, 48, 58, 67, 83, 90, 93, 95, 97)),
)
GROUP_COUNT = 11


def display_channels(values):
    """Project a canonical five-channel sequence into the operator's R/A/G/B/UV order."""
    orange, red, green, blue, violet = values
    return red, orange, green, blue, violet


DISPLAY_CHANNELS = display_channels(GROUP_CHANNELS)
DISPLAY_ALIASES = tuple(alias for _, alias, _, _ in DISPLAY_CHANNELS)


def column_mapping(key):
    return next(levels for channel, _, _, levels in GROUP_CHANNELS if channel == key)


@dataclass(frozen=True)
class GroupSample:
    key: str
    alias: str
    level: int
    spectrum: object | None
    column: int | None
    status: str
    warning: str = ''


@dataclass(frozen=True)
class CalibrationGroup:
    number: int
    samples: tuple[GroupSample, ...]

    @property
    def count(self):
        return sum(item.spectrum is not None for item in self.samples)

    @property
    def complete(self):
        return self.count == len(GROUP_CHANNELS)


def calibration_groups(curves, errors=None):
    errors = errors or {}
    groups = []
    for index in range(GROUP_COUNT):
        samples = []
        for key, alias, _, levels in GROUP_CHANNELS:
            level = levels[index]
            curve = curves.get(key)
            response_error = getattr(curve, 'response_error', '')
            spectrum, column = None, None
            if key in errors and errors[key] != response_error:
                status = '标定无效：' + errors[key]
            elif curve is None:
                status = '未导入该路'
            else:
                recorded = getattr(curve, 'column_levels', ())
                spectra = getattr(curve, 'spectra', ())
                if level not in recorded:
                    status = f'缺少 PWM={level} 的实测列'
                else:
                    original = recorded.index(level)
                    column = original + 1
                    if original < len(spectra):
                        spectrum = spectra[original]
                        status = f'原第 {column} 列'
                    else:
                        status = '无完整实测谱，请重新标定'
            samples.append(GroupSample(key, alias, level, spectrum, column, status,
                                       response_error if spectrum is not None else ''))
        groups.append(CalibrationGroup(index + 1, tuple(samples)))
    return tuple(groups)


def group_spectrum_filename(group):
    levels = '_'.join(f'{sample.alias}{sample.level}' for sample in display_channels(group.samples))
    return f'第{group.number:02d}组_{levels}_叠加光谱.csv'


def save_group_spectrum_csv(api, group, path, *, allow_unit_mismatch=False, protected_paths=()):
    """Save one raw five-channel sum, independent of reference and display scale."""
    import csv
    from pathlib import Path
    import tempfile
    from runtime_support import APP_VERSION, verify_snapshots

    if not group.complete:
        missing = '、'.join(s.alias for s in display_channels(group.samples) if s.spectrum is None)
        raise ValueError(f'第{group.number}组缺测 {missing}，五路齐全后才能保存本组光谱。')
    units = {s.spectrum.unit for s in group.samples}
    if not allow_unit_mismatch and (len(units) != 1 or '' in units):
        raise ValueError('五路单位不一致或未知；如只保存数值，请勾选“仅比较数值（忽略单位）”。')
    unit = next(iter(units)) if len(units) == 1 else ''
    snapshots = tuple(s.spectrum.input_file for s in group.samples if s.spectrum.input_file)
    destination = Path(path).resolve()
    protected = [Path(p).resolve() for p in protected_paths if p]
    protected.extend(Path(s.path).resolve() for s in snapshots)

    def check_destination():
        for source in protected:
            if destination == source or (
                    destination.exists() and source.exists() and destination.samefile(source)):
                raise ValueError('不能覆盖正在使用的输入光谱文件，请选择新的CSV文件名。')

    check_destination()
    verify_snapshots(snapshots)
    # A supplies the sampling grid; only this group's common band is retained.
    # Reuse the comparison's alignment/order, never extrapolate or rescale PWM.
    wave, _, matrix = api.align_sources_to_target(
        group.samples[0].spectrum, {s.key: s.spectrum for s in group.samples})
    estimated = matrix.sum(axis=1)
    rows = [
        ('组号', group.number),
        *((s.alias, s.level) for s in display_channels(group.samples)),
        ('光谱类型', '五路单路实测叠加估计（非混光实测）'),
        ('保存方式', '原始数值；未归一化；未作PWM二次缩放；未换算量纲'),
        ('数值模式', '仅比较数值' if allow_unit_mismatch else '五路同单位'),
        ('对齐方式', '采用A路波长点，五路公共波段，必要时线性插值'),
        ('软件版本', APP_VERSION),
    ]
    for sample in display_channels(group.samples):
        spectrum = sample.spectrum
        rows.append((f'{sample.alias}原始量纲', spectrum.unit or '未知'))
        if spectrum.input_file:
            rows.append((f'{sample.alias}来源',
                         f'{Path(spectrum.input_file.path).name}；原第{sample.column}列'))
            rows.append((f'{sample.alias}文件SHA256', spectrum.input_file.sha256))
        if sample.warning:
            rows.append((f'{sample.alias}标定提示', sample.warning))
    rows.append(('波长(nm)', f'叠加光谱({unit})' if unit else '叠加数值（未换算，量纲未知或不一致）'))
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8-sig', newline='',
                prefix='.group_spectrum_', suffix='.tmp', dir=destination.parent, delete=False) as handle:
            temporary = Path(handle.name)
            writer = csv.writer(handle)
            writer.writerows(rows)
            writer.writerows((format(float(w), '.17g'), format(float(v), '.17g'))
                             for w, v in zip(wave, estimated))
        verify_snapshots(snapshots)
        check_destination()
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination


@dataclass(frozen=True)
class GroupComparison:
    number: int
    wavelengths: object = None
    reference: object = None
    estimated: object = None
    normalized_reference: object = None
    normalized_estimated: object = None
    metrics: object = None
    shape_metrics: object = None
    overlap_percent: float | None = None
    shape_overlap_percent: float | None = None
    reason: str = ''


@dataclass(frozen=True)
class GroupComparisons:
    target: object
    groups: tuple[GroupComparison, ...]
    numeric_only: bool = False


def compare_groups_to_standard(api, groups, target, *, allow_unit_mismatch=False):
    """Same-band comparison of measured-channel sums; never a mixed measurement.

    Area overlap is 100 * integral(min(reference, estimate)) /
    integral(max(reference, estimate)), with the existing trapezoid weights.
    Shape view peak-normalizes both curves independently, on that same band.
    Numeric-only mode uses original numbers without converting or rewriting units.
    """
    import numpy as np

    reasons, eligible = {}, []
    for group in groups:
        if not group.complete:
            missing = '、'.join(s.alias for s in display_channels(group.samples) if s.spectrum is None)
            reasons[group.number] = f'缺测 {missing}；五路齐全后才能叠加对比。'
        elif not allow_unit_mismatch and (not target.unit or any(not s.spectrum.unit for s in group.samples)):
            reasons[group.number] = '标准或单路光谱单位未知；可勾选“仅比较数值”后重新对比。'
        elif not allow_unit_mismatch and any(s.spectrum.unit != target.unit for s in group.samples):
            reasons[group.number] = '标准与单路光谱单位不一致；可勾选“仅比较数值”后重新对比。'
        else:
            eligible.append(group)
    # Every evaluated group uses exactly the same target grid and band.
    spectra = [s.spectrum for group in eligible for s in group.samples]
    lower = max([api.VISIBLE_MIN_NM, target.wavelengths[0]] +
                [s.wavelengths[0] for s in spectra])
    upper = min([api.VISIBLE_MAX_NM, target.wavelengths[-1]] +
                [s.wavelengths[-1] for s in spectra])
    mask = (target.wavelengths >= lower) & (target.wavelengths <= upper)
    wave, reference = target.wavelengths[mask], target.intensities[mask]
    if eligible and wave.size < 10:
        for group in eligible:
            reasons[group.number] = '标准与各完整组的公共波段不足10个采样点，无法统一比较。'
        eligible = []
    if eligible:
        try:
            api._check_gaps(target, lower, upper)
            if np.max(reference) <= 0:
                raise ValueError('标准在公共波段全为零，无法计算相对误差和谱形重合度。')
        except ValueError as exc:
            for group in eligible:
                reasons[group.number] = str(exc)
            eligible = []
    compared = {}
    if eligible:
        clipped_target = api.Spectrum(wave, reference, '标准光谱', target.unit)
        weights = api.quadrature_weights(wave)
        normalized_reference = reference / np.max(reference)
        def overlap(a, b):
            denominator = float(np.dot(weights, np.maximum(a, b)))
            return (float(np.clip(100 * np.dot(weights, np.minimum(a, b)) / denominator, 0, 100))
                    if denominator > 0 else None)
        for group in eligible:
            try:
                _, _, matrix = api.align_sources_to_target(
                    clipped_target, {s.key: s.spectrum for s in group.samples})
                # Each input is already measured at this group's actual PWM.
                # Do not apply fitted coefficients or PWM scaling a second time.
                estimated = matrix.sum(axis=1)
                maximum = float(np.max(estimated))
                normalized = estimated / maximum if maximum > 0 else np.zeros_like(estimated)
                for array in (wave, reference, estimated, normalized_reference, normalized):
                    array.setflags(write=False)
                compared[group.number] = GroupComparison(
                    group.number, wave, reference, estimated, normalized_reference, normalized,
                    api.calculate_metrics(reference, estimated, wave),
                    api.calculate_metrics(normalized_reference, normalized, wave),
                    overlap(reference, estimated), overlap(normalized_reference, normalized))
            except ValueError as exc:
                reasons[group.number] = str(exc)
    return GroupComparisons(target, tuple(
        compared.get(g.number) or GroupComparison(g.number, reason=reasons[g.number]) for g in groups),
        numeric_only=bool(allow_unit_mismatch))
