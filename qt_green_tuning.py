"""Independent group measurements; the orange peak in each mixture is its own target."""
import csv
import math
import re
from pathlib import Path

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QHBoxLayout, QHeaderView, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QMenu, QInputDialog,
)

from green_peak_tuning import GREEN_BAND, ORANGE_BAND, EQUAL_TOLERANCE, format_peak_ratio, green_advice, measure_peaks, mixed_columns
from green_tuning_history import Reading, import_history, relink, link_selected
from production_service import load_spectrum, _require_acquisition, check_mixed_levels
from qt_components import FileInput, TaskRunner, button, fit_window, label
from qt_plot import SpectrumPlot


def read_files(paths):
    readings = []
    def group_order(path):
        file = Path(path)
        chinese = ('一', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一')
        match = re.search(r'第?(\d+|[一二三四五六七八九十]+)组', file.stem)
        token = match.group(1) if match else ''
        order = math.inf
        if token.isdecimal():
            order = int(token)
        elif token in chinese:
            order = chinese.index(token) + 1
        return str(file.parent), order, file.name
    for path in sorted(paths, key=group_order):
        try:
            for column, count, spectrum, error in mixed_columns(path):
                name = f'{Path(path).parent.name} / {Path(path).stem}'
                if count > 1:
                    name += f' · 列{column}'
                meta = dict(spectrum.metadata) if spectrum else {}
                levels = tuple(meta.get(alias + '实际档位', '') for alias in ('A', 'R', 'G', 'B', 'UV'))
                readings.append(Reading(name, spectrum, f'{path} [列{column}]', levels[2], error=error,
                                        levels=levels, device=meta.get('设备编号', '')))
        except (OSError, ValueError) as exc:
            readings.append(Reading(Path(path).stem, None, str(path), error=str(exc)))
    return readings


HEADERS = ('组 / 文件', '实际 G', '绿峰高度', '橙峰高度', '绿 / 橙', '建议 G', '调测结果')


class GreenTuningDialog(QDialog):
    def __init__(self, task_loader=None, parent=None, *, store=None):
        super().__init__(parent)
        self.setWindowTitle('逐组调绿峰')
        fit_window(self, 1040, 730)
        self.rows = []
        self.workbench = parent
        self.store = store
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.loaded)
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        self.add = button('选择混光实测…', self.choose_files, primary=True)
        toolbar.addWidget(self.add)
        self.history_button = button('导入旧十一组')
        history_menu = QMenu(self.history_button)
        history_menu.addAction('选择档位表或记录备份…', self.choose_history)
        if store is not None:
            history_menu.addAction('选择历史设备轮次…', self.choose_task)
        self.locate = history_menu.addAction('定位缺失光谱的目录…', self.locate_missing)
        self.link_one = history_menu.addAction('指定所选组的文件与列…', self.locate_one)
        self.history_button.setMenu(history_menu)
        toolbar.addWidget(self.history_button)
        self.from_task = button('读取本台各组实测')
        self.from_task.setVisible(task_loader is not None)
        if task_loader:
            self.from_task.clicked.connect(lambda: self.start(task_loader))
        toolbar.addWidget(self.from_task)
        self.retest = button('复测选中组…', self.replace_reading)
        toolbar.addWidget(self.retest)
        self.remove = button('移除选中组', self.remove_row)
        toolbar.addWidget(self.remove)
        toolbar.addStretch()
        layout.addLayout(toolbar)
        layout.addWidget(label('每组以自己的橙峰为目标，只调 G。双击“实际 G”填写本次测量档位。'))
        settings = QHBoxLayout()
        self.bounds = []
        for name, lo, hi in (('绿峰 nm', *GREEN_BAND), ('橙峰 nm', *ORANGE_BAND)):
            settings.addWidget(label(name))
            for index, value in enumerate((lo, hi)):
                if index:
                    settings.addWidget(label('–'))
                spin = QSpinBox()
                spin.setRange(390, 700)
                spin.setValue(value)
                spin.valueChanged.connect(self.recalculate)
                self.bounds.append(spin)
                settings.addWidget(spin)
        settings.addStretch()
        settings.addWidget(label('等高容差 ±'))
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setRange(0, 50)
        self.tolerance.setValue(100 * EQUAL_TOLERANCE)
        self.tolerance.setSuffix('%')
        self.tolerance.valueChanged.connect(self.recalculate)
        settings.addWidget(self.tolerance)
        layout.addLayout(settings)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 210)
        header.setStretchLastSection(True)
        self.table.itemChanged.connect(self.edited)
        self.table.itemSelectionChanged.connect(self.show_selected)
        layout.addWidget(self.table, 1)
        self.plot = SpectrumPlot(image_export=True)
        self.plot.caption.setText('本组混光实测')
        self.plot.focus.hide()
        self.plot.setMinimumHeight(self.plot.minimumSizeHint().height())
        layout.addWidget(self.plot, 1)
        footer = QHBoxLayout()
        self.status = label('', role='muted')
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        if hasattr(parent, 'capture_for'):
            collect = button('下发采集')
            menu = QMenu(collect)
            menu.addAction('新增一组实测…', self.collect_new)
            self.collect_selected = menu.addAction('下发并复测选中组…', self.collect_retest)
            collect.setMenu(menu)
            footer.addWidget(collect)
        self.export = button('导出表格…', self.export_csv)
        footer.addWidget(self.export)
        footer.addWidget(button('关闭', self.reject))
        layout.addLayout(footer)
        self.show_selected()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '选择各组混光实测（多列按列分组）',
                                                FileInput.directory, '光谱 (*.csv *.txt *.tsv)')
        if paths:
            FileInput.directory = str(Path(paths[0]).parent)
            self.start(lambda: read_files(paths))

    def start(self, work):
        if self.runner.submit('读取', work):
            self.status.setText('正在读取实测…')
            self.show_selected()

    def choose_history(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入旧十一组档位表或记录备份',
                                              FileInput.directory, '档位表与备份 (*.csv *.json)')
        if path:
            FileInput.directory = str(Path(path).parent)
            self.start(lambda: import_history(path))

    def locate_missing(self):
        reports = list(dict.fromkeys(row.missing_file[2] for row in self.rows if row.missing_file))
        if not reports:
            return
        report = reports[0]
        if len(reports) > 1:
            choice, ok = QInputDialog.getItem(self, '定位原始光谱', '为哪份档位表定位文件？',
                                              [str(p) for p in reports], 0, False)
            if not ok:
                return
            report = Path(choice)
        directory = QFileDialog.getExistingDirectory(self, f'{report.parent.name} · 选择原始混光实测目录', str(report.parent))
        if directory:
            missing = [row for row in self.rows if row.missing_file and row.missing_file[2] == report]
            self.start(lambda: relink(missing, directory))

    def choose_task(self):
        from green_tuning_history import task_readings
        options = []
        offset = 0
        while True:
            page = self.store.list_tasks(limit=200, offset=offset)
            options.extend(t for t in page if t['status'] != '准备中')
            if len(page) < 200:
                break
            offset += len(page)
        if not options:
            self.status.setText('历史记录中没有已调测的设备')
            return
        labels = [f'{i}. {t["device"]} · {t.get("chassis") or t["product"]} · 第{t["run_number"]}轮 · {t["updated_at"]}'
                  for i, t in enumerate(options, 1)]
        choice, ok = QInputDialog.getItem(self, '导入历史十一组', '设备与轮次', labels, 0, False)
        if ok:
            task = options[labels.index(choice)]
            self.start(lambda: task_readings(self.store, task['id']))

    def locate_one(self):
        row = self.rows[self.table.currentRow()]
        popup = QDialog(self)
        popup.setWindowTitle(f'指定原始实测 · {row.name}')
        form = QFormLayout(popup)
        source = FileInput()
        raw, column, report = row.missing_file
        source.set_value(raw if Path(raw).is_file() else str(report.parent / raw) if raw else '', column)
        form.addRow('原始混光实测', source)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(popup.accept)
        actions.rejected.connect(popup.reject)
        form.addRow(actions)
        if popup.exec() == QDialog.DialogCode.Accepted:
            selection = source.value()
            self.start(lambda: [link_selected(row, selection)])

    def loaded(self, key, rows, error):
        if error:
            self.status.setText(str(error))
        else:
            seen = {r.original_source: r for r in self.rows if not r.history_key}
            by_key = {r.history_key: i for i, r in enumerate(self.rows) if r.history_key}
            start = len(self.rows)
            for row in rows:
                if row.history_key in by_key:
                    index = by_key[row.history_key]
                    if self.rows[index].missing_file:
                        self.rows[index] = row
                    continue
                existing = seen.get(row.source)
                if existing is not None:
                    if not row.history_key:
                        continue
                    if (existing.source == row.source and existing.current in ('', row.current) and not existing.previous
                            and row.spectrum is not None):
                        existing.current = row.current
                        existing.name = row.name
                        existing.history_key = row.history_key
                        existing.levels, existing.device = row.levels, row.device
                        seen.pop(row.source)
                        continue
                if not row.history_key and any(row.source in (r.original_source, r.source) for r in self.rows):
                    continue
                self.rows.append(row)
            self.recalculate()
            if len(self.rows) > start:
                self.table.selectRow(start)
            missing = sum(bool(r.missing_file) for r in self.rows)
            self.status.setText((f'已载入 {len(self.rows)} 组' if self.rows else '没有已保存的实测组')
                                + (f'，{missing} 组需定位实测文件' if missing else ''))
        self.show_selected()

    def recalculate(self, *_):
        lo, hi, alo, ahi = (s.value() for s in self.bounds)
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.rows))
            for index, row in enumerate(self.rows):
                row.peaks = row.suggestion = None
                row.note = row.error
                if row.spectrum is not None:
                    try:
                        row.peaks = measure_peaks(row.spectrum, (lo, hi), (alo, ahi))
                        current = int(row.current) if row.current else None
                        previous = None
                        if row.previous:
                            old_g, old_spectrum = row.previous
                            previous = old_g, measure_peaks(old_spectrum, (lo, hi), (alo, ahi)).ratio
                        row.suggestion, row.note = green_advice(row.peaks.ratio, current,
                                                                self.tolerance.value()/100, previous)
                    except ValueError as exc:
                        row.note = str(exc) if not row.current or row.current.isdecimal() else '实际 G 须为 0–4095 整数'
                p = row.peaks
                fields = (row.name, row.current, f'{p.green:.5g}' if p else '', f'{p.orange:.5g}' if p else '',
                          format_peak_ratio(p.ratio) if p else '', str(row.suggestion) if row.suggestion is not None else '', row.note)
                for col, value in enumerate(fields):
                    item = self.table.item(index, col)
                    if item is None:
                        item = QTableWidgetItem()
                        if col != 1:
                            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                        self.table.setItem(index, col, item)
                    item.setText(value)
                    item.setToolTip(row.source if col == 0 else value)
        self.show_selected()

    def edited(self, item):
        if item.column() == 1:
            self.rows[item.row()].current = item.text().strip()
            self.recalculate()

    def show_selected(self):
        index = self.table.currentRow()
        selected = 0 <= index < len(self.rows)
        idle = not self.runner.workers
        self.add.setEnabled(idle)
        self.history_button.setEnabled(idle)
        self.locate.setEnabled(idle and any(row.missing_file for row in self.rows))
        self.link_one.setEnabled(idle and selected and bool(self.rows[index].missing_file))
        self.from_task.setEnabled(idle)
        self.remove.setEnabled(selected and idle)
        self.retest.setEnabled(selected and idle)
        if hasattr(self, 'collect_selected'):
            self.collect_selected.setEnabled(selected and idle)
        self.export.setEnabled(bool(self.rows) and idle)
        if not selected or self.rows[index].spectrum is None:
            self.plot.canvas.clear()
            self.plot.caption.setText('本组混光实测')
            return
        row = self.rows[index]
        self.plot.caption.setText(row.name)
        s = row.spectrum
        series = [(s.wavelengths, s.intensities, '本组混光实测', '#304d61')]
        self.plot.canvas.show_series(series, ylabel=s.unit or '实测强度', lock=self.plot.lock.isChecked(),
                                     peaks=row.peaks)

    def remove_row(self):
        index = self.table.currentRow()
        if 0 <= index < len(self.rows):
            self.rows.pop(index)
            self.recalculate()
            self.status.setText(f'已载入 {len(self.rows)} 组')

    def replace_reading(self):
        index = self.table.currentRow()
        if not 0 <= index < len(self.rows):
            return
        row = self.rows[index]
        dlg = QDialog(self)
        dlg.setWindowTitle(f'复测 · {row.name}')
        form = QFormLayout(dlg)
        source = FileInput()
        level = QSpinBox()
        level.setRange(-1, 4095)
        level.setSpecialValueText('请填写')
        level.setValue(-1)
        check = QCheckBox('已核对同一组的 R、A、B、UV 档位及测量条件均相同')
        form.addRow('复测混光文件', source)
        form.addRow('本次实际 G', level)
        form.addRow(check)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok = actions.button(QDialogButtonBox.StandardButton.Ok)
        ok.setText('使用本次实测')
        ok.setEnabled(False)
        def enable():
            ok.setEnabled(bool(source.value()[0]) and level.value() >= 0 and check.isChecked())
        check.toggled.connect(enable)
        source.changed.connect(enable)
        level.valueChanged.connect(enable)
        actions.accepted.connect(dlg.accept)
        actions.rejected.connect(dlg.reject)
        form.addRow(actions)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.apply_retest(row, source.value(), level.value())

    def collect_new(self):
        def receive(path, levels):
            reading, = read_files([path])
            if reading.error:
                raise ValueError(reading.error)
            reading.levels, reading.current = levels, str(levels[2])
            reading.device = dict(reading.spectrum.metadata).get('设备编号', '')
            self.loaded('采集', [reading], None)
        self.workbench.capture_for(self, '绿峰混光', receive)

    def collect_retest(self):
        row = self.rows[self.table.currentRow()]
        levels = list(row.levels or ('',) * 5)
        levels[2] = row.suggestion if row.suggestion is not None else row.current
        locked = [i for i in (0, 1, 3, 4) if levels[i] not in (None, '')]
        def receive(path, actual):
            if not self.apply_retest(row, (str(path), ''), actual[2]):
                raise ValueError(self.status.text())
            row.levels = actual
            row.device = dict(row.spectrum.metadata).get('设备编号', row.device)
        def state():
            i = self.table.currentRow()
            return (id(self.rows[i]), row.source, row.current) if 0 <= i < len(self.rows) else None
        self.workbench.capture_for(self, '绿峰复测', receive, initial=levels, locked=locked,
                                   state=state, device=row.device, close_on_capture=True)

    def apply_retest(self, row, selection, level):
        try:
            spectrum = load_spectrum(selection)
            _require_acquisition(spectrum, '复测')
            levels = list(row.levels or ('',) * 5)
            levels[2] = level
            check_mixed_levels(spectrum, levels)
            if row.spectrum is not None and (row.spectrum.input_file == spectrum.input_file and
                    dict(row.spectrum.metadata).get('选择的强度列') == dict(spectrum.metadata).get('选择的强度列')):
                raise ValueError('请选调档后新采集的光谱')
            lo, hi, alo, ahi = (s.value() for s in self.bounds)
            measure_peaks(spectrum, (lo, hi), (alo, ahi))
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        row.previous = ((int(row.current), row.spectrum) if row.peaks and row.current.isdecimal()
                        and 0 <= int(row.current) <= 4095 else None)
        row.current, row.spectrum, row.error = str(level), spectrum, ''
        row.levels = tuple(levels)
        row.missing_file = ()
        row.source = f'{selection[0]} [列{selection[1] or 1}]'
        self.recalculate()
        self.status.setText(f'已更新 {row.name} 的实测')
        return True

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, '保存逐组调绿峰结果', '逐组调绿峰.csv', 'CSV (*.csv)')
        if path:
            try:
                target = Path(path).resolve()
                for row in self.rows:
                    for spectrum in (row.spectrum, row.previous[1] if row.previous else None):
                        if spectrum and spectrum.input_file and Path(spectrum.input_file.path).resolve() == target:
                            raise ValueError('请另选结果文件名，保留原始实测光谱')
                with open(path, 'w', encoding='utf-8-sig', newline='') as handle:
                    writer = csv.writer(handle)
                    writer.writerow((*HEADERS, '绿峰 nm', '橙峰 nm', '等高容差 %', '实测来源', '实测原文件', '强度列号',
                                     '设备编号', 'A实际', 'R实际', 'G实际', 'B实际', 'UV实际'))
                    for i, row in enumerate(self.rows):
                        writer.writerow((*(self.table.item(i, j).text() for j in range(len(HEADERS))),
                                         row.peaks.green_nm if row.peaks else '', row.peaks.orange_nm if row.peaks else '',
                                         self.tolerance.value(), row.source,
                                         row.spectrum.input_file.path if row.spectrum and row.spectrum.input_file else '',
                                         dict(row.spectrum.metadata).get('选择的强度列', '') if row.spectrum else '',
                                         row.device, *(row.levels[:2] or ('', '')), row.current,
                                         *(row.levels[3:] or ('', ''))))
                self.status.setText(f'已保存 {path}')
            except (ValueError, OSError) as exc:
                self.status.setText(str(exc))

    def reject(self):
        if not self.runner.workers:
            super().reject()
