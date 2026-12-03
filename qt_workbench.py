"""Production-first Qt window. Store commits are the authority for visible save state."""
from datetime import datetime
from pathlib import Path
import threading

from PySide6.QtCore import Qt, QSignalBlocker, QTimer, QUrl, QPropertyAnimation
from PySide6.QtGui import QDesktopServices, QCloseEvent, QShortcut, QKeySequence, QFont
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QTabWidget, QStackedWidget,
    QScrollArea, QCheckBox, QDialog, QDialogButtonBox, QMenu, QDoubleSpinBox,
    QMessageBox, QFileDialog, QInputDialog, QApplication, QPlainTextEdit, QGraphicsOpacityEffect,
    QProgressBar, QButtonGroup, QHeaderView,
)

from qt_components import (
    label, button, highlight_button, card, divider, set_badge, build_style, mono_font,
    FileInput, LevelInputs, TaskRunner, ComboBox as QComboBox, fit_window, WrapLayout,
)
from qt_plot import SpectrumPlot
from qt_light_control import LightSession
from qt_models import SummaryModel, table
from qt_preparation import NewTaskDialog, PreparationForm, AddGroupsDialog
from qt_history import HistoryPage, EngineeringPage
from calibration_groups import DISPLAY_ALIASES, display_channels
from custom_groups import group_ids, display_number, get_group
from production_workflow import current_measurement, group_records
from green_peak_tuning import measure_peaks, green_advice, EQUAL_TOLERANCE, format_peak_ratio
from production_advice import level_advice
import production_service as service

from runtime_support import APP_VERSION as VERSION


def display_levels(values):
    return '  '.join(f'{alias} {value}' for alias, value in zip(DISPLAY_ALIASES, display_channels(values)))


class ProductionWindow(QMainWindow):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.task = self.batch = None
        self.group = None
        self._loading = False
        self._dirty = False
        self._revision = 0
        self._context = 0
        self._callbacks = {}
        self._callback_depth = 0
        self._close_pending = False
        self._tools = {}
        self.light = LightSession(self)
        self.light.changed.connect(self.update_hardware_status)
        self.light.runner.completed.connect(self._tool_work_finished)
        self._peak_request = 0
        self._transition = False
        self._confirm_ready = False
        self._record_cache = {}
        self._level_advice = None
        self._persisted_draft = None
        self._navigation_pending = None
        self._preparation_dirty = False
        self._shown_token = ''
        self._displayed_actual = ()
        self._green_trial = None
        self._peak_feedback = (None, None, '')
        self._import_cancel = None
        self.setWindowTitle(f'五色光源 · 生产工作台 {VERSION}')
        self.setMinimumSize(680, 400)
        fit_window(self, 1300, 860)
        self.runner = TaskRunner(self)
        self.runner.completed.connect(self._task_finished)
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header_bar = card('headerBar')
        header_bar.setFixedHeight(46)
        top = QHBoxLayout(header_bar)
        top.setContentsMargins(16, 6, 16, 6)
        top.setSpacing(12)
        top.addWidget(label('五色光源', role='sectionTitle'))

        nav_pill = card('navPill')
        nav_layout = QHBoxLayout(nav_pill)
        nav_layout.setContentsMargins(3, 3, 3, 3)
        nav_layout.setSpacing(2)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for idx, text in enumerate(('生产调测', '历史记录', '模板与工程')):
            nav_btn = button(text)
            nav_btn.setCheckable(True)
            nav_btn.setProperty('nav', True)
            nav_layout.addWidget(nav_btn)
            self._nav_group.addButton(nav_btn, idx)
        self._nav_group.button(0).setChecked(True)
        top.addWidget(nav_pill)

        self.identity = label('尚未开始设备', role='muted')
        self.identity.setFont(mono_font(12))
        self.identity.setMinimumWidth(0)
        self.identity.setWordWrap(False)
        top.addWidget(self.identity, 1)

        self.hardware_chip = button('', self.light_control)
        self.hardware_chip.setProperty('chip', True)
        top.addWidget(self.hardware_chip)
        self.bench_light = button('串口试调…', self.light_control)
        self.bench_light.setProperty('ghost', True)
        top.addWidget(self.bench_light)
        self.new_device = button('+ 开始一台', self.new_task)
        self.new_device.hide()
        top.addWidget(self.new_device)

        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()
        self.production = QStackedWidget()

        self.welcome = QWidget()
        welcome_outer = QVBoxLayout(self.welcome)
        welcome_outer.addStretch()
        welcome_wrap = QWidget()
        welcome_wrap.setMaximumWidth(720)
        wrap_layout = QVBoxLayout(welcome_wrap)
        wrap_layout.setSpacing(14)

        hero_card = card('card')
        hero_layout = QHBoxLayout(hero_card)
        hero_layout.setContentsMargins(28, 24, 28, 24)
        hero_layout.setSpacing(24)
        hero_left = QVBoxLayout()
        hero_left.setSpacing(8)
        welcome_badge = label('精密光学生产工作台')
        set_badge(welcome_badge, 'primary')
        badge_row = QHBoxLayout()
        badge_row.addWidget(welcome_badge)
        badge_row.addStretch()
        hero_left.addLayout(badge_row)
        hero_left.addWidget(label('五色光源校准与分组实测', role='heroTitle'))
        desc = label('连接光源串口自动建档并读取 SN，完成五路标定与基准匹配后，即可进入分组快速实测与小步谱形优化。', role='muted')
        desc.setWordWrap(True)
        hero_left.addWidget(desc)
        hero_layout.addLayout(hero_left, 1)
        hero_right = QVBoxLayout()
        hero_right.setSpacing(8)
        welcome_start = button('+ 开始一台新设备', self.new_task, primary=True)
        welcome_start.setMinimumWidth(180)
        welcome_start.setMinimumHeight(36)
        hero_right.addWidget(welcome_start)
        hero_hist = button('从历史记录继续', lambda: self.tabs.setCurrentIndex(1))
        hero_hist.setMinimumWidth(180)
        hero_right.addWidget(hero_hist)
        hero_layout.addLayout(hero_right)
        wrap_layout.addWidget(hero_card)

        tools_row = QHBoxLayout()
        tools_row.setSpacing(10)
        for title, hint_text, slot in (
            ('逐组调绿峰…', '仅调 G 通道实现绿/橙双峰等高', self.green_tuning),
            ('光源串口试调…', '读 SN、开灯待机与手动下发', self.light_control),
            ('单组光谱分析…', '五色基底重建与单次比对', self.single_analysis),
        ):
            tcard = card('card')
            tlayout = QVBoxLayout(tcard)
            tlayout.setContentsMargins(14, 12, 14, 12)
            tlayout.setSpacing(4)
            btn = button(title, slot)
            btn.setProperty('link', True)
            tlayout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignLeft)
            tlayout.addWidget(label(hint_text, role='muted'))
            tools_row.addWidget(tcard, 1)
        wrap_layout.addLayout(tools_row)
        welcome_outer.addWidget(welcome_wrap, alignment=Qt.AlignmentFlag.AlignHCenter)
        welcome_outer.addStretch()

        self.production.addWidget(self.welcome)
        self.preparation = PreparationForm()
        self.preparation.capture_requested.connect(lambda key: self.preparation_capture(self.preparation, key))
        self.preparation.generate.connect(self.generate)
        self.preparation.changed.connect(self.preparation_changed)
        self.production.addWidget(self.preparation)
        self.tuning = self._build_tuning()
        settings = button('采集设置')
        settings.setProperty('chip', True)
        settings.setMenu(self.ohsp.menu)
        top.addWidget(settings)
        self.preparation.standard_file.layout().addWidget(button('下发采集…', lambda:
            self.capture_file(self.preparation, self.preparation.standard_file, '标准光谱')))
        self.production.addWidget(self.tuning)
        self.history = HistoryPage(store)
        self.history.open_task.connect(self.open_task)
        self.history.rework.connect(self.rework)
        self.history.import_requested.connect(self.import_records)
        self.history.backup_requested.connect(self.backup)
        self.history.restore_requested.connect(self.restore_backup)
        self.history.recovery_requested.connect(self.recover_preparation)
        self.history.reports_requested.connect(self.show_reports)
        self.engineering = EngineeringPage(store)
        self.engineering.save_template.connect(self.save_template)
        self.engineering.publish_template.connect(self.publish_template)
        self.engineering.calibration_requested.connect(self.show_calibration)
        self.engineering.analysis_requested.connect(self.single_analysis)
        self.engineering.batch_compare_requested.connect(self.batch_analysis)
        self.engineering.green_tuning_requested.connect(self.green_tuning)
        self.engineering.export_requested.connect(self.export_engineering_records)
        self.engineering.theme_changed.connect(self.apply_theme)
        self.tabs.addTab(self.production, '生产调测')
        self.tabs.addTab(self.history, '历史记录')
        self.tabs.addTab(self.engineering, '模板与工程')
        self._nav_group.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self._sync_nav_tab)
        self.tabs.currentChanged.connect(self.page_changed)
        self.production.currentChanged.connect(self.update_new_device)
        root.addWidget(header_bar)
        root.addWidget(self.tabs, 1)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(0)
        self.status = label('本机记录自动保留', role='status')
        self.status.setWordWrap(True)
        self.status_effect = QGraphicsOpacityEffect(self.status)
        self.status.setGraphicsEffect(self.status_effect)
        self.status_animation = QPropertyAnimation(self.status_effect, b'opacity', self)
        self.status_animation.setDuration(130)
        footer.addWidget(self.status, 1)
        self.cancel_import = button('取消导入', self.cancel_import_job)
        self.cancel_import.hide()
        footer.addWidget(self.cancel_import)
        root.addLayout(footer)
        self.setCentralWidget(central)
        self.apply_theme(self.store.preference('theme', 'light'))
        self.autosave = QTimer(self)
        self.autosave.setSingleShot(True)
        self.autosave.setInterval(650)
        self.autosave.timeout.connect(self.persist_draft)
        self.navigation_save = QTimer(self)
        self.navigation_save.setSingleShot(True)
        self.navigation_save.setInterval(300)
        self.navigation_save.timeout.connect(self.persist_navigation)
        self.confirm_delay = QTimer(self)
        self.confirm_delay.setSingleShot(True)
        self.confirm_delay.setInterval(700)
        self.confirm_delay.timeout.connect(self.arm_confirmation)
        self.prep_save = QTimer(self)
        self.prep_save.setSingleShot(True)
        self.prep_save.setInterval(800)
        self.prep_save.timeout.connect(self.persist_preparation)
        for sequence, callback in (('Ctrl+S', self.save_measurement), ('Ctrl+O', self.choose_measurement),
                                   ('Ctrl+0', self.plot.canvas.reset)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            if sequence == 'Ctrl+0':
                shortcut.setParent(self.tuning)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(callback)
        last = self.store.preference('active_task')
        if last:
            QTimer.singleShot(0, lambda: self.open_task(last))

    def _sync_nav_tab(self, index):
        if hasattr(self, '_nav_group'):
            btn = self._nav_group.button(index)
            if btn is not None and not btn.isChecked():
                btn.setChecked(True)

    def _telemetry_item(self, caption, initial='—'):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(2)
        head = label(caption, role='kpiLabel')
        value = label(initial, role='kpiValue')
        value.setFont(mono_font(14, bold=True))
        value.setMinimumHeight(20)
        layout.addWidget(head)
        layout.addWidget(value)
        return box, value

    def apply_theme(self, theme=None):
        theme = theme or self.store.preference('theme', 'light')
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_style(theme))
        self.plot.apply_theme(theme)
        for tool in self._tools.values():
            for plot in tool.findChildren(SpectrumPlot):
                plot.apply_theme(theme)

    def _build_tuning(self):
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 1. 左栏：组列表与批次操作 (204px)
        self.sidebar_panel = card('sidebarPanel')
        self.sidebar_panel.setFixedWidth(204)
        side_layout = QVBoxLayout(self.sidebar_panel)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(0)

        side_head = QHBoxLayout()
        side_head.setContentsMargins(12, 10, 8, 8)
        side_head.setSpacing(6)
        self.progress = label('分组 0/11', role='sectionTitle')
        side_head.addWidget(self.progress, 1)
        side_layout.addLayout(side_head)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName('compactProgress')
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 11)
        self.progress_bar.setValue(0)
        side_layout.addWidget(self.progress_bar)

        self.group_model = SummaryModel((('number', '组'), ('overlap', '重合'), ('status', '状态')))
        self.group_table = table(self.group_model)
        header = self.group_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.group_table.selectionModel().currentRowChanged.connect(self.table_selected)
        side_layout.addWidget(self.group_table, 1)

        layout.addWidget(self.sidebar_panel)

        # 2. 中栏：全高光谱舞台 (stretch=1)
        stage = QWidget()
        stage_layout = QVBoxLayout(stage)
        stage_layout.setContentsMargins(16, 10, 16, 12)
        stage_layout.setSpacing(8)

        round_bar = card('headerBar')
        round_row = QHBoxLayout(round_bar)
        round_row.setContentsMargins(12, 4, 12, 4)
        round_row.setSpacing(8)
        self.group_title = label('', role='title')
        round_row.addWidget(self.group_title)
        self.group_combo = QComboBox()
        self.group_combo.currentIndexChanged.connect(self.combo_selected)
        round_row.addWidget(self.group_combo)
        round_row.addStretch()
        self.previous_button = button('返回准备', self.previous_step)
        round_row.addWidget(self.previous_button)
        self.round_operations = button('本轮操作')
        operations = QMenu(self.round_operations)
        operations.addAction('下一待处理组', self.next_pending)
        self.configure_groups_action = operations.addAction('组配置…', self.add_groups)
        self.group_import_menu = operations.addMenu('导入分组实测')
        self.group_import_menu.addAction('选择实测档位表…', self.import_group_files)
        self.group_import_menu.addAction('选择光谱目录…', lambda: self.import_group_files(directory=True))
        operations.addAction('导出本台报告…', self.export_report)
        self.round_operations.setMenu(operations)
        round_row.addWidget(self.round_operations)
        self.complete_button = button('完成本轮', self.complete)
        round_row.addWidget(self.complete_button)
        page_layout.addWidget(round_bar)
        page_layout.addLayout(layout, 1)

        stage_tools = QWidget()
        stage_head = WrapLayout(stage_tools)
        self.resume = button('确认条件并继续调测', self.acknowledge_resume, primary=True)
        stage_head.addWidget(self.resume)

        ov_box, self.kpi_overlap = self._telemetry_item('面积重合度')
        rmse_box, self.kpi_rmse = self._telemetry_item('相对 RMSE')
        ratio_box, self.kpi_peak_ratio = self._telemetry_item('绿 / 橙峰高比')
        stage_head.addWidget(ov_box)
        stage_head.addWidget(rmse_box)
        stage_head.addWidget(ratio_box)
        self.tolerance = QDoubleSpinBox()
        self.tolerance.setAccessibleName('绿橙峰等高容差')
        self.tolerance.setToolTip('绿橙峰等高容差（%），可直接输入或用箭头调整')
        self.tolerance.setRange(0, 50)
        self.tolerance.setPrefix('±')
        self.tolerance.setSuffix('%')
        self.tolerance.setValue(100 * EQUAL_TOLERANCE)
        self.tolerance.setKeyboardTracking(False)
        self.tolerance.valueChanged.connect(self.update_peak_advice)
        self.tolerance.hide()
        stage_head.addWidget(self.tolerance)
        self.green_button = button('填入试调 G', self.fill_green)
        self.green_button.setProperty('link', True)
        stage_head.addWidget(self.green_button)

        self.consistency_button = button('各路峰高', self.show_consistency)
        self.consistency_button.setProperty('ghost', True)
        stage_head.addWidget(self.consistency_button)
        details_btn = button('详情')
        details_btn.setProperty('ghost', True)
        details_menu = QMenu(details_btn)
        details_menu.addAction('仪器表格指标…', self.show_metrics)
        details_menu.addAction('本组测量历史…', self.show_measurements)
        details_menu.addAction('全部档位表…', self.show_levels)
        details_btn.setMenu(details_menu)
        stage_head.addWidget(details_btn)
        self.plot = SpectrumPlot()
        self.plot.focus.toggled.connect(self.focus_plot)
        stage_head.addWidget(self.plot.focus)
        stage_layout.addWidget(stage_tools)

        self.plot_card = card('card')
        plot_card_layout = QVBoxLayout(self.plot_card)
        plot_card_layout.setContentsMargins(12, 10, 12, 8)
        plot_card_layout.setSpacing(4)
        plot_card_layout.addWidget(self.plot, 1)
        meta_row = QHBoxLayout()
        self.metrics = label('尚无实测', role='muted')
        self.metrics.setWordWrap(True)
        meta_row.addWidget(self.metrics, 1)
        self.kpi_align = label('待实测对齐', role='muted')
        self.kpi_align.setFont(mono_font(11))
        meta_row.addWidget(self.kpi_align)
        plot_card_layout.addLayout(meta_row)
        stage_layout.addWidget(self.plot_card, 1)
        layout.addWidget(stage, 1)

        # 3. 右栏：三步操作检查器 (300px)
        self.inspector_panel = card('inspectorPanel')
        self.inspector_panel.setFixedWidth(300)
        insp_layout = QVBoxLayout(self.inspector_panel)
        insp_layout.setContentsMargins(0, 0, 0, 0)
        insp_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName('scrollContent')
        right = QVBoxLayout(content)
        right.setContentsMargins(14, 14, 14, 14)
        right.setSpacing(12)

        self.levels = LevelInputs(orientation='vertical')
        self.levels.fill_suggestions.show()
        self.levels.fill_requested.connect(self.fill_prediction)
        self.levels.suggestion_changing.connect(self.clear_trial_file)
        self.levels.changed.connect(self.input_changed)
        right.addWidget(self.levels)
        self.hint = label('', role='muted')
        self.hint.setWordWrap(True)
        right.addWidget(self.hint)
        self.saved_actual = label('', role='muted')
        self.saved_actual.setWordWrap(True)
        right.addWidget(self.saved_actual)

        right.addWidget(divider())

        source_head = QHBoxLayout()
        source_head.addWidget(label('② 实测采集与文件', role='sectionTitle'), 1)
        self.group_capture = button('下发采集…', self.light_control)
        self.group_capture.setProperty('link', True)
        source_head.addWidget(self.group_capture)
        right.addLayout(source_head)
        self.file = FileInput()
        self.file.changed.connect(self.input_changed)
        right.addWidget(self.file)
        from qt_ohsp import OhspCapture
        self.ohsp = OhspCapture(self, compact=True)
        self.ohsp.mode_changed.connect(self.update_hardware_status)
        self.update_hardware_status()
        self.ohsp.runner.completed.connect(self._tool_work_finished)
        right.addWidget(self.ohsp)

        right.addWidget(divider())

        right.addWidget(label('③ 优化工具', role='sectionTitle'))
        self.refine_button = button('小步调优建议')
        refine_menu = QMenu(self.refine_button)
        refine_menu.addAction('固定橙光 · 只调其余四路', lambda: self.refine(fixed_orange=True))
        refine_menu.addAction('可调橙光 · 五路联调', lambda: self.refine(fixed_orange=False))
        refine_menu.addAction('固定 A、G · 调 R、B、UV', lambda: self.refine(fixed_orange=True, fixed_green=True))
        self.refine_button.setMenu(refine_menu)
        right.addWidget(self.refine_button)
        self.discard_button = button('恢复已保存输入', self.discard_draft)
        self.discard_button.setProperty('ghost', True)
        right.addWidget(self.discard_button)
        right.addStretch(1)
        scroll.setWidget(content)
        insp_layout.addWidget(scroll, 1)

        action_bar = card('footerBar')
        action_box = QVBoxLayout(action_bar)
        action_box.setContentsMargins(14, 10, 14, 12)
        action_box.setSpacing(8)
        self.group_status = label('', role='muted')
        self.group_status.setWordWrap(True)
        action_box.addWidget(self.group_status)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_button = button('保存并比较', self.save_measurement, primary=True)
        self.save_button.setToolTip('保存本次实测并比较（Ctrl+S）')
        self.confirm_button = button('确认并下一组', self.confirm_next)
        actions.addWidget(self.save_button, 1)
        actions.addWidget(self.confirm_button, 1)
        action_box.addLayout(actions)
        insp_layout.addWidget(action_bar)
        layout.addWidget(self.inspector_panel)
        return page

    def notify(self, text):
        changed = self.status.text() != str(text)
        self.status.setText(str(text))
        if changed and not self.engineering.reduced_motion.isChecked():
            self.status_animation.stop()
            self.status_animation.setStartValue(.65)
            self.status_animation.setEndValue(1.)
            self.status_animation.start()

    def focus_plot(self, focused):
        self.inspector_panel.setVisible(not focused)
        for widget in (self.levels, self.file, self.ohsp):
            widget.setVisible(not focused)
        self.hint.setVisible(not focused and bool(self.hint.text()))
        self.saved_actual.setVisible(bool(self._dirty and self.saved_actual.text()) and not focused)
        show_sidebar = not focused and self.width() >= 1040
        self.sidebar_panel.setVisible(show_sidebar)
        self.group_table.setVisible(show_sidebar)

    def _run(self, key, function, success, *, context=None):
        if self.runner.busy(key):
            return
        self._callbacks[key] = (success, context)
        self.runner.submit(key, function)
        self.refresh_actions()

    def _task_finished(self, key, result, error):
        callback, context = self._callbacks.pop(key, (None, None))
        if key == '写入分组':
            self.centralWidget().setEnabled(True)
        if key.startswith('导入') and not self.runner.busy('导入记录'):
            self.cancel_import.hide()
            self._import_cancel = None
            self.tuning.setEnabled(True)
            self.preparation.setEnabled(True)
        if error:
            self._close_pending = False
            self.notify(f'{key}失败：{error}')
            if key == f'读取各路峰高 {self._peak_request}' and '各路峰高' in self._tools:
                self._tools['各路峰高'].summary.setText(f'峰高读取失败：{error}')
            if key == '恢复备份':
                self.centralWidget().setEnabled(True)
            if key.startswith('读取设备') and key == '读取设备' + str(self._context):
                self._transition = False
                self.preparation.setEnabled(True)
                self.tuning.setEnabled(True)
        elif context is not None and context != self.context_key():
            self.notify('输入或设备已改变，本次计算结果未写入。')
        elif callback:
            self._callback_depth += 1
            try:
                callback(result)
            except Exception as exc:
                self._close_pending = False
                from runtime_support import log_exception
                log_exception('生产任务提交失败')
                self.notify(f'未完成：{exc}')
            finally:
                self._callback_depth -= 1
        if key == '生成建议' and context and self.batch is None and context[:2] == self.context_key()[:2]:
            self.preparation.status.setText(str(error or self.status.text()))
        self.preparation.start.setEnabled(not self.runner.busy('生成建议'))
        self.refresh_actions()
        if self._close_pending and not self.runner.workers and not self._callback_depth:
            QTimer.singleShot(0, self.close)

    def context_key(self):
        return (self._context, self.task['id'] if self.task else None, self.group, self._revision)

    def _raise_tool(self, key):
        dialog = self._tools.get(key)
        if dialog is None:
            return False
        if dialog.isMinimized():
            dialog.showNormal()
        dialog.raise_()
        dialog.activateWindow()
        return True

    def _show_tool(self, key, dialog):
        # Independent native windows can go behind the workbench or onto another screen.
        dialog.setParent(None, Qt.WindowType.Window)
        dialog.setWindowIcon(self.windowIcon())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._tools[key] = dialog
        for plot in dialog.findChildren(SpectrumPlot):
            plot.apply_theme(self.store.preference('theme', 'light'))
        dialog.finished.connect(lambda _: self._tools.pop(key, None))
        if hasattr(dialog, 'runner') and dialog.runner is not self.light.runner:
            dialog.runner.completed.connect(self._tool_work_finished)
        dialog.show()

    def _tool_work_finished(self, *_):
        if self._close_pending:
            QTimer.singleShot(0, self.close)

    def page_changed(self, index):
        self.update_new_device()
        if index != 0:
            self.ohsp.cancel()
        if '光源控制' in self._tools:
            self._tools['光源控制'].sync()
        try:
            if index == 1:
                self.history.refresh()
            if index == 2:
                self.engineering.refresh()
        except Exception as exc:
            self.notify(exc)

    def update_new_device(self):
        self.new_device.setVisible(self.tabs.currentIndex() != 0 or
                                   self.production.currentWidget() is not self.welcome)

    def new_task(self):
        if self._raise_tool('开始一台'):
            return
        if self.runner.busy('导入记录'):
            self.notify('正在导入记录，请稍候。')
            return
        if not self.flush():
            return
        dialog = NewTaskDialog(self.store.templates(), self.task, self)
        def create():
            if self._transition or not self.centralWidget().isEnabled() or self.runner.busy('导入记录'):
                self.notify('设备正在切换或导入，请稍后再开始一台。')
                return
            if not self.flush():
                return
            try:
                job, template_id = dialog.values()
                task = self.store.create_task(job, template_id)
                self.open_task(task['id'])
            except Exception as exc:
                self.notify(exc)
        dialog.accepted.connect(create)
        self._show_tool('开始一台', dialog)

    def open_task(self, identity, *, show=True):
        self.ohsp.cancel()
        if self.runner.busy('导入记录'):
            self.notify('正在导入记录，请稍候。')
            return
        if not self.flush():
            return
        for key in ('各路峰高', '小步调优', '组配置', '光源控制'):
            if key in self._tools:
                self._tools[key].close()
        self._context += 1
        self._transition = True
        self.preparation.setEnabled(False)
        self.tuning.setEnabled(False)
        self.notify('正在读取设备记录…')
        context = self._context
        def load():
            return self.store.get_task(identity), self.store.get_batch(identity)
        def apply(value):
            if context != self._context:
                return
            self.task, self.batch = value
            self._preparation_dirty = False
            self._record_cache = {}
            self._persisted_draft = None
            self._transition = False
            self.preparation.setEnabled(True)
            self.tuning.setEnabled(True)
            self._dirty = False
            self.group = None
            self.store.set_preference('active_task', identity)
            self.update_task_identity()
            if show:
                self.tabs.setCurrentIndex(0)
            if self.batch is None:
                template = self.store.template(self.task['template_id']) if self.task['template_id'] else None
                self.preparation.load(self.task['preparation'], template)
                self.preparation.status.setText('填写本台准备资料。')
                self.production.setCurrentWidget(self.preparation)
                self.notify('本台准备资料会自动保存')
            else:
                self.production.setCurrentWidget(self.tuning)
                self.refresh_groups()
                if self.load_group(self.task['selected_group'] or group_ids(self.batch)[0]):
                    self.notify('已读取本轮记录' + (' · 请确认续测条件' if self.task['resume_required'] else ''))
            self.refresh_actions()
        self._run('读取设备' + str(context), load, apply)

    def preparation_changed(self):
        if self.task and self.batch is None:
            self._revision += 1
            self._preparation_dirty = True
            self.prep_save.start()

    def previous_step(self):
        if not self.batch or self.runner.workers or not self.flush():
            return
        from custom_groups import layout_for
        from qt_preparation import RevisitPreparation
        task = self.task
        key = ('本台准备', task['id'])
        if self._raise_tool(key):
            return
        template = self.store.template(task['template_id']) if task['template_id'] else None
        values = task['preparation']
        if not values:
            from production_migration import _preparation
            from session_import import batch_inputs
            values = _preparation(batch_inputs(self.batch, service.legacy_defaults()))
        layout = layout_for(self.batch)
        def generate(values):
            batch = service.prepare_batch(values, template, layout=layout)
            job = {key: task[key] for key in ('device', 'product', 'work_order', 'operator')}
            return self.store.create_task(job, task['template_id'], task['id'], prepared=(values, batch))
        dialog = RevisitPreparation(values, template, generate, self)
        dialog.form.standard_file.layout().addWidget(button('下发采集…', lambda:
            self.capture_file(dialog, dialog.form.standard_file, '标准光谱', device=task['device'])))
        dialog.form.capture_requested.connect(lambda key: self.preparation_capture(dialog.form, key, task['id']))
        dialog.setWindowTitle(f'本台准备 · {self.identity.text()}')
        def prepared():
            if not self._transition and self.task and task['id'] == self.task['id']:
                self.open_task(dialog.new_task['id'])
            else:
                self.notify('新轮次已保存，可从历史记录打开')
        dialog.accepted.connect(prepared)
        self._show_tool(key, dialog)

    def persist_preparation(self):
        self.prep_save.stop()
        if self.task and self.batch is None:
            try:
                self.task = self.store.save_preparation(self.task['id'], self.preparation.values())
                self._preparation_dirty = False
                self.notify('准备资料已保存')
                return True
            except Exception as exc:
                self.notify(f'准备资料未保存：{exc}')
                return False
        return True

    def generate(self, values):
        if not self.task or self.batch is not None:
            return
        if not self.persist_preparation():
            return
        task_id, expected = self.task['id'], self.task['revision']
        template = self.store.template(self.task['template_id']) if self.task['template_id'] else None
        context = self.context_key()
        self.preparation.start.setEnabled(False)
        self.preparation.status.setText('正在读取五路标定并计算…')
        self.notify('正在建立本台匹配基准…')
        def done(batch):
            self.store.attach_batch(task_id, batch, expected)
            self.open_task(task_id)
        self._run('生成建议', lambda: service.prepare_batch(values, template), done, context=context)

    def current_values(self):
        path, column = self.file.value()
        return dict(path=path, column=column, actual=list(self.levels.values()))

    def choose_measurement(self):
        if (self.tabs.currentIndex() == 0 and self.production.currentWidget() is self.tuning
                and self.file.isEnabled()):
            self.file.choose()

    def input_changed(self):
        if self._loading or not self.batch or not self.task:
            return
        self.ohsp.cancel()
        self._clear_peak_preview()
        self._revision += 1
        was_dirty = self._dirty
        self._dirty = True
        if not was_dirty:
            self.saved_actual.setText('图中已保存实际  ' + display_levels(self._displayed_actual)
                                      if self._displayed_actual else '')
            self.saved_actual.setVisible(bool(self._displayed_actual) and not self.plot.focus.isChecked())
            self.group_model.replace([dict(row, status='输入未保存') if row['id'] == self.group else row
                                      for row in self.group_model.rows])
            index = self.group_combo.findData(self.group)
            if index >= 0:
                self.group_combo.setItemText(index, f'第{index+1}组 · 输入未保存')
            done = sum(row['status'] == '已确认' for row in self.group_model.rows)
            self.progress.setText(f'分组 {done}/{len(self.group_model.rows)}')
            self.progress_bar.setRange(0, max(1, len(self.group_model.rows)))
            self.progress_bar.setValue(done)
        self.autosave.start()
        self.refresh_actions()

    def fill_prediction(self):
        if not self.batch or not self.levels.fill_suggestions.isEnabled():
            return
        if self._level_advice and self._level_advice.levels:
            self.apply_prediction(self._level_advice.levels)

    def clear_trial_file(self):
        # The accompanying level edit emits the single consolidated draft change.
        with QSignalBlocker(self.file):
            self.file.set_value('', '')

    def apply_prediction(self, values, *, context=None):
        """Explicit user action changes draft inputs only, never a measurement."""
        if context is not None and context != self.context_key():
            self.notify('设备或输入已改变，请重新计算建议。')
            return False
        if (not self.task or not self.batch or self._transition or self.task['status'] == '已完成'
                or self.task['resume_required'] or not self.levels.isEnabled()):
            return False
        from group_transfer import parse_levels
        try:
            values = parse_levels(values)
        except ValueError as exc:
            self.notify(str(exc))
            return False
        self._loading = True
        try:
            self.levels.set_values(values)
            self.clear_trial_file()
            self.levels.clear_error()
        finally:
            self._loading = False
        self.input_changed()
        self.file.path.setFocus()
        self.notify('建议已填入 · 调光后选择新实测文件，再保存比较')
        return True

    def fill_green(self):
        if self.green_button.isEnabled() and self._green_trial is not None:
            values = list(self._displayed_actual)
            values[2] = self._green_trial
            self.apply_prediction(values)

    def persist_draft(self):
        self.autosave.stop()
        if self.task and self.batch and self.group and self._dirty and self.task['status'] != '已完成':
            try:
                values = self.current_values()
                signature = (self.task['id'], self.group, repr(values))
                if signature == self._persisted_draft:
                    return True
                self.store.save_draft(self.task['id'], self.group, values, pending=True)
                self._persisted_draft = signature
                self.task = self.store.get_task(self.task['id'])
                self.notify('草稿已保留；尚未提交实测')
                return True
            except Exception as exc:
                self.notify(f'草稿未保存：{exc}')
                return False
        return True

    def flush(self):
        if not hasattr(self, 'autosave'):
            return True
        if not self.persist_navigation():
            return False
        return self.persist_draft() if self.batch else self.persist_preparation() if self._preparation_dirty else True

    def persist_navigation(self):
        if not self._navigation_pending:
            return True
        self.navigation_save.stop()
        try:
            self.store.select_group(*self._navigation_pending)
            self._navigation_pending = None
        except Exception as exc:
            self.notify(f'当前位置未保存：{exc}')
            self.navigation_save.start()
            return False
        return True

    def refresh_groups(self):
        if not self.batch:
            return
        self._loading = True
        try:
            self.task = self.store.get_task(self.task['id'])
            rows = self.store.summaries(self.task['id'], self.batch)
            for row in rows:
                event = row['confirmed_event']
                if event == 'anchor':
                    row['confirmed_levels'] = self.batch.anchor_levels
                elif event:
                    key = self.task['id'], row['id']
                    if self._record_cache.get(key, (None, ''))[1] != event:
                        self._record_cache[key] = self.store.latest_acquisition(*key)
                    record, token = self._record_cache[key]
                    if token == event:
                        row['confirmed_levels'] = record.actual_levels
            self.group_model.replace(rows)
            same_groups = [self.group_combo.itemData(i) for i in range(self.group_combo.count())] == [
                row['id'] for row in rows]
            if not same_groups:
                self.group_combo.clear()
            for i, row in enumerate(rows):
                text = f'第{row["number"]}组 · {row["status"]}'
                if same_groups:
                    self.group_combo.setItemText(i, text)
                else:
                    self.group_combo.addItem(text, row['id'])
            done = sum(row['status'] == '已确认' for row in rows)
            self.progress.setText(f'分组 {done}/{len(rows)}')
            self.progress_bar.setRange(0, max(1, len(rows)))
            self.progress_bar.setValue(done)
            if self.group in group_ids(self.batch):
                index = group_ids(self.batch).index(self.group)
                self.group_table.selectRow(index)
                self.group_combo.setCurrentIndex(index)
        finally:
            self._loading = False

    def table_selected(self, index, previous):
        if not self._loading and index.isValid():
            self.load_group(self.group_model.rows[index.row()]['id'])

    def combo_selected(self, index):
        if not self._loading and index >= 0:
            self.load_group(self.group_combo.itemData(index))

    def load_group(self, identity):
        if self._loading or not self.batch or identity not in group_ids(self.batch):
            return
        self.ohsp.cancel()
        self._loading = True
        self._level_advice = None
        try:
            if not self.persist_draft():
                return False
            cache_key = (self.task['id'], identity)
            if cache_key not in self._record_cache:
                self._record_cache[cache_key] = self.store.latest_acquisition(self.task['id'], identity)
            record, token = self._record_cache[cache_key]
            records = (record,) if record else ()
            grouped = group_records(self.batch, records)
            measured, actual, comparison, _ = current_measurement(self.batch, identity, grouped)
            draft, pending = self.store.get_draft(self.task['id'], identity)
            group = get_group(self.batch, identity)
            number = display_number(self.batch, identity)
            self.group = identity
            self._clear_peak_preview()
            self._revision += 1
            self._confirm_ready = False
            self.confirm_delay.start()
            self._shown_token = token
            self._displayed_actual = actual
            self._dirty = pending
            self.saved_actual.setText(
                '图中已保存实际  ' + display_levels(actual)
                if pending and actual else '')
            self.saved_actual.setVisible(bool(pending and actual) and not self.plot.focus.isChecked())
            if draft:
                self.levels.set_values(draft.get('actual', ()))
                self.file.set_value(draft.get('path', ''), draft.get('column', ''))
            else:
                self.levels.set_values(actual)
                self.file.set_value(
                    measured.input_file.path if measured is not None and measured.input_file else '',
                    dict(measured.metadata).get('选择的强度列', '') if measured is not None else '')
            advice = level_advice(self.batch, group, self.group_model.rows)
            self._level_advice = advice
            self.levels.set_suggestions(advice.levels)
            self.group_title.setText(f'第{number}组' + (' · 本台匹配基准' if identity == self.batch.anchor_group else ''))
            peaks, previous, error = self.group_peaks(measured, actual, token)
            if measured is not None and comparison is None:
                self.plot.canvas.show_series(
                    [(measured.wavelengths, measured.intensities, '本组混光实测', '#19877d')],
                    ylabel=measured.unit or '实测强度', lock=self.plot.lock.isChecked(), peaks=peaks,
                    keys=('measured',))
            else:
                self.plot.show_data(comparison, self.batch.standard,
                                    group.shape_comparison if advice.source != '已确认组推算' else None, peaks=peaks)
            self.kpi_overlap.setText(f'{comparison.overlap:.2f}%' if comparison else '—')
            self.kpi_rmse.setText(f'{comparison.relative_rmse:.2f}%' if comparison else '—')
            self.kpi_align.setText(
                f'评价 {comparison.wavelengths[0]:g}–{comparison.wavelengths[-1]:g} nm'
                + (f' · ×{comparison.gain:.3f}' if comparison.alignment_sample else '')
                if comparison else '尚无可比较的实测')
            self._peak_feedback = peaks, previous, error
            self.update_peak_advice()
            self.hint.setText(advice.note)
            self.hint.setVisible(bool(self.hint.text()) and not self.plot.focus.isChecked())
            self._navigation_pending = (self.task['id'], identity)
            self.navigation_save.start()
            state = next(r['status'] for r in self.group_model.rows if r['id'] == identity)
            self.group_status.setText(state)
        except Exception as exc:
            self.notify(f'读取分组失败：{exc}')
            if self.group is None:
                self.production.setCurrentWidget(self.welcome)
            return False
        finally:
            if self.group is not None:
                selected = self.group_combo.findData(self.group)
                self.group_table.selectRow(selected)
                self.group_combo.setCurrentIndex(selected)
            self._loading = False
        self.refresh_actions()
        return True

    def group_peaks(self, measured, actual, token):
        if measured is None:
            return None, None, ''
        try:
            peaks = measure_peaks(measured)
        except ValueError as exc:
            return None, None, str(exc)
        previous = None
        if token and token != 'anchor':
            prior = self.store.previous_acquisition(self.task['id'], self.group, token)
            if prior is not None:
                old_levels, old_spectrum = prior.actual_levels, prior.measured
            elif self.group == self.batch.anchor_group:
                old_levels, old_spectrum = self.batch.anchor_levels, self.batch.anchor_measured
            else:
                old_levels, old_spectrum = (), None
            if (old_spectrum is not None and old_levels[:2] + old_levels[3:] == actual[:2] + actual[3:]
                    and old_levels[2] != actual[2]):
                try:
                    previous = old_levels[2], measure_peaks(old_spectrum).ratio
                except ValueError:
                    pass  # An unusable earlier spectrum cannot supply a local slope.
        return peaks, previous, ''

    def update_peak_advice(self):
        peaks, previous, detail = self._peak_feedback
        self._green_trial = None
        self.tolerance.setVisible(peaks is not None)
        if peaks is not None:
            current = self._displayed_actual[2]
            trial, note = green_advice(peaks.ratio, current, self.tolerance.value()/100, previous)
            detail = note
            if trial is not None and trial != current:
                self._green_trial = trial
                self.green_button.setText(f'填入 G {trial}')
        self.green_button.setVisible(self._green_trial is not None)
        self.green_button.setEnabled(self._green_trial is not None and self.refine_button.isEnabled())
        self.kpi_peak_ratio.setText(format_peak_ratio(peaks.ratio) if peaks is not None else '—')
        self.metrics.setText(detail)

    def refresh_actions(self):
        if not hasattr(self, 'save_button'):
            return
        self.bench_light.setVisible(self.batch is None)
        self.bench_light.setEnabled(not self._transition)
        self.engineering.save_button.setEnabled(self.batch is not None and not self._transition)
        peaks = self._tools.get('各路峰高')
        if peaks is not None and self.group in peaks.numbers:
            loading = self.runner.busy('刷新峰高 CSV') or self.runner.busy(f'读取各路峰高 {self._peak_request}')
            peaks.refresh.setText(f'刷新第{peaks.numbers[self.group]}组 CSV')
            peaks.refresh.setEnabled(not self._transition and not loading)
        active = bool(not self._transition and self.task and self.batch and self.task['status'] != '已完成')
        ready = active and not self.task['resume_required']
        busy = self.runner.busy('保存实测') or self.runner.busy('新增分组')
        self.previous_button.setEnabled(bool(self.batch and not self.runner.workers and not self._transition))
        reason = self.levels.invalid_reason() if ready else (
            '本轮已完成，可建立返工轮次' if self.task and self.task['status'] == '已完成' else '请先确认续测条件')
        if ready and not reason and not self.file.path.text().strip():
            reason = '下发采集，或选择本次实测文件'
        self.save_button.setEnabled(ready and not reason and not busy)
        current = next((r for r in self.group_model.rows if r['id'] == self.group), {})
        self.confirm_button.setEnabled(
            ready and not busy and not self._dirty and self._confirm_ready
            and current.get('status') in ('待确认', '待复核'))
        self.configure_groups_action.setEnabled(ready and not busy)
        self.group_import_menu.menuAction().setEnabled(ready and not self.runner.workers)
        self.complete_button.setEnabled(
            ready and not busy and not self._dirty and bool(self.group_model.rows)
            and all(row['status'] == '已确认' for row in self.group_model.rows))
        self.refine_button.setEnabled(ready and not busy and not self._dirty
                                      and bool(self._shown_token) and not self.runner.busy('小步调优'))
        self.green_button.setEnabled(self.refine_button.isEnabled() and self._green_trial is not None)
        self.discard_button.setVisible(bool(ready and self._dirty))
        self.discard_button.setEnabled(not busy)
        self.resume.setVisible(bool(active and self.task['resume_required']))
        self.levels.setEnabled(ready and not busy)
        self.file.setEnabled(ready and not busy)
        self.ohsp.capture.setEnabled(bool(ready and not busy and not self.levels.invalid_reason()))
        available = bool(self.batch and self.group and self._level_advice and self._level_advice.levels)
        self.levels.fill_suggestions.setEnabled(ready and not busy and available)
        self.levels.fill_suggestions.setToolTip(
            self._level_advice.source + ' · 填入后需实测' if available else '本组暂无完整建议档位')
        review = not self._dirty and current.get('status') in ('待确认', '待复核')
        primary = None
        if ready and not busy:
            if self.complete_button.isEnabled():
                primary = self.complete_button
            elif review:
                primary = self.confirm_button
            elif self.save_button.isEnabled() and (self._dirty or current.get('status') != '已确认'):
                primary = self.save_button
            elif not self.file.value()[0] and not self.levels.invalid_reason():
                primary = self.group_capture
            elif available and self.levels.invalid_reason():
                primary = self.levels.fill_suggestions
        for control in (self.save_button, self.confirm_button, self.complete_button, self.group_capture,
                        self.levels.fill_suggestions):
            highlight_button(control, control is primary)
        if self.batch:
            self.group_status.setText(current.get('status', '') if review and ready else
                                      reason or ('输入未保存' if self._dirty else current.get('status', '')))
        if '光源控制' in self._tools:
            self._tools['光源控制'].sync()

    def update_hardware_status(self):
        light_text = f'光源 {self.light.port.port}' if self.light.port else '光源未连接'
        ohsp_text = 'USB 直采' if self.ohsp.usb else 'OHSP 备用'
        self.hardware_chip.setText(f'{light_text} · {ohsp_text}')

    def arm_confirmation(self):
        self._confirm_ready = True
        self.refresh_actions()

    def discard_draft(self):
        if not self.batch or not self._dirty:
            return
        if QMessageBox.question(self, '恢复输入', '放弃本组未提交的输入，恢复最后保存的实测档位和文件？') != QMessageBox.StandardButton.Yes:
            return
        record = self.store.latest_record(self.task['id'], self.group)
        grouped = group_records(self.batch, (record,) if record else ())
        measured, actual, _, _ = current_measurement(self.batch, self.group, grouped)
        value = dict(path=measured.input_file.path if measured and measured.input_file else '',
                     column=dict(measured.metadata).get('选择的强度列', '') if measured else '',
                     actual=list(map(str, actual)) if actual else [''] * 5)
        try:
            self.autosave.stop()
            self.store.save_draft(self.task['id'], self.group, value, pending=False)
            self._dirty = False
            self._persisted_draft = None
            self.refresh_groups()
            self.load_group(self.group)
            self.notify('已恢复保存时的输入')
        except Exception as exc:
            self.notify(f'未恢复：{exc}')

    def save_measurement(self):
        if (self.tabs.currentIndex() != 0 or not self.save_button.isEnabled()
                or self.production.currentWidget() is not self.tuning):
            return
        if not self.persist_draft():
            return
        task_id, group, batch = self.task['id'], self.group, self.batch
        expected, values, context = self.task['revision'], self.current_values(), self.context_key()
        def done(record):
            if self.store.duplicate_source(task_id, record):
                if QMessageBox.question(self, '重复引用',
                        '本台已保存过相同文件内容与测量列。仍作为一次追加记录保存？') != QMessageBox.StandardButton.Yes:
                    self.notify('未追加；输入仍保留')
                    return
            event_id = self.store.commit_measurement(task_id, record, expected, values)
            self._record_cache[(task_id, group)] = (record, event_id)
            self._persisted_draft = None
            self._dirty = False
            self.refresh_groups()
            self.load_group(group)
            self._refresh_peaks()
            self.notify('实测已保存，请核对结果后确认' if record.comparison else f'实测已保存；无法比较：{record.note}')
        self.notify('正在读取实测并比较…')
        self._run('保存实测', lambda: service.compare_measurement(batch, group, values), done, context=context)

    def confirm_next(self):
        if not self.confirm_button.isEnabled():
            return
        # Disable immediately; separate control prevents a save double-click from confirming.
        self.confirm_button.setEnabled(False)
        self._confirm_ready = False
        self.confirm_delay.start()
        try:
            self.store.confirm(self.task['id'], self.group, self.task['revision'],
                               expected_token=self._shown_token)
            self.refresh_groups()
            self.next_pending()
            self.notify('本组已人工确认')
        except Exception as exc:
            self.notify(exc)
        self.refresh_actions()

    def next_pending(self):
        if not self.batch:
            return
        rows = self.store.summaries(self.task['id'], self.batch)
        ids = group_ids(self.batch)
        index = ids.index(self.group) if self.group in ids else -1
        ordered = rows[index + 1:] + rows[:index + 1]
        target = next((r['id'] for r in ordered if r['status'] != '已确认'), None)
        if target is not None:
            self.load_group(target)

    def update_task_identity(self):
        details = [self.task['device']]
        if self.task.get('chassis'):
            details.append('机箱 ' + self.task['chassis'])
        details.extend((f'第{self.task["run_number"]}轮', self.task['template'] or '本台配置'))
        self.identity.setText(' · '.join(details))

    def acknowledge_resume(self):
        if not self.task:
            return
        device = self.task['device']
        if device == '未绑定设备':
            device, accepted = QInputDialog.getText(self, '绑定设备', '设备编号')
            if not accepted:
                return
        if QMessageBox.question(self, '继续本轮', f'确认仍为设备 {device}，测量条件与已保存基准一致？') != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.acknowledge_resume(self.task['id'], device)
            self.task = self.store.get_task(self.task['id'])
            self.update_task_identity()
            self.refresh_actions()
            self.notify('可以继续调测；新实测将追加到本轮')
        except Exception as exc:
            self.notify(exc)

    def complete(self):
        if not self.complete_button.isEnabled():
            return
        try:
            self.store.complete(self.task['id'], self.task['revision'])
            self.task = self.store.get_task(self.task['id'])
            self.notify('本轮已完成 · 可导出报告或开始下一台')
            self.refresh_actions()
        except Exception as exc:
            self.notify(exc)

    def rework(self, identity):
        if not self.flush():
            return
        try:
            previous = self.store.get_task(identity)
            if QMessageBox.question(self, '建立返工轮次',
                                    f'为 {previous["device"]} 新建一轮，并重新进行本台准备？') != QMessageBox.StandardButton.Yes:
                return
            task = self.store.create_task(
                {key: previous[key] for key in ('device', 'product', 'work_order', 'operator')},
                previous['template_id'], parent_id=identity)
            self.open_task(task['id'])
        except Exception as exc:
            self.notify(exc)

    def add_groups(self):
        if not self.batch or self._raise_tool('组配置') or not self.flush():
            return
        dialog = AddGroupsDialog(len(self.batch.groups), self)
        dialog.accepted.connect(lambda: self._add_groups(dialog.position.currentData(), dialog.parsed))
        self._show_tool('组配置', dialog)

    def _add_groups(self, position, values):
        if self._transition or not self.configure_groups_action.isEnabled() or not self.flush():
            return
        task_id, expected, batch, context = self.task['id'], self.task['revision'], self.batch, self.context_key()
        def done(updated):
            self.store.replace_batch(task_id, updated, expected)
            self.batch = updated
            self.refresh_groups()
            self.load_group(self.group)
            self._refresh_peaks()
            self.notify(f'已更新为 {len(updated.groups)} 组')
        self._run('新增分组', lambda: service.add_groups(batch, position, values), done, context=context)

    def refine(self, *, fixed_orange=None, fixed_green=False):
        if not self.refine_button.isEnabled():
            return
        batch, group, task_id = self.batch, self.group, self.task['id']
        context, shown_token = self.context_key(), self._shown_token
        def work():
            from types import SimpleNamespace
            record, token = self.store.latest_acquisition(task_id, group)
            if token != shown_token:
                raise ValueError('当前实测已更新，请重新打开本组后计算。')
            if record is None and group == batch.anchor_group:
                record = SimpleNamespace(measured=batch.anchor_measured, actual_levels=batch.anchor_levels)
            if record is None:
                raise ValueError('请先保存本组实测。')
            return service.refinement(batch, group, record, fixed_orange=fixed_orange, fixed_green=fixed_green)
        def done(result):
            dialog = QDialog(self)
            dialog.setWindowTitle(f'小步调优建议 · {self.identity.text()} · 第{display_number(batch, group)}组')
            fit_window(dialog, 880, 640)
            layout = QVBoxLayout(dialog)
            layout.setSpacing(10)
            plot_card = card('card')
            plot_layout = QVBoxLayout(plot_card)
            plot_layout.setContentsMargins(10, 8, 10, 8)
            plot = SpectrumPlot(show_prediction=True)
            plot.focus.hide()
            plot.show_data(result.before, predicted=result.after)
            plot_layout.addWidget(plot, 1)
            layout.addWidget(plot_card, 1)
            summary_card = card('subtleCard')
            summary_layout = QVBoxLayout(summary_card)
            summary_layout.setContentsMargins(12, 8, 12, 8)
            text = label('\n'.join(
                f'{alias}: {actual} → {suggested}' for alias, actual, suggested in
                zip(DISPLAY_ALIASES, display_channels(result.actual_levels), display_channels(result.suggested_levels)))
                + f'\n\n预测重合度 {result.before.overlap:.2f}% → {result.after.overlap:.2f}%'
                + ('\n' + '\n'.join(result.notes) if result.notes else ''), role='muted')
            text.setWordWrap(True)
            summary_layout.addWidget(text)
            layout.addWidget(summary_card)
            actions = QHBoxLayout()
            actions.addStretch()
            actions.addWidget(button('关闭', dialog.reject))
            def apply():
                if self.apply_prediction(result.suggested_levels, context=context):
                    dialog.accept()
            fill = button('填入建议档位' if result.improved else '保持当前档位', apply, primary=True)
            fill.setEnabled(result.improved)
            actions.addWidget(fill)
            def capture_trial():
                if self.apply_prediction(result.suggested_levels, context=context):
                    dialog.accept()
                    self.light_control()
            trial = button('下发建议并采集…', capture_trial)
            trial.setEnabled(result.improved)
            actions.addWidget(trial)
            layout.addLayout(actions)
            if '小步调优' in self._tools:
                self._tools['小步调优'].close()
            self._show_tool('小步调优', dialog)
        self.notify('正在根据本组最新实测计算小步建议…')
        self._run('小步调优', work, done, context=context)

    def export_report(self):
        if not self.task or not self.batch or self._transition or self.runner.busy('导出报告'):
            return
        task_id = self.task['id']
        output = QFileDialog.getExistingDirectory(self, '选择报告保存目录')
        if not output or not self.flush():
            return
        selection = self.store.report_selection(task_id)
        def work():
            identity, snapshot = self.store.prepare_report(task_id, selection)
            try:
                path = service.export_report(output, snapshot['batch'], snapshot['records'],
                                             snapshot['job'], snapshot['final_only'])
                self.store.finish_report(identity, path)
                return path
            except Exception as exc:
                self.store.finish_report(identity, error=str(exc))
                raise
        self.notify('报告正在独立进程中生成，可继续查看记录…')
        self._run('导出报告', work, lambda path: self.notify(f'报告已保存：{path}'))

    def import_group_files(self, *, directory=False):
        if not self.group_import_menu.menuAction().isEnabled() or not self.flush():
            return
        path = (QFileDialog.getExistingDirectory(self, '选择本轮光谱目录') if directory else
                QFileDialog.getOpenFileName(self, '选择实测档位表', '', '实测档位表 (*.csv)')[0])
        if not path:
            return
        from production_group_import import prepare_groups
        batch, task_id = self.batch, self.task['id']
        revision, context = self.task['revision'], self.context_key()

        def preview(prepared):
            if self._close_pending:
                return
            device = prepared.device or '未填写'
            count = len(prepared.drafts)
            kind = '组实测及五路档位' if prepared.records else '组光谱草稿，需补填实测档位'
            message = (f'来源：{prepared.source.name}（设备 {device}）\n'
                       f'目标：{self.identity.text()}\n\n读取到 {count} {kind}。已有实测、草稿或确认的组将跳过。')
            if QMessageBox.question(self, '导入到本轮调测', message) != QMessageBox.StandardButton.Yes:
                return
            self.centralWidget().setEnabled(False)
            def done(groups):
                self._record_cache.clear()
                self.refresh_groups()
                self.load_group(groups[0] if groups else self.group)
                self._refresh_peaks()
                self.notify(f'已导入 {len(groups)} 组，跳过 {count-len(groups)} 组')
            self._run('写入分组', lambda: self.store.import_groups(task_id, revision, prepared), done)

        self.notify('正在读取分组光谱…')
        self._run('读取分组文件', lambda: prepare_groups(path, batch), preview, context=context)

    def import_records(self):
        if self.runner.busy('导入预览') or self.runner.busy('导入记录') or not self.flush():
            return
        path, _ = QFileDialog.getOpenFileName(self, '导入旧记录', '', '会话与完整记录 (*.json)')
        if not path:
            return
        from production_migration import preview_record, import_preview
        cancel = threading.Event()
        self._import_cancel = cancel
        self.cancel_import.show()
        self.notify('正在读取并核验旧记录…')
        def preview_done(value):
            conflicts = value.get('conflicts', [])
            summary = value.get('summary', {})
            text = (f'设备任务 {summary.get("tasks", 0)} 个，分组 {summary.get("groups", 0)} 组\n'
                    f'实测 {summary.get("measurements", 0)} 条，草稿 {summary.get("drafts", 0)} 份\n'
                    f'本次新增任务 {summary.get("added_tasks", 0)} 个，新增实测 {summary.get("added_measurements", 0)} 条\n'
                    f'已存在实测 {summary.get("skipped", 0)} 条')
            if conflicts:
                self.show_text('导入冲突', text + '\n\n' + '\n'.join(map(str, conflicts)))
                return
            if QMessageBox.question(self, '确认导入', text + '\n\n原文件保留。继续导入？') != QMessageBox.StandardButton.Yes:
                return
            if not self.flush():
                return
            self._context += 1
            self.tuning.setEnabled(False)
            self.preparation.setEnabled(False)
            self._import_cancel = cancel
            self.cancel_import.show()
            self._run('导入记录', lambda: import_preview(self.store, value, cancel.is_set), import_done)
        def import_done(result):
            if self.task:
                self._record_cache.clear()
                self._persisted_draft = None
                self._dirty = False  # local pending values were flushed before import and preserved transactionally
                self.open_task(self.task['id'], show=False)
            self.history.refresh()
            self.engineering.refresh()
            self.tabs.setCurrentIndex(1)
            self.notify(f'导入完成 · 新增 {result["added_tasks"]} 个任务、'
                        f'{result["added_measurements"]} 条实测')
        self._run('导入预览', lambda: preview_record(path, self.store, cancel.is_set), preview_done)

    def cancel_import_job(self):
        if self._import_cancel:
            self._import_cancel.set()
            self.notify('正在取消，未提交内容将回滚…')

    def backup(self):
        if self.runner.busy('备份记录库'):
            return
        path, _ = QFileDialog.getSaveFileName(
            self, '备份记录库', f'生产记录_{datetime.now():%Y%m%d_%H%M%S}.sqlite3', '记录库 (*.sqlite3)')
        if path and self.flush():
            self._run('备份记录库', lambda: self.store.backup(path),
                      lambda result: self.notify(f'备份已保存：{result}'))

    def restore_backup(self):
        if self.runner.workers:
            self.notify('请等待当前任务完成后恢复备份。')
            return
        path, _ = QFileDialog.getOpenFileName(self, '恢复记录库备份', '', '记录库备份 (*.sqlite3)')
        if not path:
            return
        if QMessageBox.question(self, '恢复备份',
                '将备份校验为一个新的本机记录库。当前库保留，下次启动使用恢复库。继续？') != QMessageBox.StandardButton.Yes:
            return
        if not self.flush():
            return
        from production_backup import restore_copy
        def done(result):
            self.notify(f'已恢复 {result["tasks"]} 个任务。请关闭后重新启动；当前库已保留。')
            self._close_pending = True
        self.centralWidget().setEnabled(False)
        self.notify('正在校验并恢复备份…')
        self._run('恢复备份', lambda: restore_copy(path), done)

    def recover_preparation(self):
        items = self.store.preference('import_recovery_drafts', [])
        if not items:
            self.notify('没有导入的准备草稿。')
            return
        labels = [f'{index + 1}. {value.get("job", {}).get("device") or "未绑定设备"} · '
                  f'{Path(value["path"]).name}' for index, value in enumerate(items)]
        selected, ok = QInputDialog.getItem(self, '恢复准备草稿', '选择导入来源', labels, editable=False)
        if not ok or not self.flush():
            return
        value = items[labels.index(selected)]
        device, ok = QInputDialog.getText(self, '确认草稿所属设备', '设备编号（仅用于同一台光源）',
                                         text=value.get('job', {}).get('device', ''))
        if not ok or not device.strip():
            return
        try:
            job = dict(value.get('job', {}), device=device.strip())
            task = self.store.create_task(job, value.get('template_id'))
            self.store.save_preparation(task['id'], value['preparation'])
            self.open_task(task['id'])
        except Exception as exc:
            self.notify(exc)

    def save_template(self):
        if not self.batch:
            self.notify('先完成本台基准准备，再保存产品模板。')
            return
        name, ok = QInputDialog.getText(self, '保存模板草稿', '模板名称')
        if ok:
            try:
                self.store.save_template_draft(name, service.template_for(self.batch))
                self.engineering.refresh()
                self.notify('模板草稿已保存；发布后可用于下一台')
            except Exception as exc:
                self.notify(exc)

    def publish_template(self, identity):
        try:
            self.store.publish_template(identity)
            self.engineering.refresh()
            self.notify('模板版本已发布')
        except Exception as exc:
            self.notify(exc)

    def show_text(self, title, text):
        if self._raise_tool(title):
            self._tools[title].findChild(QPlainTextEdit).setPlainText(text)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        fit_window(dialog, 720, 500)
        layout = QVBoxLayout(dialog)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(text)
        layout.addWidget(view)
        layout.addWidget(button('关闭', dialog.accept))
        self._show_tool(title, dialog)

    def show_consistency(self):
        if not self.batch or self._transition or self._raise_tool('各路峰高'):
            return
        from qt_channel_consistency import ChannelConsistencyDialog
        dialog = ChannelConsistencyDialog(({}, {}, {}, (), {}), self, anchor_group=self.batch.anchor_group)
        dialog.setWindowTitle(f'各路峰高 · {self.identity.text()}')
        dialog.summary.setText('正在读取实测峰高…')
        def navigate(group):
            if not self._transition and self.centralWidget().isEnabled() and self.load_group(group):
                self.tabs.setCurrentIndex(0)
                if self.isMinimized():
                    self.showNormal()
                self.raise_()
                self.activateWindow()
                return True
        dialog.group_requested.connect(navigate)
        dialog.capture_requested.connect(lambda group: self.light_control() if navigate(group) else None)
        dialog.refresh_requested.connect(self._preview_peak_csv)
        self._show_tool('各路峰高', dialog)
        self._refresh_peaks()

    def _clear_peak_preview(self):
        dialog = self._tools.get('各路峰高')
        if dialog is not None:
            dialog.clear_preview()

    def _preview_peak_csv(self):
        dialog = self._tools.get('各路峰高')
        if dialog is None or self._transition or self.runner.busy('刷新峰高 CSV'):
            return
        dialog.clear_preview()
        group, batch, values = self.group, self.batch, self.current_values()
        context, request = self.context_key(), self._peak_request
        def message(text):
            dialog.source_note.setText(text)
            dialog.source_note.setVisible(dialog.mixed)
        if not values['path']:
            message('请在主窗口选择当前组的实测 CSV')
            return
        message(f'正在读取第{display_number(batch, group)}组 CSV…')
        def work():
            try:
                return service.preview_peaks(batch, group, values), ''
            except (ValueError, OSError) as exc:
                return None, str(exc)
        def done(result):
            if (self._tools.get('各路峰高') is not dialog or self.context_key() != context
                    or self._peak_request != request):
                return
            pair, error = result
            if error:
                message(f'刷新失败 · {error}（表内为已保存记录）')
            else:
                dialog.preview_csv(group, pair, Path(values['path']).name)
        self._run('刷新峰高 CSV', work, done)

    def _refresh_peaks(self):
        dialog = self._tools.get('各路峰高')
        if dialog is None:
            return
        from channel_consistency import collect
        task_id, batch = self.task['id'], self.batch
        self._peak_request += 1
        request = self._peak_request
        def done(data):
            if self._tools.get('各路峰高') is dialog and self._peak_request == request:
                dialog.set_data(data)
        self._run(f'读取各路峰高 {request}', lambda: collect(batch, self.store.latest_records(task_id)), done)

    def show_levels(self):
        if not self.batch:
            return
        task_id, batch = self.task['id'], self.batch
        rows = tuple(self.group_model.rows)
        def work():
            records = group_records(batch, self.store.latest_records(task_id))
            lines = ['\t'.join(('组', '类型', *DISPLAY_ALIASES))]
            for group in batch.groups:
                number = display_number(batch, group.number)
                advice = level_advice(batch, group, rows)
                lines.append('\t'.join(map(str, (number, advice.source or '建议',
                                                  *display_channels(advice.levels or ('—',) * 5)))))
                _, actual, _, _ = current_measurement(batch, group.number, records)
                lines.append('\t'.join(map(str, (number, '实际', *display_channels(actual or ('—',) * 5)))))
            return '\n'.join(lines)
        self.notify('正在读取本台档位…')
        title = f'全部档位表 · {self.identity.text()}'
        self._run('读取档位表', work, lambda text: self.show_text(title, text),
                  context=self.context_key())

    def show_metrics(self):
        if not self.batch:
            return
        from report_metadata import read_table_metrics, DEFINITIONS
        record = self._record_cache.get((self.task['id'], self.group), (None, ''))[0]
        records = group_records(self.batch, (record,) if record else ())
        measured, _, _, _ = current_measurement(self.batch, self.group, records)
        target = read_table_metrics({'metadata_rows': self.batch.standard.metadata})
        actual = read_table_metrics({'metadata_rows': measured.metadata if measured else ()})
        self.show_text(f'仪器表格指标 · {self.identity.text()} · 第{display_number(self.batch, self.group)}组',
                       '指标\t对照基准\t实测\n' + '\n'.join(
            f'{d.label}\t{target[d.key].display}\t{actual[d.key].display}' for d in DEFINITIONS))

    def show_measurements(self):
        if self.task and self.group:
            task_id, group = self.task['id'], self.group
            def work():
                records = self.store.records(task_id, group)
                return '\n'.join(
                    f'{r.created_at}\n实际  {display_levels(r.actual_levels)}\n'
                    + (f'重合 {r.comparison.overlap:.2f}%' if r.comparison else '无法比较')
                    for r in records) or '暂无追加实测；基准组保留本台准备时的真实测量。'
            self.notify('正在读取本组测量历史…')
            title = f'测量历史 · {self.identity.text()} · 第{display_number(self.batch, group)}组'
            self._run('读取测量历史', work, lambda text: self.show_text(title, text),
                      context=self.context_key())

    def show_reports(self, identity):
        reports = self.store.reports(identity)
        self.show_text('报告记录', '\n\n'.join(
            f'{r["created_at"]} · {r["state"]}\n{r["path"] or r["error"]}' for r in reports) or '尚未导出报告')

    def show_calibration(self):
        if not self.batch:
            self.notify('先完成本台标定。')
            return
        from qt_engineering import CalibrationDialog
        key = ('标定', self.task['id'])
        if not self._raise_tool(key):
            dialog = CalibrationDialog(self.batch, self)
            dialog.setWindowTitle(f'本台标定光谱 · {self.identity.text()}')
            self._show_tool(key, dialog)

    def single_analysis(self):
        from qt_engineering import AnalysisDialog
        if not self._raise_tool('单组分析'):
            self._show_tool('单组分析', AnalysisDialog(self))

    def light_control(self):
        dialog = self._tools.get('光源控制')
        if hasattr(dialog, 'form') or getattr(dialog, 'capture_title', ''):
            if dialog.runner.workers:
                self.notify('光源正由其他采集操作使用，请待完成后从此处重试。')
                return
            dialog.close()
        if not self._transition and not self._raise_tool('光源控制'):
            from qt_light_control import LightControl
            self._show_tool('光源控制', LightControl(self))

    def capture_file(self, owner, field, title, **options):
        self.capture_for(owner, title, lambda path, _: field.set_value(path),
                         state=field.value, **options)

    def capture_for(self, owner, title, received, **options):
        if self._transition:
            return
        dialog = self._tools.get('光源控制')
        if dialog:
            if dialog.runner.workers:
                message = '光源正由其他采集操作使用，请待完成后从此处重试。'
                self.notify(message)
                if hasattr(owner, 'status'):
                    owner.status.setText(message)
                return
            dialog.close()
        self.ohsp.cancel()
        from qt_light_control import LightControl
        dialog = LightControl(self, title=title, received=received, **options)
        if isinstance(owner, QDialog):
            owner.finished.connect(dialog.close)
        self._show_tool('光源控制', dialog)

    def preparation_capture(self, form, key, task_id=None):
        if (self._transition or not self.task or task_id and task_id != self.task['id']
                or self.runner.workers):
            form.status.setText('请在当前设备准备就绪后采集。')
            return
        from qt_calibration_capture import PreparationCapture
        dialog = self._tools.get('光源控制')
        if dialog and getattr(dialog, 'form', None) is not form:
            if dialog.runner.workers:
                form.status.setText('光源正在执行操作，请稍后再试。')
                return
            dialog.close()
            dialog = None
        self.ohsp.cancel()
        if dialog is None:
            dialog = PreparationCapture(self, form, key)
            if task_id is not None:
                form.window().finished.connect(dialog.close)
            self._show_tool('光源控制', dialog)
        else:
            if not dialog.runner.workers:
                dialog.select(key)
            self._raise_tool('光源控制')

    def batch_analysis(self):
        from qt_batch_compare import BatchComparisonDialog
        if not self._raise_tool('批次对比'):
            self._show_tool('批次对比', BatchComparisonDialog(self))

    def green_tuning(self):
        from qt_green_tuning import GreenTuningDialog
        from green_tuning_history import task_readings
        store = self.store
        task_id = self.task['id'] if self.task else None
        key = ('逐组调绿峰', task_id, self.batch is not None)
        if self._raise_tool(key):
            return
        def load_current():
            return task_readings(store, task_id)
        dialog = GreenTuningDialog(load_current if task_id and self.batch else None, self, store=store)
        if self.task:
            dialog.setWindowTitle(f'逐组调绿峰 · {self.identity.text()}')
        self._show_tool(key, dialog)

    def export_engineering_records(self):
        if self.runner.busy('导出工程记录') or self._transition:
            return
        if not self.batch:
            self.notify('请先打开已建立基准的设备任务。')
            return
        task_id = self.task['id']
        output = QFileDialog.getExistingDirectory(self, '导出建议、实测与MATLAB数组')
        if not output or not self.flush():
            return
        selection = self.store.report_selection(task_id, include_drafts=True)
        from production_workflow import empty_production
        from group_transfer import export_transfer_session
        def work():
            snapshot = self.store.read_report_snapshot(task_id, selection)
            batch = snapshot['batch']
            production = empty_production()
            production['jobs'][batch.identity] = snapshot['job']
            production['selected'] = batch.identity
            production['positions'][batch.identity] = selection['task']['selected_group']
            return export_transfer_session(output, (batch,), snapshot['records'],
                                           active_id=batch.identity, production=production,
                                           drafts={batch.identity: selection['drafts']})
        self.notify('正在导出本台建议与实测记录…')
        self._run('导出工程记录', work,
            lambda value: self.notify(f'建议与记录已导出：{value}'))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'group_table'):
            show_sidebar = self.width() >= 1040 and not self.plot.focus.isChecked()
            self.sidebar_panel.setVisible(show_sidebar)
            self.group_table.setVisible(show_sidebar)

    def closeEvent(self, event):
        self.ohsp.cancel()
        light = self._tools.get('光源控制')
        if hasattr(light, 'form') and light.runner.busy('标定采集'):
            light.cancel_capture()
        if light and light.runner.busy('下发采集'):
            light.stop_capture.set()
        if not self.flush():
            event.ignore()
            return
        if (self.runner.workers or self.light.runner.workers or self.ohsp.runner.workers or self._callback_depth or
                any(tool.runner.workers for tool in self._tools.values() if hasattr(tool, 'runner'))):
            self._close_pending = True
            self.notify('正在完成后台任务并保存记录，完成后退出…')
            event.ignore()
            return
        for dialog in list(self._tools.values()):
            dialog.close()
        self.light.disconnect()
        self.store.set_preference('window_size', (self.width(), self.height()))
        event.accept()
