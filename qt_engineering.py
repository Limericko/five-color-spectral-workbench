"""Secondary engineering tools using the same GUI-independent numerical core."""
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
    QCheckBox, QFileDialog,
)
from calibration_groups import DISPLAY_CHANNELS, calibration_groups, display_channels
from qt_components import label, button, FileInput, TaskRunner, ComboBox as QComboBox, fit_window
from qt_plot import SpectrumPlot
from spectrum_display import reset_spectrum_view
import spectral_core as api


def analysis_series(result, validation):
    if validation is None:
        wave = result.wavelengths
        return [(wave, result.target, '标准', '#304d61', '-'),
                (wave, result.reconstructed, '理论重建', '#b47e42', ':')]
    wave = validation.wavelengths
    series = [(wave, validation.target, '标准', '#304d61', '-'),
              (wave, validation.measured, '实测', '#19877d', '--')]
    if validation.theoretical is not None:
        series.append((wave, validation.theoretical, '理论重建', '#b47e42', ':'))
    return series


class CalibrationDialog(QDialog):
    def __init__(self, batch, parent=None):
        super().__init__(parent)
        self.batch = batch
        self.setWindowTitle('本台标定光谱')
        fit_window(self, 960, 680)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(['按组查看五路', '按通道查看十一组'])
        self.selector = QComboBox()
        controls.addWidget(self.mode)
        controls.addWidget(self.selector)
        controls.addStretch()
        layout.addLayout(controls)
        self.plot = SpectrumPlot()
        self.plot.caption.setText('原始标定光谱')
        self.plot.focus.hide()
        self.canvas = self.plot.canvas
        self.figure, self.axis = self.canvas.figure, self.canvas.axis
        layout.addWidget(self.plot, 1)
        self.info = label('', role='muted')
        layout.addWidget(self.info)
        layout.addWidget(button('关闭', self.accept))
        self.mode.currentIndexChanged.connect(self.populate)
        self.selector.currentIndexChanged.connect(self.draw)
        self._calibration_groups = calibration_groups(dict(batch.curves))
        self.populate()

    def populate(self):
        self.selector.blockSignals(True)
        self.selector.clear()
        if self.mode.currentIndex() == 0:
            self.selector.addItems([f'原第{i}组' for i in range(1, 12)])
        else:
            for key, alias, color, _ in DISPLAY_CHANNELS:
                self.selector.addItem(f'{alias} {color}', key)
        self.selector.blockSignals(False)
        self.draw()

    def draw(self):
        if self.selector.currentIndex() < 0:
            return
        curves = dict(self.batch.curves)
        colors = {spec.key: spec.plot_color for spec in api.COLOR_SPECS}
        series, keys = [], []
        if self.mode.currentIndex() == 0:
            group = self._calibration_groups[self.selector.currentIndex()]
            for item in display_channels(group.samples):
                if item.spectrum is not None:
                    keys.append(item.key)
                    series.append((item.spectrum.wavelengths, item.spectrum.intensities,
                                   f'{item.alias} PWM {item.level}', colors[item.key]))
            self.info.setText(f'原第{group.number}组 · {group.count}/5 路实测')
        else:
            curve = curves[self.selector.currentData()]
            palette = ('#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd', '#8c564b',
                       '#e377c2', '#7f7f7f', '#bcbd22', '#17becf', '#304d61')
            for i, (level, spectrum) in enumerate(zip(curve.column_levels, curve.spectra)):
                keys.append((self.selector.currentData(), level))
                series.append((spectrum.wavelengths, spectrum.intensities, f'PWM {level}',
                               palette[i % len(palette)]))
            self.info.setText(curve.response_error or '原始单路测量')
        self.canvas.show_series(series, lock=self.plot.lock.isChecked(), keys=keys)

    def reset(self):
        self.canvas.reset()


class AnalysisDialog(QDialog):
    """Retain single-spectrum reconstruction as an engineering tool, never a DUT record."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('单组分析')
        fit_window(self, 980, 730)
        self.result = self.validation = None
        self.revision = 0
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.done_work)
        self.contexts = {}
        layout = QVBoxLayout(self)
        self.standard = FileInput()
        self.sources = FileInput(column=False)
        self.measured = FileInput()
        if hasattr(parent, 'capture_file'):
            for field, title, basis in ((self.standard, '标准光谱', False), (self.measured, '混光实测', False),
                                        (self.sources, '五色基底', True)):
                field.layout().addWidget(button('下发采集…', lambda checked=False, f=field, t=title, b=basis:
                    parent.capture_file(self, f, t, basis=b)))
        form = QFormLayout()
        form.addRow('标准光谱', self.standard)
        form.addRow('混光实测', self.measured)
        form.addRow('五色基底（计算配比用）', self.sources)
        self.numeric = QCheckBox('仅比较数值（忽略单位）')
        form.addRow(self.numeric)
        layout.addLayout(form)
        actions = QHBoxLayout()
        self.solve_button = button('计算配比', self.solve, primary=True)
        self.compare_button = button('比较实测', self.compare)
        self.export_button = button('导出分析结果…', self.export)
        actions.addWidget(self.solve_button)
        actions.addWidget(self.compare_button)
        actions.addWidget(self.export_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.plot = SpectrumPlot(image_export=True)
        self.plot.caption.setText('单组光谱对比')
        self.plot.focus.hide()
        layout.addWidget(self.plot, 1)
        self.status = label('工程分析不会填写生产实际档位。', role='muted')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addWidget(button('关闭', self.close))
        for widget in (self.standard, self.sources):
            widget.changed.connect(self.changed)
        self.measured.changed.connect(lambda: self.changed(keep_result=True))
        self.numeric.toggled.connect(self.changed)
        self.changed()

    def changed(self, *_, keep_result=False):
        self.revision += 1
        self.clear_analysis(keep_result=keep_result)
        self.status.setText('')
        self.refresh_actions()

    def clear_analysis(self, *, keep_result):
        if not keep_result:
            self.result = None
        self.validation = None
        self.plot.canvas.clear(lock=self.plot.lock.isChecked())

    def refresh_actions(self):
        ready = not self.runner.workers and bool(self.standard.value()[0])
        self.solve_button.setEnabled(ready and bool(self.sources.value()[0]))
        self.compare_button.setEnabled(ready and bool(self.measured.value()[0]))
        self.export_button.setEnabled(not self.runner.workers and self.result is not None)

    def solve(self):
        from production_service import load_spectrum
        selected = self.standard.value()
        path = self.sources.path.text().strip()
        ignore = self.numeric.isChecked()
        def work():
            target = load_spectrum(selected)
            sources = api.load_combined_sources(path)
            return api.solve_reconstruction(target, sources, allow_unit_mismatch=ignore)
        if self.runner.submit('配比', work):
            self.contexts['配比'] = self.revision
            self.clear_analysis(keep_result=False)
            self.refresh_actions()
            self.status.setText('正在计算…')

    def compare(self):
        from production_service import load_spectrum
        selected, standard, result = self.measured.value(), self.standard.value(), self.result
        ignore = self.numeric.isChecked()
        if self.runner.submit('实测', lambda: api.validate_measured_spectrum(
                load_spectrum(standard), load_spectrum(selected), result, allow_unit_mismatch=ignore)):
            self.contexts['实测'] = self.revision
            self.clear_analysis(keep_result=True)
            self.refresh_actions()
            self.status.setText('正在比较…')

    def done_work(self, key, value, error):
        self.refresh_actions()
        if self.contexts.pop(key, None) != self.revision:
            return
        if error is not None:
            self.status.setText(str(error))
            return
        if key == '配比':
            self.result = value
            coefficients = {spec.key: c for spec, c in zip(api.COLOR_SPECS, value.coefficients)}
            self.status.setText('  '.join(f'{color}光 {coefficients[key]:.4f}'
                                         for key, _, color, _ in DISPLAY_CHANNELS)
                                + f'    理论相对RMSE {value.metrics.relative_rmse_percent:.2f}%')
        elif key == '实测':
            self.validation = value
            self.status.setText(f'实测相对RMSE {value.metrics.relative_rmse_percent:.2f}%')
        elif key == '导出':
            self.status.setText(f'已导出：{value}')
            return
        self.plot.canvas.show_series(analysis_series(self.result, self.validation),
                                     ylabel='强度数值', lock=self.plot.lock.isChecked())
        self.refresh_actions()

    def export(self):
        output = QFileDialog.getExistingDirectory(self, '导出工程分析')
        if output and self.result:
            self.contexts['导出'] = self.revision
            result, validation = self.result, self.validation
            def work():
                from matplotlib.figure import Figure
                figure = Figure(figsize=(8, 4))
                axis = figure.subplots()
                for x, y, name, color, style in analysis_series(result, validation):
                    axis.plot(x, y, label=name, color=color, linestyle=style)
                axis.set(xlabel='波长 / nm', ylabel='强度数值')
                reset_spectrum_view(axis)
                axis.legend()
                try:
                    return api.export_result_bundle(output, result, validation, figure)
                finally:
                    figure.clear()
            self.runner.submit('导出', work)
            self.refresh_actions()

    def closeEvent(self, event):
        if self.runner.workers:
            self.status.setText('后台任务完成后可关闭。')
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if not self.runner.workers:
            super().reject()
