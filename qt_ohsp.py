"""One-shot OHSP capture bound to an unchanged production draft."""
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Event
from time import monotonic

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QMenu, QWidget, QInputDialog, QMessageBox

import production_ohsp as ohsp
from production_usb import open_instrument, usb_ports
from custom_groups import display_number
from qt_components import TaskRunner, button, label


class OhspCapture(QWidget):
    mode_changed = Signal()

    def __init__(self, window, *, compact=False):
        super().__init__()
        self.window = window
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.received)
        self.timer = QTimer(self)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self.poll)
        self.generation = 0
        self.context = None
        self.pending = ohsp.PendingTests()
        self.usb = window.store.preference('spectrum_transport', 'usb') != 'ohsp'
        self.usb_port = window.store.preference('spectrum_usb_port', '')
        self.stop_usb = None
        self._database = window.store.preference('ohsp_path')
        self.csv_directory = window.store.preference('ohsp_csv_directory', '')
        self.auto = bool(window.store.preference('ohsp_auto', True))
        self.capture = button(self.capture_label(), self.toggle)
        self.trigger = button('启动单测', self.start_test)
        self.trigger.hide()
        self.status = label('', role='muted')
        self.status.setWordWrap(True)
        options = button('采集设置')
        menu = QMenu(options)
        self.menu = menu
        self.modes = QActionGroup(menu)
        for enabled, text in ((True, 'USB 光谱仪直采'), (False, 'OHSP 软件回读（备用）')):
            action = menu.addAction(text)
            self.modes.addAction(action)
            action.setCheckable(True)
            action.setChecked(enabled == self.usb)
            action.triggered.connect(lambda checked, mode=enabled: self.set_mode(mode))
        self.port_action = menu.addAction('选择光谱仪 USB 端口…', self.choose_port)
        menu.addSeparator()
        option = menu.addAction('分组下发档位后自动采集或等候')
        option.setCheckable(True)
        option.setChecked(self.auto)
        option.toggled.connect(self.set_auto)
        self.profile_action = menu.addAction('选择 OHSP 的 profiles 目录…', self.choose_profiles)
        self.detect_action = menu.addAction('用一次单测查找回读库…', self.detect_database)
        self.file_action = menu.addAction('选择 OHSP 数据库文件…', self.choose)
        menu.aboutToShow.connect(self.update_database_actions)
        menu.addSeparator()
        menu.addAction('设置 CSV 保存目录…', self.choose_csv_directory)
        self.reset_directory = menu.addAction('恢复默认保存目录', lambda: self.set_csv_directory(''))
        self.reset_directory.setEnabled(bool(self.csv_directory))
        options.setMenu(menu)
        if compact:
            col = QVBoxLayout(self)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(4)
            btn_row = QHBoxLayout()
            btn_row.setContentsMargins(0, 0, 0, 0)
            btn_row.setSpacing(6)
            btn_row.addWidget(self.capture, 1)
            btn_row.addWidget(self.trigger)
            col.addLayout(btn_row)
            col.addWidget(self.status)
            options.hide()
            col.addWidget(options)
        else:
            row = QHBoxLayout(self)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(self.capture)
            row.addWidget(self.trigger)
            row.addWidget(self.status, 1)
            row.addWidget(options)

    def capture_label(self):
        return 'USB 单测采集' if self.usb else '接收 OHSP 实测'

    def capture_source(self):
        return (None, self.usb_port) if self.usb else (self.database_for_capture(), None)

    def set_mode(self, usb):
        self.window.store.set_preference('spectrum_transport', 'usb' if usb else 'ohsp')
        self.usb = usb
        self.modes.actions()[0 if usb else 1].setChecked(True)
        self.cancel()
        self.mode_changed.emit()

    def choose_port(self):
        choices = ['自动识别'] + usb_ports()
        idx = choices.index(self.usb_port) if self.usb_port in choices else 0
        value, ok = QInputDialog.getItem(self, '光谱仪 USB 端口', '光谱仪端口', choices, idx, False)
        if ok:
            selected = '' if value == choices[0] else value
            self.window.store.set_preference('spectrum_usb_port', selected)
            self.usb_port = selected

    def csv_folder(self):
        return Path(self.csv_directory) if self.csv_directory else self.window.store.path.parent / 'OHSP实测'

    def acquisition_target(self, sn, device, levels):
        folder = self.csv_folder() / ohsp.archive_component(sn)
        task = self.window.task or {}
        metadata = ohsp.acquisition_metadata(sn, device, levels)
        if task.get('chassis') is not None and device == task['device']:
            if sn != device:
                raise ValueError(f'当前光源为 {sn}，本轮光源为 {device}，请核对连接。')
            chassis = task['chassis']
            if chassis:
                folder /= ohsp.archive_component(chassis)
                metadata.append(('机箱编号', chassis))
        else:
            folder /= ohsp.archive_component(device)
        return folder, metadata

    def choose_csv_directory(self):
        folder = self.csv_folder()
        initial = folder if folder.is_dir() else self.window.store.path.parent
        selected = QFileDialog.getExistingDirectory(self, '选择实测 CSV 保存目录', str(initial))
        if selected:
            self.set_csv_directory(selected)

    def set_csv_directory(self, selected):
        try:
            if selected:
                with NamedTemporaryFile(dir=selected, prefix='.ohsp-', suffix='.tmp'):
                    pass
            self.window.store.set_preference('ohsp_csv_directory', selected)
        except (OSError, sqlite3.Error) as exc:
            self.status.setText(f'保存目录设置失败：{exc}')
            self.window.notify(self.status.text())
            return
        self.csv_directory = selected
        self.reset_directory.setEnabled(bool(selected))
        self.status.setText(f'CSV 保存目录：{self.csv_folder()}')
        self.window.notify(self.status.text())

    def set_auto(self, enabled):
        self.auto = enabled
        self.window.store.set_preference('ohsp_auto', enabled)

    @property
    def path(self):
        if self._database:
            return Path(self._database)
        matches = ohsp.profile_databases(ohsp.DEFAULT_DB.parent)
        return matches[0] if len(matches) == 1 else ohsp.DEFAULT_DB

    @path.setter
    def path(self, path):
        self._database = str(path)

    def database_for_capture(self):
        if self._database:
            return Path(self._database)
        matches = ohsp.profile_databases(ohsp.DEFAULT_DB.parent)
        if len(matches) > 1:
            raise ValueError('检测到两个 OHSP 临时库。请先在采集设置点“用一次单测查找回读库”。')
        return matches[0] if matches else ohsp.DEFAULT_DB

    def update_database_actions(self):
        light = self.window._tools.get('光源控制')
        idle = self.context is None and not self.runner.workers and not (light and light.runner.workers) and not self.window.runner.workers
        self.modes.setEnabled(idle)
        self.port_action.setEnabled(idle and self.usb)
        for action in (self.profile_action, self.detect_action, self.file_action):
            action.setEnabled(idle and not self.usb)

    def detect_database(self):
        folder = QFileDialog.getExistingDirectory(self, '选择本机 OHSP 的 profiles 目录', str(self.path.parent))
        if not folder:
            return
        def baseline_ready(before):
            started = datetime.now()
            choice = QMessageBox.question(self, '查找 OHSP 回读库',
                '现在请在 OHSP 手动单测一次，保持窗口打开。测量完成后点“确定”。',
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if choice == QMessageBox.StandardButton.Ok:
                self.window._run('检查单测结果', lambda: ohsp.changed_databases(
                    before, ohsp.readback_snapshot(folder), started), finished)
        def finished(paths):
            if len(paths) == 1:
                self.set_database(paths[0])
            else:
                msg = ('多个库同时更新，请在“选择 OHSP 数据库文件”核对实际使用的文件。\n' +
                       '\n'.join(map(str, paths)) if paths else
                       '所选目录及对应 VirtualStore 中没有可确认的新谱。请核对仪器时间，或导出本次实测 CSV 后导入。')
                QMessageBox.information(self, 'OHSP 回读检查', msg)
        self.window._run('读取单测前状态', lambda: ohsp.readback_snapshot(folder), baseline_ready)

    def choose_profiles(self):
        folder = QFileDialog.getExistingDirectory(self, '选择 OHSP 安装目录或 profiles 目录', str(self.path.parent))
        if not folder:
            return
        matches = ohsp.profile_databases(folder)
        if len(matches) == 1:
            self.set_database(matches[0])
        else:
            msg = ('安装目录和 VirtualStore 同时有临时库，请选择本次单测实际更新的文件。' if matches else
                   '未找到 HPCS_tmp.db。请在采集设置点“用一次单测查找回读库”。')
            self.status.setText(msg)
            self.window.notify(msg)

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择 OHSP 单测实际更新的数据库',
                                              str(self.path.parent), 'OHSP 数据库 (*.db)')
        if path:
            self.set_database(Path(path))

    def set_database(self, path):
        try:
            ohsp.latest(path)  # Empty tables are valid. Reading never creates a DB.
            self.window.store.set_preference('ohsp_path', str(path))
        except (OSError, sqlite3.Error) as exc:
            message = f'无法使用 {path}，请选择包含 OHSP 测量表的数据库。{exc}'
        else:
            self.cancel()
            self.path = path
            message = f'OHSP 回读文件：{path}'
        self.status.setText(message)
        self.window.notify(message)

    def cancel(self):
        if self.stop_usb is not None:
            self.stop_usb.set()
            self.stop_usb = None
        self.timer.stop()
        self.context = None
        self.generation += 1
        self.capture.setText(self.capture_label())
        self.trigger.hide()
        self.status.clear()

    def toggle(self):
        if self.context is not None:
            self.cancel()
        else:
            self.arm()

    def available(self):
        w = self.window
        light = w._tools.get('光源控制')
        return (not hasattr(light, 'form') and (not light or not light.runner.workers) and
                w.group is not None and w.batch and not w._transition and w.tabs.currentIndex() == 0
                and w.production.currentWidget() is w.tuning and w.tuning.isEnabled()
                and w.levels.isEnabled() and not w.levels.invalid_reason()
                and not w.runner.busy('保存实测'))

    def arm(self, sn=''):
        self.cancel()
        if not self.available():
            self.status.setText('请先选组并填好五路实际档位。')
            return
        light = self.window._tools.get('光源控制')
        context = self.window.context_key()
        sn = sn or getattr(light, 'sn', '')
        device = self.window.task['device']
        if not sn and self.window.task.get('chassis') is not None:
            sn = device
        if not sn:
            sn, ok = QInputDialog.getText(self, '本次实测归档', '光源 SN（见光源铭牌）')
            if not ok or not sn.strip():
                self.status.setText('采集未启动，请填写光源 SN 或连接光源读取。')
                return
            if self.window.context_key() != context or not self.available():
                self.status.setText('设备或档位已改变，请重新开始采集。')
                return
        sn = sn.strip().upper()
        if len(sn) == 12 and sn.isascii() and sn.isdigit():
            sn = 'SN' + sn
        try:
            self.database, port = self.capture_source()
            self.folder, self.metadata = self.acquisition_target(sn, device, self.window.levels.values())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.window.file.set_value('', '')
        self.context = self.window.context_key()
        if self.usb:
            stop = self.stop_usb = Event()
            def read_usb():
                with open_instrument(port, stop) as instrument:
                    return instrument.measure()
            self.capture.setText('取消采集')
            self.status.setText('正在通过 USB 采集本次实测…')
            self.runner.submit(str(self.generation), read_usb)
            return
        self.base_ready = False
        self.baseline = None
        self.started = datetime.now()
        self.deadline = monotonic() + 120
        self.capture.setText('取消等候')
        self.status.setText('正在读取测量起点…')
        self.timer.start()
        self.poll()

    def start_test(self):
        if not self.base_ready or self.context != self.window.context_key() or not self.available():
            self.cancel()
            return
        try:
            from production_ohsp_menu import start_single_test
            baseline = ohsp.latest(self.database)
            started = datetime.now()
            start_single_test(self.database)
            self.generation += 1  # Ignore a poll queued before the button was pressed.
            self.deadline = monotonic() + 120
            self.baseline, self.started = baseline, started
            self.pending.started(self.database, self.baseline, self.started)
            self.trigger.hide()
            self.status.setText('已请求 OHSP 单测，正在等候新谱…')
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.status.setText(str(exc))

    def poll(self):
        if self.context != self.window.context_key() or not self.available():
            self.cancel()
        elif monotonic() > self.deadline:
            self.cancel()
            self.status.setText(ohsp.readback_timeout(self.database))
        elif not self.runner.workers:
            path = self.database
            def read():
                try:
                    return ohsp.latest(path)
                except sqlite3.OperationalError as exc:
                    if getattr(exc, 'sqlite_errorcode', None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        return False
                    raise
            self.runner.submit(str(self.generation), read)

    def received(self, key, row, error):
        if key != str(self.generation) or self.context is None:
            return
        if self.context != self.window.context_key() or not self.available():
            self.cancel()
            return
        try:
            if error:
                if self.usb:
                    raise ValueError(str(error))
                raise ValueError(f'无法读取 {self.database}，请在“采集设置”选择 OHSP 临时库。{error}')
            if not self.usb:
                if row is False:
                    return
                if not self.pending.settled(self.database, row):
                    if not self.base_ready:
                        self.status.setText('正在排除上次单测。若已中止，请在 OHSP 手动单测一次。')
                    return
                if not self.base_ready:
                    self.baseline = row
                    self.base_ready = True
                    self.trigger.show()
                    self.status.setText('已就绪，可启动单测或在 OHSP 测试。')
                    return
                if not ohsp.fresh(row, self.baseline, self.started):
                    return
            w = self.window
            path = ohsp.export_csv(row, self.folder, display_number(w.batch, w.group), metadata=self.metadata)
            self.cancel()
            w.file.set_value(path, '')
            self.status.setText(f'收到 {row["TestTime"]} 实测')
            w.save_measurement()
        except (OSError, ValueError, TypeError) as exc:
            self.cancel()
            self.status.setText(str(exc))
