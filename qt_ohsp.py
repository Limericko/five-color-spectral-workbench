"""One-shot OHSP capture bound to an unchanged production draft."""
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from time import monotonic

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMenu, QWidget, QInputDialog

import production_ohsp as ohsp
from custom_groups import display_number
from qt_components import TaskRunner, button, label


class OhspCapture(QWidget):
    def __init__(self, window):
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
        self.path = Path(window.store.preference('ohsp_path') or ohsp.DEFAULT_DB)
        self.csv_directory = window.store.preference('ohsp_csv_directory', '')
        self.auto = bool(window.store.preference('ohsp_auto', True))
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.capture = button('接收 OHSP 实测', self.toggle)
        row.addWidget(self.capture)
        self.trigger = button('启动单测', self.start_test)
        self.trigger.hide()
        row.addWidget(self.trigger)
        self.status = label('', role='muted')
        self.status.setWordWrap(True)
        row.addWidget(self.status, 1)
        options = button('采集设置')
        menu = QMenu(options)
        self.menu = menu
        option = menu.addAction('下发档位后等候新测量')
        option.setCheckable(True)
        option.setChecked(self.auto)
        option.toggled.connect(self.set_auto)
        menu.addAction('选择 OHSP 临时数据库…', self.choose)
        menu.addSeparator()
        menu.addAction('设置 CSV 保存目录…', self.choose_csv_directory)
        self.reset_directory = menu.addAction('恢复默认保存目录', lambda: self.set_csv_directory(''))
        self.reset_directory.setEnabled(bool(self.csv_directory))
        options.setMenu(menu)
        row.addWidget(options)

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
        selected = QFileDialog.getExistingDirectory(self, '选择 OHSP 实测 CSV 保存目录', str(initial))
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

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择 OHSP 的 profiles/HPCS_tmp.db',
                                              str(self.path.parent), 'OHSP 临时库 (HPCS_tmp.db)')
        if path:
            self.cancel()
            self.path = Path(path)
            self.window.store.set_preference('ohsp_path', path)
            self.status.setText('已选 ' + self.path.name)

    def cancel(self):
        self.timer.stop()
        self.context = None
        self.generation += 1
        self.capture.setText('接收 OHSP 实测')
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
            self.folder, self.metadata = self.acquisition_target(sn, device, self.window.levels.values())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.window.file.set_value('', '')
        self.context = self.window.context_key()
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
            baseline = ohsp.latest(self.path)
            started = datetime.now()
            start_single_test(self.path)
            self.generation += 1  # Ignore a poll queued before the button was pressed.
            self.deadline = monotonic() + 120
            self.baseline, self.started = baseline, started
            self.pending.started(self.path, self.baseline, self.started)
            self.trigger.hide()
            self.status.setText('已请求 OHSP 单测，正在等候新谱…')
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.status.setText(str(exc))

    def poll(self):
        if self.context != self.window.context_key() or not self.available():
            self.cancel()
        elif monotonic() > self.deadline:
            self.cancel()
            self.status.setText('两分钟内未读到新测量。请检查 OHSP 测试时间和临时库，也可选择实测 CSV。')
        elif not self.runner.workers:
            path = self.path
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
                raise ValueError(f'无法读取 {self.path.name}，请在“采集设置”选择 OHSP 临时库。{error}')
            if row is False:
                return
            if not self.pending.settled(self.path, row):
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
