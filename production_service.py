"""GUI-independent production operations using the unchanged scientific core."""
from dataclasses import replace
from pathlib import Path
import re
import spectral_core as api
import group_transfer as gt
import group_optimization as opt
from custom_groups import apply_layout, extend_batch


def load_spectrum(selection):
    path, column = selection
    if not str(path).strip():
        raise ValueError('请选择光谱文件。')
    return api.load_single_spectrum(
        path, intensity_column=int(column) if str(column).strip() else None,
        visible_only=False)


_NON_ACQUIRED = re.compile(
    r'(?<!非)(?:模拟|仿真|合成|预测|理论)|未实测|非实测|残差|混光分解|'
    r'(?<!not )(?<!non )\b(?:simulated|simulation|synthetic|predicted|prediction|'
    r'theoretical|modeled|modelled|reconstructed|unmeasured|not measured|residual)\b',
    re.IGNORECASE)


def _require_acquisition(spectrum, role):
    for key, value in spectrum.metadata:
        key = key.casefold().replace('_', ' ')
        column_header = (key.startswith(('波长', '光谱数据', 'wavelength', 'spectrum data'))
                         or key in ('nm', 'no', 'no.', 'λ', '强度', 'intensity'))
        if key in api.SPECTRUM_ORIGIN_FLAGS and value.casefold() in ('true', 'yes', '1', '是'):
            declaration = key
        elif key in api.SPECTRUM_PROVENANCE_FIELDS or column_header:
            declaration = value
        else:
            continue
        if key in ('source', 'data source', '来源', '数据来源'):
            # Inspect source descriptions as words. Paths and filenames are opaque.
            words = re.split(r'[\s,，;；()（）]+', declaration)
            declaration = ' '.join(word for word in words if word.isalpha())
        if _NON_ACQUIRED.search(declaration.replace('_', ' ').replace('-', ' ')):
            raise ValueError(f'{role}需要真实实测光谱，所选数据标注为“{key}: {value}”。')


def check_mixed_levels(spectrum, levels):
    """Older instrument CSVs lack PWM metadata. Check every known pair when provided."""
    from calibration_groups import GROUP_CHANNELS
    metadata = dict(spectrum.metadata)
    if metadata.get('采集类型') in ('单路标定', '五色基底'):
        raise ValueError('此列是单路测量，请选择五路同时点亮时的混光实测。')
    for (_, alias, _, _), actual in zip(GROUP_CHANNELS, levels):
        recorded = metadata.get(alias + '实际档位')
        if recorded is not None and actual not in (None, ''):
            if not str(actual).isdecimal() or int(actual) != int(recorded):
                raise ValueError(f'{alias} 档位不符：实测文件为 {recorded}，填写的是 {actual}。')


def compare_batches(reference_file, entries, mode, alignment_sample):
    """Evaluate every batch on the same samples of the selected reference."""
    if not entries:
        raise ValueError('请至少添加一条待比较光谱。')
    reference = load_spectrum(reference_file)
    spectra = []
    for name, selection in entries:
        try:
            spectra.append(load_spectrum(selection))
        except (OSError, ValueError) as exc:
            raise ValueError(f'{name}：{exc}') from exc
    lower = max(s.wavelengths[0] for s in [reference, *spectra])
    upper = min(s.wavelengths[-1] for s in [reference, *spectra])
    wave = reference.wavelengths
    start, stop = int(wave.searchsorted(lower)), int(wave.searchsorted(upper, side='right'))
    if stop - start < 10:
        raise ValueError('所有批次的公共波段不足10个参考采样点。')
    if mode == gt.MATLAB_MODE:
        if not start < alignment_sample <= stop:
            raise ValueError('参考谱的对齐点不在各批次公共波段内，请修改点号或选择归一化谱形。')
        alignment_sample -= start
    shared = replace(reference, wavelengths=wave[start:stop], intensities=reference.intensities[start:stop])
    results = []
    for (name, _), spectrum in zip(entries, spectra):
        try:
            comparison = gt.compare_spectra(api, shared, spectrum, mode, '参考批次',
                                            alignment_sample=alignment_sample)
        except ValueError as exc:
            raise ValueError(f'{name}：{exc}') from exc
        if comparison.alignment_sample is not None:
            comparison = replace(comparison, alignment_sample=comparison.alignment_sample + start)
        results.append(comparison)
    return results


def prepare_batch(values, template=None, *, layout=None):
    standard = template['standard'] if template else load_spectrum(values['standard'])
    calibration = {}
    for key, (path, mapping) in values['calibration'].items():
        if not path:
            raise ValueError(f'缺少 {key} 标定文件。')
        levels = api.parse_calibration_mapping(mapping) if mapping.strip() else None
        calibration[key] = api.load_calibration_csv(
            path, levels, expected_color=key, require_monotonic=False)
        for spectrum in calibration[key].spectra:
            _require_acquisition(spectrum, f'{key} 标定')
    measured = load_spectrum(values['anchor'])
    _require_acquisition(measured, '本台匹配基准')
    check_mixed_levels(measured, values['actual'])
    settings = template['settings'] if template else values['settings']
    anchor_group = settings.get('anchor_group', gt.ANCHOR_GROUP)
    method = settings.get('method', opt.FIXED_A)
    frozen_standard = replace(standard, input_file=None) if template else standard
    if method == opt.LEGACY:
        batch = gt.predict_groups(
            api, calibration, frozen_standard, measured, values['actual'],
            mode=settings.get('mode', gt.MATLAB_MODE),
            alignment_sample=settings.get('alignment_sample', 299),
            anchor_group=anchor_group, confirmed=values['confirmed'])
    else:
        # Published standard lives in its immutable template snapshot. Its old
        # filesystem location may legitimately have moved between releases.
        batch = opt.predict_optimized(
            api, calibration, frozen_standard, measured, values['actual'],
            targets=settings.get('targets'),
            alignment_sample=int(settings.get('alignment_sample', 299)),
            allow_low=bool(settings.get('allow_low', False)),
            minimum_overlap=float(settings.get('minimum_overlap', 90)),
            anchor_group=anchor_group, confirmed=values['confirmed'], method=method)
    if layout is None and template:
        layout = template.get('layout')
    if layout:
        # Layout is a frozen template property. Baseline spectra were just read;
        # only standard's old source is exempt from rereading.
        batch = apply_layout(api, batch, layout)
    if template:
        batch = replace(batch, standard=standard)
    return batch


def _read_measurement(values):
    measured = load_spectrum((values['path'], values.get('column', '')))
    _require_acquisition(measured, '采集记录')
    check_mixed_levels(measured, values['actual'])
    return measured


def preview_peaks(batch, group, values):
    from channel_consistency import mixed_peaks
    from custom_groups import comparison_mode, get_group
    measured = _read_measurement(values)
    mode = comparison_mode(batch, group)
    comparison = gt.compare_group_spectrum(api, batch, get_group(batch, group), measured, mode)
    levels = tuple(int(s) if s.isascii() and s.isdecimal() and int(s) <= 4095 else None
                   for s in values['actual'])
    return mixed_peaks(comparison, levels)


def compare_measurement(batch, group, values):
    return gt.record_measurement(api, batch, group, _read_measurement(values), values['actual'],
                                 use_saved_reference=True)


def add_groups(batch, position, values):
    return extend_batch(api, batch, position, values, use_saved_reference=True)


def refinement(batch, group, record, *, fixed_orange=None, fixed_green=False):
    return opt.refine_measurement(api, batch, group, record.measured, record.actual_levels,
                                  use_saved_reference=True, fixed_orange=fixed_orange, fixed_green=fixed_green)


def template_for(batch):
    from custom_groups import layout_for
    optimization = batch.optimization
    return dict(standard=batch.standard, layout=layout_for(batch), settings=dict(
        anchor_group=batch.anchor_group, mode=batch.mode, method=optimization.method if optimization else opt.LEGACY,
        alignment_sample=batch.anchor_comparison.alignment_sample or 299,
        allow_low=optimization.allow_low if optimization else False,
        minimum_overlap=optimization.minimum_overlap if optimization else 90,
        targets=','.join(map(str, optimization.targets)) if optimization and optimization.targets
        else opt.rebase_targets(opt.DEFAULT_TARGETS, batch.anchor_group)))


def legacy_defaults():
    inputs = dict(combined_path='', target_path='', measured_path='', target_column_var='',
                  measured_column_var='', allow_unit_mismatch_var=False, calibration_levels_var='',
                  transfer_standard_path='', transfer_standard_column='', transfer_anchor_path='',
                  transfer_anchor_column='', transfer_anchor_group=gt.ANCHOR_GROUP, transfer_mode=gt.MATLAB_MODE,
                  transfer_alignment_sample='299', transfer_method=opt.FIXED_A,
                  transfer_output_targets=opt.DEFAULT_TARGETS, transfer_allow_low=False,
                  transfer_minimum_overlap='90', calibration_paths={})
    for key, _, _, _ in __import__('calibration_groups').GROUP_CHANNELS:
        for prefix in ('actual_level_vars.', 'calibration_mapping_vars.', 'transfer_anchor_levels.'):
            inputs[prefix + key] = ''
    return inputs


def report_process(output, batch, records, job, final_only, result_queue):
    """Spawn entry: only numerical core and PDF backend are loaded here."""
    try:
        from runtime_diagnostics import configure_plot_cache
        configure_plot_cache()
        from group_measurement_report import export_group_measurement_report
        directory = export_group_measurement_report(
            output, api, batch, records, job=job, final_only=final_only, preserve_saved=True)
        result_queue.put(('ok', str(directory)))
    except BaseException as exc:
        from runtime_support import log_exception
        log_exception('生产报告子进程失败')
        result_queue.put(('error', str(exc)))


def export_report(output, batch, records, job, final_only=False):
    """Run outside GUI and fail visibly if the report process exits prematurely."""
    import multiprocessing
    import queue
    import time
    context = multiprocessing.get_context('spawn')
    result = context.Queue()
    process = context.Process(target=report_process, args=(
        str(output), batch, tuple(records), job, final_only, result), daemon=False)
    process.start()
    started = time.monotonic()
    try:
        while True:
            if time.monotonic() - started > 300:
                raise TimeoutError('报告超过5分钟未完成，可保留实测记录后重试。')
            try:
                status, payload = result.get(timeout=.2)
                process.join(timeout=10)
                if status != 'ok':
                    raise ValueError(payload)
                return Path(payload)
            except queue.Empty:
                if not process.is_alive():
                    # The queue feeder can trail child exit by a short interval.
                    try:
                        status, payload = result.get(timeout=1)
                    except queue.Empty:
                        raise RuntimeError(f'报告进程异常退出（{process.exitcode}），可重试。')
                    if status != 'ok':
                        raise ValueError(payload)
                    return Path(payload)
    finally:
        process.join(timeout=2)
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
        result.close()
