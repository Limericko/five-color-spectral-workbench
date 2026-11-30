"""Matrix and curve drill-down for a production run's channel checks."""
from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from calibration_groups import DISPLAY_CHANNELS
from channel_consistency import BANDS, assess
from qt_components import ComboBox, button, fit_window, label
from qt_plot import SpectrumPlot


def format_deviation(percent):
    text = f'{percent:+.3f}'
    if abs(percent) > 1 and text in ('+1.000', '-1.000'):
        return '> +1%' if percent > 0 else '< −1%'
    return text + '%'


class ChannelConsistencyDialog(QDialog):
    group_requested = Signal(int)
    capture_requested = Signal(int)
    refresh_requested = Signal()

    def __init__(self, data, parent=None, *, anchor_group=None):
        super().__init__(parent)
        self.anchor_group = anchor_group
        self.setWindowTitle('各路峰高')
        fit_window(self, 940, 800)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.mode = ComboBox()
        self.mode.addItems(['混光实测 · 对齐峰高', '单路标定 · 原始峰高'])
        bar.addWidget(self.mode)
        bar.addWidget(label(f'原第{anchor_group}组标准谱 · 峰高容差 ±1%' if anchor_group else '标准谱 · 峰高容差 ±1%'))
        bar.addStretch()
        self.numeric_only = QCheckBox('仅比较数值')
        bar.addWidget(self.numeric_only)
        self.refresh = button('刷新主窗口 CSV', lambda: self.refresh_requested.emit())
        self.refresh.setToolTip('重新读取主窗口当前组的文件和强度列，预览峰高')
        bar.addWidget(self.refresh)
        layout.addLayout(bar)
        self.source_note = label('', role='muted')
        self.source_note.setWordWrap(True)
        self.source_note.hide()
        layout.addWidget(self.source_note)
        self.summary = label('', role='muted')
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 5)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        min_width = self.table.fontMetrics().horizontalAdvance('0.8383944 · 不合格') + 16
        self.table.horizontalHeader().setMinimumSectionSize(min_width)
        layout.addWidget(self.table, 2)
        self.detail = label('', role='muted')
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.plot = SpectrumPlot(image_export=True)
        self.band_patch = None
        self.plot.focus.hide()
        self.plot.caption.setText('标准谱与实测谱')
        layout.addWidget(self.plot, 3)
        self.open_group = button('去调试选中组', lambda: self.group_requested.emit(self.selected_group))
        bar = QHBoxLayout()
        bar.addStretch()
        bar.addWidget(button('关闭', self.reject))
        bar.addWidget(self.open_group)
        self.collect = button('下发采集选中组…', lambda: self.capture_requested.emit(self.selected_group))
        bar.addWidget(self.collect)
        layout.addLayout(bar)
        self.mode.currentIndexChanged.connect(self.populate)
        self.numeric_only.toggled.connect(self.calculate)
        self.table.currentCellChanged.connect(self.draw)
        self.set_data(data)

    def set_data(self, data):
        self.mixes, self.singles, self.numbers, self.standard, self.references = data
        self.preview_group = None
        self.source_note.hide()
        self.populate()

    def preview_csv(self, group, pair, filename):
        self.preview_group = self.selected_group = group
        self.preview_pair = pair
        self.source_note.setText(f'第{self.numbers[group]}组 · {filename} · 未保存预览')
        self.populate()

    def clear_preview(self):
        self.source_note.hide()
        if self.preview_group is not None:
            self.preview_group = None
            self.preview_pair = None
            self.populate()

    def populate(self):
        self.mixed = self.mode.currentIndex() == 0
        self.readings = self.mixes if self.mixed else self.singles
        if self.mixed and self.preview_group is not None:
            self.readings = {**self.mixes, self.preview_group: self.preview_pair[0]}
        self.source_note.setVisible(self.mixed and self.preview_group is not None)
        self.refresh.setVisible(self.mixed)
        self.refresh.setEnabled(bool(self.mixes))
        self.numeric_only.setVisible(not self.mixed)
        self.ids = list(self.readings)
        self.calculate()

    def reference_peaks(self, group):
        if self.mixed and group == self.preview_group:
            return self.preview_pair[1]
        return self.references[group] if self.mixed else self.standard

    def calculate(self):
        row, col = self.table.currentRow(), self.table.currentColumn()
        selection = getattr(self, 'selected_group', None)
        if selection in self.ids:
            row = self.ids.index(selection)
        else:
            row, col = self.ids.index(self.anchor_group) if self.anchor_group in self.ids else 0, 0
        counts = dict.fromkeys(('合格', '不合格', '待判定'), 0)
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.ids))
            self.table.setHorizontalHeaderLabels([
                f'{alias} {color}' + f'\n{lo}–{hi} nm'
                for (_, alias, color, _), (lo, hi) in zip(DISPLAY_CHANNELS, BANDS)])
            self.table.setVerticalHeaderLabels([f'第{self.numbers[g]}组' +
                (' *' if self.mixed and g == self.preview_group else '') for g in self.ids])
            for index, group in enumerate(self.ids):
                references = self.reference_peaks(group)
                for channel, reading in enumerate(self.readings[group]):
                    text = '—' if reading.height is None else f'{reading.height:.7g}'
                    deviation, status, reason = assess(reading, references[channel],
                                                       numeric_only=self.mixed or self.numeric_only.isChecked())
                    counts[status] += 1
                    item = QTableWidgetItem(f'{text} · {status}')
                    if status == '不合格':
                        item.setBackground(QColor('#fce7e3'))
                        item.setForeground(QColor('#8a3026'))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setToolTip(reason or f'相对标准峰高 {format_deviation(deviation)}')
                    self.table.setItem(index, channel, item)
            self.table.setCurrentCell(row, col)
        self.summary.setText('通道判定　' + '　'.join(f'{name} {n}' for name, n in counts.items()))
        self.draw()

    def draw(self, *_):
        if self.band_patch is not None:
            self.band_patch.remove()
            self.band_patch = None
        row, col = self.table.currentRow(), self.table.currentColumn()
        self.selected_group = self.ids[row] if row >= 0 else None
        self.open_group.setEnabled(self.selected_group is not None)
        self.collect.setVisible(self.mixed)
        self.collect.setEnabled(self.selected_group is not None)
        if row < 0 or col < 0:
            self.plot.canvas.clear()
            self.detail.clear()
            return
        group = self.selected_group
        reference, measured = self.reference_peaks(group)[col], self.readings[group][col]
        if reference.spectrum is None and measured.spectrum is None:
            self.detail.setText(f'第{self.numbers[group]}组 · {measured.reason}')
            self.plot.canvas.clear()
            return
        names = [('标准', '标准谱', reference, '#304d61'),
                 ('实测', f'实测第{self.numbers[group]}组', measured, '#19877d')]
        lines, details, keys = [], [], []
        units = set()
        for role, name, r, color in names:
            if role == '实测':
                name += f' · {DISPLAY_CHANNELS[col][1]} {r.level}' if r.level is not None else ' · 档位未知'
            metric = r.reason
            if r.spectrum is not None:
                unit = r.spectrum.unit
                units.add(unit)
                lines.append((r.spectrum.wavelengths, r.spectrum.intensities, name, color,
                              '--' if role == '实测' else '-'))
                keys.append(role)
                if r.height is not None:
                    metric = f'峰高 {r.height:.7g}' + (f' {unit}' if unit else '') + f'（{r.wavelength:g} nm）'
                    lines.append((BANDS[col], (r.height, r.height), f'{role}峰高', color, ':'))
                    keys.append(role + '峰高')
            details.append(f'{name} · {metric}')
        deviation, status, reason = assess(measured, reference, numeric_only=self.mixed or self.numeric_only.isChecked())
        if deviation is not None:
            delta = measured.height - reference.height
            suffix = '（仅比数值）' if not self.mixed and self.numeric_only.isChecked() else ''
            details.append(f'峰高差 {delta:+.7g} · 偏差 {format_deviation(deviation)} · {status}{suffix}')
        elif reason not in ' '.join(details):
            details.append(f'{status} · {reason}')
        self.detail.setText('    '.join(details))
        if lines:
            self.band_patch = self.plot.canvas.axis.axvspan(*BANDS[col], color='#c6d7df', alpha=.3, zorder=0)
        unit = next(iter(units)) if len(units) == 1 else ''
        ylabel = '对齐后强度数值' if self.mixed else '原表强度' + (f' / {unit}' if unit else '')
        self.plot.canvas.show_series(lines, ylabel=ylabel,
                                     lock=self.plot.lock.isChecked(), keys=keys)
