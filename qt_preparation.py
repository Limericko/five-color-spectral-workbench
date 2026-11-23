"""Device preparation and versioned template editing forms."""
from PySide6.QtCore import QSignalBlocker, Signal, Qt
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFormLayout, QGroupBox,
    QLineEdit, QCheckBox, QSpinBox, QDoubleSpinBox, QScrollArea,
    QDialog, QDialogButtonBox, QPlainTextEdit,
)
from calibration_groups import DISPLAY_CHANNELS
from qt_components import FileInput, LevelInputs, label, button, ComboBox as QComboBox
import group_optimization as opt
import group_transfer as gt


class NewTaskDialog(QDialog):
    def __init__(self, templates, previous=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('开始一台')
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.addWidget(label('设备与模板', role='title'))
        form = QFormLayout()
        self.fields = {}
        for key, text in (('device', '设备编号'), ('product', '产品'),
                          ('work_order', '工单'), ('operator', '操作员')):
            edit = QLineEdit()
            edit.setMaxLength(120)
            if key != 'device':
                edit.setText((previous or {}).get(key, ''))
            edit.setPlaceholderText('必填' if key == 'device' else '选填')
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
        buttons.addButton(button('开始', self.submit, primary=True), QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(buttons)
        self.fields['device'].setFocus()

    def submit(self):
        if not self.fields['device'].text().strip():
            self.error.setText('请填写设备编号。')
            self.fields['device'].setFocus()
        else:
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
        layout = QVBoxLayout(content)
        layout.setContentsMargins(6, 4, 6, 4)
        self.heading = label('本台准备', role='title')
        layout.addWidget(self.heading)
        standard_box = QGroupBox('1  标准谱形')
        standard_layout = QVBoxLayout(standard_box)
        self.standard_info = label('', role='muted')
        self.standard_file = FileInput()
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
            grid.addWidget(label(f'{alias} {color}'), row, 0)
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
        bottom = QHBoxLayout()
        self.status = label('填写本台准备资料。', role='muted')
        self.status.setWordWrap(True)
        self.start = button('读取标定并生成建议', self.request_generate, primary=True)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.start)
        outer.addLayout(bottom)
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
        self.refresh_options()

    def refresh_options(self):
        method = self.method.currentData()
        legacy = method == opt.LEGACY
        if not legacy:
            with QSignalBlocker(self.mode):
                self.mode.setCurrentText(gt.MATLAB_MODE)
            self.mode.setToolTip(gt.MATLAB_MODE)
        editable = not self._template_locked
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
                    settings=dict(mode=self.mode.currentText(), method=self.method.currentData(),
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
                '使用已发布模板中的标准快照' if template else '只有原第3组真实标准，各组共用谱形参考')
            self.standard_file.setVisible(not bool(template))
            settings = (template or {}).get('settings', values.get('settings', {}))
            for key, (file, mapping) in self.calibration.items():
                path, levels = values.get('calibration', {}).get(key, ('', ''))
                file.set_value(path)
                mapping.setText(levels)
            self.levels.set_values(values.get('actual', ()))
            self.confirm.setChecked(False)  # Every preparation must be explicitly checked.
            self._template_locked = bool(template)
            self.method.setCurrentIndex(self.method.findData(settings.get('method', opt.FIXED_A)))
            self.mode.setCurrentText(settings.get('mode', gt.MATLAB_MODE))
            self.point.setValue(int(settings.get('alignment_sample', 299)))
            self.allow_low.setChecked(bool(settings.get('allow_low', False)))
            self.threshold.setValue(float(settings.get('minimum_overlap', 90)))
            self.targets.setText(settings.get('targets', opt.DEFAULT_TARGETS))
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
