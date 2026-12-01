"""Modeless LJX bench control, also follows the active production group's draft."""
from pathlib import Path
import sqlite3
from threading import Event

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QFileDialog, QLineEdit
from serial.tools.list_ports import comports
from production_usb import instrument_port

from production_light import DEFAULT_TABLE, KNOWN_DEVICES, SOFT_ON, STANDBY, LightWriteError, connect_light, level_frame, read_table, write_frame
from qt_components import ComboBox, LevelInputs, TaskRunner, button, highlight_button, label


class LightSession(QObject):
    """Keep one port, command table and serial queue for the workbench lifetime."""
    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.store = window.store
        self.port = self.table = None
        self.sn = self.table_name = self.connect_message = ''
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.finished_io)

    def table_key(self):
        return f'light_manual_table/{self.sn}'

    def load_table(self, path):
        self.table = None
        self.table_name = ''
        self.table = read_table(path)
        self.table_name = path.name

    def disconnect(self):
        if self.port:
            self.port.close()
        self.port = self.table = None
        self.sn = self.table_name = ''
        self.changed.emit()

    def finished_io(self, action, result, error):
        if isinstance(error, LightWriteError) or (action == '读取建档编号' and (error or result != self.sn)):
            self.disconnect()
        elif action == '连接光源' and not error:
            self.port, self.sn = result
            self.connect_message = '请为此 SN 选择厂家手动命令表。'
            try:
                saved = self.store.preference(self.table_key(), '')
                if saved or self.sn in KNOWN_DEVICES:
                    self.load_table(Path(saved) if saved else DEFAULT_TABLE)
                    self.connect_message = '已读取 SN 和手动命令表'
                self.store.set_preference('light_port', self.port.port)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.connect_message = str(exc)
            self.changed.emit()


class LightControl(QDialog):
    progress = Signal(str)

    def __init__(self, window, *, title='', received=None, initial=(), state=None, basis=False,
                 locked=(), device=None, close_on_capture=False):
        super().__init__(window)
        self.window = window
        self.group_mode = window.batch is not None and not title
        self.capture_title = title
        self.apply_capture = received
        self.close_on_capture = close_on_capture
        self.target_state = state
        self.open_state = state() if state else None
        self.basis = basis
        self.stop_capture = Event()
        self.light = window.light
        self.retired = False
        self.runner = self.light.runner
        self.runner.completed.connect(self.finished_io)
        self.setWindowTitle('光源控制')
        self.resize(560, 290)
        layout = QVBoxLayout(self)
        self.device_id = QLineEdit(device if device is not None else (window.task or {}).get('device', ''))
        self.device_id.setPlaceholderText('请输入归档用设备编号')
        self.device_id.setReadOnly(self.group_mode or hasattr(self, 'form'))
        id_row = QHBoxLayout()
        id_row.addWidget(label('光源编号' if (window.task or {}).get('chassis') is not None else '设备编号'))
        id_row.addWidget(self.device_id, 1)
        options = button('采集设置')
        options.setMenu(window.ohsp.menu)
        id_row.addWidget(options)
        layout.addLayout(id_row)
        row = QHBoxLayout()
        self.ports = ComboBox()
        self.ports.setAccessibleName('光源串口')
        self.ports.setPlaceholderText('选择光源串口')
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
        self.inputs.set_values(initial if title else (0,) * 5)
        for index in locked:
            self.inputs.edits[index].setReadOnly(True)
        if locked:
            self.inputs.paste.hide()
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
        self.collect = button('下发并采集' if not basis else '逐路下发并采集五色基底', self.collect_spectrum, primary=True)
        self.collect.setVisible(not hasattr(self, 'form'))
        layout.addWidget(self.collect)
        if title:
            self.setWindowTitle(f'{title} · 下发采集')
            self.send.hide()
        self.status = label('')
        self.status.setWordWrap(True)
        self.progress.connect(self.status.setText)
        layout.addWidget(self.status)
        self.inputs.changed.connect(self.sync)
        self.device_id.textChanged.connect(self.sync)
        self.ports.currentIndexChanged.connect(self.sync)
        self.find_ports()
        self.light.changed.connect(self.sync)

    def find_ports(self):
        previous = self.light.port.port if self.light.port else (
            self.ports.currentData() or self.window.store.preference('light_port', ''))
        self.ports.clear()
        for info in sorted(comports()):
            if instrument_port(info):
                continue
            self.ports.addItem(f'{info.device} · {info.description}', info.device)
        if self.light.port and self.ports.findData(previous) < 0:
            self.ports.addItem(previous, previous)
        idx = self.ports.findData(previous)
        self.ports.setCurrentIndex(idx if idx >= 0 or self.ports.count() != 1 else 0)
        if not self.ports.count():
            self.status.setText('未找到串口。插入光源串口适配器后点击“刷新串口”。')
        else:
            self.status.clear()
        self.sync()

    def toggle_port(self):
        if self.light.port:
            self.light.disconnect()
            self.status.setText('串口已断开')
        elif self.ports.currentData() and not self.runner.workers:
            name = self.ports.currentData()
            expected = self.device_id.text().strip()
            # A numeric DUT identifier need not be the light source's serial number.
            expected = expected if expected.upper().startswith('SN') else ''
            self.runner.submit('连接光源', lambda: connect_light(name, expected))
            self.status.setText('正在读取设备 SN…')
        self.sync()

    def choose_table(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择该台光源的 4096 档手动命令表', '', 'CSV (*.csv)')
        if path:
            try:
                self.light.load_table(Path(path))
                self.window.store.set_preference(self.light.table_key(), path)
                self.status.setText('已选择手动命令表')
            except (OSError, sqlite3.Error, ValueError) as exc:
                self.status.setText(str(exc))
            self.sync()

    def settings(self):
        if not self.group_mode:
            return self.capture_title or '独立试调', self.inputs.values()
        w = self.window
        if not (w.group is not None and w.tuning.isEnabled() and w.levels.isEnabled()
                and not w._transition and not w.runner.workers and w.tabs.currentIndex() == 0
                and w.production.currentWidget() is w.tuning):
            raise ValueError('请在生产调测页打开可调试的组。')
        return w.group_title.text(), w.levels.values()

    def sync(self):
        from qt_workbench import display_levels
        busy = bool(self.runner.workers) or self.retired
        self.device.setText(' · '.join(filter(None, (self.light.port.port, self.light.sn, self.light.table_name)))
                            if self.light.port else '尚未连接')
        self.link.setText('断开串口' if self.light.port else '连接并读 SN')
        self.link.setEnabled(not busy and bool(self.light.port or self.ports.currentData()))
        self.ports.setEnabled(not self.light.port and not busy)
        self.scan.setEnabled(not self.light.port and not busy)
        self.select_table.setVisible(bool(self.light.port and (self.light.sn not in KNOWN_DEVICES or not self.light.table)))
        self.select_table.setEnabled(not busy)
        self.inputs.setEnabled(not busy)
        self.device_id.setEnabled(not busy)
        self.on.setEnabled(False)
        self.off.setEnabled(bool(self.light.port) and not busy)
        self.send.setEnabled(False)
        self.group_label.setText('')
        try:
            expected = self.device_id.text().strip().upper()
            if self.light.sn and expected.startswith('SN') and expected[2:].isdigit() and expected != self.light.sn:
                raise ValueError(f'当前光源为 {self.light.sn}，目标为 {expected}，请更换连接。')
            group, values = self.settings()
            self.on.setEnabled(bool(self.light.port and self.light.table) and not busy)
            self.group_label.setText(f'{group}　{display_levels(values)}' if self.group_mode else group)
            if self.light.table:
                frame = level_frame(self.light.table, values)
                if self.basis:
                    from production_calibration_capture import calibration_steps
                    steps = calibration_steps('basis', values)
                    frame = level_frame(self.light.table, steps[0])
                self.preview.setText(('首路　' if self.basis else '待发　') + frame.hex(' ').upper())
                self.send.setEnabled(not busy)
            else:
                self.preview.clear()
        except ValueError as exc:
            self.preview.setText(str(exc))
        collecting = self.runner.busy('下发采集')
        self.collect.setText('停止采集' if collecting else '逐路下发并采集五色基底' if self.basis else '下发并采集')
        self.collect.setEnabled(collecting or (self.send.isEnabled() and bool(self.light.sn and self.device_id.text().strip())))
        primary = self.next_action()
        for action in (self.scan, self.link, self.select_table, self.collect, self.send):
            highlight_button(action, action is primary)

    def next_action(self):
        if not self.light.port:
            return self.link if self.link.isEnabled() else self.scan if not self.ports.count() else None
        if not self.light.table:
            return self.select_table
        if not self.collect.isHidden() and self.collect.isEnabled():
            return self.collect
        if not self.send.isHidden() and self.send.isEnabled():
            return self.send

    def collect_spectrum(self):
        if self.runner.busy('下发采集'):
            self.stop_capture.set()
            return
        if not self.collect.isEnabled() or self.retired:
            return
        if self.target_state and self.target_state() != self.open_state:
            self.status.setText('目标输入已改变，请从需要采集的位置重新打开。')
            return
        from production_calibration_capture import acquire
        from group_transfer import parse_levels
        from custom_groups import display_number
        w = self.window
        title, values = self.settings()
        levels = parse_levels(values)
        device = self.device_id.text().strip()
        try:
            database, usb_port = w.ohsp.capture_source()
            folder, metadata = w.ohsp.acquisition_target(self.light.sn, device, levels)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        w.ohsp.cancel()
        if self.group_mode:
            title = f'第{display_number(w.batch, w.group)}组'
            w.file.set_value('', '')
        self.capture_revision = w.context_key() if self.group_mode else None
        self.capture_state = self.target_state() if self.target_state else None
        self.captured_levels = levels
        self.stop_capture.clear()
        args = (self.light.port, self.light.table, database, folder,
                'basis' if self.basis else 'anchor', levels, self.stop_capture, self.progress.emit)
        pending = w.ohsp.pending
        self.runner.submit('下发采集', lambda: acquire(*args, title=title, metadata=metadata, pending=pending, usb_port=usb_port))
        self.sync()

    def send_levels(self):
        if not self.send.isEnabled():
            return
        group, levels = self.settings()
        frame = level_frame(self.light.table, levels)
        self.dispatch(group, frame)

    def dispatch(self, action, frame):
        if not self.light.port or self.runner.workers or self.retired:
            return
        self.window.ohsp.cancel()
        port = self.light.port
        # A physical change invalidates the selected pre-adjustment measurement,
        # including when a partial write leaves the device state uncertain.
        if self.group_mode and self.window.levels.isEnabled() and not self.window._transition:
            if self.window.file.value() == ('', ''):
                self.window.input_changed()
            else:
                self.window.file.set_value('', '')
        self.runner.submit(action, lambda: write_frame(port, frame))
        self.status.setText(f'{action} · 正在发送…')
        self.sync()

    def finished_io(self, action, result, error):
        if action == '下发采集':
            if error:
                self.status.setText(f'采集未完成：{error}')
            elif not self.retired and not self.stop_capture.is_set():
                self.status.setText(f'已保存：{result}')
                try:
                    if self.group_mode and self.capture_revision == self.window.context_key() and self.window.ohsp.available():
                        self.window.file.set_value(result)
                        self.window.save_measurement()
                    elif self.apply_capture and (not self.target_state or self.target_state() == self.capture_state):
                        self.apply_capture(result, self.captured_levels)
                        if self.close_on_capture:
                            self.accept()
                            return
                        if self.target_state:
                            self.open_state = self.target_state()
                except (OSError, ValueError) as exc:
                    self.status.setText(f'已保存 {result}，回填失败：{exc}')
        elif error:
            self.status.setText(f'{action}失败：{error}')
        elif action == '读取建档编号':
            if not self.light.port:
                self.status.setText('光源已更换，请重新连接后调试。')
        elif action == '连接光源':
            self.status.setText(self.light.connect_message)
        else:
            self.status.setText(f'{action} · 串口已写入，请实测确认')
        if self.retired:
            self.reject()
        else:
            self.sync()

    def done(self, result):
        self.stop_capture.set()
        if self.runner.workers:
            self.retired = True
            self.setEnabled(False)
            return
        self.runner.completed.disconnect(self.finished_io)
        self.light.changed.disconnect(self.sync)
        super().done(result)
