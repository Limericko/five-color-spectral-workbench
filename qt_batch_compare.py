"""Overlay production batches against an explicitly selected reference CSV."""
from pathlib import Path

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QFileDialog, QTableWidget,
    QTableWidgetItem, QHeaderView, QSpinBox, QAbstractItemView,
)

from group_transfer import MATLAB_MODE
from production_service import compare_batches
from qt_components import FileInput, TaskRunner, ComboBox, button, fit_window, label
from qt_plot import SpectrumPlot


class BatchComparisonDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('多批次光谱对比')
        fit_window(self, 960, 760)
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.completed)
        layout = QVBoxLayout(self)
        self.reference = FileInput()
        if hasattr(parent, 'capture_file'):
            self.reference.layout().addWidget(button('下发采集…', lambda:
                parent.capture_file(self, self.reference, '参考批次')))
        form = QFormLayout()
        form.addRow('参考批次光谱', self.reference)
        layout.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(button('添加批次…', self.choose))
        if hasattr(parent, 'capture_for'):
            row.addWidget(button('下发采集批次…', lambda: parent.capture_for(
                self, '批次实测', lambda path, _: self.add_paths([path]))))
        self.remove = button('移除所选', self.remove_selected)
        row.addWidget(self.remove)
        row.addStretch()
        self.mode = ComboBox()
        self.mode.addItems([MATLAB_MODE, '归一化谱形'])
        row.addWidget(self.mode)
        self.point = QSpinBox()
        self.point.setRange(1, 100000)
        self.point.setPrefix('对齐点 ')
        self.point.setValue(299)
        row.addWidget(self.point)
        layout.addLayout(row)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['批次名称', '强度列号', '重合度', '文件'])
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setMaximumHeight(190)
        layout.addWidget(self.table)
        self.plot = SpectrumPlot(image_export=True)
        self.plot.caption.setText('多批次谱形')
        self.plot.focus.hide()
        layout.addWidget(self.plot, 1)
        footer = QHBoxLayout()
        self.status = label('', role='muted')
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.run = button('比较重合度', self.compare, primary=True)
        footer.addWidget(self.run)
        footer.addWidget(button('关闭', self.reject))
        layout.addLayout(footer)
        self.revision = 0
        self.reference.changed.connect(self.changed)
        self.mode.currentIndexChanged.connect(self.changed)
        self.point.valueChanged.connect(self.changed)
        self.table.itemChanged.connect(self.changed)
        self.table.itemSelectionChanged.connect(self.refresh)
        self.changed()

    def choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '添加待比较批次', FileInput.directory,
                                                '光谱文件 (*.csv *.txt *.tsv);;所有文件 (*)')
        if paths:
            FileInput.directory = str(Path(paths[0]).parent)
            self.add_paths(paths)

    def add_paths(self, paths):
        with QSignalBlocker(self.table):
            for path in paths:
                i = self.table.rowCount()
                self.table.insertRow(i)
                for col, value in enumerate((self.default_name(path), '', '', str(path))):
                    item = QTableWidgetItem(value)
                    if col >= 2:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip(str(path) if col == 3 else
                                    '多列文件填写强度列号，从1开始' if col == 1 else value)
                    self.table.setItem(i, col, item)
        self.changed()

    @staticmethod
    def default_name(path):
        file = Path(path)
        if file.parent.name and file.stem.startswith('第') and file.stem.endswith('组'):
            return f'{file.parent.name} {file.stem}'
        return file.stem

    def remove_selected(self):
        for row in sorted((i.row() for i in self.table.selectionModel().selectedRows()), reverse=True):
            self.table.removeRow(row)
        self.changed()

    def changed(self, *_):
        self.revision += 1
        self.clear_results()
        self.status.setText('')
        self.refresh()

    def clear_results(self):
        with QSignalBlocker(self.table):
            for i in range(self.table.rowCount()):
                self.table.item(i, 2).setText('')
        self.plot.canvas.clear(lock=self.plot.lock.isChecked())

    def refresh(self):
        self.run.setEnabled(bool(self.reference.value()[0] and self.table.rowCount()) and not self.runner.workers)
        self.remove.setEnabled(bool(self.table.selectionModel().selectedRows()))
        self.point.setVisible(self.mode.currentText() == MATLAB_MODE)

    def compare(self):
        revision = self.revision
        ref, mode, point = self.reference.value(), self.mode.currentText(), self.point.value()
        entries = []
        for i in range(self.table.rowCount()):
            path = self.table.item(i, 3).text()
            name = self.table.item(i, 0).text().strip() or self.default_name(path)
            entries.append((name, (path, self.table.item(i, 1).text().strip())))
        if self.runner.submit('比较', lambda: compare_batches(ref, entries, mode, point)):
            self.running_revision = revision
            self.running_names = [name for name, _ in entries]
            self.clear_results()
            self.status.setText('正在比较…')
            self.refresh()

    def completed(self, key, results, error):
        self.refresh()
        if self.running_revision != self.revision:
            return
        if error:
            self.status.setText(str(error))
            return
        ref = results[0]
        name = self.default_name(self.reference.value()[0])
        series = [(ref.wavelengths, ref.reference, f'参考 · {name}', '#172e38')]
        colors = ('#0072b2', '#d55e00', '#009e73', '#a64d94', '#b27c00', '#5268aa')
        styles = ('--', ':', '-.')
        with QSignalBlocker(self.table):
            for i, comparison in enumerate(results):
                self.table.item(i, 2).setText(f'{comparison.overlap:.2f}%')
                legend = f'{self.running_names[i]}  {comparison.overlap:.2f}%'
                series.append((comparison.wavelengths, comparison.candidate, legend,
                               colors[i % len(colors)], styles[i % len(styles)]))
        keys = ['reference', *((self.table.item(i, 3).text(), self.table.item(i, 1).text())
                                for i in range(len(results)))]
        self.plot.canvas.show_series(series, ylabel='对齐后强度' if ref.alignment_sample else '归一化强度',
                                     lock=self.plot.lock.isChecked(), keys=keys)
        alignment = f' · 第{ref.alignment_sample}点' if ref.alignment_sample else ''
        self.status.setText(f'{ref.mode}{alignment} · 共同计算波段 '
                            f'{ref.wavelengths[0]:g}–{ref.wavelengths[-1]:g} nm')

    def reject(self):
        if not self.runner.workers:
            super().reject()
