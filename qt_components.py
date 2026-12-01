"""Qt presentation primitives; no task persistence or calculation ownership."""
from pathlib import Path
from datetime import datetime

from PySide6.QtCore import (
    Qt, Signal, QTimer, QObject, QRunnable, Slot, QThreadPool, QSignalBlocker, QSize, QRect, QPointF, QEvent,
)
from PySide6.QtGui import QIntValidator, QFont, QPainter, QColor
from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QGridLayout, QLabel, QLineEdit, QFrame,
    QPushButton, QFileDialog, QComboBox, QApplication, QSizePolicy, QListView,
    QStyledItemDelegate, QProxyStyle, QStyle, QButtonGroup, QLayout,
)

from calibration_groups import DISPLAY_CHANNELS, GROUP_CHANNELS, display_channels

CHANNELS = tuple(channel[:3] for channel in GROUP_CHANNELS)
CHANNEL_COLORS = {
    'red': '#EF4444',
    'orange': '#F97316',
    'green': '#22C55E',
    'blue': '#3B82F6',
    'violet': '#8B5CF6',
}

THEME_TOKENS = {
    'light': {
        'bg': '#F4F5F7',
        'surface': '#FFFFFF',
        'surface_alt': '#F9FAFB',
        'surface_muted': '#F1F3F6',
        'border': '#E4E7EC',
        'border_strong': '#CFD5DE',
        'text': '#101828',
        'text_muted': '#667085',
        'text_disabled': '#98A2B3',
        'primary': '#0F766E',
        'primary_hover': '#0B5E57',
        'primary_pressed': '#084C46',
        'primary_soft': '#ECFDF8',
        'primary_border': '#99E0D4',
        'primary_disabled': '#B7D1CC',
        'primary_fg': '#FFFFFF',
        'selection_bg': '#ECFDF8',
        'selection_fg': '#0F766E',
        'danger': '#DC2626',
        'danger_soft': '#FEF2F2',
        'success': '#16A34A',
        'success_soft': '#ECFDF3',
        'warn': '#D97706',
        'warn_soft': '#FFFAEB',
        'plot_bg': '#FFFFFF',
        'plot_grid': '#F2F4F7',
        'plot_tick': '#667085',
        'plot_ref': '#1D2939',
        'plot_meas': '#0F766E',
        'plot_pred': '#D97706',
        'tooltip_bg': '#101828',
        'tooltip_fg': '#FFFFFF',
    },
    'dark': {
        'bg': '#0D1014',
        'surface': '#151920',
        'surface_alt': '#1B2029',
        'surface_muted': '#232934',
        'border': '#252C37',
        'border_strong': '#343D4B',
        'text': '#F2F4F7',
        'text_muted': '#98A2B3',
        'text_disabled': '#667085',
        'primary': '#14B8A6',
        'primary_hover': '#2DD4BF',
        'primary_pressed': '#0D9488',
        'primary_soft': '#142F30',
        'primary_border': '#1F6A64',
        'primary_disabled': '#244A47',
        'primary_fg': '#042F2E',
        'selection_bg': '#142F30',
        'selection_fg': '#5EEAD4',
        'danger': '#F87171',
        'danger_soft': '#3E1F23',
        'success': '#4ADE80',
        'success_soft': '#162F22',
        'warn': '#FBBF24',
        'warn_soft': '#362A13',
        'plot_bg': '#151920',
        'plot_grid': '#1E242E',
        'plot_tick': '#98A2B3',
        'plot_ref': '#93C5FD',
        'plot_meas': '#2DD4BF',
        'plot_pred': '#FBBF24',
        'tooltip_bg': '#232934',
        'tooltip_fg': '#F2F4F7',
    },
}


def mono_font(size=12, bold=False):
    font = QFont('Cascadia Mono', size)
    if not font.exactMatch():
        font = QFont('Consolas', size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def theme_tokens(theme='light'):
    """Return design tokens for 'light' (precision optical) or 'dark' (darkroom)."""
    return THEME_TOKENS.get(theme, THEME_TOKENS['light'])


def build_style(theme='light'):
    """Build the full Qt stylesheet from semantic theme tokens."""
    t = theme_tokens(theme)
    icons = (Path(__file__).resolve().parent / 'data' / 'icons').as_posix()
    return f"""
QWidget {{ font-family: 'Microsoft YaHei UI'; font-size: 13px; color: {t['text']}; }}
QMainWindow, QDialog {{ background: {t['bg']}; }}
QLabel, QCheckBox, QRadioButton {{ color: {t['text']}; }}
QCheckBox::indicator {{ width: 15px; height: 15px; }}
QFrame#headerBar {{
    background: {t['surface']}; border: 0; border-bottom: 1px solid {t['border']};
}}
QFrame#footerBar {{
    background: {t['surface']}; border: 0; border-top: 1px solid {t['border']};
}}
QFrame#sidebarPanel {{
    background: {t['surface']}; border: 0; border-right: 1px solid {t['border']};
}}
QFrame#inspectorPanel {{
    background: {t['surface']}; border: 0; border-left: 1px solid {t['border']};
}}
QFrame#navPill {{
    background: {t['bg']}; border-radius: 8px; border: 0;
}}
QFrame#card, QFrame#toolCard {{
    background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 10px;
}}
QFrame#subtleCard, QFrame#channelRow {{
    background: {t['surface_alt']}; border: 0; border-radius: 8px;
}}
QFrame#channelRow[focused="true"] {{
    background: {t['surface_muted']};
}}
QFrame#divider {{
    background: {t['border']}; border: 0; max-height: 1px; min-height: 1px;
}}
QLabel#title {{ font-size: 16px; font-weight: 700; color: {t['text']}; }}
QLabel#heroTitle {{ font-size: 20px; font-weight: 700; color: {t['text']}; }}
QLabel#sectionTitle {{ font-size: 13px; font-weight: 600; color: {t['text']}; }}
QLabel#kpiLabel {{ font-size: 11px; color: {t['text_muted']}; }}
QLabel#kpiValue {{ font-size: 15px; font-weight: 700; color: {t['text']}; }}
QLabel#muted {{ color: {t['text_muted']}; font-size: 12px; }}
QLabel#error {{ color: {t['danger']}; font-weight: 500; font-size: 12px; }}
QLabel#status {{
    padding: 4px 10px; background: {t['surface_alt']}; color: {t['text_muted']};
    border: 0; border-top: 1px solid {t['border']}; font-size: 12px;
}}
QLabel#chip {{
    padding: 3px 9px; background: {t['surface_alt']}; color: {t['text_muted']};
    border: 1px solid {t['border']}; border-radius: 6px; font-size: 12px;
}}
QLabel[badge="primary"] {{
    padding: 2px 8px; background: {t['primary_soft']}; color: {t['primary']};
    border-radius: 5px; font-weight: 600; font-size: 11px;
}}
QLabel[badge="success"] {{
    padding: 2px 8px; background: {t['success_soft']}; color: {t['success']};
    border-radius: 5px; font-weight: 600; font-size: 11px;
}}
QLabel[badge="warn"] {{
    padding: 2px 8px; background: {t['warn_soft']}; color: {t['warn']};
    border-radius: 5px; font-weight: 600; font-size: 11px;
}}
QLabel[badge="neutral"] {{
    padding: 2px 8px; background: {t['surface_muted']}; color: {t['text_muted']};
    border-radius: 5px; font-size: 11px;
}}
QPushButton {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border_strong']};
    border-radius: 7px; padding: 5px 11px; min-height: 18px;
}}
QPushButton:hover {{ background: {t['surface_muted']}; border-color: {t['primary']}; }}
QPushButton:pressed {{ background: {t['selection_bg']}; }}
QPushButton:focus {{ border: 2px solid {t['primary']}; padding: 4px 10px; }}
QPushButton:disabled {{ color: {t['text_disabled']}; background: {t['surface_alt']}; border-color: {t['border']}; }}
QPushButton[primary="true"] {{
    background: {t['primary']}; color: {t['primary_fg']}; border-color: {t['primary']}; font-weight: 600;
}}
QPushButton[primary="true"]:hover {{ background: {t['primary_hover']}; border-color: {t['primary_hover']}; }}
QPushButton[primary="true"]:pressed {{ background: {t['primary_pressed']}; }}
QPushButton[primary="true"]:disabled {{
    background: {t['primary_disabled']}; border-color: {t['primary_disabled']}; color: {t['surface']};
}}
QPushButton[nav="true"] {{
    background: transparent; color: {t['text_muted']}; border: 1px solid transparent; border-radius: 6px;
    padding: 5px 12px; font-size: 12px; font-weight: 500;
}}
QPushButton[nav="true"]:hover {{ background: {t['surface_muted']}; color: {t['text']}; }}
QPushButton[nav="true"]:checked {{
    background: {t['primary_soft']}; color: {t['primary']}; font-weight: 600;
    border-color: {t['primary_border']};
}}
QPushButton[nav="true"]:focus {{ border-color: {t['primary']}; padding: 5px 12px; }}
QPushButton[nav="true"]:pressed {{ background: {t['selection_bg']}; border-color: {t['primary']}; }}
QPushButton[ghost="true"] {{
    background: transparent; color: {t['text_muted']}; border: 0; border-radius: 6px;
    padding: 4px 8px; font-size: 12px;
}}
QPushButton[ghost="true"]:hover {{ background: {t['surface_muted']}; color: {t['text']}; }}
QPushButton[link="true"] {{
    background: transparent; color: {t['primary']}; border: 0; border-radius: 5px;
    padding: 3px 6px; font-size: 12px; font-weight: 600;
}}
QPushButton[link="true"]:hover {{ background: {t['primary_soft']}; }}
QPushButton[link="true"]:disabled {{ color: {t['text_disabled']}; background: transparent; }}
QPushButton[choice="true"] {{
    padding: 4px 9px; font-size: 12px; font-weight: 500; border: 1px solid {t['border']};
    background: {t['surface_alt']}; border-radius: 6px;
}}
QPushButton[choice="true"]:focus {{ padding: 3px 8px; }}
QPushButton[choice="true"]:checked {{
    background: {t['primary']}; color: {t['primary_fg']}; border-color: {t['primary']}; font-weight: 600;
}}
QPushButton[choice="true"]:checked:hover {{ background: {t['primary_hover']}; }}
QPushButton[chip="true"] {{
    background: {t['bg']}; border: 0; border-radius: 6px;
    padding: 4px 10px; font-size: 12px; color: {t['text_muted']};
}}
QPushButton[chip="true"]:hover {{ background: {t['surface_muted']}; color: {t['text']}; }}
QPushButton:has-menu {{ padding-right: 22px; }}
QPushButton::menu-indicator {{
    image: url("{icons}/step-down.svg"); width: 11px; height: 8px;
    subcontrol-origin: padding; subcontrol-position: center right; right: 6px;
}}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border_strong']};
    border-radius: 7px; padding: 5px 8px; min-height: 20px; selection-background-color: {t['primary']};
    selection-color: {t['primary_fg']};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border: 2px solid {t['primary']}; padding: 4px 7px;
}}
QSpinBox, QDoubleSpinBox {{ padding-right: 27px; }}
QSpinBox:focus, QDoubleSpinBox:focus {{ padding-right: 26px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
    subcontrol-origin: padding; width: 23px;
    border: 0; border-left: 1px solid {t['border_strong']}; background: {t['surface_alt']};
}}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px; }}
QAbstractSpinBox::down-button {{
    subcontrol-position: bottom right; border-bottom-right-radius: 6px;
    border-top: 1px solid {t['border']};
}}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {t['primary_soft']}; }}
QAbstractSpinBox::up-button:pressed, QAbstractSpinBox::down-button:pressed {{ background: {t['primary_border']}; }}
QAbstractSpinBox::up-button:off, QAbstractSpinBox::down-button:off {{ background: {t['surface_muted']}; }}
QAbstractSpinBox::up-arrow {{ image: url("{icons}/step-up.svg"); width: 12px; height: 8px; }}
QAbstractSpinBox::down-arrow {{ image: url("{icons}/step-down.svg"); width: 12px; height: 8px; }}
QAbstractSpinBox::up-arrow:off, QAbstractSpinBox::down-arrow:off {{ width: 9px; height: 6px; }}
QComboBox {{ padding-right: 24px; }}
QComboBox:focus {{ padding-right: 23px; }}
QComboBox::drop-down {{
    subcontrol-origin: padding; subcontrol-position: top right; width: 20px;
    border-left: 1px solid {t['border']};
}}
QComboBox::down-arrow {{ image: url("{icons}/step-down.svg"); width: 12px; height: 8px; }}
QComboBox QAbstractItemView {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border_strong']};
    outline: 0; selection-background-color: {t['primary']}; selection-color: {t['primary_fg']};
}}
QComboBox QAbstractItemView::item:selected {{ background: {t['primary']}; color: {t['primary_fg']}; }}
QLineEdit:read-only {{ background: {t['surface_alt']}; color: {t['text_muted']}; }}
QTabWidget::pane {{ border: 0px; background: {t['bg']}; }}
QTableView {{
    background: {t['surface']}; color: {t['text']}; border: 0;
    gridline-color: transparent;
    selection-background-color: {t['selection_bg']}; selection-color: {t['selection_fg']};
    alternate-background-color: {t['surface']};
}}
QTableView::item {{ padding: 0px 6px 0px 10px; }}
QHeaderView::section {{
    background: {t['surface_alt']}; color: {t['text_muted']}; padding: 7px 8px;
    border: 0; border-bottom: 1px solid {t['border']}; font-weight: 600; font-size: 11px;
}}
QHeaderView::section:vertical {{ padding: 2px 5px; }}
QGroupBox {{
    background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 10px;
    margin-top: 14px; padding: 12px; font-weight: 600;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {t['text']}; }}
QScrollArea, QWidget#qt_scrollarea_viewport, QWidget#scrollContent {{ border: 0; background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; }}
QToolTip {{ background: {t['tooltip_bg']}; color: {t['tooltip_fg']}; border: 0; padding: 6px 8px; border-radius: 5px; }}
QSplitter::handle {{ background: {t['border']}; width: 1px; }}
QProgressBar#compactProgress {{
    background: {t['border']}; border: 0; max-height: 2px; min-height: 2px;
}}
QProgressBar#compactProgress::chunk {{
    background: {t['primary']};
}}
QMenu {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border_strong']};
    border-radius: 8px; padding: 4px;
}}
QMenu::item {{ padding: 6px 18px; border-radius: 5px; }}
QMenu::item:selected {{ background: {t['primary_soft']}; color: {t['primary']}; }}
"""


STYLE = build_style('light')


def card(name='card'):
    frame = QFrame()
    frame.setObjectName(name)
    return frame


def divider():
    line = QFrame()
    line.setObjectName('divider')
    return line


def set_badge(widget, tone='neutral'):
    widget.setProperty('badge', tone)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


class ChannelDot(QWidget):
    """8px optical channel dot with optional focus halo."""
    def __init__(self, key, parent=None):
        super().__init__(parent)
        self._color = QColor(CHANNEL_COLORS.get(key, '#64748B'))
        self._glow = False
        self.setFixedSize(16, 16)

    def set_glow(self, active):
        if self._glow != bool(active):
            self._glow = bool(active)
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() / 2, self.height() / 2)
        if self._glow:
            ring = QColor(self._color)
            ring.setAlpha(60)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(ring)
            painter.drawEllipse(center, 7.0, 7.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(center, 4.0, 4.0)
        painter.end()


class ChannelLabel(QLabel):
    """QLabel keeping exact text() for test compatibility while painting an 8px channel dot."""
    def __init__(self, key, text, parent=None):
        super().__init__(text, parent)
        self._color = QColor(CHANNEL_COLORS.get(key, '#64748B'))
        self.setIndent(16)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QPointF(6.0, self.height() / 2.0), 4.0, 4.0)
        painter.end()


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
    suggestion_changing = Signal()
    changed = Signal()
    fill_requested = Signal()

    def __init__(self, parent=None, *, show_suggestions=True, orientation='horizontal'):
        super().__init__(parent)
        self._orientation = orientation
        self._dots, self._rows, self._edit_by_key, self._suggestion_by_key = {}, {}, {}, {}
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        edits, suggestions = {}, {}
        font = mono_font(12, bold=(orientation == 'vertical'))
        sug_font = mono_font(11 if orientation == 'vertical' else 12)

        def make_edit(key, alias):
            edit = QLineEdit()
            edit.setFont(font)
            edit.setValidator(QIntValidator(0, 4095, self))
            edit.setPlaceholderText('—' if orientation == 'vertical' else '未记录')
            edit.setAccessibleName(f'{alias}实际档位')
            if orientation == 'vertical':
                edit.setAlignment(Qt.AlignmentFlag.AlignRight)
            edit.textChanged.connect(self.changed)
            edit.installEventFilter(self)
            self._edit_by_key[key] = edit
            return edit

        def make_suggestion(key):
            suggestion = label('—', role='muted')
            suggestion.setFont(sug_font)
            suggestion.setVisible(show_suggestions)
            if orientation == 'vertical':
                suggestion.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                suggestion.setCursor(Qt.CursorShape.PointingHandCursor)
                suggestion.setToolTip('点击填入此路建议档位')
                suggestion.installEventFilter(self)
            self._suggestion_by_key[key] = suggestion
            return suggestion

        if orientation == 'vertical':
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(5)
            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 2)
            header.addWidget(label('① 五路档位', role='sectionTitle'))
            header.addStretch(1)
            self.fill_suggestions = button('填入建议', self.fill_requested.emit)
            self.fill_suggestions.setProperty('link', True)
            self.fill_suggestions.setToolTip('将建议填入本组输入；调光后选择本次实测文件再保存。')
            self.fill_suggestions.hide()
            self.paste = button('粘贴', self.paste_levels)
            self.paste.setProperty('ghost', True)
            self.paste.setToolTip('五个数值按 R/A/G/B/UV 顺序粘贴；带通道名时可按任意顺序。')
            header.addWidget(self.fill_suggestions)
            header.addWidget(self.paste)
            grid.addLayout(header, 0, 0, 1, 3)

            col_ch = label('通道', role='kpiLabel')
            col_sug = label('建议', role='kpiLabel')
            col_sug.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            col_sug.setVisible(show_suggestions)
            col_act = label('实际 PWM', role='kpiLabel')
            col_act.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(col_ch, 1, 0)
            grid.addWidget(col_sug, 1, 1)
            grid.addWidget(col_act, 1, 2)
            grid.setColumnStretch(0, 5)
            grid.setColumnStretch(1, 3)
            grid.setColumnStretch(2, 4)

            for row, (key, alias, color, _) in enumerate(DISPLAY_CHANNELS, 2):
                row_frame = card('channelRow')
                row_layout = QHBoxLayout(row_frame)
                row_layout.setContentsMargins(8, 4, 8, 4)
                row_layout.setSpacing(6)
                dot = ChannelDot(key, row_frame)
                self._dots[key] = dot
                self._rows[key] = row_frame
                row_layout.addWidget(dot)
                row_layout.addWidget(label(f'{alias} {color}'))
                row_layout.addStretch(1)
                grid.addWidget(row_frame, row, 0)
                sug = make_suggestion(key)
                grid.addWidget(sug, row, 1)
                edit = make_edit(key, alias)
                grid.addWidget(edit, row, 2)
                edits[key], suggestions[key] = edit, sug
            error_row = 7
        else:
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(4)
            suggestion_title = label('建议', role='muted')
            grid.addWidget(suggestion_title, 1, 0)
            suggestion_title.setVisible(show_suggestions)
            grid.addWidget(label('实际'), 2, 0)
            for i, (key, alias, color, _) in enumerate(DISPLAY_CHANNELS, 1):
                head_box = QWidget()
                head_layout = QHBoxLayout(head_box)
                head_layout.setContentsMargins(0, 0, 0, 0)
                head_layout.setSpacing(5)
                dot = ChannelDot(key, head_box)
                self._dots[key] = dot
                head_layout.addWidget(dot)
                head_layout.addWidget(label(f'{alias} {color}'))
                head_layout.addStretch(1)
                grid.addWidget(head_box, 0, i)
                suggestion = make_suggestion(key)
                grid.addWidget(suggestion, 1, i)
                edit = make_edit(key, alias)
                grid.addWidget(edit, 2, i)
                grid.setColumnStretch(i, 1)
                edits[key], suggestions[key] = edit, suggestion
            self.paste = button('粘贴五路', self.paste_levels)
            self.paste.setToolTip('五个数值按 R/A/G/B/UV 顺序粘贴；带通道名时可按任意顺序。')
            grid.addWidget(self.paste, 2, 6)
            self.fill_suggestions = button('填入建议', self.fill_requested.emit)
            self.fill_suggestions.setToolTip('将建议填入本组输入；调光后选择本次实测文件再保存。')
            grid.addWidget(self.fill_suggestions, 1, 6)
            self.fill_suggestions.hide()
            error_row = 3

        # Qt traverses the creation order. Programmatic callers index these by stored order.
        self.edits = [edits[key] for key, _, _ in CHANNELS]
        self.suggestions = [suggestions[key] for key, _, _ in CHANNELS]
        self.setFocusProxy(edits[DISPLAY_CHANNELS[0][0]])
        self.error = label('', role='error')
        self.error.setWordWrap(True)
        self.error.hide()
        self.changed.connect(self.clear_error)
        grid.addWidget(self.error, error_row, 0 if orientation == 'vertical' else 1, 1,
                       3 if orientation == 'vertical' else 6)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            for key, edit in self._edit_by_key.items():
                if watched is edit:
                    active = event.type() == QEvent.Type.FocusIn
                    if key in self._dots:
                        self._dots[key].set_glow(active)
                    if key in self._rows:
                        row = self._rows[key]
                        row.setProperty('focused', active)
                        row.style().unpolish(row)
                        row.style().polish(row)
                    break
        elif (event.type() == QEvent.Type.MouseButtonRelease and self._orientation == 'vertical'
              and event.button() == Qt.MouseButton.LeftButton):
            for key, sug in self._suggestion_by_key.items():
                if watched is sug and self.isEnabled():
                    text = sug.text().strip()
                    edit = self._edit_by_key[key]
                    if text.isdecimal() and edit.text() != text:
                        self.suggestion_changing.emit()
                        edit.setText(text)
                        edit.setFocus()
                    break
        return super().eventFilter(watched, event)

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
