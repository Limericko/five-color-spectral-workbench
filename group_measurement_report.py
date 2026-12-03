"""Eleven-group actual measurements, never predictions or unsaved UI drafts."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import csv
import tempfile
import uuid

from matplotlib import rc_context
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure

import group_transfer as gt
from calibration_groups import DISPLAY_ALIASES, DISPLAY_CHANNELS, display_channels
from channel_consistency import assess, mixed_peaks
from ratio_report import Report, WIDTH, HEIGHT, LEFT, RIGHT, TEXT, MUTED, ACCENT, TARGET, MEASURED
from report_metadata import DEFINITIONS, read_table_metrics
from runtime_support import APP_VERSION, verify_snapshots
from spectrum_display import reset_spectrum_view
from custom_groups import group_ids, display_number, group_caption

STYLE = {'font.family': 'sans-serif',
         'font.sans-serif': ['Microsoft YaHei', 'SimHei', 'WenQuanYi Micro Hei', 'DejaVu Sans'],
         'axes.unicode_minus': False, 'pdf.fonttype': 42,
         'text.usetex': False, 'text.parse_math': False}


@dataclass(frozen=True)
class MeasuredGroup:
    number: int
    actual: tuple
    measured: object
    saved_at: str
    source_kind: str
    saved_count: int
    comparison: object
    error: str


def select_measurements(api, batch, records, *, preserve_saved=False):
    """Append order means last saved; never choose the best-scoring measurement."""
    latest, counts = {}, {}
    for record in records:
        if record.batch_id == batch.identity:
            if record.group_number not in group_ids(batch):
                raise ValueError('实测记录包含无效组号。')
            latest[record.group_number] = record
            counts[record.group_number] = counts.get(record.group_number, 0)+1
    rows = []
    sample = batch.anchor_comparison.alignment_sample or 299
    for number in group_ids(batch):
        record = latest.get(number)
        if record is not None:
            actual, measured, saved_at = record.actual_levels, record.measured, record.created_at
            kind = '最后保存实测'
        elif number == batch.anchor_group:
            actual, measured, saved_at = batch.anchor_levels, batch.anchor_measured, batch.created_at
            kind = '基准实测（确认时间）'
        else:
            rows.append(MeasuredGroup(number, (), None, '', '未实测', 0, None, ''))
            continue
        actual = gt.parse_levels(actual)
        comparison, error = None, ''
        if preserve_saved:
            comparison = record.comparison if record is not None else batch.anchor_comparison
            if comparison is None:
                error = record.note if record else '没有已保存的比较结果'
        else:
            # Historical report explicitly reevaluates against the shared standard.
            # New production reports opt into the saved-evaluation contract.
            try:
                comparison = gt.compare_spectra(api, batch.standard, measured, gt.MATLAB_MODE,
                    f'第{batch.anchor_group}组标准谱形（共用参考）', alignment_sample=sample)
            except ValueError as exc:
                error = str(exc)
        rows.append(MeasuredGroup(number, actual, measured, saved_at, kind,
                                  counts.get(number, 0), comparison, error))
    return tuple(rows)


def source_state(batch, rows):
    sources = tuple(dict.fromkeys(s.input_file for s in
        (batch.standard, *(r.measured for r in rows if r.measured is not None)) if s.input_file))
    try:
        verify_snapshots(sources)
    except (OSError, ValueError):
        return '历史快照 · 源文件缺失或已改变'
    if any(s.input_file is None for s in
           (batch.standard, *(r.measured for r in rows if r.measured is not None))):
        return '已保存快照 · 部分来源未校验'
    return ''


def source_name(spectrum):
    return Path(spectrum.input_file.path).name if spectrum.input_file else spectrum.name or '未记录文件名'


def peak_verdict(row):
    measured, reference = mixed_peaks(row.comparison, row.actual)
    statuses = [assess(m, r, numeric_only=True)[1] for m, r in zip(measured, reference)]
    if '不合格' in statuses:
        return '不合格'
    return '合格' if all(s == '合格' for s in statuses) else '待判定'


class GroupReport(Report):
    def new_page(self):
        self.figure = Figure(figsize=(WIDTH/72, HEIGHT/72), dpi=100, facecolor='white')
        self.pages.append(self.figure)

    def save(self, path):
        with PdfPages(path, metadata={
            'Title': '分组实测档位与光谱对比报告',
            'Author': '五色光源重建工具',
            'Creator': f'五色光源重建工具 {APP_VERSION}',
            'Subject': '实际PWM、最后保存实测、与共用标准谱形对比；缺测不填预测',
        }) as pdf:
            for index, figure in enumerate(self.pages, 1):
                self.figure = figure
                self.text(LEFT, 24, self.exported_at, 8, MUTED)
                self.text(RIGHT, 24, f'{index} / {len(self.pages)}', 8, MUTED, align='right')
                pdf.savefig(figure, facecolor='white', bbox_inches=None)
        return len(self.pages)


def build_group_report(api, batch, records, *, exported_at=None, freshness=None, job=None, final_only=False,
                       preserve_saved=False):
    if final_only:
        from production_workflow import final_selection
        final_selection(batch, records, job or {})
    rows = select_measurements(api, batch, records, preserve_saved=preserve_saved)
    if final_only and any(row.comparison is None for row in rows):
        raise ValueError('最终报告存在无法与标准谱形比较的实测，请重新核对。')
    report = GroupReport(exported_at or datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    report.rows = rows
    caption = group_caption(batch)
    light_label = '光源编号' if 'chassis' in (job or {}) else '设备'
    report.text(LEFT, 795, caption+('最终实测报告' if final_only else '实测报告'), 22, ACCENT, 'bold')
    if job and job.get('device'):
        report.text(LEFT, 775, report.fit(' · '.join(v for v in (
            light_label+' '+job['device'], '机箱编号 '+job['chassis'] if job.get('chassis') else job.get('product'), job.get('work_order'),
            job.get('operator')) if v), RIGHT-LEFT), 9)
    report.text(LEFT, 752, report.fit(f'批次：{batch.created_at.replace("T", " ")} · {batch.identity[:12]}',
                                    RIGHT-LEFT), 9)
    if preserve_saved and job:
        report.text(RIGHT, 731, report.fit(
            f'第{job.get("run_number", 1)}轮 · {job.get("template") or "本台配置"}', (RIGHT-LEFT)/2),
            8, MUTED, align='right')
    name_width = (RIGHT-LEFT)/2-8 if preserve_saved and job else RIGHT-LEFT
    report.text(LEFT, 731, report.fit('标准：'+source_name(batch.standard), name_width), 9)
    report.text(LEFT, 710, f'基准第{display_number(batch,batch.anchor_group)}组（原第{batch.anchor_group}组） · ' +
                ('沿用保存口径' if preserve_saved else '单点对齐谱形'), 9, MUTED)
    notice = source_state(batch, rows) if freshness is None else freshness
    if notice:
        report.text(LEFT, 689, notice, 8, MUTED)
    widths = (29, 43, 43, 43, 43, 43, 72, 80, RIGHT-LEFT-396)
    headers = ('组', *(f'{a} {color}' for _, a, color, _ in DISPLAY_CHANNELS), '重合度 %', '记录状态', '峰高判定')
    verdicts = {r.number: peak_verdict(r) for r in rows}
    counts = {s: sum(v == s for v in verdicts.values()) for s in ('合格', '不合格', '待判定')}
    count = sum(r.measured is not None for r in rows)
    for page_start in range(0, len(rows), 11):
        if page_start:
            report.new_page()
            report.text(LEFT, 795, caption+'实测汇总（续）', 18, ACCENT, 'bold')
            report.text(LEFT, 752, report.fit(
                f'{light_label} {(job or {}).get("device","—")} · 批次 {batch.identity[:12]}', RIGHT-LEFT), 9)
        table_rows = [headers]
        for row in rows[page_start:page_start+11]:
            status = ('已确认' if final_only else '无法比较' if row.error else '未实测' if row.measured is None else
                      '基准实测' if row.source_kind.startswith('基准') else '实测')
            table_rows.append((str(display_number(batch,row.number)),
                *(map(str, display_channels(row.actual)) if row.actual else ('—',)*5),
                f'{row.comparison.overlap:.2f}' if row.comparison is not None else '—', status, verdicts[row.number]))
        for ri, cells in enumerate(table_rows):
            top, x = 660-ri*40, LEFT
            for value, width in zip(cells, widths):
                report.box(x, top, width, 40, '#edf1ec' if ri == 0 else 'white')
                report.text(x+width/2, top-14, value, 9,
                            ACCENT if ri == 0 else TEXT, align='center')
                x += width
        report.text(LEFT, 157, f'已测 {count}/{len(rows)} 组　·　五路峰高 ±1%　' +
                    '　'.join(f'{s} {n} 组' for s, n in counts.items()), 10, ACCENT)
    standard_metrics = read_table_metrics({'metadata_rows': batch.standard.metadata})
    for start in range(0, len(rows), 2):
        report.new_page()
        report.text(LEFT, 810, '实测对比 · ' + ('保存时的参考与口径' if preserve_saved else f'原第{batch.anchor_group}组共用标准'),
                    12, ACCENT, 'bold')
        report.text(RIGHT, 789, report.fit(
            f'{light_label} {job["device"]}' if job and job.get('device') else f'批次 {batch.identity[:12]}',
            RIGHT-LEFT), 8, MUTED, align='right')
        for slot, row in enumerate(rows[start:start+2]):
            top = 764-slot*354
            status = '未实测' if row.measured is None else '基准实测' if row.source_kind.startswith('基准') else '实测'
            report.text(LEFT, top, f'第{display_number(batch,row.number):02d}组  ·  {status}', 13, ACCENT, 'bold')
            if row.measured is None:
                report.box(LEFT, top-37, RIGHT-LEFT, 231, '#f7f8f6')
                report.text(LEFT+18, top-64, '未实测', 12, MUTED)
                continue
            levels = '   /   '.join(f'{alias} {value}' for alias, value in
                                    zip(DISPLAY_ALIASES, display_channels(row.actual)))
            report.text(LEFT, top-26, '实际档位：'+levels, 10)
            stamp = row.saved_at.replace('T',' ')
            report.text(LEFT, top-46, report.fit(
                stamp+' · '+source_name(row.measured), RIGHT-LEFT), 8, MUTED)
            actual_metrics = read_table_metrics({'metadata_rows': row.measured.metadata})
            cell_width = (RIGHT-LEFT) / len(DEFINITIONS)
            for column, item in enumerate(DEFINITIONS):
                x = LEFT + column*cell_width
                report.text(x, top-305, item.label+' · 标准 / 实测', 7, MUTED)
                value = f'{standard_metrics[item.key].display} / {actual_metrics[item.key].display}'
                report.text(x, top-321, report.fit(value, cell_width-6), 8)
            comparison = row.comparison
            if comparison is None:
                report.box(LEFT, top-88, RIGHT-LEFT, 180)
                report.text(LEFT+12, top-107, '无法比较', 10, MUTED)
                # Wrap diagnostic text instead of truncating the reason.
                reason = row.error
                for line, offset in enumerate(range(0, len(reason), 46)):
                    if line >= 5:
                        break
                    report.text(LEFT+12, top-134-line*19, reason[offset:offset+46], 9)
                continue
            report.text(LEFT, top-68,
                f'面积重合 {comparison.overlap:.2f}%   ·   相对RMSE {comparison.relative_rmse:.2f}%'
                f'   ·   评价 {comparison.wavelengths[0]:g}–{comparison.wavelengths[-1]:g} nm', 9)
            axis = report.figure.add_axes([76/WIDTH, (top-263)/HEIGHT, (RIGHT-76)/WIDTH, 168/HEIGHT])
            axis.plot(comparison.wavelengths, comparison.reference, color=TARGET, lw=1.5,
                      label=comparison.reference_name if preserve_saved else f'原第{batch.anchor_group}组标准谱形')
            axis.plot(comparison.wavelengths, comparison.candidate, color=MEASURED, ls='--',
                      lw=1.3, label='实测（'+comparison.mode+'）' if preserve_saved else '实测（单点对齐）')
            axis.set_xlabel('波长 / nm', fontsize=8)
            axis.set_ylabel('强度数值（对齐后）' if comparison.alignment_sample else '强度数值', fontsize=8)
            axis.spines[['top','right']].set_visible(False)
            axis.grid(axis='y', color='#e2e6e1', lw=.6)
            axis.tick_params(labelsize=8, colors=MUTED)
            axis.margins(x=.01, y=.2)
            reset_spectrum_view(axis)
            axis.legend(frameon=False, fontsize=8, loc='upper right', ncol=2)
    return report


def export_group_measurement_report(parent, api, batch, records, *, job=None, final_only=False, session=None,
                                    preserve_saved=False):
    """Publish an entire completed report directory, without overwriting prior exports."""
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_')+uuid.uuid4().hex[:8]
    caption = group_caption(batch)
    destination = parent/(caption+'实测报告_'+stamp)
    with tempfile.TemporaryDirectory(prefix='.group_report_', dir=parent) as temporary:
        staging = Path(temporary)/destination.name
        staging.mkdir()
        with rc_context(STYLE):
            initial_state = source_state(batch,select_measurements(api,batch,records,preserve_saved=preserve_saved))
            report = build_group_report(api,batch,records,freshness=initial_state,job=job,final_only=final_only,
                                        preserve_saved=preserve_saved)
            try:
                report.save(staging/f'{caption}实测对比报告.pdf')
                # If files change during rendering, rebuild the notice, keeping the same snapshots.
                final_state = source_state(batch,report.rows)
                if final_state != initial_state:
                    for figure in report.pages:
                        figure.clear()
                    report = build_group_report(api,batch,records,freshness=final_state,job=job,final_only=final_only,
                                                preserve_saved=preserve_saved)
                    report.save(staging/f'{caption}实测对比报告.pdf')
                with (staging/f'{caption}实测档位.csv').open('w',encoding='utf-8-sig',newline='') as handle:
                    writer = csv.writer(handle)
                    has_chassis = 'chassis' in (job or {})
                    writer.writerow(['批次','组',*(f'{a}实际' for a in DISPLAY_ALIASES),'记录来源',
                                     '保存或基准确认时间','实测源文件','谱形重合%','相对RMSE%',
                                     '对齐点','对齐波长nm','实测对齐增益','无法比较原因',
                                     '光源编号' if has_chassis else '设备编号','机箱编号' if has_chassis else '产品',
                                     '工单','操作员','最终确认时间','组标识','强度列号'])
                    for row in report.rows:
                        comp = row.comparison
                        writer.writerow([batch.identity,display_number(batch,row.number),*display_channels(row.actual or ('',)*5),
                            row.source_kind,row.saved_at,source_name(row.measured) if row.measured else '',
                            comp.overlap if comp else '',comp.relative_rmse if comp else '',
                            comp.alignment_sample if comp else '',comp.alignment_wavelength if comp else '',
                            comp.gain if comp else '',row.error,
                            *((job or {}).get(k,'') for k in ('device','chassis' if has_chassis else 'product','work_order','operator')),
                            (job or {}).get('finals',{}).get(str(row.number),{}).get('confirmed_at','')
                            if final_only else '', row.number,
                            dict(row.measured.metadata).get('选择的强度列','') if row.measured else ''])
                if session is not None:
                    from session_store import save_session
                    save_session(staging/'记录备份.json', session)
                staging.replace(destination)
            finally:
                for figure in report.pages:
                    figure.clear()
    return destination
