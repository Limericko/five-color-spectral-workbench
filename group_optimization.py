"""Full-spectrum, measured-anchor tuning. Predictions are never acquisition records."""
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import product
import math
import uuid

import numpy as np

from calibration_groups import GROUP_CHANNELS
import group_transfer as gt
from runtime_support import verify_snapshots

OPTIMIZED = '全谱优化（实测校正）'
FIXED_A = '固定橙光 · 四路优化'
LEGACY = '标准档位比例（旧算法）'
METHODS = (FIXED_A, OPTIMIZED, LEGACY)
DEFAULT_TARGETS = '0.5,0.75,1,1.15,1.3,1.45,1.6,1.75,1.9,2.05,2.2'
ASSUMPTION = '实测基准校正单路叠加模型；相对谱面积为待调端自定义目标，非标准十一组亮度'
AREA_TOLERANCE = .02


@dataclass(frozen=True)
class OptimizationInfo:
    method: str
    targets: tuple
    gains: tuple
    fit_error_percent: float
    condition: float
    anchor_area: float
    allow_low: bool
    minimum_overlap: float
    notes: tuple
    fixed_orange: tuple = ()


@dataclass(frozen=True)
class GroupFit:
    target_output: float | None
    predicted_output: float
    acceptable: bool
    notes: tuple
    fixed_orange: int | None = None


@dataclass(frozen=True)
class Refinement:
    identity: str
    group_number: int
    created_at: str
    actual_levels: tuple
    suggested_levels: tuple
    measured: object
    predicted: object
    before: object
    after: object
    fit_error_percent: float
    output_change_percent: float
    improved: bool
    notes: tuple


def rebase_targets(text, anchor_group):
    gt.validate_anchor_group(anchor_group)
    values = _target_values(text)
    return ','.join(format(v / values[anchor_group-1], '.12g') for v in values)


def _target_values(text):
    try:
        values = tuple(float(x.strip()) for x in text.replace('，', ',').split(','))
    except (ValueError, AttributeError) as exc:
        raise ValueError('输出目标请填写11个逗号分隔的正数。') from exc
    if (len(values) != 11 or any(not math.isfinite(x) or x <= 0 for x in values)
            or any(b <= a for a,b in zip(values,values[1:]))):
        raise ValueError('需11个递增的正数作为相对谱面积目标。')
    return values


def parse_targets(text, anchor_group=gt.ANCHOR_GROUP):
    gt.validate_anchor_group(anchor_group)
    values = _target_values(text)
    if abs(values[anchor_group-1]-1) > 1e-12 or any(b-a < .01-1e-12 for a,b in zip(values,values[1:])):
        raise ValueError(f'相邻输出目标至少相差0.01，第{anchor_group}组必须为1。')
    return values


def orange_ladder(actual, anchor_group=gt.ANCHOR_GROUP):
    """Original reference A steps, except the confirmed DUT anchor in the selected group."""
    values = list(GROUP_CHANNELS[0][3])
    values[gt.validate_anchor_group(anchor_group)-1] = gt.parse_levels(actual)[0]
    return tuple(values)


class SpectralModel:
    """One common reference grid; original measured segments, no high extrapolation."""
    def __init__(self, api, curves, standard, measured, actual, sample, allow_low=False):
        self.api = api
        self.curves = tuple(curves[k] for k, _, _, _ in GROUP_CHANNELS)
        self.actual = np.array(gt.parse_levels(actual), dtype=float)
        if any(not c.spectra or len(c.spectra) != len(c.column_levels) for c in self.curves):
            raise ValueError('全谱优化需要五路每个标定档的完整光谱。')
        spectra = [s for c in self.curves for s in c.spectra]
        units = {s.unit for s in spectra}
        if len(units) != 1 or '' in units or measured.unit not in units:
            raise ValueError('实测校正要求五路标定与混光实测的单位明确且相同；标准允许异单位，只比较谱形。')
        self.unit = next(iter(units))
        lower = max(s.wavelengths[0] for s in (*spectra,standard,measured))
        upper = min(s.wavelengths[-1] for s in (*spectra,standard,measured))
        for s in (*spectra,standard,measured):
            api._check_gaps(s,lower,upper)
        self.wave = standard.wavelengths[(standard.wavelengths >= lower)&(standard.wavelengths <= upper)]
        if len(self.wave) < 10:
            raise ValueError('模型与基准公共波段不足10点。')
        sample = gt.parse_alignment_sample(sample)
        if sample > len(standard.wavelengths):
            raise ValueError('参考对齐点超出标准光谱。')
        where = np.flatnonzero(self.wave == standard.wavelengths[sample-1])
        if len(where) != 1:
            raise ValueError('参考对齐点不在完整标定与实测公共波段内。')
        self.point = int(where[0])
        self.target = np.interp(self.wave,standard.wavelengths,standard.intensities)
        self.measured = np.interp(self.wave,measured.wavelengths,measured.intensities)
        if (self.target[self.point] <= max(self.target)*1e-12
                or self.measured[self.point] <= max(self.measured)*1e-12):
            raise ValueError('对齐点强度为零或接近零，请选择有信号的参考点。')
        self.q = api.quadrature_weights(self.wave)
        self.weight = np.sqrt(self.q/self.q.sum())
        self.scale = max(self.target)
        self.nodes, self.spectra = [], []
        for c in self.curves:
            api.validate_calibration_levels(c.column_levels)
            ordered = sorted(zip(c.column_levels,c.spectra))
            pwm = np.array([p for p,_ in ordered],dtype=float)
            data = np.array([np.interp(self.wave,s.wavelengths,s.intensities) for _,s in ordered])
            if pwm[0] > 0 and allow_low:
                pwm = np.r_[0.,pwm]
                data = np.vstack((np.zeros_like(self.wave),data))
            self.nodes.append(pwm)
            self.spectra.append(data)
        self.low = np.array([n[0] for n in self.nodes])
        self.high = np.array([min(4095,n[-1]) for n in self.nodes])
        original_low = np.array([min(c.column_levels) for c in self.curves])
        if np.any(self.actual < original_low) or np.any(self.actual > self.high):
            raise ValueError('用于模型校正的实际档位必须在五路已测范围内；请补测对应单路，不能用低档估算校正。')
        matrix = self.components(self.actual)
        self.base_matrix = matrix
        norms = np.linalg.norm(matrix*self.weight[:,None],axis=0)
        if np.any(norms <= 0) or np.max(self.measured) <= 0:
            raise ValueError('混光或开启通道没有有效信号。')
        self.condition = float(np.linalg.cond(matrix*self.weight[:,None]/norms))
        if self.condition > 1000:
            raise ValueError('五路光谱无法可靠区分，请补做单路扰动测量。')
        from optional_solvers import nnls
        gains,_ = nnls(matrix*self.weight[:,None],self.measured*self.weight)
        fitted = matrix@gains
        self.fit_error = float(np.linalg.norm((fitted-self.measured)*self.weight) /
                               np.linalg.norm(self.measured*self.weight))
        if self.fit_error > .10 or np.any(gains <= 0):
            raise ValueError(f'单路模型不能可靠解释混光（拟合误差{self.fit_error:.2%}）；请核对通道、热状态和标定，或补测。')
        # Enforce the measured anchor's total area as 1.0 without changing its shape.
        self.anchor_area = float(self.q@self.measured)
        self.gains = gains*(self.anchor_area/float(self.q@fitted))

    def components(self,levels):
        values = np.asarray(levels,dtype=float)
        if (values.shape != (5,) or not np.all(np.isfinite(values))
                or np.any(values < self.low-1e-8) or np.any(values > self.high+1e-8)):
            raise ValueError('档位超出模型已允许的实测/低档估算范围，未外推。')
        columns = []
        for value,pwm,data in zip(values,self.nodes,self.spectra):
            right = min(max(1,int(np.searchsorted(pwm,value))),len(pwm)-1)
            left = right-1
            fraction = (value-pwm[left])/(pwm[right]-pwm[left])
            columns.append(data[left]+fraction*(data[right]-data[left]))
        return np.column_stack(columns)

    def predict(self,levels):
        return self.components(levels)@self.gains

    def shape_error(self,values):
        if values[self.point] <= max(max(values),1e-100)*1e-12:
            return np.full(len(values),1e6)
        aligned = values*self.target[self.point]/values[self.point]
        return (aligned-self.target)*self.weight/self.scale

    def overlap(self,values):
        if values[self.point] <= 0:
            return 0.
        aligned = values*self.target[self.point]/values[self.point]
        return float(100*(self.q@np.minimum(self.target,aligned))/(self.q@np.maximum(self.target,aligned)))

    def spectrum(self,values,name):
        return self.api.Spectrum(self.wave,values,name,self.unit)


def _solve(model, target, seed, previous_output=0.):
    """Bounded multistart fit, then explicit integer/target checks. No hidden clamping."""
    from optional_solvers import least_squares
    span = np.maximum(1,model.high-model.low)
    area_min = max(target*(1-AREA_TOLERANCE),previous_output+1e-5)
    area_max = target*(1+AREA_TOLERANCE)
    if target < 1:
        area_max = min(area_max,1-1e-5)  # Lower groups must stay below the preserved anchor.

    def residual(x):
        values = model.predict(model.low+x*span)
        output = float(model.q@values)/model.anchor_area
        # Fit target area tightly; enforce remaining tolerance again after rounding.
        return np.r_[model.shape_error(values),10*(output-target)/target]

    starts = (seed,model.actual*target,model.low+.3*span,model.low+.8*span)
    solutions = []
    for start in starts:
        x = np.clip((np.array(start)-model.low)/span,1e-9,1-1e-9)
        result = least_squares(residual,x,bounds=(np.zeros(5),np.ones(5)),
                               max_nfev=250,ftol=1e-9,xtol=1e-9,gtol=1e-9)
        if np.all(np.isfinite(result.x)):
            solutions.append(model.low+result.x*span)
    candidates = [np.clip(np.round(seed),model.low,model.high).astype(int)]
    for levels in solutions:
        candidates.extend(np.array(v) for v in product(*[
            sorted({int(np.floor(v)),int(np.ceil(v))}) for v in np.clip(levels,model.low,model.high)]))
    def score(levels):
        values = model.predict(levels)
        area = float(model.q@values)/model.anchor_area
        error = model.shape_error(values)
        feasible = area_min <= area <= area_max
        return (not feasible, -model.overlap(values) if feasible else abs(area-target),
                float(error@error)+100*((area-target)/target)**2,
                float(np.linalg.norm((levels-model.actual)/span)))
    return min(candidates,key=score),area_min,area_max


def _solve_fixed_orange(model, orange, seed):
    """Only four free channels, with measured knots as multistart seeds."""
    from optional_solvers import least_squares
    low, high = model.low[1:], model.high[1:]
    span = np.maximum(1, high-low)
    free = np.flatnonzero(high > low)
    def full(x):
        other = low.copy()
        other[free] += x*span[free]
        return np.r_[orange, other]
    def residual(x):
        return model.shape_error(model.predict(full(x)))
    starts = [seed, model.actual*orange/max(model.actual[0], 1)]
    starts.extend(np.r_[orange, low+fraction*span] for fraction in (.15, .5, .85))
    # Keep non-monotonic measured branches; never sort spectra by intensity.
    starts.extend(np.array([c[3][i] for c in GROUP_CHANNELS]) for i in range(11))
    choices = []
    for start in starts:
        x = np.clip((np.asarray(start)[1:][free]-low[free])/span[free], 1e-9, 1-1e-9)
        fit = least_squares(residual, x, bounds=(np.zeros(len(free)), np.ones(len(free))),
                            max_nfev=250, ftol=1e-9, xtol=1e-9, gtol=1e-9) if len(free) else None
        values = full(fit.x if fit is not None else x)
        choices.extend(np.array(v) for v in product(*[
            sorted({int(np.floor(v)), int(np.ceil(v))})
            for v in np.clip(values, model.low, model.high)]))
    def score(levels):
        values = model.predict(levels)
        error = model.shape_error(values)
        return (-model.overlap(values), float(error@error),
                float(np.linalg.norm((levels[1:]-model.actual[1:])/span)))
    return min(choices, key=score)


def predict_optimized(api,calibration,standard,measured,actual_levels,*,targets=None,
                      alignment_sample=299,allow_low=False,minimum_overlap=90.,confirmed=False,
                      method=OPTIMIZED,anchor_group=gt.ANCHOR_GROUP):
    gt.validate_anchor_group(anchor_group)
    if not confirmed:
        raise ValueError(f'请确认第{anchor_group}组基准和所选预测方法。')
    if method not in (FIXED_A, OPTIMIZED):
        raise ValueError('未知的全谱预测方法。')
    fixed = method == FIXED_A
    desired = () if fixed else parse_targets(
        rebase_targets(DEFAULT_TARGETS, anchor_group) if targets is None else targets, anchor_group)
    threshold = float(minimum_overlap)
    if not math.isfinite(threshold) or not 0 < threshold <= 100:
        raise ValueError('预测谱形参考线须为0–100之间的数值（不含0），不是设备合格线。')
    actual = gt.parse_levels(actual_levels)
    if any(k not in calibration for k,_,_,_ in GROUP_CHANNELS):
        raise ValueError('请先读取待调光源完整五路标定。')
    curves = tuple((k,replace(calibration[k],spectra=tuple(gt.spectrum_snapshot(s)
                    for s in calibration[k].spectra))) for k,_,_,_ in GROUP_CHANNELS)
    standard,measured = gt.spectrum_snapshot(standard),gt.spectrum_snapshot(measured)
    snapshots = tuple(dict.fromkeys(s for s in (standard.input_file,measured.input_file,
                                  *(c.input_file for _,c in curves)) if s))
    verify_snapshots(snapshots)
    model = SpectralModel(api,dict(curves),standard,measured,actual,alignment_sample,allow_low)
    oranges = orange_ladder(actual, anchor_group) if fixed else ()
    for number, value in enumerate(oranges, 1):
        if not model.low[0] <= value <= model.high[0]:
            raise ValueError(f'第{number}组固定A{value}超出允许标定范围'
                             f'{model.low[0]:g}–{model.high[0]:g}；请补测橙光，未自动缩放。')
    anchor_comp = gt.compare_spectra(api,standard,measured,gt.MATLAB_MODE,f'真实标准第{anchor_group}组',
                                    alignment_sample=alignment_sample)
    info = OptimizationInfo(method,desired,tuple(float(v) for v in model.gains),
                            model.fit_error*100,model.condition,model.anchor_area,bool(allow_low),threshold,
                            ('仅同一基准拟合，未独立验证其他档位；高低档须实测。',
                             ('固定各组橙光，仅优化R/G/B/UV；模型相对谱面积仅展示，不作为目标。'
                              if fixed else f'相对输出=公共波段谱面积/第{anchor_group}组实测谱面积；非光通量，非标准组亮度。'),
                             '默认禁止低档估算；达到标定边界应补测，不能按4095上限外推。'),
                            oranges)
    groups,previous,seed = [],0.,model.actual.copy()
    for index,target in enumerate((None,)*11 if fixed else desired):
        number = index+1
        if number == anchor_group:
            levels,area_min,area_max = model.actual.astype(int),.98,1.02
        elif fixed:
            levels = _solve_fixed_orange(model,oranges[index],seed)
        else:
            levels,area_min,area_max = _solve(model,target,seed,previous)
        values = model.predict(levels)
        output = float(model.q@values)/model.anchor_area
        spectrum = model.spectrum(values,'实测幅度校正的单路叠加预测（未实测）')
        comparison = gt.compare_spectra(api,standard,spectrum,gt.MATLAB_MODE,f'第{anchor_group}组标准谱形（共用参考）',
                                        alignment_sample=alignment_sample)
        notes = []
        within_area = True if fixed else area_min <= output <= area_max
        if not within_area:
            notes.append(f'输出目标{target:g}×未达：模型{output:.3f}×；容差±2%，未自动降低目标')
        score = anchor_comp.overlap if number == anchor_group else comparison.overlap
        acceptable = within_area and score >= threshold
        if score < threshold:
            notes.append(f'谱形{score:.2f}%低于预测参考线{threshold:g}%；'
                         + ('固定橙光未降低，请查看其余通道边界并补测' if fixed else '需调整目标或补测'))
        if number == anchor_group:
            notes.append(f'保留第{anchor_group}组真实档位；不因模型优化改写基准')
            acceptable = True
        if not fixed and number != anchor_group and output <= previous:
            acceptable = False
            notes.append('输出不递增，不能作为本组有效建议')
        channels = []
        for i,((key,alias,_,reference),anchor) in enumerate(zip(GROUP_CHANNELS,actual)):
            c = calibration[key]
            warnings = [('固定橙光' if i == 0 else '四路联合优化') if fixed
                        else '全谱联合优化；非标准PWM比例换算']
            if levels[i] < min(c.column_levels):
                warnings.append('低于最低标定档：0到首测点线性估算，须补测')
            if levels[i] in (min(c.column_levels),max(c.column_levels)):
                warnings.append('触及已测边界，扩大范围前须补测')
                if fixed and i > 0 and number != anchor_group:
                    notes.append(f'{alias}{int(levels[i])}触及已测'
                                 + ('上限' if levels[i] == max(c.column_levels) else '下限'))
            if c.response_error:
                warnings.append('保留响应回退数据，需核查对应档位')
            if number == anchor_group:
                warnings.append('保留实际基准')
            channels.append(gt.TransferChannel(key,alias,reference[index],anchor,
                reference[index]/reference[anchor_group-1],None,int(levels[i]),None,'；'.join(warnings)))
        if acceptable:
            previous = output
        seed = levels
        groups.append(gt.TransferGroup(number,tuple(channels),spectrum,'；'.join(notes),1.,comparison,
                                      GroupFit(target,output,acceptable,tuple(notes),
                                               oranges[index] if fixed else None)))
    verify_snapshots(snapshots)
    return gt.TransferBatch(uuid.uuid4().hex,datetime.now().isoformat(timespec='seconds'),gt.MATLAB_MODE,
        actual,standard,measured,anchor_comp,curves,tuple(groups),snapshots,info,anchor_group=anchor_group)


def predict_custom_group(api, batch, model, identity, orange):
    """Use the same measured-anchor four-channel solver for an explicitly added group."""
    if not model.low[0] <= orange <= model.high[0]:
        raise ValueError(f'固定A{orange}超出允许标定范围{model.low[0]:g}–{model.high[0]:g}，请补测。')
    levels = _solve_fixed_orange(model, orange, model.actual)
    values = model.predict(levels)
    output = float(model.q@values)/model.anchor_area
    spectrum = model.spectrum(values, '自定义组 · 固定橙光四路预测（未实测）')
    comparison = gt.compare_spectra(api, batch.standard, spectrum, gt.MATLAB_MODE,
        f'基准标准谱形（原第{batch.anchor_group}组）', alignment_sample=batch.anchor_comparison.alignment_sample or 299)
    threshold = batch.optimization.minimum_overlap if batch.optimization else 90.
    notes = [] if comparison.overlap >= threshold else [f'谱形低于预测参考线{threshold:g}%，需实测调优']
    channels = []
    for index, ((key, alias, _, _), anchor) in enumerate(zip(GROUP_CHANNELS, batch.anchor_levels)):
        curve = dict(batch.curves)[key]
        warning = '固定橙光' if index == 0 else '四路联合优化'
        if levels[index] < min(curve.column_levels):
            warning += '；低于最低标定档：低档估算，须补测'
        if levels[index] in (min(curve.column_levels),max(curve.column_levels)):
            notes.append(f'{alias}{int(levels[index])}触及已测边界')
        channels.append(gt.TransferChannel(key, alias, None, anchor, None, None,
                                           int(levels[index]), None, warning))
    return gt.TransferGroup(identity, tuple(channels), spectrum, '；'.join(notes), 1., comparison,
        GroupFit(None, output, comparison.overlap >= threshold, tuple(notes), orange))


def refine_measurement(api,batch,number,measured,actual_levels,*,step=.20,use_saved_reference=False,
                       fixed_orange=None, fixed_green=False):
    from custom_groups import get_group, comparison_mode
    group = get_group(batch, number)
    if comparison_mode(batch, number) != gt.MATLAB_MODE:
        raise ValueError('小步调优需要MATLAB谱形比较模式和有效组号。')
    if not math.isfinite(step) or not .01 <= step <= .5:
        raise ValueError('本轮档位变化范围应为1%–50%。')
    actual = gt.parse_levels(actual_levels)
    # Continuation uses the selected saved measurement. New acquisitions still
    # cross record_measurement's file freshness boundary.
    snapshots = () if use_saved_reference else batch.snapshots+(
        (measured.input_file,) if measured.input_file else ())
    verify_snapshots(snapshots)
    point = batch.anchor_comparison.alignment_sample or 299
    model = SpectralModel(api,dict(batch.curves),batch.standard,measured,actual,point,False)
    low = np.maximum(model.low,np.ceil(model.actual*(1-step)))
    high = np.minimum(model.high,np.floor(model.actual*(1+step)))
    fixed = fixed_orange
    if fixed is None:
        fixed = (group.optimization is not None and group.optimization.fixed_orange is not None
                 or batch.optimization is not None and batch.optimization.method == FIXED_A)
    if fixed:
        low[0] = high[0] = model.actual[0]
    if fixed_green:
        low[2] = high[2] = model.actual[2]
    span = np.maximum(1,high-low)
    def predict(levels):
        return model.measured+(model.components(levels)-model.base_matrix)@model.gains
    choices = {actual}
    def add_fit(free):
        if not len(free):
            return
        from optional_solvers import least_squares
        def full(x):
            levels = model.actual.copy()
            levels[free] = low[free]+x*span[free]
            return levels
        def residual(x):
            values = predict(full(x))
            output = float(model.q@values)/model.anchor_area
            return np.r_[model.shape_error(values),
                         np.minimum(values,0)*model.weight*100/max(model.measured),
                         2*(output-1)]
        start = np.clip((model.actual[free]-low[free])/span[free],1e-9,1-1e-9)
        fit = least_squares(residual,start,bounds=(np.zeros(len(free)),np.ones(len(free))),
                            max_nfev=300,ftol=1e-10,xtol=1e-10,gtol=1e-10)
        delta = full(fit.x)-model.actual
        for fraction in (1., .75, .5, .25):
            levels = np.clip(model.actual+fraction*delta, low, high)
            choices.update(product(*[{math.floor(v),math.ceil(v)} for v in levels]))
    free = np.flatnonzero(high > low)
    add_fit(free)
    if 0 in free:
        # Keep solutions requiring no change to A in contention as well.
        add_fit(free[free != 0])
    original_error = model.shape_error(model.measured)
    original_error = float(original_error@original_error)
    original_overlap = model.overlap(model.measured)
    def score(levels):
        values = predict(levels)
        area = float(model.q@values)/model.anchor_area
        if min(values) < 0 or abs(area-1) > .03+1e-12:
            return (1,0.,0.,0)
        error = model.shape_error(values)
        overlap = model.overlap(values)
        error = float(error@error)
        if error > original_error+1e-14 or (levels != actual and overlap <= original_overlap+1e-9):
            return (1,0.,0.,0)
        return (0,-overlap,error,sum(abs(a-b) for a,b in zip(levels,actual)))
    levels = min(choices, key=lambda v: (score(v), v))
    values = predict(levels)
    improved = not np.array_equal(levels,actual)
    predicted = model.spectrum(values,'本轮局部实测反馈预测（尚未实测）')
    # Evaluate "before" and "after" on precisely the same model-common wavelength band.
    before = gt.compare_spectra(api,batch.standard,model.spectrum(model.measured,'本轮实际实测公共波段'),
                                gt.MATLAB_MODE,f'本轮实测与第{batch.anchor_group}组标准谱形',alignment_sample=point)
    after = gt.compare_spectra(api,batch.standard,predicted,gt.MATLAB_MODE,f'第{batch.anchor_group}组标准谱形（共用参考）',
                               alignment_sample=point)
    notes = ['只预测本轮局部变化；调档后须重新测量，不自动改写实际档位。',
             f'每路不超过当前档位±{step:.0%}且在已测范围内；公共谱面积变化限制±3%。',
             '预期收益接近测量波动时，先重复测量再决定是否调整。']
    if fixed and fixed_green:
        notes.insert(0, f'保持实测 A {actual[0]}、G {actual[2]}，调 R、B、UV。')
    elif fixed_green:
        notes.insert(0, f'保持实测 G {actual[2]}，调 R、A、B、UV。')
    elif fixed:
        notes.insert(0, f'保持本次实测橙光A{actual[0]}，只调优R/G/B/UV；不改写原批次固定橙光表。')
    else:
        notes.insert(0, '五路联调，橙光 A 参与本轮预测。')
    if not improved:
        notes.append('未找到同时改善谱形重合与全谱误差的有效整数档位，建议保持当前或补测。')
    if use_saved_reference:
        notes.append('沿用本批次已保存基准、标定与所选实测快照调优。')
    verify_snapshots(snapshots)
    return Refinement(uuid.uuid4().hex,number,datetime.now().isoformat(timespec='seconds'),actual,
        tuple(int(v) for v in levels),gt.spectrum_snapshot(measured),predicted,before,after,
        model.fit_error*100,(float(model.q@values)/model.anchor_area-1)*100,improved,tuple(notes))
