"""Qt presentation primitives; no task persistence or calculation ownership."""
from pathlib import Path
from datetime import datetime

from PySide6.QtCore import (
    Qt, Signal, QTimer, QObject, QRunnable, Slot, QThreadPool, QSignalBlocker, QSize, QRect, QPointF,
)
from PySide6.QtGui import QIntValidator, QFont, QPainter, QColor, QPolygonF
from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QGridLayout, QLabel, QLineEdit,
    QPushButton, QFileDialog, QComboBox, QApplication, QSizePolicy, QListView,
    QStyledItemDelegate, QProxyStyle, QStyle, QButtonGroup, QLayout,
)

from calibration_groups import DISPLAY_CHANNELS, GROUP_CHANNELS, display_channels

CHANNELS = tuple(channel[:3] for channel in GROUP_CHANNELS)
STYLE = """
QWidget { font-family: 'Microsoft YaHei UI'; font-size: 13px; color: #243b40; }
QMainWindow, QDialog { background: #f3f5f5; }
QLabel#title { font-size: 20px; font-weight: 600; }
QLabel#muted { color: #52696e; }
QLabel#error { color: #a73729; }
QLabel#status { padding: 7px 10px; background: #e8efee; border-radius: 4px; }
QPushButton { background: #ffffff; border: 1px solid #acbcbe; border-radius: 4px;
 padding: 7px 13px; min-height: 18px; }
QPushButton:hover { background: #eaf2f1; border-color: #487b77; }
QPushButton:pressed { background: #cfe2df; }
QPushButton:focus { border: 2px solid #267f78; padding: 6px 12px; }
QPushButton:disabled { color: #879698; background: #eef1f1; border-color: #d7dfdf; }
QPushButton[primary="true"] { background: #236e68; color: white; border-color: #236e68; }
QPushButton[primary="true"]:hover { background: #185e59; }
QPushButton[primary="true"]:disabled { background: #b2c5c2; border-color: #b2c5c2; color: #f7f9f9; }
QPushButton[choice="true"] { padding: 7px 10px; font-weight: 600; }
QPushButton[choice="true"]:focus { padding: 6px 9px; }
QPushButton[choice="true"]:checked { background: #236e68; color: white; border-color: #236e68; }
QPushButton[choice="true"]:checked:hover { background: #185e59; }
QPushButton[choice="true"]:checked:focus { border-color: #113e39; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: white; border: 1px solid #b7c6c8;
 border-radius: 4px; padding: 6px; min-height: 20px; selection-background-color: #236e68; }
QLineEdit:focus, QComboBox:focus { border: 2px solid #267f78; padding: 5px; }
QComboBox { padding-right: 26px; }
QComboBox:focus { padding-right: 25px; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; width: 22px;
 border-left: 1px solid #d5dfe0; }
QComboBox::down-arrow { image: none; width: 0px; height: 0px; }
QComboBox QAbstractItemView { background: white; color: #243b40; border: 1px solid #acbcbe;
 outline: 0; selection-background-color: #236e68; selection-color: white; }
QComboBox QAbstractItemView::item:selected { background: #236e68; color: white; }
QLineEdit:read-only { background: #edf2f2; }
QTabWidget::pane { border: 0px; background: #f3f5f5; }
QTabBar::tab { padding: 12px 25px; border-bottom: 3px solid transparent; }
QTabBar::tab:selected { color: #17655f; border-bottom: 3px solid #236e68; font-weight: 600; }
QTableView { background: white; border: 1px solid #d5dfe0; gridline-color: #edf1f1;
 selection-background-color: #dcece9; selection-color: #174c48; alternate-background-color: #f7f9f9; }
QHeaderView::section { background: #eaf0ef; padding: 9px 5px; border: 0; font-weight: 500; }
QHeaderView::section:vertical { padding: 2px 5px; }
QGroupBox { background: #fff; border: 1px solid #d5dfe0; border-radius: 5px;
 margin-top: 14px; padding: 12px; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
QScrollArea { border: 0; background: transparent; }
QToolTip { background: #243b40; color: white; border: 0; padding: 5px; }
QSplitter::handle { background: #e4ebeb; }
"""


def button(text, callback=None, *, primary=False):
    widget = QPushButton(text)
    widget.setProperty('primary', primary)
    widget.setAutoDefault(False)
    if callback:
        widget.clicked.connect(callback)
    return widget


def label(text='', *, role=None):
    widget = QLabel(text)
    if role:
        widget.setObjectName(role)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    return widget


def highlight_button(widget, active):
    if widget.property('primary') != active:
        widget.setProperty('primary', active)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


def fit_window(widget, width, height):
    """Keep client area plus native borders within the current screen's work area."""
    available = widget.screen().availableGeometry()
    widget.resize(min(width, max(widget.minimumWidth(), available.width()-32)),
                  min(height, max(widget.minimumHeight(), available.height()-64)))
    widget.move(available.x() + max(0, (available.width()-widget.width())//2),
                available.y() + max(0, (available.height()-widget.height()-32)//2))


class _ComboStyle(QProxyStyle):
    def __init__(self, parent):
        super().__init__('Fusion')
        self.setParent(parent)

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_ComboBox_Popup:
            # Use an ordinary list below/above the field, not menu-style scrollers.
            return 0
        return super().styleHint(hint, option, widget, returnData)


class _ComboDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width() + 20, max(32, size.height() + 12))


class ComboBox(QComboBox):
    """Popup row metrics come from the same delegate used to render the list."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._popup_style = _ComboStyle(self)
        self.setStyle(self._popup_style)
        view = QListView(self)
        view.setUniformItemSizes(True)
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setView(view)
        self.setItemDelegate(_ComboDelegate(self))
        self.setMaxVisibleItems(10)
        self.currentTextChanged.connect(self.setToolTip)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(min(360, max(110, size.width())))
        return size

    def minimumSizeHint(self):
        size = self.sizeHint()
        size.setWidth(min(240, size.width()))
        return size

    def paintEvent(self, event):
        super().paintEvent(event)
        # The stylesheet owns the drop-down border; paint a DPI-independent indicator.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#60777c' if self.isEnabled() else '#a6b3b5'))
        x = self.width()-12 if self.layoutDirection() == Qt.LayoutDirection.LeftToRight else 12
        y = self.height()/2
        painter.drawPolygon(QPolygonF((QPointF(x-4, y-2), QPointF(x+4, y-2), QPointF(x, y+2))))
        painter.end()

    def showPopup(self):
        if self.count():
            # Long template names can widen the popup without stretching the whole page.
            width = max(self.width(), self.view().sizeHintForColumn(0) + 26)
            self.view().setMinimumWidth(min(width, self.screen().availableGeometry().width() - 32))
        super().showPopup()

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            # Scrolling a page should never change the task group or algorithm.
            event.ignore()


class ChoiceButtons(QWidget):
    """Small exclusive choices remain visible and never open a popup over the chart."""
    currentIndexChanged = Signal(int)

    def __init__(self, options, title, parent=None):
        super().__init__(parent)
        self.setAccessibleName(title)
        self._options = tuple(options)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        for index, (text, value, tip) in enumerate(self._options):
            control = button(text)
            control.setCheckable(True)
            control.setProperty('choice', True)
            control.setAccessibleName(f'{title}：{text}')
            control.setToolTip(tip)
            self._group.addButton(control, index)
            layout.addWidget(control)
        self._group.button(0).setChecked(True)
        self._group.idToggled.connect(
            lambda index, checked: self.currentIndexChanged.emit(index) if checked else None)

    def currentIndex(self):
        return self._group.checkedId()

    def currentData(self):
        return self._options[self.currentIndex()][1]

    def setCurrentIndex(self, index):
        control = self._group.button(index)
        if control is not None:
            control.setChecked(True)


class WrapLayout(QLayout):
    """Lay out whole control groups, wrapping before a group would be clipped."""
    def __init__(self, parent=None, spacing=8):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), measure=True)

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size

    def sizeHint(self):
        items = [item for item in self._items if not item.isEmpty()]
        return QSize(sum(i.sizeHint().width() for i in items) + self.spacing()*max(0, len(items)-1),
                     max((i.sizeHint().height() for i in items), default=0))

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, measure=False)

    def _arrange(self, rect, *, measure):
        x, y, row_height = rect.x(), rect.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint().expandedTo(item.minimumSize())
            if row_height and x + size.width() > rect.x() + rect.width():
                x = rect.x()
                y += row_height + self.spacing()
                row_height = 0
            if not measure:
                item.setGeometry(QRect(x, y, size.width(), size.height()))
            x += size.width() + self.spacing()
            row_height = max(row_height, size.height())
        return y + row_height - rect.y()


class FileInput(QWidget):
    """Explicit file/column input with drag-drop, directory memory and blank column."""
    changed = Signal()
    directory = ''

    def __init__(self, *, column=True, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.path = QLineEdit()
        self.path.setPlaceholderText('选择或拖入 CSV 文件')
        self.path.setAccessibleName('光谱文件路径')
        self.path.textChanged.connect(self.path.setToolTip)
        self.path.textChanged.connect(self.changed)
        self.column = QLineEdit()
        self.column.setAccessibleName('强度列号')
        self.column.setPlaceholderText('列号')
        self.column.setToolTip('强度列号从1开始；多列文件须明确选择。')
        self.column.setValidator(QIntValidator(1, 999, self))
        self.column.setMaximumWidth(66)
        self.column.textChanged.connect(self.changed)
        layout.addWidget(self.path, 1)
        if column:
            layout.addWidget(self.column)
        layout.addWidget(button('选择…', self.choose))

    def choose(self):
        dialog = QFileDialog(self, '选择光谱文件', self.path.text() or self.directory)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilters(['光谱文件 (*.csv *.txt *.tsv)', '所有文件 (*)'])
        dialog.setViewMode(QFileDialog.ViewMode.Detail)
        if dialog.exec() and dialog.selectedFiles():
            path = dialog.selectedFiles()[0]
            FileInput.directory = str(Path(path).parent)
            self.set_value(path)
            try:
                stamp = datetime.fromtimestamp(Path(path).stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
                self.path.setToolTip(f'{path}\n文件修改时间：{stamp}')
            except OSError:
                self.path.setToolTip(path)

    def value(self):
        return self.path.text().strip(), self.column.text().strip()

    def set_value(self, path='', column=''):
        previous = self.value()
        with QSignalBlocker(self.path), QSignalBlocker(self.column):
            self.path.setText(str(path))
            self.column.setText(str(column))
        self.path.setToolTip(self.path.text())
        if previous != self.value():
            self.changed.emit()

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            self.set_value(urls[0].toLocalFile())
            event.acceptProposedAction()


class LevelInputs(QWidget):
    changed = Signal()
    fill_requested = Signal()

    def __init__(self, parent=None, *, show_suggestions=True):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        edits, suggestions = {}, {}
        suggestion_title = label('建议', role='muted')
        grid.addWidget(suggestion_title, 1, 0)
        suggestion_title.setVisible(show_suggestions)
        grid.addWidget(label('实际'), 2, 0)
        for i, (key, alias, color, _) in enumerate(DISPLAY_CHANNELS, 1):
            grid.addWidget(label(f'{alias} {color}'), 0, i)
            suggestion = label('—', role='muted')
            suggestion.setFont(QFont('Consolas', 12))
            grid.addWidget(suggestion, 1, i)
            suggestion.setVisible(show_suggestions)
            suggestions[key] = suggestion
            edit = QLineEdit()
            edit.setFont(QFont('Consolas', 12))
            edit.setValidator(QIntValidator(0, 4095, self))
            edit.setPlaceholderText('未记录')
            edit.setAccessibleName(f'{alias}实际档位')
            edit.textChanged.connect(self.changed)
            grid.addWidget(edit, 2, i)
            grid.setColumnStretch(i, 1)
            edits[key] = edit
        # Qt traverses the creation order. Programmatic callers index these by stored order.
        self.edits = [edits[key] for key, _, _ in CHANNELS]
        self.suggestions = [suggestions[key] for key, _, _ in CHANNELS]
        self.setFocusProxy(edits[DISPLAY_CHANNELS[0][0]])
        self.paste = button('粘贴五路', self.paste_levels)
        self.paste.setToolTip('五个数值按 R/A/G/B/UV 顺序粘贴；带通道名时可按任意顺序。')
        grid.addWidget(self.paste, 2, 6)
        self.fill_suggestions = button('填入建议', self.fill_requested.emit)
        self.fill_suggestions.setToolTip('将建议填入本组输入；调光后选择本次实测文件再保存。')
        grid.addWidget(self.fill_suggestions, 1, 6)
        self.fill_suggestions.hide()
        self.error = label('', role='error')
        self.error.setWordWrap(True)
        self.error.hide()
        self.changed.connect(self.clear_error)
        grid.addWidget(self.error, 3, 1, 1, 6)

    def clear_error(self):
        self.error.clear()
        self.error.hide()

    def paste_levels(self):
        from production_workflow import parse_level_paste
        try:
            values = parse_level_paste(QApplication.clipboard().text())
            self.set_values(values)
            self.clear_error()
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()

    def values(self):
        return tuple(edit.text().strip() for edit in self.edits)

    def set_values(self, values=()):
        previous = self.values()
        values = tuple(values or ())
        if len(values) > 5:
            raise ValueError('只能填写五路档位。')
        self.clear_error()
        for edit, value in zip(self.edits, values + ('',) * (5-len(values))):
            with QSignalBlocker(edit):
                edit.setText('' if value is None else str(value))
        if previous != self.values():
            self.changed.emit()

    def set_suggestions(self, values=()):
        values = tuple(values or ())
        for widget, value in zip(self.suggestions, values + (None,) * (5-len(values))):
            widget.setText('—' if value is None else str(value))

    def invalid_reason(self):
        for (_, alias, _, _), edit in zip(DISPLAY_CHANNELS, display_channels(self.edits)):
            if not edit.text().strip():
                return f'请填写 {alias} 实际档位'
            if not edit.hasAcceptableInput():
                return f'{alias} 须为0–4095整数'
        return ''


class WorkerSignals(QObject):
    finished = Signal(str, object, object)


class Worker(QRunnable):
    def __init__(self, key, function):
        super().__init__()
        self.key, self.function = key, function
        self.signals = WorkerSignals()

    @Slot()
    def run(self):
        try:
            self.signals.finished.emit(self.key, self.function(), None)
        except Exception as exc:
            from runtime_support import log_exception
            log_exception('生产后台任务：' + self.key)
            self.signals.finished.emit(self.key, None, exc)


class TaskRunner(QObject):
    """Keep workers alive, marshal delivery to GUI thread, isolate per-operation busy state."""
    completed = Signal(str, object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.workers = {}

    def submit(self, key, function):
        if key in self.workers:
            return False
        worker = Worker(key, function)
        self.workers[key] = worker
        worker.signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self.pool.start(worker)
        return True

    @Slot(str, object, object)
    def _finished(self, key, result, error):
        self.workers.pop(key, None)
        self.completed.emit(key, result, error)

    def busy(self, key):
        return key in self.workers
