"""Device preparation and versioned template editing forms."""
from PySide6.QtCore import QSignalBlocker, Signal, Qt
from serial.tools.list_ports import comports
from production_usb import instrument_port
import sqlite3
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFormLayout, QGroupBox,
    QLineEdit, QCheckBox, QSpinBox, QDoubleSpinBox, QScrollArea,
    QDialog, QDialogButtonBox, QPlainTextEdit,
)
from calibration_groups import DISPLAY_CHANNELS
from qt_components import FileInput, LevelInputs, TaskRunner, ChannelLabel, label, button, card, ComboBox as QComboBox
from production_light import probe_light_sn, read_light_sn
import group_optimization as opt
import group_transfer as gt


class NewTaskDialog(QDialog):
    def __init__(self, templates, previous=None, parent=None):
        super().__init__(parent)
        self.workbench = parent
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.read_finished)
        self.pending_close = False
        self.reader = None
        self.setWindowTitle('开始一台')
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.addWidget(label('光源与机箱', role='title'))
        form = QFormLayout()
        self.ports = QComboBox()
        self.ports.setPlaceholderText('选择光源串口')
        port_row = QHBoxLayout()
        port_row.addWidget(self.ports, 1)
        self.refresh = button('刷新串口', self.refresh_ports)
        port_row.addWidget(self.refresh)
        form.addRow('光源串口', port_row)
        self.fields = {}
        for key, text in (('device', '光源编号（SN）'), ('chassis', '机箱编号'),
                          ('work_order', '工单'), ('operator', '操作员')):
            edit = QLineEdit()
            edit.setMaxLength(120)
            if key in ('work_order', 'operator'):
                edit.setText((previous or {}).get(key, ''))
            edit.setPlaceholderText('从光源串口读取' if key == 'device' else '选填')
            if key == 'device':
                edit.setReadOnly(True)
                sn_row = QHBoxLayout()
                sn_row.addWidget(edit, 1)
                self.retry = button('重新读取', self.read_number)
                sn_row.addWidget(self.retry)
                form.addRow(text, sn_row)
            else:
                form.addRow(text, edit)
            self.fields[key] = edit
        self.template = QComboBox()
        self.template.addItem('从本台准备建立', None)
        for item in templates:
            self.template.addItem(f'{item["name"]} · v{item["version"]}', item['id'])
        previous_template = (previous or {}).get('template_id')
        if previous_template:
            index = self.template.findData(previous_template)
            if index >= 0:
                self.template.setCurrentIndex(index)
        form.addRow('产品模板', self.template)
        layout.addLayout(form)
        layout.addWidget(label('下一步：读取本台五路标定与匹配基准。', role='muted'))
        self.error = label('', role='error')
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        self.start = button('开始', self.submit, primary=True)
        buttons.addButton(self.start, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(buttons)
        self.ports.currentIndexChanged.connect(self.read_number)
        self.refresh_ports()

    def refresh_ports(self):
        light = self.workbench._tools.get('光源控制')
        connected = getattr(getattr(light, 'port', None), 'port', '')
        selected = connected or self.ports.currentData() or self.workbench.store.preference('light_port', '')
        with QSignalBlocker(self.ports):
            self.ports.clear()
            for port in sorted(comports()):
                if instrument_port(port):
                    continue
                self.ports.addItem(f'{port.device} · {port.description}', port.device)
            if connected and self.ports.findData(connected) < 0:
                self.ports.addItem(connected, connected)
            self.ports.setCurrentIndex(self.ports.findData(selected))
        self.read_number()

    def read_number(self):
        self.fields['device'].clear()
        self.start.setEnabled(False)
        name = self.ports.currentData()
        self.retry.setEnabled(bool(name))
        if not name:
            self.error.setText('选择光源使用的串口后自动读号。' if self.ports.count() else
                               '未找到串口，请连接光源后刷新。')
            return
        light = self.workbench._tools.get('光源控制')
        shared = getattr(light, 'port', None)
        self.reader = self.runner
        if shared and shared.port == name:
            if light.runner.workers or light.retired:
                self.error.setText('光源正在使用，请稍后重新读取。')
                return
            self.reader = light.runner
            self.reader.completed.connect(self.read_finished)
            self.reader.submit('读取建档编号', lambda: read_light_sn(shared))
            light.sync()
        else:
            self.runner.submit('读取建档编号', lambda: probe_light_sn(name))
        self.ports.setEnabled(False)
        self.retry.setEnabled(False)
        self.refresh.setEnabled(False)
        self.error.setText(f'正在从 {name} 读取光源编号…')

    def read_finished(self, action, number, error):
        if action != '读取建档编号':
            return
        if self.reader is not self.runner:
            self.reader.completed.disconnect(self.read_finished)
        self.reader = None
        if self.pending_close:
            self.reject()
            return
        self.ports.setEnabled(True)
        self.refresh.setEnabled(True)
        self.retry.setEnabled(True)
        if error:
            self.error.setText(f'读号失败，请核对串口后重试。{error}')
            return
        self.fields['device'].setText(number)
        self.start.setEnabled(True)
        self.error.clear()
        try:
            self.workbench.store.set_preference('light_port', self.ports.currentData())
        except (sqlite3.Error, OSError):
            self.error.setText('已读到编号，本次串口选择未能保存。')
        self.fields['chassis'].setFocus()

    def done(self, result):
        if self.runner.workers:
            self.pending_close = True
            self.setEnabled(False)
            return
        super().done(result)

    def submit(self):
        if self.start.isEnabled() and self.fields['device'].text():
            self.accept()

    def values(self):
        return {key: edit.text().strip() for key, edit in self.fields.items()}, self.template.currentData()


class PreparationForm(QWidget):
    generate = Signal(dict)
    changed = Signal()
    capture_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loading = False
        self._template_locked = False
        self._standard = None
        self._layout = ()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        self.scroll = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName('scrollContent')
        layout = QVBoxLayout(content)
        layout.setContentsMargins(6, 4, 6, 4)
        self.heading = label('本台准备', role='title')
        layout.addWidget(self.heading)
        standard_box = QGroupBox('1  标准谱形')
        standard_layout = QVBoxLayout(standard_box)
        self.standard_info = label('', role='muted')
        self.standard_file = FileInput()
        row = QFormLayout()
        self.anchor_group = QSpinBox()
        self.anchor_group.setRange(1, 11)
        self.anchor_group.setValue(gt.ANCHOR_GROUP)
        self.anchor_group.setAccessibleName('标准谱所属组')
        row.addRow('标准谱所属组', self.anchor_group)
        standard_layout.addLayout(row)
        standard_layout.addWidget(self.standard_info)
        standard_layout.addWidget(self.standard_file)
        layout.addWidget(standard_box)

        calibration_box = QGroupBox('2  本台五路标定')
        grid = QGridLayout(calibration_box)
        grid.setVerticalSpacing(4)
        grid.addWidget(label('通道'), 0, 0)
        grid.addWidget(label('实测文件'), 0, 1)
        grid.addWidget(label('逐列实际 PWM（有 PWM 表头可留空）'), 0, 2)
        self.calibration = {}
        self.calibration_buttons = {}
        for row, (key, alias, color, _) in enumerate(DISPLAY_CHANNELS, 1):
            file = FileInput(column=False)
            mapping = QLineEdit()
            file.path.setAccessibleName(f'{alias} {color}标定文件')
            mapping.setAccessibleName(f'{alias} {color}逐列实际 PWM')
            mapping.setPlaceholderText('例如 173,500,718,…')
            channel_label = ChannelLabel(key, f'{alias} {color}')
            grid.addWidget(channel_label, row, 0)
            grid.addWidget(file, row, 1)
            grid.addWidget(mapping, row, 2)
            self.calibration[key] = file, mapping
            capture = button('下发采集…', lambda checked=False, k=key: self.capture_requested.emit(k))
            self.calibration_buttons[key] = capture
            grid.addWidget(capture, row, 3)
            file.changed.connect(self.notify)
            mapping.textChanged.connect(self.notify)
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(2, 2)
        fill = button('按原十一组顺序填写映射', self.fill_mapping)
        fill.setToolTip('仅在CSV的11列确实对应原十一组顺序时使用。')
        grid.addWidget(fill, 6, 1)
        layout.addWidget(calibration_box)

        anchor_box = QGroupBox('3  本台匹配基准')
        anchor_layout = QVBoxLayout(anchor_box)
        self.anchor_file = FileInput()
        anchor_layout.addWidget(self.anchor_file)
        self.levels = LevelInputs(show_suggestions=False)
        anchor_layout.addWidget(self.levels)
        anchor_layout.addWidget(button('下发基准档位并采集…', lambda: self.capture_requested.emit('anchor')))
        self.confirm = QCheckBox('已核对：这是本台光源匹配标准时的实测与实际档位')
        anchor_layout.addWidget(self.confirm)
        layout.addWidget(anchor_box)

        strategy = QFormLayout()
        self.method = QComboBox()
        for method in opt.METHODS:
            self.method.addItem('可调橙光 · 五路联调' if method == opt.OPTIMIZED else method, method)
        strategy.addRow('建议档位算法', self.method)
        layout.addLayout(strategy)
        advanced = QGroupBox('工程参数')
        advanced.setCheckable(True)
        advanced.setChecked(False)
        options = QWidget()
        form = QFormLayout(options)
        self.mode = QComboBox()
        self.mode.addItems(gt.MATCH_MODES)
        self.point = QSpinBox()
        self.point.setRange(1, 100000)
        self.point.setValue(299)
        self.allow_low = QCheckBox('允许低于实测下限的估算')
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(.01, 100)
        self.threshold.setValue(90)
        self.targets = QLineEdit(opt.DEFAULT_TARGETS)
        for text, field in (('比较口径', self.mode), ('原始对齐点号', self.point),
                            ('预测参考线 %', self.threshold), ('相对输出目标（五路联调）', self.targets),
                            ('估算', self.allow_low)):
            form.addRow(text, field)
        form.addRow(label('预测参考线不作为合格判定。', role='muted'))
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.addWidget(options)
        options.setVisible(False)
        advanced.toggled.connect(options.setVisible)
        layout.addWidget(advanced)
        layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        bottom_bar = card('footerBar')
        bottom = QHBoxLayout(bottom_bar)
        bottom.setContentsMargins(12, 8, 12, 8)
        self.status = label('填写本台准备资料。', role='muted')
        self.status.setWordWrap(True)
        self.start = button('读取标定并生成建议', self.request_generate, primary=True)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.start)
        outer.addWidget(bottom_bar)
        for file in (self.standard_file, self.anchor_file):
            file.changed.connect(self.notify)
        self.levels.changed.connect(self.notify)
        self.confirm.toggled.connect(self.notify)
        for widget in (self.mode, self.method):
            widget.currentTextChanged.connect(self.refresh_options)
            widget.currentTextChanged.connect(self.notify)
        for widget in (self.point, self.threshold):
            widget.valueChanged.connect(self.notify)
        self.allow_low.toggled.connect(self.notify)
        self.targets.textChanged.connect(self.notify)
        self.anchor_group.valueChanged.connect(self.change_anchor_group)
        self.refresh_options()

    def change_anchor_group(self, number):
        if self._loading:
            return
        self.confirm.setChecked(False)
        self.confirm.setText(f'已核对本台匹配第{number}组标准时的实测光谱与实际档位')
        try:
            targets = opt.rebase_targets(self.targets.text(), number)
        except ValueError:
            self.status.setText(f'请检查相对输出目标，第{number}组应为1。')
        else:
            self.targets.setText(targets)
        self.notify()

    def refresh_options(self):
        method = self.method.currentData()
        legacy = method == opt.LEGACY
        if not legacy:
            with QSignalBlocker(self.mode):
                self.mode.setCurrentText(gt.MATLAB_MODE)
            self.mode.setToolTip(gt.MATLAB_MODE)
        editable = not self._template_locked
        self.anchor_group.setEnabled(editable)
        self.method.setEnabled(editable)
        self.mode.setEnabled(editable and legacy)
        self.point.setEnabled(editable and self.mode.currentText() == gt.MATLAB_MODE)
        self.threshold.setEnabled(editable and not legacy)
        self.allow_low.setEnabled(editable and not legacy)
        self.targets.setEnabled(editable and method == opt.OPTIMIZED)

    def notify(self, *_):
        if not self._loading:
            self.changed.emit()

    def fill_mapping(self):
        from calibration_groups import column_mapping
        for key, (_, mapping) in self.calibration.items():
            mapping.setText(','.join(map(str, column_mapping(key))))

    def values(self):
        return dict(standard=self.standard_file.value(), anchor=self.anchor_file.value(),
                    calibration={key: (file.path.text().strip(), mapping.text().strip())
                                 for key, (file, mapping) in self.calibration.items()},
                    actual=self.levels.values(), confirmed=self.confirm.isChecked(),
                    settings=dict(anchor_group=self.anchor_group.value(), mode=self.mode.currentText(), method=self.method.currentData(),
                                  alignment_sample=self.point.value(), allow_low=self.allow_low.isChecked(),
                                  minimum_overlap=self.threshold.value(), targets=self.targets.text().strip()))

    def load(self, values=None, template=None):
        values = values or {}
        self._loading = True
        try:
            self.standard_file.set_value(*values.get('standard', ('', '')))
            self.anchor_file.set_value(*values.get('anchor', ('', '')))
            self._standard = template.get('standard') if template else None
            self._layout = template.get('layout', ()) if template else ()
            self.standard_info.setText(
                '使用已发布模板中的标准快照' if template else '各组共用这条标准谱形。')
            self.standard_file.setVisible(not bool(template))
            settings = (template or {}).get('settings', values.get('settings', {}))
            self.anchor_group.setValue(settings.get('anchor_group', gt.ANCHOR_GROUP))
            for key, (file, mapping) in self.calibration.items():
                path, levels = values.get('calibration', {}).get(key, ('', ''))
                file.set_value(path)
                mapping.setText(levels)
            self.levels.set_values(values.get('actual', ()))
            self.confirm.setText(f'已核对本台匹配第{self.anchor_group.value()}组标准时的实测光谱与实际档位')
            self.confirm.setChecked(False)  # Every preparation must be explicitly checked.
            self._template_locked = bool(template)
            self.method.setCurrentIndex(self.method.findData(settings.get('method', opt.FIXED_A)))
            self.mode.setCurrentText(settings.get('mode', gt.MATLAB_MODE))
            self.point.setValue(int(settings.get('alignment_sample', 299)))
            self.allow_low.setChecked(bool(settings.get('allow_low', False)))
            self.threshold.setValue(float(settings.get('minimum_overlap', 90)))
            self.targets.setText(settings.get('targets', opt.rebase_targets(opt.DEFAULT_TARGETS, self.anchor_group.value())))
            self.refresh_options()
        finally:
            self._loading = False

    def request_generate(self):
        reason = self.levels.invalid_reason()
        if reason:
            self.status.setText(reason)
            target = next(edit for edit in self.levels.findChildren(QLineEdit)
                          if not edit.hasAcceptableInput())
            target.setFocus()
            self.scroll.ensureWidgetVisible(target)
            return
        if not self.confirm.isChecked():
            self.status.setText('请先核对并勾选本台匹配基准。')
            self.confirm.setFocus()
            self.scroll.ensureWidgetVisible(self.confirm)
            return
        self.generate.emit(self.values())


class RevisitPreparation(QDialog):
    def __init__(self, values, template, generate, parent):
        super().__init__(parent)
        from qt_components import TaskRunner, fit_window
        self.setWindowTitle('本台准备')
        fit_window(self, 900, 730)
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self.finished_work)
        self.new_task = None
        layout = QVBoxLayout(self)
        self.form = PreparationForm()
        self.form.load(values, template)
        self.form.start.setText('生成新轮次建议')
        self.form.status.setText('重新生成将建立同一设备的新轮次，原轮次的实测和草稿会保留。')
        layout.addWidget(self.form)
        self.back = button('回到当前组', self.reject)
        layout.addWidget(self.back)
        def start(inputs):
            self.form.setEnabled(False)
            self.back.setEnabled(False)
            self.form.status.setText('正在生成建议…')
            self.runner.submit('生成建议', lambda: generate(inputs))
        self.form.generate.connect(start)

    def finished_work(self, key, task, error):
        if error:
            self.form.setEnabled(True)
            self.back.setEnabled(True)
            self.form.status.setText(str(error))
        else:
            self.new_task = task
            self.accept()

    def reject(self):
        if not self.runner.workers:
            super().reject()


class AddGroupsDialog(QDialog):
    def __init__(self, count, parent=None):
        super().__init__(parent)
        self.setWindowTitle('组配置')
        self.count = count
        layout = QVBoxLayout(self)
        layout.addWidget(label(f'当前 {count} 组', role='title'))
        form = QFormLayout()
        self.position = QComboBox()
        self.position.addItem('第一组前', 'before')
        self.position.addItem('最后一组后', 'after')
        self.predict = QComboBox()
        self.predict.addItem('固定 A，预测其他四路', True)
        self.predict.addItem('空组，手动调测', False)
        self.values = QLineEdit()
        self.values.setPlaceholderText('固定 A 档位，用逗号分隔')
        self.predict.currentIndexChanged.connect(lambda: self.values.setPlaceholderText(
            '固定 A 档位，用逗号分隔' if self.predict.currentData() else '新增组数'))
        form.addRow('位置', self.position)
        form.addRow('方式', self.predict)
        form.addRow('数值', self.values)
        layout.addLayout(form)
        self.error = label('', role='error')
        layout.addWidget(self.error)
        row = QHBoxLayout()
        row.addWidget(button('取消', self.reject))
        row.addWidget(button('添加', self.submit, primary=True))
        layout.addLayout(row)

    def submit(self):
        from custom_groups import parse_additions
        try:
            self.parsed = parse_additions(self.values.text(), predict=self.predict.currentData(),
                                          existing_count=self.count)
            self.accept()
        except ValueError as exc:
            self.error.setText(str(exc))
