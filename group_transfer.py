"""Selected reference group -> DUT levels using an explicit reference-linear assumption."""
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
import csv
import json
import math
import tempfile
import uuid

import numpy as np

from calibration_groups import DISPLAY_ALIASES, GROUP_CHANNELS, display_channels
from runtime_support import APP_VERSION, verify_snapshots

ANCHOR_GROUP = 3
MATLAB_MODE = '单点对齐谱形（MATLAB）'
MATCH_MODES = (MATLAB_MODE, '原始强度', '归一化谱形', '仅数值')
ASSUMPTION = '标准端各通道输出按标准PWM比例变化；待调端使用实测峰值响应反查；非十一组等效标定'


def frozen_array(values):
    values = np.array(values, dtype=float, copy=True)
    values.setflags(write=False)
    return values


def spectrum_snapshot(spectrum):
    return replace(spectrum, wavelengths=frozen_array(spectrum.wavelengths),
                   intensities=frozen_array(spectrum.intensities))


def validate_anchor_group(number):
    if type(number) is not int or not 1 <= number <= 11:
        raise ValueError('标准谱所属组须为原始第1至11组。')
    return number


def parse_levels(values):
    if len(values) != 5:
        raise ValueError('请完整记录五路实际档位。')
    result = []
    for (_, alias, _, _), value in zip(GROUP_CHANNELS, values):
        text = str(value).strip()
        if not text.isascii() or not text.isdecimal() or not 0 <= int(text) <= 4095:
            raise ValueError(f'{alias}实际档位须为0–4095整数，未知不能留空或用0代替。')
        result.append(int(text))
    return tuple(result)


@dataclass(frozen=True)
class Comparison:
    wavelengths: object
    reference: object
    candidate: object
    overlap: float
    relative_rmse: float
    mode: str
    reference_name: str
    gain: float = 1.0
    alignment_sample: int | None = None
    alignment_wavelength: float | None = None


def compare_spectra(api, reference, candidate, mode, reference_name, *, alignment_sample=299):
    if mode not in MATCH_MODES:
        raise ValueError('请选择有效比较口径。')
    if mode == '原始强度' and (
            not reference.unit or reference.unit != candidate.unit):
        raise ValueError('原始强度比较需要明确同单位；可明确选择归一化谱形或仅数值，不能据此认定物理输出一致。')
    lower = max(reference.wavelengths[0], candidate.wavelengths[0])
    upper = min(reference.wavelengths[-1], candidate.wavelengths[-1])
    api._check_gaps(reference, lower, upper)
    api._check_gaps(candidate, lower, upper)
    mask = (reference.wavelengths >= lower) & (reference.wavelengths <= upper)
    wave = reference.wavelengths[mask]
    if len(wave) < 10:
        raise ValueError('两份光谱公共波段不足10个点。')
    a = reference.intensities[mask].copy()
    b = np.interp(wave, candidate.wavelengths, candidate.intensities)
    if not np.all(np.isfinite(a)) or not np.all(np.isfinite(b)) or min(a.min(), b.min()) < 0:
        raise ValueError('比较光谱含无效强度。')
    if max(a) <= 0 or max(b) <= 0:
        raise ValueError('公共波段全零，无法确认匹配或评价谱形。')
    gain, sample, alignment_wave = 1.0, None, None
    if mode == MATLAB_MODE:
        sample = parse_alignment_sample(alignment_sample)
        if sample > len(reference.wavelengths):
            raise ValueError(f'参考光谱仅{len(reference.wavelengths)}点，无法使用第{sample}点；请修改对齐点。')
        alignment_wave = float(reference.wavelengths[sample-1])
        if not lower <= alignment_wave <= upper:
            raise ValueError(f'第{sample}点（{alignment_wave:g} nm）不在两谱公共波段内。')
        ref_value = float(reference.intensities[sample-1])
        value = float(np.interp(alignment_wave, candidate.wavelengths, candidate.intensities))
        if ref_value <= max(a)*1e-12 or value <= max(b)*1e-12:
            raise ValueError('对齐点强度为零或接近零，请选择信号有效的参考光谱点；未自动改用峰值。')
        gain = ref_value/value
        b = b*gain
        if not np.isfinite(gain) or not np.all(np.isfinite(b)):
            raise ValueError('对齐增益过大，无法进行有限数值比较。')
    elif mode == '归一化谱形':
        a, b = a / max(a), b / max(b)
    q = api.quadrature_weights(wave)
    overlap = float(100 * np.dot(q, np.minimum(a, b)) / np.dot(q, np.maximum(a, b)))
    metrics = api.calculate_metrics(a, b, wave)
    return Comparison(frozen_array(wave), frozen_array(a), frozen_array(b), overlap,
                      metrics.relative_rmse_percent, mode, reference_name, gain, sample, alignment_wave)


def parse_alignment_sample(value):
    text = str(value).strip()
    if not text.isascii() or not text.isdecimal() or int(text) < 1:
        raise ValueError('对齐点须为参考光谱中的正整数点号（从1开始）。')
    return int(text)


@dataclass(frozen=True)
class TransferChannel:
    key: str
    alias: str
    reference: int
    anchor: int
    ratio: float
    desired_peak: float | None
    suggested: int | None
    achieved_peak: float | None
    note: str


@dataclass(frozen=True)
class TransferGroup:
    number: int
    channels: tuple
    predicted: object = None
    model_note: str = ''
    output_scale: float = 1.0
    shape_comparison: Comparison | None = None
    optimization: object = None
    custom_identity: str = ''

    @property
    def complete(self):
        return (all(c.suggested is not None for c in self.channels)
                and (self.optimization is None or self.optimization.acceptable))


@dataclass(frozen=True)
class TransferBatch:
    identity: str
    created_at: str
    mode: str
    anchor_levels: tuple
    standard: object
    anchor_measured: object
    anchor_comparison: Comparison
    curves: tuple
    groups: tuple
    snapshots: tuple
    optimization: object = None
    refinements: tuple = ()
    anchor_group: int = ANCHOR_GROUP

    def __post_init__(self):
        validate_anchor_group(self.anchor_group)


@dataclass(frozen=True)
class TransferMeasurement:
    batch_id: str
    group_number: int
    actual_levels: tuple
    measured: object
    created_at: str
    comparison: Comparison | None
    note: str
    follows_suggestion: bool


def model_spectrum(api, curves, levels, *, allow_low_estimate=False):
    """Interpolate single-channel spectra; optional explicit off-to-first low estimate."""
    sources = {}
    for (key, alias, _, _), value in zip(GROUP_CHANNELS, levels):
        curve = curves.get(key)
        if curve is None or not curve.spectra:
            raise ValueError(f'{alias}缺少完整单路实测谱。')
        ordered = sorted(zip(curve.column_levels, curve.spectra))
        pwm = np.array([p for p, _ in ordered])
        if allow_low_estimate and 0 <= value < pwm[0]:
            first = ordered[0][1]
            sources[key] = replace(first, intensities=first.intensities*(value/pwm[0]),
                                   name=f'{alias} PWM={value} 低档线性估算（待实测）')
            continue
        if not pwm[0] <= value <= pwm[-1]:
            raise ValueError(f'{alias}档位{value}超出实测范围{pwm[0]}–{pwm[-1]}，未外推。')
        right = int(np.searchsorted(pwm, value))
        if pwm[right] == value:
            sources[key] = ordered[right][1]
            continue
        left = right - 1
        a, b = ordered[left][1], ordered[right][1]
        if not a.unit or a.unit != b.unit:
            raise ValueError(f'{alias}插值两端量纲不一致或未知。')
        lower, upper = max(a.wavelengths[0], b.wavelengths[0]), min(a.wavelengths[-1], b.wavelengths[-1])
        api._check_gaps(a, lower, upper)
        api._check_gaps(b, lower, upper)
        wave = a.wavelengths[(a.wavelengths >= lower) & (a.wavelengths <= upper)]
        if len(wave) < 10:
            raise ValueError(f'{alias}插值公共波段不足10点。')
        fraction = (value - pwm[left]) / (pwm[right] - pwm[left])
        intensity = ((1-fraction)*np.interp(wave, a.wavelengths, a.intensities)
                     + fraction*np.interp(wave, b.wavelengths, b.intensities))
        sources[key] = api.Spectrum(wave, intensity, f'{alias} PWM={value} 单路插值', a.unit)
    units = {s.unit for s in sources.values()}
    if len(units) != 1 or '' in units:
        raise ValueError('五路模型量纲不同或未知，保留档位建议但不生成伪共同量纲的预测谱。')
    wave, _, matrix = api.align_sources_to_target(sources['orange'], sources)
    return spectrum_snapshot(api.Spectrum(
        wave, matrix.sum(axis=1), '单路叠加模型（未实测，非标准光谱）', next(iter(units))))


def _shape_points(curve):
    """Retain measured response order, including descending segments; add only off=0."""
    points = np.array(sorted(curve.points), dtype=float)
    if (points.ndim != 2 or points.shape[1] != 2 or len(points) < 2
            or not np.all(np.isfinite(points)) or np.any(points < 0)
            or np.any(np.diff(points[:, 0]) <= 0) or np.any(points[:, 0] > 4095)):
        raise ValueError('单路响应点无效或档位超出0–4095。')
    if points[0, 0] > 0:
        points = np.vstack(([0., 0.], points))
    return points.T


def _shape_channels(calibration, actual, index, anchor_group=ANCHOR_GROUP):
    """Find all five responses at one common output scale, without per-channel clipping."""
    data = []
    for (key, alias, _, reference), anchor in zip(GROUP_CHANNELS, actual):
        curve = calibration[key]
        pwm, peaks = _shape_points(curve)
        if not min(curve.column_levels) <= anchor <= pwm[-1] or anchor == 0:
            raise ValueError(f'{alias}基准必须为已测范围内的非零档位。')
        present = float(np.interp(anchor, pwm, peaks))
        if present <= 0:
            raise ValueError(f'{alias}基准输出为零，无法建立比例。')
        ratio = reference[index]/reference[anchor_group-1]
        data.append((key, alias, reference[index], anchor, ratio, pwm, peaks, present*ratio))
    scale = min(1., *(float(max(item[6])/item[7]) for item in data))
    result = []
    for key, alias, reference, anchor, ratio, pwm, peaks, nominal in data:
        desired = nominal*scale
        tolerance = max(max(peaks), desired)*1e-12
        # Every original segment is eligible; do not sort peaks or flatten a reversal.
        positions = []
        hint = anchor*ratio*scale
        for p0, p1, y0, y1 in zip(pwm[:-1], pwm[1:], peaks[:-1], peaks[1:]):
            if min(y0, y1)-tolerance <= desired <= max(y0, y1)+tolerance:
                if abs(y1-y0) <= tolerance:
                    positions.append(float(np.clip(hint, p0, p1)))
                else:
                    positions.append(float(p0+(p1-p0)*np.clip((desired-y0)/(y1-y0), 0, 1)))
        if not positions:
            raise ValueError(f'{alias}未找到可用响应区间。')
        position = min(positions, key=lambda p: (abs(p-hint), p))
        candidates = {int(math.floor(position)), int(math.ceil(position))}
        candidates = [p for p in candidates if 0 <= p <= min(4095, pwm[-1])]
        level = min(candidates, key=lambda p: (abs(np.interp(p, pwm, peaks)-desired), abs(p-hint), p))
        achieved = float(np.interp(level, pwm, peaks))
        notes = ['谱形模式逐段反查', f'五路共同输出系数{scale:.6g}', '整数档位近似，待实测']
        if level < min(calibration[key].column_levels):
            notes.append('低于最低标定档：按0档关闭至最低实测点线性估算')
        if calibration[key].response_error:
            notes.append('实测响应有回退，保留原数据逐段求解')
        if len(set(round(p, 8) for p in positions)) > 1:
            notes.append('存在多解，选接近同比档位的分支')
        result.append(TransferChannel(key, alias, reference, anchor, ratio, desired, level,
                                      achieved, '；'.join(notes)))
    return result, scale


def _channel_suggestion(api, curve, key, alias, reference, anchor, ratio):
    desired = None
    try:
        if curve is None:
            raise ValueError('缺少单路标定')
        if anchor == 0:
            raise ValueError('基准通道关闭，不能由零档建立输出比例')
        if curve.response_error:
            raise ValueError(curve.response_error)
        points = api._validated_calibration_points(curve)
        pwm, peaks = np.array(points).T
        if not pwm[0] <= anchor <= pwm[-1]:
            raise ValueError('基准实际档位超出实测范围，禁止外推')
        present = float(np.interp(anchor, pwm, peaks))
        if present <= 0:
            raise ValueError('基准通道输出为零，不能建立比例响应')
        desired = present * ratio
        tolerance = max(abs(peaks[-1]), abs(desired), 1e-300) * 1e-12
        if desired < peaks[0]-tolerance or desired > peaks[-1]+tolerance:
            raise ValueError('期望输出超出实测范围，未截断或外推')
        desired = float(np.clip(desired, peaks[0], peaks[-1]))
        exact = np.flatnonzero(np.abs(peaks - desired) <= tolerance)
        if len(exact) > 1:
            raise ValueError('响应平台存在多个对应档位，需补测确认')
        position = float(np.interp(desired, peaks, pwm))
        candidates = {int(math.floor(position)), int(math.ceil(position))}
        candidates = [v for v in candidates if pwm[0] <= v <= pwm[-1] and 0 <= v <= 4095]
        suggested = min(candidates, key=lambda v: (abs(np.interp(v, pwm, peaks)-desired), v))
        achieved = float(np.interp(suggested, pwm, peaks))
        return TransferChannel(key, alias, reference, anchor, ratio, desired, suggested, achieved,
                               '实测峰值响应反查；整数档位近似；待复测')
    except ValueError as exc:
        return TransferChannel(key, alias, reference, anchor, ratio, desired, None, None, str(exc))


def predict_groups(api, calibration, standard, measured, actual_levels, *, mode, confirmed=False,
                   alignment_sample=299, anchor_group=ANCHOR_GROUP):
    validate_anchor_group(anchor_group)
    if not confirmed:
        raise ValueError(f'请确认第{anchor_group}组匹配记录，并明确接受标准端比例假设。')
    actual = parse_levels(actual_levels)
    if not any(actual):
        raise ValueError('五路全为0不能建立匹配基准。')
    if any(key not in calibration for key, _, _, _ in GROUP_CHANNELS):
        raise ValueError('请先读取待调光源五路标定文件；响应异常可保留，但不能缺少通道。')
    curves = tuple((key, replace(calibration[key], spectra=tuple(
        spectrum_snapshot(s) for s in calibration[key].spectra)))
        for key, _, _, _ in GROUP_CHANNELS)
    standard, measured = spectrum_snapshot(standard), spectrum_snapshot(measured)
    snapshots = tuple(dict.fromkeys(s for s in
        (standard.input_file, measured.input_file, *(c.input_file for _, c in curves)) if s))
    verify_snapshots(snapshots)
    comparison = compare_spectra(api, standard, measured, mode, f'真实标准第{anchor_group}组',
                                 alignment_sample=alignment_sample)
    calibration = dict(curves)
    groups = []
    for index in range(11):
        channels, scale = [], 1.0
        for (key, alias, _, reference), anchor in zip(GROUP_CHANNELS, actual):
            ratio = reference[index] / reference[anchor_group-1]
            if index == anchor_group-1:
                curve = calibration[key]
                note = '保留已确认实际档位，不反查'
                if curve.response_error and mode != MATLAB_MODE:
                    note += '；其他组反查不可用：' + curve.response_error
                channels.append(TransferChannel(
                    key, alias, reference[index], anchor, ratio, None, anchor, None, note))
            elif mode != MATLAB_MODE:
                channels.append(_channel_suggestion(
                    api, calibration[key], key, alias, reference[index], anchor, ratio))
        if mode == MATLAB_MODE and index != anchor_group-1:
            channels, scale = _shape_channels(calibration, actual, index, anchor_group)
        predicted, note, shape_comparison = None, '', None
        if all(c.suggested is not None for c in channels):
            try:
                predicted = model_spectrum(api, calibration, tuple(c.suggested for c in channels),
                                           allow_low_estimate=mode == MATLAB_MODE)
            except ValueError as exc:
                note = str(exc)
        else:
            note = '部分通道无法可靠反查，未生成完整预测谱。'
        if mode == MATLAB_MODE and predicted is not None:
            try:
                shape_comparison = compare_spectra(
                    api, standard, predicted, mode, f'第{anchor_group}组标准谱形（共用参考）',
                    alignment_sample=comparison.alignment_sample)
            except ValueError as exc:
                note += ' 预测谱形暂不可比较：' + str(exc)
        groups.append(TransferGroup(index+1, tuple(channels), predicted, note, scale, shape_comparison))
    verify_snapshots(snapshots)
    return TransferBatch(uuid.uuid4().hex, datetime.now().isoformat(timespec='seconds'), mode,
                         actual, standard, measured, comparison, curves, tuple(groups), snapshots, anchor_group=anchor_group)


def validate_saved_reference(api, batch):
    """Validate embedded sources for explicit continuation, without reopening old CSVs."""
    from session_store import validate_state
    validate_state(dict(inputs={}, batches=(batch,), records=(), drafts={}), api)
    compare_spectra(api, batch.standard, batch.anchor_measured, batch.mode,
                    f'真实标准第{batch.anchor_group}组',
                    alignment_sample=batch.anchor_comparison.alignment_sample or 299)
    for _, curve in batch.curves:
        if not curve.spectra or not all(isinstance(s, api.Spectrum) for s in curve.spectra):
            raise ValueError('历史记录缺少单路标定光谱，不能继续调测。')


def measurement_sources(batch, measured, *, use_saved_reference=False):
    """Only the reference is frozen; a new acquisition must always match its file."""
    return (() if use_saved_reference else batch.snapshots) + (
        (measured.input_file,) if measured.input_file else ())


def compare_group_spectrum(api, batch, group, measured, mode):
    number = group.number
    if number == batch.anchor_group or mode == MATLAB_MODE:
        reference = batch.standard
        title = f'真实标准第{batch.anchor_group}组' if number == batch.anchor_group else f'第{batch.anchor_group}组标准谱形（共用参考）'
    else:
        reference, title = group.predicted, '本组建议档位的单路叠加模型'
    if reference is None:
        raise ValueError('本组缺少完整预测谱，仅记录实测，不给出模型一致性评分。')
    return compare_spectra(api, reference, measured, mode, title,
                           alignment_sample=batch.anchor_comparison.alignment_sample or 299)


def record_measurement(api, batch, number, measured, actual_levels, *, use_saved_reference=False):
    from custom_groups import get_group, comparison_mode
    group = get_group(batch, number)
    mode = comparison_mode(batch, number)
    actual = parse_levels(actual_levels)
    sources = measurement_sources(batch, measured, use_saved_reference=use_saved_reference)
    verify_snapshots(sources)
    measured = spectrum_snapshot(measured)
    follows = group.complete and tuple(c.suggested for c in group.channels) == actual
    comparison, note = None, ''
    try:
        comparison = compare_group_spectrum(api, batch, group, measured, mode)
    except ValueError as exc:
        note = str(exc)
    if number != batch.anchor_group:
        note += (f' 共用第{batch.anchor_group}组标准只看谱形，不代表本组标准亮度。' if mode == MATLAB_MODE
                 else ' 无本组真实标准；模型一致性不是标准符合性。')
    if not follows:
        note += ' 实际档位与建议不同（或建议不完整），本次不是按完整建议的验证。'
    if use_saved_reference:
        note += ' 沿用本批次已保存基准续测；新实测文件已核对。'
    verify_snapshots(sources)
    return TransferMeasurement(batch.identity, number, actual, measured,
        datetime.now().isoformat(timespec='seconds'), comparison, note.strip(), follows)


def _spectrum_data(spectrum):
    if spectrum is None:
        return None
    return dict(name=spectrum.name, unit=spectrum.unit, wavelengths=spectrum.wavelengths.tolist(),
                intensities=spectrum.intensities.tolist(), metadata=list(spectrum.metadata),
                warnings=list(spectrum.warnings),
                source=asdict(spectrum.input_file) if spectrum.input_file else None)


def _comparison_data(comparison):
    if comparison is None:
        return None
    return dict(reference_name=comparison.reference_name, mode=comparison.mode,
                overlap=comparison.overlap, relative_rmse=comparison.relative_rmse,
                gain=comparison.gain, alignment_sample=comparison.alignment_sample,
                alignment_wavelength=comparison.alignment_wavelength,
                wavelengths=comparison.wavelengths.tolist(), reference=comparison.reference.tolist(),
                candidate=comparison.candidate.tolist())


def export_transfer_session(parent, batches, records, *, active_id=None, production=None, drafts=None):
    """Archive complete snapshots, labeling stale inputs instead of losing old records."""
    from custom_groups import display_number, group_caption, comparison_mode
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / ('分组档位预测_' + datetime.now().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:8])
    with tempfile.TemporaryDirectory(prefix='.group_transfer_', dir=parent) as temporary:
        staging = Path(temporary) / destination.name
        staging.mkdir()
        manifest = dict(version=APP_VERSION, assumption='各批次方法和假设见batches；每个批次仅基准组有真实标准',
                        active_id=active_id, batches=[])
        if production is not None:
            from session_store import encode
            manifest['production'] = encode(production)
        if drafts is not None:
            from session_store import encode
            manifest['drafts'] = encode(drafts)
        for batch_index, batch in enumerate(batches, 1):
            caption = group_caption(batch)
            selected = [r for r in records if r.batch_id == batch.identity]
            inputs = batch.snapshots + tuple(r.measured.input_file for r in (*selected,*batch.refinements)
                                            if r.measured.input_file)
            freshness = '来源文件与快照一致'
            try:
                verify_snapshots(inputs)
            except (OSError, ValueError) as exc:
                freshness = '历史快照，源文件已变化或不可用：' + str(exc)
            folder = staging/f'批次{batch_index:02d}'
            folder.mkdir()
            with (folder/f'{caption}建议汇总.csv').open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.writer(handle)
                writer.writerow(['组', *(f'{a}建议PWM' for a in DISPLAY_ALIASES),
                                 *(f'{a}标准参考PWM' for a in DISPLAY_ALIASES),
                                 '状态', '匹配口径', '不可用原因', '五路共同输出系数', '预测谱形重合%',
                                 '对齐点号', '对齐波长nm', '预测对齐增益', '建议说明',
                                 '预测方法','相对输出目标','模型相对输出','建议可用','固定橙光PWM'])
                for group in batch.groups:
                    channels = display_channels(group.channels)
                    writer.writerow([display_number(batch,group.number), *(c.suggested for c in channels),
                        *(c.reference for c in channels),
                        f'原第{batch.anchor_group}组已确认基准' if group.number == batch.anchor_group else '待实测' if group.complete else '目标未达/不可用',
                        comparison_mode(batch,group.number), '；'.join([*(f'{c.alias}：{c.note}' for c in channels
                                            if c.suggested is None),
                                            *([group.model_note] if not group.complete else [])]), group.output_scale,
                        group.shape_comparison.overlap if group.shape_comparison else '',
                        batch.anchor_comparison.alignment_sample,
                        batch.anchor_comparison.alignment_wavelength,
                        group.shape_comparison.gain if group.shape_comparison else '',
                        '；'.join([*(f'{c.alias}：{c.note}' for c in channels),group.model_note]),
                        ('固定橙光 · 四路优化' if group.number > 11 and group.optimization else
                         '手动调测' if group.number > 11 else
                         batch.optimization.method if batch.optimization else '标准档位比例（旧算法）'),
                        group.optimization.target_output if group.optimization else '',
                        group.optimization.predicted_output if group.optimization else '',group.complete,
                        group.optimization.fixed_orange if group.optimization else ''])
            array_names = ('aa', 'bb_r', 'bb_g', 'bb_b', 'bb_uv')
            aliases = '/'.join(DISPLAY_ALIASES)
            lines = [f'% 预测建议，尚待实测；顺序{aliases}，索引对应显示组1至{len(batch.groups)}。',
                     f'% 第{display_number(batch,batch.anchor_group)}组为原第{batch.anchor_group}组基准；NaN表示无建议，不能作为设备指令。']
            for index, name in display_channels(enumerate(array_names)):
                values = [str(g.channels[index].suggested) if g.complete and g.channels[index].suggested is not None
                          else 'NaN' for g in batch.groups]
                lines.append(f'{name} = [{", ".join(values)}];')
            (folder/f'{caption}建议数组.m').write_text('\n'.join(lines)+'\n', encoding='utf-8')
            with (folder/f'{caption}建议档位.csv').open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.writer(handle)
                writer.writerow(['组', '通道', '标准参考PWM', f'基准实际PWM（原第{batch.anchor_group}组）', '标准比例',
                                 '期望峰值', '诊断/建议PWM', '整数档位峰值', '状态', '比较口径','建议可用'])
                for group in batch.groups:
                    for c in display_channels(group.channels):
                        writer.writerow([display_number(batch,group.number), c.alias, c.reference, c.anchor, c.ratio,
                                         c.desired_peak, c.suggested, c.achieved_peak,
                                         c.note+'；'+group.model_note,comparison_mode(batch,group.number),group.complete])
            with (folder/'逐组实测记录.csv').open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.writer(handle)
                writer.writerow(['记录', '组', '时间', *(f'{a}实际' for a in DISPLAY_ALIASES),
                                 '比较对象', '比较口径', '面积重合%', '相对RMSE%', '按完整建议执行', '备注',
                                 '对齐增益', '对齐点号', '对齐波长nm'])
                for n, record in enumerate(selected, 1):
                    comp = record.comparison
                    writer.writerow([n, display_number(batch,record.group_number), record.created_at, *display_channels(record.actual_levels),
                        comp.reference_name if comp else '', comparison_mode(batch,record.group_number), comp.overlap if comp else '',
                        comp.relative_rmse if comp else '', record.follows_suggestion, record.note,
                        comp.gain if comp else '', comp.alignment_sample if comp else '',
                        comp.alignment_wavelength if comp else ''])
            def write_spectrum(filename, spectrum, levels, kind):
                if spectrum is None:
                    return
                with (folder/filename).open('w', encoding='utf-8-sig', newline='') as handle:
                    writer = csv.writer(handle)
                    writer.writerow(['记录类型', kind])
                    for alias, value in zip(DISPLAY_ALIASES, display_channels(levels)):
                        writer.writerow([alias, value])
                    writer.writerow(['波长(nm)', spectrum.unit or '未知量纲'])
                    writer.writerows(zip(spectrum.wavelengths, spectrum.intensities))
            write_spectrum(f'标准第{batch.anchor_group:02d}组.csv', batch.standard,
                           tuple(x[3][batch.anchor_group-1] for x in GROUP_CHANNELS), f'真实标准第{batch.anchor_group}组')
            write_spectrum(f'第{display_number(batch,batch.anchor_group):02d}组匹配基准实测.csv', batch.anchor_measured, batch.anchor_levels, '已确认匹配基准实测')
            for group in batch.groups:
                write_spectrum(f'第{display_number(batch,group.number):02d}组_预测未实测.csv', group.predicted,
                               tuple(c.suggested for c in group.channels), '单路叠加预测，非标准，未实测')
            for n, record in enumerate(selected, 1):
                write_spectrum(f'第{display_number(batch,record.group_number):02d}组_实测记录{n:03d}.csv', record.measured,
                               record.actual_levels, '用户实际测量')
            if batch.refinements:
                with (folder/'小步调优建议_未实测.csv').open('w',encoding='utf-8-sig',newline='') as handle:
                    writer=csv.writer(handle)
                    writer.writerow(['组','时间',*(f'{a}原实际' for a in DISPLAY_ALIASES),
                        *(f'{a}建议' for a in DISPLAY_ALIASES),'原实测重合%','预测重合%',
                        '谱面积预计变化%','是否预测改善','说明'])
                    for result in batch.refinements:
                        writer.writerow([display_number(batch,result.group_number),result.created_at,*display_channels(result.actual_levels),
                            *display_channels(result.suggested_levels),result.before.overlap,result.after.overlap,
                            result.output_change_percent,result.improved,'；'.join(result.notes)])
                        write_spectrum(f'调优{result.identity}_预测未实测.csv',result.predicted,
                                       result.suggested_levels,'局部反馈预测，未实测')
                        write_spectrum(f'调优{result.identity}_来源实测.csv',result.measured,
                                       result.actual_levels,'调优来源真实实测')
            manifest['batches'].append(dict(
                identity=batch.identity, created_at=batch.created_at, mode=batch.mode,
                group_count=len(batch.groups), group_order=[g.number for g in batch.groups],
                anchor_group=batch.anchor_group, anchor_display_number=display_number(batch,batch.anchor_group),
                assumption=(('固定各组橙光，仅联合优化R/G/B/UV；面积仅展示，非标准十一组亮度'
                             if batch.optimization.fixed_orange else
                             '待调端自定义谱面积梯度；实测校正全谱优化，非标准十一组亮度')
                            if batch.optimization else ASSUMPTION),
                optimization=asdict(batch.optimization) if batch.optimization else None,
                historical=batch.identity != active_id, input_status=freshness,
                anchor_levels=batch.anchor_levels, standard=_spectrum_data(batch.standard),
                anchor_measured=_spectrum_data(batch.anchor_measured),
                anchor_comparison=_comparison_data(batch.anchor_comparison),
                calibration={key: dict(points=list(curve.points), levels=curve.column_levels,
                    response_error=curve.response_error, spectra=[_spectrum_data(s) for s in curve.spectra])
                    for key, curve in batch.curves},
                groups=[dict(number=g.number, display_number=display_number(batch,g.number), channels=[asdict(c) for c in g.channels],
                             custom_identity=g.custom_identity,
                             predicted=_spectrum_data(g.predicted), model_note=g.model_note,
                             output_scale=g.output_scale, shape_comparison=_comparison_data(g.shape_comparison),
                             optimization=asdict(g.optimization) if g.optimization else None)
                        for g in batch.groups],
                refinements=[dict(identity=r.identity,group=r.group_number,time=r.created_at,
                    actual_levels=r.actual_levels,suggested_levels=r.suggested_levels,
                    measured=_spectrum_data(r.measured),predicted=_spectrum_data(r.predicted),
                    before=_comparison_data(r.before),after=_comparison_data(r.after),
                    fit_error_percent=r.fit_error_percent,output_change_percent=r.output_change_percent,
                    improved=r.improved,notes=r.notes) for r in batch.refinements],
                measurements=[dict(group=r.group_number, actual_levels=r.actual_levels, time=r.created_at,
                    measured=_spectrum_data(r.measured), comparison=_comparison_data(r.comparison),
                    note=r.note, follows_suggestion=r.follows_suggestion) for r in selected]))
        # Recheck after serialization; snapshots remain valid historical evidence
        # even if the original files have moved or changed during export.
        for batch, entry in zip(batches, manifest['batches']):
            sources = batch.snapshots + tuple(r.measured.input_file for r in records
                if r.batch_id == batch.identity and r.measured.input_file) + tuple(
                    r.measured.input_file for r in batch.refinements if r.measured.input_file)
            try:
                verify_snapshots(sources)
            except (OSError, ValueError) as exc:
                entry['input_status'] = '历史快照，源文件已变化或不可用：' + str(exc)
        (staging/'完整记录.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2,
                                                     allow_nan=False), encoding='utf-8')
        (staging/'导出状态.txt').write_text(
            '导出完成。\n预测方法与假设见各批次完整记录；新优化梯度不是标准各组亮度。\n'
            '目标未达组仅供诊断，MATLAB数组为NaN；小步调优未经过新实测。\n'
            '仅所选基准组具有真实标准。原始快照与现存源文件状态见完整记录.json。\n',
            encoding='utf-8')
        staging.replace(destination)
    return destination
