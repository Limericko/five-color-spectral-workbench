"""Modeless LJX bench control, also follows the active production group's draft."""
from pathlib import Path

from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QFileDialog
from serial.tools.list_ports import comports

from production_light import DEFAULT_TABLE, KNOWN_DEVICES, SOFT_ON, STANDBY, connect_light, level_frame, read_table, write_frame
from qt_components import ComboBox, LevelInputs, TaskRunner, button, label


class LightControl(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.group_mode = window.batch is not None
        self.port = None
        self.sn = ''
        self.table = None
        self.retired = False
        self.capture_context = None
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.finished_io)
        self.setWindowTitle('光源控制')
        self.resize(560, 290)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.ports = ComboBox()
        self.scan = button('刷新串口', self.find_ports)
        self.link = button('连接并读 SN', self.toggle_port)
        row.addWidget(self.ports, 1)
        row.addWidget(self.scan)
        row.addWidget(self.link)
        layout.addLayout(row)
        self.device = label('尚未连接')
        layout.addWidget(self.device)
        self.select_table = button('选择该设备的手动命令表…', self.choose_table)
        layout.addWidget(self.select_table)
        self.group_label = label('')
        layout.addWidget(self.group_label)
        self.inputs = LevelInputs(show_suggestions=False)
        self.inputs.setVisible(not self.group_mode)
        self.inputs.set_values((0,) * 5)
        layout.addWidget(self.inputs)
        self.preview = label('')
        self.preview.setWordWrap(True)
        layout.addWidget(self.preview)
        actions = QHBoxLayout()
        self.on = button('打开光源', lambda: self.dispatch('打开光源', SOFT_ON))
        self.off = button('待机', lambda: self.dispatch('待机', STANDBY))
        self.send = button('下发本组档位' if self.group_mode else '下发测试档位', self.send_levels, primary=True)
        for control in (self.on, self.off, self.send):
            actions.addWidget(control)
        layout.addLayout(actions)
        self.status = label('')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.inputs.changed.connect(self.sync)
        self.find_ports()

    def find_ports(self):
        previous = self.ports.currentData()
        self.ports.clear()
        for info in sorted(comports()):
            self.ports.addItem(f'{info.device} · {info.description}', info.device)
        idx = self.ports.findData(previous)
        if idx >= 0:
            self.ports.setCurrentIndex(idx)
        if not self.ports.count():
            self.status.setText('未找到串口。插入光源串口适配器后点击“刷新串口”。')
        self.sync()

    def toggle_port(self):
        if self.port:
            self.disconnect_port()
            self.status.setText('串口已断开')
        elif self.ports.currentData() and not self.runner.workers:
            name = self.ports.currentData()
            expected = self.window.task['device'] if self.window.task else ''
            self.runner.submit('连接光源', lambda: connect_light(name, expected))
            self.status.setText('正在读取设备 SN…')
        self.sync()

    def disconnect_port(self):
        if self.port:
            self.port.close()
        self.port = self.table = None
        self.sn = ''
        self.device.setText('尚未连接')

    def choose_table(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择该台光源的 4096 档手动命令表', '', 'CSV (*.csv)')
        if path:
            try:
                self.table = read_table(Path(path))
                self.device.setText(f'{self.port.port} · {self.sn} · {Path(path).name}')
            except (OSError, ValueError) as exc:
                self.table = None
                self.device.setText(f'{self.port.port} · {self.sn}')
                self.status.setText(str(exc))
            self.sync()

    def settings(self):
        if not self.group_mode:
            return '独立试调', self.inputs.values()
        w = self.window
        if not (w.group is not None and w.tuning.isEnabled() and w.levels.isEnabled()
                and not w._transition and not w.runner.workers and w.tabs.currentIndex() == 0
                and w.production.currentWidget() is w.tuning):
            raise ValueError('请在生产调测页打开可调试的组。')
        return w.group_title.text(), w.levels.values()

    def sync(self):
        from qt_workbench import display_levels
        busy = bool(self.runner.workers) or self.retired
        self.link.setText('断开串口' if self.port else '连接并读 SN')
        self.link.setEnabled(not busy and bool(self.port or self.ports.currentData()))
        self.ports.setEnabled(not self.port and not busy)
        self.scan.setEnabled(not self.port and not busy)
        self.select_table.setVisible(bool(self.port and self.sn not in KNOWN_DEVICES))
        self.select_table.setEnabled(not busy)
        self.inputs.setEnabled(not busy)
        self.on.setEnabled(False)
        self.off.setEnabled(bool(self.port) and not busy)
        self.send.setEnabled(False)
        self.group_label.setText('')
        try:
            group, values = self.settings()
            self.on.setEnabled(bool(self.port and self.table) and not busy)
            self.group_label.setText(f'{group}　{display_levels(values)}' if self.group_mode else group)
            if self.table:
                frame = level_frame(self.table, values)
                self.preview.setText(f'待发　{frame.hex(" ").upper()}')
                self.send.setEnabled(not busy)
            else:
                self.preview.clear()
        except ValueError as exc:
            self.preview.setText(str(exc))

    def send_levels(self):
        if not self.send.isEnabled():
            return
        group, levels = self.settings()
        frame = level_frame(self.table, levels)
        self.dispatch(group, frame)

    def dispatch(self, action, frame):
        if not self.port or self.runner.workers or self.retired:
            return
        port = self.port
        # A physical change invalidates the selected pre-adjustment measurement,
        # including when a partial write leaves the device state uncertain.
        if self.group_mode and self.window.levels.isEnabled() and not self.window._transition:
            if self.window.file.value() == ('', ''):
                self.window.input_changed()
            else:
                self.window.file.set_value('', '')
        self.capture_context = (self.window.context_key() if self.group_mode and
                                frame.startswith(b'\xfe\x01') and self.window.ohsp.auto else None)
        self.runner.submit(action, lambda: write_frame(port, frame))
        self.status.setText(f'{action} · 正在发送…')
        self.sync()

    def finished_io(self, action, result, error):
        if error:
            self.disconnect_port()
            self.status.setText(f'{action}失败：{error}')
        elif action == '连接光源':
            self.port, self.sn = result
            self.device.setText(f'{self.port.port} · {self.sn}')
            try:
                self.table = read_table(DEFAULT_TABLE) if self.sn in KNOWN_DEVICES else None
                self.status.setText('已读取 SN' if self.table else '请为此 SN 选择厂家手动命令表。')
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))
        else:
            self.status.setText(f'{action} · 串口已写入，请实测确认')
            if (not self.retired and self.capture_context == self.window.context_key()
                    and self.window.ohsp.auto and self.window.ohsp.available()):
                self.window.ohsp.arm()
        self.capture_context = None
        if self.retired:
            self.reject()
        else:
            self.sync()

    def done(self, result):
        if self.runner.workers:
            self.retired = True
            self.setEnabled(False)
            return
        self.disconnect_port()
        super().done(result)
