"""Render an export snapshot in a separate process, keeping Tk responsive."""
import multiprocessing
import time
from spectrum_display import reset_spectrum_view


def build_export_figure(api, sources, result, validation):
    from matplotlib.figure import Figure
    r, v = result, validation
    figure = Figure(figsize=(10.5, 10), dpi=100, constrained_layout=True, facecolor='white')
    source, spectrum, residual = figure.subplots(3, 1)
    for _, spec in api.ENGINEERING_DISPLAY_SPECS:
        s = sources[spec.key]
        source.plot(s.wavelengths, s.intensities, color=spec.plot_color, lw=1.5,
                    label=f'{api.LED_CHANNEL[spec.key]} {spec.display_name}')
    source.set_title('五路原始光谱')
    source.set_ylabel(next(iter(sources.values())).unit or '强度（单位未知）')
    spectrum.plot(r.wavelengths, r.target, color='#434b4c', label='标准')
    spectrum.plot(r.wavelengths, r.reconstructed, color='#356f75', ls='--', label='理论重建')
    residual.plot(r.wavelengths, r.residual, color='#356f75', ls='--', label='理论残差')
    if v:
        spectrum.plot(v.wavelengths, v.measured, color='#946426', ls='-.', label='实测')
        residual.plot(v.wavelengths, v.residual, color='#946426', ls='-.', label='实测残差')
    spectrum.set_title('标准 / 理论 / 实测对比')
    spectrum.set_ylabel(r.unit or '强度（单位未知）')
    residual.set_title('残差 = 标准 − 理论 / 实测')
    residual.axhline(0, color='#5f6668', lw=.6)
    residual.set_ylabel(r.unit or '强度残差')
    for axis in (source, spectrum, residual):
        axis.set_xlabel('波长 / nm')
        axis.grid(axis='y', alpha=.2)
        axis.legend(frameon=False, fontsize=9, ncol=5 if axis is source else 3)
        reset_spectrum_view(axis)
    return figure


def _render_snapshot(payload, connection):
    """Child entry point: no Tk objects or GUI figures cross the boundary."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import spectral_core as api
        if payload.get('group_report'):
            from group_measurement_report import export_group_measurement_report
            output = export_group_measurement_report(
                payload['parent'], api, payload['batch'], payload['records'],
                job=payload.get('job'), final_only=payload.get('final_only', False),
                session=payload.get('session'))
            connection.send((True, str(output)))
            return
        from background_workflow import verify_current_files
        r, v = payload['reconstruction'], payload['validation']
        verify_current_files(r, v, payload['calibration_snapshots'], payload['missing_paths'])
        if payload.get('report_only'):
            from datetime import datetime
            from pathlib import Path
            import tempfile
            import uuid
            from ratio_report import export_ratio_report
            if v is None:
                raise ValueError('请先验证本次测量，再导出报告 PDF。')
            parent = Path(payload['parent'])
            parent.mkdir(parents=True, exist_ok=True)
            output = parent / ('实测报告_' + datetime.now().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4().hex[:8])
            with tempfile.TemporaryDirectory(prefix='.report_', dir=parent) as staging:
                manifest = {'exported_at': datetime.now().isoformat(timespec='seconds'),
                            'configuration': payload['configuration'], 'input_files': []}
                export_ratio_report(Path(staging)/'配比报告.pdf', api, r, v, (), manifest)
                verify_current_files(r, v, payload['calibration_snapshots'], payload['missing_paths'])
                # Publish only the completed, freshness-checked PDF.
                output.mkdir()
                (Path(staging)/'配比报告.pdf').replace(output/'配比报告.pdf')
            connection.send((True, str(output)))
            return
        figure = build_export_figure(api, payload['sources'], r, v)
        output = api.export_result_bundle(
            payload['parent'], r, v, figure, calibration=payload['calibration'],
            calibration_errors=payload['calibration_errors'],
            configuration=payload['configuration'], prediction=payload['prediction'])
        try:
            verify_current_files(r, v, payload['calibration_snapshots'], payload['missing_paths'])
        except Exception:
            (output / '导出状态.txt').write_text(
                '导出未完成；输入或标定文件在导出期间改变，请重新计算。\n', encoding='utf-8')
            raise
        connection.send((True, str(output)))
    except Exception as exc:
        from runtime_support import log_exception
        log_exception('后台导出失败')
        connection.send((False, str(exc)))
    finally:
        connection.close()


def render_in_process(payload, cancel):
    context = multiprocessing.get_context('spawn')
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_render_snapshot, args=(payload, sender),
                              name='FiveColorReport', daemon=True)
    started = False
    try:
        process.start()
        started = True
        sender.close()
        deadline = time.monotonic() + 180
        while not receiver.poll(.05):
            if cancel.is_set():
                raise RuntimeError('程序关闭，已取消导出。')
            if not process.is_alive():
                raise RuntimeError(f'报告生成进程异常退出（{process.exitcode}）。')
            if time.monotonic() > deadline:
                raise TimeoutError('报告生成超时，请检查输出目录与输入数据。')
        try:
            ok, value = receiver.recv()
        except EOFError as exc:
            raise RuntimeError('报告生成进程提前退出，未收到完整结果。') from exc
        if not ok:
            raise RuntimeError(value)
        return value
    finally:
        sender.close()
        receiver.close()
        if started:
            process.join(timeout=.5)
            if process.is_alive():
                process.terminate()
                process.join(timeout=2)
            process.close()
