"""History browser and template controls; parent application owns commands."""
from PySide6.QtCore import Signal, QTimer
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QCheckBox
from qt_components import label, button, card, WrapLayout, ComboBox as QComboBox
from qt_models import SummaryModel, table


def selected_record(view):
    rows = view.selectionModel().selectedRows()
    return view.model().rows[rows[0].row()] if rows else {}


def reload_records(view, rows):
    identity = selected_record(view).get('id')
    view.model().replace(rows)
    if identity is not None and not selected_record(view):
        for i, row in enumerate(view.model().rows):
            if row['id'] == identity:
                view.selectRow(i)
                break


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
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        heading = QHBoxLayout()
        heading.addWidget(label('历史记录', role='title'), 1)
        heading.addWidget(button('导入旧记录…', self.import_requested.emit))
        heading.addWidget(button('备份记录库…', self.backup_requested.emit))
        heading.addWidget(button('恢复备份…', self.restore_requested.emit))
        layout.addLayout(heading)
        filter_card = card('card')
        filters = QHBoxLayout(filter_card)
        filters.setContentsMargins(10, 8, 10, 8)
        filters.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText('光源编号 / 机箱编号 / 工单 / 日期')
        self.search.setAccessibleName('搜索历史记录')
        self.search.setClearButtonEnabled(True)
        self.status = QComboBox()
        self.status.addItems(['全部状态', '准备中', '调测中', '已完成'])
        filters.addWidget(self.search, 1)
        filters.addWidget(self.status)
        filters.addWidget(button('刷新', self.refresh))
        filters.addWidget(button('导入的准备草稿…', self.recovery_requested.emit))
        layout.addWidget(filter_card)
        self.model = SummaryModel((
            ('device', '光源编号'), ('run_number', '轮次'), ('identifier', '机箱编号 / 旧产品'),
            ('work_order', '工单'), ('updated_at', '更新时间'), ('status', '记录状态')))
        self.table = table(self.model)
        self.table.doubleClicked.connect(lambda _: self.open_selected())
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.summary = label('', role='muted')
        self.summary.setWordWrap(True)
        actions.addWidget(self.summary, 1)
        self.previous_page = button('上一页', lambda: self.page(-1))
        self.next_page = button('下一页', lambda: self.page(1))
        actions.addWidget(self.previous_page)
        actions.addWidget(self.next_page)
        self.record_actions = (
            button('报告记录…', lambda: self.emit_selected(self.reports_requested)),
            button('建立返工轮次', lambda: self.emit_selected(self.rework)),
            button('打开 / 继续调测', self.open_selected, primary=True))
        for action in self.record_actions:
            actions.addWidget(action)
        layout.addLayout(actions)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(250)
        self.debounce.timeout.connect(self.new_search)
        self.search.textChanged.connect(self.search_edited)
        self.status.currentIndexChanged.connect(self.new_search)
        self.table.selectionModel().selectionChanged.connect(self.update_actions)
        self.update_actions()

    def search_edited(self):
        self.debounce.start()
        self.update_actions()

    def update_actions(self):
        enabled = bool(self.selected())
        for action in self.record_actions:
            action.setEnabled(enabled)

    def selected(self):
        if not self.debounce.isActive():
            return selected_record(self.table).get('id')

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
        if self.debounce.isActive():
            self.debounce.stop()
            self.offset = 0
        rows = self.store.list_tasks(self.search.text().strip(),
                                     '' if self.status.currentIndex() == 0 else self.status.currentText(),
                                     limit=51, offset=self.offset)
        self.previous_page.setEnabled(self.offset > 0)
        self.next_page.setEnabled(len(rows) > 50)
        rows = rows[:50]
        for row in rows:
            row['identifier'] = row['chassis'] if row['chassis'] is not None else row['product']
        reload_records(self.table, rows)
        self.update_actions()
        filtered = self.search.text().strip() or self.status.currentIndex()
        self.summary.setText(f'第 {self.offset // 50 + 1} 页 · {len(rows)} 条' if rows else
                             '没有匹配的记录，请调整筛选条件' if filtered else '暂无生产记录')


class EngineeringPage(QWidget):
    save_template = Signal()
    publish_template = Signal(str)
    calibration_requested = Signal()
    analysis_requested = Signal()
    batch_compare_requested = Signal()
    green_tuning_requested = Signal()
    export_requested = Signal()
    theme_changed = Signal(str)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        row = QHBoxLayout()
        row.addWidget(label('模板与工程', role='title'), 1)
        row.addWidget(label('外观主题', role='muted'))
        self.theme_choice = QComboBox()
        self.theme_choice.addItem('精密光学浅色', 'light')
        self.theme_choice.addItem('暗房实验深色', 'dark')
        current_theme = store.preference('theme', 'light')
        self.theme_choice.setCurrentIndex(max(0, self.theme_choice.findData(current_theme)))
        self.theme_choice.currentIndexChanged.connect(self._change_theme)
        row.addWidget(self.theme_choice)
        self.reduced_motion = QCheckBox('减少动效')
        self.reduced_motion.setChecked(bool(store.preference('reduced_motion', False)))
        self.reduced_motion.toggled.connect(lambda value: store.set_preference('reduced_motion', value))
        row.addWidget(self.reduced_motion)
        layout.addLayout(row)
        tools_card = card('card')
        tools_card_layout = QVBoxLayout(tools_card)
        tools_card_layout.setContentsMargins(12, 10, 12, 10)
        tools_card_layout.setSpacing(8)
        tools_card_layout.addWidget(label('工程分析与独立工具', role='sectionTitle'))
        tools = QWidget()
        wrap = WrapLayout(tools)
        for text, tip, signal in (
            ('单组分析…', '单次实测与标准谱对比及五色理论重建', self.analysis_requested),
            ('多批次光谱对比…', '同型号多台次谱形叠加与 MATLAB 点号对齐', self.batch_compare_requested),
            ('逐组调绿峰…', '以混光橙峰为目标只调 G 通道实现双峰等高', self.green_tuning_requested),
            ('本台标定谱…', '查看五路各组单路标定曲线与通道单调性', self.calibration_requested),
            ('导出建议与记录…', '导出完整 JSON、CSV 与未提交草稿快照', self.export_requested),
        ):
            item = button(text, signal.emit)
            item.setToolTip(tip)
            wrap.addWidget(item)
        tools_card_layout.addWidget(tools)
        layout.addWidget(tools_card)
        layout.addWidget(label('模板仅保存标准、组配置与比较口径。每台设备独立标定。', role='muted'))
        self.model = SummaryModel((('name', '模板名称'), ('version', '版本'),
                                   ('state', '状态'), ('created_at', '建立时间')))
        self.table = table(self.model)
        table_card = card('card')
        table_layout = QVBoxLayout(table_card)
        table_layout.setContentsMargins(1, 1, 1, 1)
        table_layout.addWidget(self.table)
        layout.addWidget(table_card, 1)
        actions = QHBoxLayout()
        self.message = label('', role='muted')
        self.message.setWordWrap(True)
        actions.addWidget(self.message, 1)
        self.save_button = button('由当前任务保存草稿…', self.save_template.emit)
        self.save_button.setToolTip('完成本台匹配基准后可保存模板草稿')
        self.save_button.setEnabled(False)
        self.publish_button = button('发布选中草稿', self.publish, primary=True)
        actions.addWidget(self.save_button)
        actions.addWidget(self.publish_button)
        layout.addLayout(actions)
        self.table.selectionModel().selectionChanged.connect(self.update_actions)
        self.update_actions()

    def _change_theme(self):
        theme = self.theme_choice.currentData() or 'light'
        self.store.set_preference('theme', theme)
        self.theme_changed.emit(theme)

    def refresh(self):
        reload_records(self.table, self.store.templates(published_only=False))
        self.update_actions()

    def update_actions(self):
        state = selected_record(self.table).get('state')
        self.publish_button.setEnabled(state == '草稿')
        self.message.setText('已发布，可用于新设备' if state == '已发布' else
                             '发布后可用于新设备' if state == '草稿' else
                             '选择草稿后可发布' if self.model.rows else '暂无模板')

    def publish(self):
        row = selected_record(self.table)
        if row.get('state') == '草稿':
            self.publish_template.emit(row['id'])
