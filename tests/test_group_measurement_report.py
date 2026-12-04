"""Batch isolation, saved actuals, complete/missing groups and PDF subprocess."""
from dataclasses import replace
from pathlib import Path
import csv
import re
import threading

import numpy as np
import pytest
from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg

import five_color_reconstruction_tool as api
import group_transfer as gt
import group_measurement_report as reports
from test_group_transfer import setup_curves, make_batch, setup_ui, ANCHOR
from test_workbench_ui import workbench
from test_performance_workflow import pump


@pytest.fixture
def measured_case(tmp_path):
    curves = setup_curves(tmp_path)
    return make_batch(curves, mode=gt.MATLAB_MODE)


def record(batch, number, actual=ANCHOR, scale=1.):
    measured = replace(batch.anchor_measured,
                       intensities=batch.anchor_measured.intensities*scale, name=f'实测{number}.csv')
    return gt.record_measurement(api,batch,number,measured,actual)


def _cjk_faces():
    """Return (regular, bold) paths when Noto Sans SC is installed, else None."""
    from matplotlib import font_manager
    try:
        regular = font_manager.findfont('Noto Sans SC', fallback_to_default=False)
        bold = font_manager.findfont(
            font_manager.FontProperties(family='Noto Sans SC', weight='bold'),
            fallback_to_default=False)
    except ValueError:
        return None
    return regular, bold


def text(report):
    return '\n'.join(t.get_text() for fig in report.pages for t in fig.texts)


def test_production_summary_grades_all_five_channels_from_saved_comparison():
    from production_self_check import synthetic_batch
    import spectral_core
    batch = synthetic_batch()
    x = batch.standard.wavelengths
    peaks = sum(np.maximum(0, 1 - abs(x-c)/8) for c in (640, 600, 540, 455, 405))
    standard = spectral_core.Spectrum(x, peaks + .01)
    comp = gt.compare_spectra(spectral_core, standard, standard, gt.MATLAB_MODE, '标准')
    batch = replace(batch, standard=standard, anchor_measured=standard, anchor_comparison=comp)
    early = gt.record_measurement(spectral_core, batch, 1, standard, ANCHOR, use_saved_reference=True)
    changed = replace(comp, candidate=comp.candidate * np.where((x > 430) & (x < 500), 1.02, 1.))
    late = replace(early, comparison=changed)
    report = reports.build_group_report(spectral_core, batch, (early, late), preserve_saved=True)
    assert '合格 1 组　不合格 1 组　待判定 9 组' in text(report)
    assert reports.peak_verdict(report.rows[0]) == '不合格'
    assert reports.peak_verdict(report.rows[2]) == '合格'


def test_latest_saved_actuals_not_best_score_prediction_or_other_batch(measured_case):
    batch = measured_case
    first = record(batch,1)
    # Last saved wins even if timestamp is earlier (clock changed) or result is worse.
    altered = replace(first.measured, intensities=first.measured.intensities*
                      np.linspace(.5,1.5,len(first.measured.intensities)))
    last = replace(first,actual_levels=(0,4095,120,22,7),measured=altered,created_at='2020-01-01T00:00:00')
    unrelated = replace(last,batch_id='another batch',actual_levels=(999,)*5)
    rows = reports.select_measurements(api,batch,(first,last,unrelated))
    assert rows[0].actual==(0,4095,120,22,7)
    assert rows[0].measured is altered
    assert rows[0].saved_count==2
    assert rows[0].comparison.overlap < first.comparison.overlap
    assert rows[2].actual==ANCHOR and rows[2].source_kind.startswith('基准')
    assert rows[1].actual==() and rows[1].measured is None
    override = record(batch,3,(100,200,300,400,500))
    assert reports.select_measurements(api,batch,(override,))[2].actual==override.actual_levels
    assert batch.anchor_levels==ANCHOR


def test_pdf_curves_are_latest_measured_against_standard_not_legacy_model(measured_case):
    batch = replace(measured_case,mode='原始强度')
    actual = record(batch,11,(4095,850,1400,410,90),scale=2.5)
    # Old-mode stored comparison is a prediction-model comparison: report must not use it.
    assert actual.comparison.reference_name=='本组建议档位的单路叠加模型'
    report = reports.build_group_report(api,batch,(actual,))
    assert len(report.pages)==7
    assert len(report.pages[0].axes)==0
    assert len(report.pages[-1].axes)==1
    comp = report.rows[-1].comparison
    assert comp.mode==gt.MATLAB_MODE
    assert comp.gain==pytest.approx(.4)
    axis = report.pages[-1].axes[0]
    np.testing.assert_array_equal(axis.lines[1].get_ydata(),comp.candidate)
    np.testing.assert_array_equal(axis.lines[0].get_ydata(),comp.reference)
    assert '实际档位：R 850   /   A 4095   /   G 1400   /   B 410   /   UV 90' in text(report)
    summary = [item.get_text() for item in report.pages[0].texts]
    assert summary[summary.index('组')+1:summary.index('重合度 %')] == ['R 红', 'A 橙', 'G 绿', 'B 蓝', 'UV 紫']
    assert summary[summary.index('11')+1:summary.index('11')+6] == ['850', '4095', '1400', '410', '90']
    assert '未实测' in text(report)
    assert sum(len(fig.axes) for fig in report.pages)==2  # group3 fallback + group11


def test_failed_latest_comparison_keeps_actual_and_never_falls_back(measured_case):
    batch = measured_case
    good = record(batch,3)
    failed = replace(good,actual_levels=(10,20,30,40,50),
                     measured=replace(good.measured,intensities=np.zeros_like(good.measured.intensities),
                                      metadata=(('R9','-12'),)))
    report = reports.build_group_report(api,batch,(good,failed))
    assert report.rows[2].actual==failed.actual_levels
    assert report.rows[2].comparison is None
    assert '全零' in report.rows[2].error
    assert sum(len(fig.axes) for fig in report.pages)==0
    assert '无法比较' in text(report)
    assert '未提供 / -12' in text(report)


def test_complete_eleven_pdf_csv_font_and_layout(tmp_path,measured_case):
    batch = measured_case
    records = tuple(record(batch,i,(i,2*i,3*i,4*i,5*i),1+i/10) for i in range(1,12))
    with rc_context(reports.STYLE):
        report = reports.build_group_report(api,batch,records)
        assert sum(len(fig.axes) for fig in report.pages)==11
        for figure in report.pages:
            canvas = FigureCanvasAgg(figure)
            canvas.draw()
            renderer = canvas.get_renderer()
            for item in (*figure.texts, *(label for ax in figure.axes for label in
                         (ax.xaxis.label,ax.yaxis.label))):
                bounds=item.get_window_extent(renderer)
                assert bounds.x0>=0 and bounds.y0>=0
                assert bounds.x1<=figure.bbox.width and bounds.y1<=figure.bbox.height
    output = reports.export_group_measurement_report(tmp_path/'report',api,batch,records)
    raw=(output/'十一组实测对比报告.pdf').read_bytes()
    assert raw.startswith(b'%PDF-') and b'/FontFile2' in raw
    fonts = {name.split(b'+')[-1] for name in re.findall(rb'/BaseFont\s*/([A-Za-z0-9+\-]+)', raw)}
    faces = _cjk_faces()
    if faces:
        assert faces[0] != faces[1]
        assert any(b'NotoSansSC-Bold' in name for name in fonts)
        assert any(b'NotoSansSC-Regular' in name for name in fonts)
    else:
        # No CJK font installed: reports must still render through a fallback.
        assert any(name.startswith((b'DejaVuSans', b'MicrosoftYaHei', b'SimHei', b'ArialUnicode'))
                   for name in fonts)
    assert len(re.findall(rb'/Type\s*/Page\b',raw))==7
    with (output/'十一组实测档位.csv').open(encoding='utf-8-sig') as handle:
        rows=list(csv.DictReader(handle))
    assert len(rows)==11
    assert list(rows[-1])[2:7] == ['R实际', 'A实际', 'G实际', 'B实际', 'UV实际']
    assert list(rows[-1].values())[2:7] == ['22', '11', '33', '44', '55']
    assert all(row['记录来源']=='最后保存实测' for row in rows)
    assert not list(output.parent.glob('.group_report_*'))


def test_snapshot_missing_sources_remains_exportable_and_marked(tmp_path,measured_case):
    batch=measured_case
    from runtime_support import file_snapshot
    source=tmp_path/'source.csv'
    source.write_text('original',encoding='utf-8')
    standard=replace(batch.standard,input_file=file_snapshot(source))
    batch=replace(batch,standard=standard)
    source.unlink()
    report=reports.build_group_report(api,batch,())
    assert '源文件缺失或已改变' in text(report)
    assert report.rows[2].comparison is not None


def test_atomic_failure_does_not_publish_or_overwrite(tmp_path,measured_case,monkeypatch):
    previous=tmp_path/'十一组实测报告_old'
    previous.mkdir()
    old=previous/'十一组实测对比报告.pdf'
    old.write_bytes(b'previous')
    def fail(self,path):
        Path(path).write_bytes(b'partial')
        raise OSError('模拟磁盘写入失败')
    monkeypatch.setattr(reports.GroupReport,'save',fail)
    with pytest.raises(OSError,match='磁盘'):
        reports.export_group_measurement_report(tmp_path,api,measured_case,())
    assert list(tmp_path.glob('十一组实测报告_*'))==[previous]
    assert old.read_bytes()==b'previous'
    assert not list(tmp_path.glob('.group_report_*'))


def test_source_changes_during_pdf_render_update_notice(tmp_path,measured_case,monkeypatch):
    from runtime_support import file_snapshot
    source=tmp_path/'standard.csv'
    source.write_text('original',encoding='utf-8')
    batch=replace(measured_case,standard=replace(measured_case.standard,input_file=file_snapshot(source)))
    notices=[]
    save=reports.GroupReport.save
    def changing_save(self,path):
        notices.append(text(self))
        result=save(self,path)
        if len(notices)==1:
            source.write_text('changed while exporting',encoding='utf-8')
        return result
    monkeypatch.setattr(reports.GroupReport,'save',changing_save)
    output=reports.export_group_measurement_report(tmp_path/'report',api,batch,())
    assert len(notices)==2
    assert '源文件缺失或已改变' not in notices[0]
    assert '源文件缺失或已改变' in notices[1]
    assert (output/'十一组实测对比报告.pdf').is_file()


def test_real_subprocess_exports_report(tmp_path,measured_case):
    from export_workflow import render_in_process
    batch=measured_case
    output=Path(render_in_process(dict(group_report=True,parent=str(tmp_path/'child'),
        batch=batch,records=(record(batch,11),)),threading.Event()))
    assert (output/'十一组实测对比报告.pdf').is_file()
    assert (output/'十一组实测档位.csv').is_file()


def test_ui_export_snapshots_selected_history_and_stays_responsive(workbench,tmp_path,monkeypatch):
    import export_workflow
    app=workbench
    setup_ui(app,tmp_path)
    batch=app.transfer_batch
    saved=record(batch,7,(17,27,37,47,57))
    other=replace(saved,batch_id='unrelated')
    app.transfer_records.extend((saved,other))
    app._transfer_historical=True
    app._refresh_transfer_controls()
    assert app.transfer_report_button.instate(['!disabled'])
    app._show_session_center()
    assert app.session_export_buttons[3].instate(['!disabled'])
    started,release=threading.Event(),threading.Event()
    captured={}
    main=threading.get_ident()
    def controlled(payload,cancel):
        captured.update(payload)
        captured['worker']=threading.get_ident()
        started.set()
        assert release.wait(10)
        return str(tmp_path/'report')
    monkeypatch.setattr(export_workflow,'render_in_process',controlled)
    monkeypatch.setattr(api.filedialog,'askdirectory',lambda **kw:str(tmp_path))
    try:
        assert app._export_transfer_report()
        pump(app,started.is_set)
        assert app.transfer_report_button.instate(['disabled'])
        assert app.session_export_buttons[3].instate(['disabled'])
        assert not app._export_transfer_report()
        tick=[]
        app.root.after(0,lambda:tick.append(True))
        app.root.update()
        assert tick and captured['worker']!=main
        app.transfer_actual_levels['orange'].set('1234')
        app.transfer_anchor_levels['orange'].set('1')  # Invalidates current UI, not clicked export.
        assert captured['batch'] is batch
        assert captured['records']==(saved,)
    finally:
        release.set()
        pump(app,lambda:not app._busy)
    assert '实测报告已导出' in app.status_text.get()
    assert app.transfer_report_button.instate(['disabled'])
    assert not app._test_dialogs
