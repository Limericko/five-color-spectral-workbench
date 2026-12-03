"""One-page summary of the latest validated measurement and actual LED settings."""
from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path

from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle

from runtime_support import APP_VERSION
from report_metadata import comparison_rows
from spectrum_display import reset_spectrum_view

WIDTH, HEIGHT = 595.28, 841.89
LEFT, RIGHT, BOTTOM = 44, 551.28, 40
TEXT, MUTED, ACCENT = '#252d30', '#596669', '#365e58'
TARGET, MEASURED = '#434b4c', '#946426'


def number(value, digits=5):
    if value is None or not math.isfinite(value):
        return '—'
    return f'{value:.{digits}g}'


def band(wave):
    return f'{wave[0]:g}–{wave[-1]:g} nm'


def metric_value(value, *, percent=False, signed=False):
    if value is None or not math.isfinite(value):
        return '—'
    # Avoid displaying round-off such as -0.00% or obscuring a meaningful tiny error.
    if abs(value) < 1e-10:
        value = 0.
    if percent:
        if value and abs(value) < .01:
            return ('+' if signed and value > 0 else '−' if value < 0 else '') + '<0.01%'
        if abs(value) >= 1e4:
            return f'{value:+.3g}%' if signed else f'{value:.3g}%'
        return f'{value:+.2f}%' if signed and value else f'{value:.2f}%'
    return f'{value:.5f}'


class Report:
    """A single A4 page; file names are shortened to keep the layout stable."""
    def __init__(self, exported_at):
        self.exported_at = exported_at
        self.font = FontProperties(family=['Microsoft YaHei', 'SimHei', 'WenQuanYi Micro Hei', 'DejaVu Sans'])
        self.figure = Figure(figsize=(WIDTH / 72, HEIGHT / 72), dpi=100, facecolor='white')
        self.pages = [self.figure]
        self.renderer = FigureCanvasAgg(Figure(figsize=(1, 1), dpi=72)).get_renderer()

    def text(self, x, y, value, size=10, color=TEXT, weight='normal', align='left'):
        return self.figure.text(
            x / WIDTH, y / HEIGHT, str(value), fontproperties=self.font,
            fontsize=size, color=color, fontweight=weight, ha=align, va='top',
            parse_math=False)

    def fit(self, value, width, size=9):
        value = str(value).replace('\r', ' ').replace('\n', ' ')
        prop = self.font.copy()
        prop.set_size(size)
        def extent(text):
            return self.renderer.get_text_width_height_descent(text, prop, ismath=False)[0]
        if extent(value) <= width:
            return value
        # Preserve the end of the name, where measurement numbers often occur.
        keep = max(1, len(value) // 2)
        while keep > 0:
            candidate = value[:keep] + '…' + value[-keep:]
            if extent(candidate) <= width:
                return candidate
            keep -= 1
        return '…'

    def box(self, x, top, width, height, color='#f3f5f2'):
        self.figure.add_artist(Rectangle(
            (x / WIDTH, (top - height) / HEIGHT), width / WIDTH, height / HEIGHT,
            transform=self.figure.transFigure, facecolor=color,
            edgecolor='#d8dcd6', linewidth=.5))

    def save(self, path):
        self.text(LEFT, 24, f'五色光源 {APP_VERSION}  ·  导出 {self.exported_at}', 8, MUTED)
        self.text(RIGHT, 24, '1 / 1', 8, MUTED, align='right')
        with PdfPages(path, metadata={
                'Title': '实测光谱对比报告', 'Author': '五色光源重建工具',
                'Creator': f'五色光源重建工具 {APP_VERSION}',
                'Subject': '实测与标准光谱差异、表格光通量/色温/Ra/R9对比及实际LED档位',
                'CreationDate': datetime.now().astimezone(),
        }) as pdf:
            pdf.savefig(self.figure, facecolor='white', bbox_inches=None)
        return 1


def _input_label(validation, manifest, index):
    details = validation.input_details
    detail = details[index] if index < len(details) else {}
    recorded_file = detail.get('input_file') or {}
    # Use the validated snapshot, not any later-edited configuration value.
    path = recorded_file.get('path')
    if not path:
        path = (validation.measured_source_path if index else
                manifest.get('configuration', {}).get('target_file'))
    return Path(path).name if path else detail.get('name') or '未记录文件名'


def _comparison_status(validation):
    units = [detail.get('unit', '') for detail in validation.input_details[:2]]
    if len(units) != 2 or any(not unit for unit in units):
        return False, '标准或实测强度单位未确认；暂不评价重合程度。'
    if units[0] != units[1]:
        return False, '标准与实测单位不一致；仅展示原始数值，暂不评价重合程度。'
    return True, ''


def build_report(api, reconstruction, validation, plans, manifest, prediction=None):
    """Legacy arguments are accepted, but only the validation snapshot is reported."""
    if validation is None:
        raise ValueError('没有有效实测结果，请先验证本次测量再生成报告。')
    v = validation
    report = Report(manifest['exported_at'].replace('T', ' '))
    report.text(LEFT, 809, '五色光源  /  测量结果', 9, MUTED)
    report.text(LEFT, 780, '实测光谱对比报告', 22, ACCENT, 'bold')
    report.figure.add_artist(Line2D(
        [LEFT / WIDTH, RIGHT / WIDTH], [744 / HEIGHT] * 2,
        transform=report.figure.transFigure, color='#d8dcd6', lw=.8))
    report.text(LEFT, 728, '验证时间：' + (v.validated_at.replace('T', ' ') or '未记录'), 9, MUTED)
    for index, y, label in ((0, 707, '标准光谱：'), (1, 688, '本次实测：')):
        report.text(LEFT, y, report.fit(label + _input_label(v, manifest, index), RIGHT - LEFT), 9)
    comparable, warning = _comparison_status(v)
    coverage = '评价波段：' + band(v.wavelengths)
    if v.wavelengths[0] > 380 or v.wavelengths[-1] < 780:
        coverage += '（局部波段）'
    report.text(LEFT, 666, coverage + '  ·  原始强度比较，未归一化', 9, MUTED)

    figure = report.figure
    main = figure.add_axes([72 / WIDTH, 491 / HEIGHT, (RIGHT - 72) / WIDTH, 148 / HEIGHT])
    difference = figure.add_axes([72 / WIDTH, 423 / HEIGHT, (RIGHT - 72) / WIDTH, 38 / HEIGHT],
                                 sharex=main)
    main.plot(v.wavelengths, v.target, color=TARGET, lw=1.6, label='标准光谱')
    main.plot(v.wavelengths, v.measured, color=MEASURED, lw=1.4, ls='--', label='本次实测')
    main.set_ylabel(v.unit if comparable else '原始强度数值', fontsize=9)
    main.tick_params(labelbottom=False)
    main.legend(frameon=False, fontsize=9, ncol=2, loc='upper left')
    difference.plot(v.wavelengths, v.residual, color=MEASURED, lw=1.1,
                    label='差异（标准 − 实测）')
    difference.axhline(0, color=MUTED, lw=.65)
    difference.set_ylabel('差异', fontsize=9)
    difference.set_xlabel('波长 / nm', fontsize=9)
    for axis in (main, difference):
        axis.spines[['top', 'right']].set_visible(False)
        axis.spines[['left', 'bottom']].set_color('#bcc4be')
        axis.grid(axis='y', color='#e2e6e1', lw=.6)
        axis.tick_params(labelsize=8, colors=MUTED)
        axis.margins(x=.015, y=.16)
        reset_spectrum_view(axis)
    report.text(LEFT, 383, '差异 = 标准 − 实测', 8.5, MUTED)

    metrics = v.metrics
    values = (
        ('相对 RMSE', metric_value(metrics.relative_rmse_percent, percent=True)),
        ('积分偏差 · 实测相对标准', metric_value(metrics.integral_error_percent, percent=True, signed=True)),
        ('相关系数', metric_value(metrics.correlation)),
    )
    width = (RIGHT - LEFT - 16) / 3
    for index, (label, value) in enumerate(values):
        x = LEFT + index * (width + 8)
        report.box(x, 362, width, 47)
        report.text(x + 9, 355, label, 8.5, MUTED)
        report.text(x + 9, 339, value if comparable else '—', 16, ACCENT, 'bold')
    if warning:
        report.text(LEFT, 305, warning, 8, '#9c3936')

    report.text(LEFT, 270, '表格指标对比', 12, ACCENT, 'bold')
    widths = (147, 115, 115, RIGHT - LEFT - 377)
    x_positions = [LEFT]
    for column_width in widths:
        x_positions.append(x_positions[-1] + column_width)
    headers = ('指标', '标准光谱', '本次实测', '差异（标准 − 实测）')
    for row_index, row in enumerate((headers, *comparison_rows(v))):
        top = 250 - row_index * 22
        for column, value in enumerate(row):
            x, cell_width = x_positions[column], widths[column]
            report.box(x, top, cell_width, 22,
                       color='#edf1ec' if row_index == 0 else 'white')
            report.text(x + 10 if column == 0 else x + cell_width / 2, top - 6,
                        value, 8.5 if row_index == 0 else 10,
                        ACCENT if row_index == 0 else TEXT,
                        align='left' if column == 0 else 'center')

    report.text(LEFT, 111, '本次实测档位（0–4095）', 12, ACCENT, 'bold')
    order = sorted(enumerate(api.COLOR_SPECS), key=lambda item: api.LED_CHANNEL[item[1].key])
    cell_width = (RIGHT - LEFT) / 5
    for column, (index, spec) in enumerate(order):
        x = LEFT + column * cell_width
        report.box(x, 91, cell_width, 43, color='white')
        report.box(x, 91, cell_width, 21, color='#edf1ec')
        report.text(x + cell_width / 2, 86, f'{api.LED_CHANNEL[spec.key]} {spec.display_name}',
                    9, ACCENT, align='center')
        actual = v.actual_levels[index] if index < len(v.actual_levels) else None
        report.text(x + cell_width / 2, 68, '未记录' if actual is None else str(actual),
                    12, align='center')
    return report


def export_ratio_report(path, api, reconstruction, validation, plans, manifest, prediction=None):
    path = Path(path)
    temporary = path.with_suffix('.pdf.part')
    with rc_context({'font.family': 'sans-serif',
                     'font.sans-serif': ['Microsoft YaHei', 'SimHei', 'WenQuanYi Micro Hei', 'DejaVu Sans'],
                     'axes.unicode_minus': False, 'pdf.fonttype': 42,
                     'text.usetex': False, 'text.parse_math': False}):
        report = build_report(api, reconstruction, validation, plans, manifest, prediction)
        pages = report.save(temporary)
    temporary.replace(path)
    return pages
