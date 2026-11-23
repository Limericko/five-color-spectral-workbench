"""One-shot OHSP capture bound to an unchanged production draft."""
from datetime import datetime
from pathlib import Path
import sqlite3
from time import monotonic

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMenu, QWidget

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
        self.path = Path(window.store.preference('ohsp_path') or ohsp.DEFAULT_DB)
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
        option = menu.addAction('下发档位后等候新测量')
        option.setCheckable(True)
        option.setChecked(self.auto)
        option.toggled.connect(self.set_auto)
        menu.addAction('选择 OHSP 临时数据库…', self.choose)
        options.setMenu(menu)
        row.addWidget(options)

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
        return (w.group is not None and w.batch and not w._transition and w.tabs.currentIndex() == 0
                and w.production.currentWidget() is w.tuning and w.tuning.isEnabled()
                and w.levels.isEnabled() and not w.levels.invalid_reason()
                and not w.runner.busy('保存实测'))

    def arm(self):
        self.cancel()
        if not self.available():
            self.status.setText('请先选组并填好五路实际档位。')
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
            start_single_test(self.path)
            self.trigger.hide()
            self.status.setText('已请求 OHSP 单测，正在等候新谱…')
        except (ValueError, OSError) as exc:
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
            if not self.base_ready:
                self.baseline = row
                self.base_ready = True
                self.trigger.show()
                self.status.setText('已就绪，可启动单测或在 OHSP 测试。')
                return
            if not ohsp.fresh(row, self.baseline, self.started):
                return
            w = self.window
            dest = w.store.path.parent / 'OHSP实测' / str(w.task['id'])
            path = ohsp.export_csv(row, dest, display_number(w.batch, w.group))
            self.cancel()
            w.file.set_value(path, '')
            self.status.setText(f'收到 {row["TestTime"]} 实测')
            w.save_measurement()
        except (OSError, ValueError, TypeError) as exc:
            self.cancel()
            self.status.setText(str(exc))
