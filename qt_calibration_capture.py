"""Modeless LJX control for one preparation channel or the mixed anchor."""
from threading import Event

from calibration_groups import GROUP_CHANNELS, column_mapping
from production_light import LightWriteError
from production_calibration_capture import acquire, calibration_steps
from qt_components import button
from qt_light_control import LightControl
from spectral_core import load_calibration_csv, parse_calibration_mapping


class PreparationCapture(LightControl):
    def __init__(self, window, form, key):
        self.form = form
        self.key = key
        self.levels = ()
        self.stop = Event()
        super().__init__(window)
        self.group_mode = False
        self.inputs.hide()
        self.setWindowTitle('本台准备 · 下发与采集')
        self.send.setText('下发并采集')
        self.stop_button = button('停止采集', self.cancel_capture)
        self.layout().addWidget(self.stop_button)
        self.form.changed.connect(self.form_changed)
        self.select(key)

    def cancel_capture(self):
        self.stop.set()
        self.stop_button.setEnabled(False)
        self.status.setText('正在停止采集…')

    def field_state(self):
        if self.key == 'anchor':
            return self.form.anchor_group.value(), self.form.levels.values(), self.form.anchor_file.value()
        file, mapping = self.form.calibration[self.key]
        return file.value(), mapping.text()

    def form_changed(self):
        if self.retired:
            return
        if self.snapshot != self.field_state():
            if self.runner.busy('标定采集'):
                self.stop.set()
            else:
                self.select(self.key)

    def select(self, key):
        self.key = key
        self.snapshot = self.field_state()
        self.levels = ()
        try:
            if key == 'anchor':
                self.levels = self.form.levels.values()
                self.description = '匹配基准'
            else:
                file, mapping = self.form.calibration[key]
                levels = parse_calibration_mapping(mapping.text())
                if not levels and file.value()[0]:
                    levels = load_calibration_csv(file.value()[0], expected_color=key).column_levels
                self.levels = levels or column_mapping(key)
                self.description = next(f'{alias} {color}' for k, alias, color, _ in GROUP_CHANNELS if k == key)
            self.status.setText('请确认光源已打开，采集方式可在“采集设置”切换。')
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
        self.sync()

    def settings(self):
        if not self.levels:
            raise ValueError('请检查档位映射。')
        return self.description, calibration_steps(self.key, self.levels)[0]

    def sync(self):
        super().sync()
        if not hasattr(self, 'stop_button'):
            return
        self.stop_button.setEnabled(self.runner.busy('标定采集') and not self.stop.is_set())
        if self.levels:
            shown = '、'.join(map(str, self.levels))
            if self.key == 'anchor':
                from qt_workbench import display_levels
                shown = display_levels(self.levels)
            else:
                shown += '（其余四路为 0）'
            self.group_label.setText(f'{self.description}　{shown}')

    def send_levels(self):
        if not self.send.isEnabled() or not self.form.isEnabled() or self.window.runner.workers:
            return
        if self.key == 'anchor' and self.form.levels.invalid_reason():
            self.status.setText(self.form.levels.invalid_reason())
            return
        self.stop.clear()
        self.snapshot = self.field_state()
        capture = self.window.ohsp
        device = self.window.task['device']
        try:
            database, usb_port = capture.capture_source()
            folder, metadata = capture.acquisition_target(self.sn, device, self.levels if self.key == 'anchor' else ())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        args = (self.port, self.table, database, folder, self.key, self.levels)
        pending = capture.pending
        self.runner.submit('标定采集', lambda: acquire(*args, self.stop, self.progress.emit,
                                                   metadata=metadata, pending=pending, usb_port=usb_port))
        self.sync()

    def finished_io(self, action, result, error):
        if action != '标定采集':
            super().finished_io(action, result, error)
            return
        if self.retired:
            self.reject()
            return
        if error:
            if isinstance(error, LightWriteError):
                self.disconnect_port()
            self.status.setText(f'采集未完成：{error}')
        elif self.snapshot == self.field_state() and not self.stop.is_set() and self.form.isEnabled():
            if self.key == 'anchor':
                self.form.confirm.setChecked(False)
                self.form.anchor_file.set_value(result)
            else:
                self.form.calibration[self.key][0].set_value(result)
            self.status.setText(f'已回填：{result}')
            self.form.status.setText(self.status.text())
        else:
            self.status.setText(f'输入已改变，本次采集另存于 {result}')
        if self.stop.is_set() and self.snapshot != self.field_state():
            self.select(self.key)
        self.sync()

    def done(self, result):
        self.stop.set()
        super().done(result)
