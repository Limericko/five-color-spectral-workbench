"""History browser and template controls; parent application owns commands."""
from PySide6.QtCore import Signal, QTimer
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QCheckBox
from qt_components import label, button, ComboBox as QComboBox
from qt_models import SummaryModel, table


class HistoryPage(QWidget):
    open_task = Signal(str)
    rework = Signal(str)
    import_requested = Signal()
    backup_requested = Signal()
    restore_requested = Signal()
    recovery_requested = Signal()
    reports_requested = Signal(str)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store, self.offset = store, 0
        layout = QVBoxLayout(self)
        heading = QHBoxLayout()
        heading.addWidget(label('历史记录', role='title'), 1)
        heading.addWidget(button('导入旧记录…', self.import_requested.emit))
        heading.addWidget(button('备份记录库…', self.backup_requested.emit))
        heading.addWidget(button('恢复备份…', self.restore_requested.emit))
        layout.addLayout(heading)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('设备 / 产品 / 工单 / 日期')
        self.status = QComboBox()
        self.status.addItems(['全部状态', '准备中', '调测中', '已完成'])
        filters.addWidget(self.search, 1)
        filters.addWidget(self.status)
        filters.addWidget(button('刷新', self.refresh))
        filters.addWidget(button('导入的准备草稿…', self.recovery_requested.emit))
        layout.addLayout(filters)
        self.model = SummaryModel((
            ('device', '设备'), ('run_number', '轮次'), ('product', '产品'),
            ('work_order', '工单'), ('updated_at', '更新时间'), ('status', '记录状态')))
        self.table = table(self.model)
        self.table.doubleClicked.connect(lambda _: self.open_selected())
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.summary = label('', role='muted')
        actions.addWidget(self.summary, 1)
        self.previous_page = button('上一页', lambda: self.page(-1))
        self.next_page = button('下一页', lambda: self.page(1))
        actions.addWidget(self.previous_page)
        actions.addWidget(self.next_page)
        actions.addWidget(button('报告记录…', lambda: self.emit_selected(self.reports_requested)))
        actions.addWidget(button('建立返工轮次', lambda: self.emit_selected(self.rework)))
        actions.addWidget(button('打开 / 继续调测', self.open_selected, primary=True))
        layout.addLayout(actions)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(250)
        self.debounce.timeout.connect(self.new_search)
        self.search.textChanged.connect(lambda: self.debounce.start())
        self.status.currentIndexChanged.connect(self.new_search)

    def selected(self):
        index = self.table.currentIndex()
        return self.model.rows[index.row()]['id'] if index.isValid() else None

    def emit_selected(self, signal):
        identity = self.selected()
        if identity:
            signal.emit(identity)
        else:
            self.summary.setText('请先选择一台设备。')

    def open_selected(self):
        self.emit_selected(self.open_task)

    def new_search(self):
        self.offset = 0
        self.refresh()

    def page(self, direction):
        if direction > 0 and not self.next_page.isEnabled():
            return
        self.offset = max(0, self.offset + direction * 50)
        self.refresh()

    def refresh(self):
        rows = self.store.list_tasks(self.search.text().strip(),
                                     '' if self.status.currentIndex() == 0 else self.status.currentText(),
                                     limit=51, offset=self.offset)
        self.previous_page.setEnabled(self.offset > 0)
        self.next_page.setEnabled(len(rows) > 50)
        rows = rows[:50]
        self.model.replace(rows)
        self.summary.setText(f'第 {self.offset // 50 + 1} 页 · {len(rows)} 条' if rows else '没有匹配的记录')


class EngineeringPage(QWidget):
    save_template = Signal()
    publish_template = Signal(str)
    calibration_requested = Signal()
    analysis_requested = Signal()
    batch_compare_requested = Signal()
    green_tuning_requested = Signal()
    export_requested = Signal()

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(label('模板与工程', role='title'), 1)
        self.reduced_motion = QCheckBox('减少动效')
        self.reduced_motion.setChecked(bool(store.preference('reduced_motion', False)))
        self.reduced_motion.toggled.connect(lambda value: store.set_preference('reduced_motion', value))
        row.addWidget(self.reduced_motion)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(button('单组分析…', self.analysis_requested.emit))
        row.addWidget(button('多批次光谱对比…', self.batch_compare_requested.emit))
        row.addWidget(button('逐组调绿峰…', self.green_tuning_requested.emit))
        row.addWidget(button('本台标定谱…', self.calibration_requested.emit))
        row.addWidget(button('导出建议与记录…', self.export_requested.emit))
        layout.addLayout(row)
        layout.addWidget(label('模板仅保存标准、组配置与比较口径。每台设备独立标定。', role='muted'))
        self.model = SummaryModel((('name', '模板名称'), ('version', '版本'),
                                   ('state', '状态'), ('created_at', '建立时间')))
        self.table = table(self.model)
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.message = label('已发布版本用于新设备；进行中的任务保持原版本。', role='muted')
        actions.addWidget(self.message, 1)
        actions.addWidget(button('由当前任务保存草稿…', self.save_template.emit))
        actions.addWidget(button('发布选中草稿', self.publish, primary=True))
        layout.addLayout(actions)

    def refresh(self):
        self.model.replace(self.store.templates(published_only=False))

    def publish(self):
        index = self.table.currentIndex()
        if index.isValid():
            row = self.model.rows[index.row()]
            if row['state'] == '草稿':
                self.publish_template.emit(row['id'])
            else:
                self.message.setText('该版本已发布；修改请保存新草稿。')
