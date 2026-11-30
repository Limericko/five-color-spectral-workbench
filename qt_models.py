"""Small model/view tables populated from indexed summaries."""
from PySide6.QtCore import QAbstractTableModel, Qt, QRectF
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QTableView, QAbstractItemView, QHeaderView, QStyledItemDelegate, QStyle


class SummaryModel(QAbstractTableModel):
    def __init__(self, columns, parent=None):
        super().__init__(parent)
        self.columns, self.rows = columns, []

    def rowCount(self, parent=None):
        return len(self.rows)

    def columnCount(self, parent=None):
        return len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.columns[section][1]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        key = self.columns[index.column()][0]
        value = row.get(key, '')
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return '—' if value is None else str(value)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if key in ('overlap', 'run_number'):
                return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole and key == 'status':
            if value == '已确认' or value == '已完成':
                return QColor('#16A34A')
            if value == '待确认' or value == '调测中':
                return QColor('#0F766E')
            if value in ('待复核', '无法比较', '输入未保存'):
                return QColor('#D97706')

    def replace(self, rows):
        rows = list(rows)
        if self.rows == rows:
            return
        if (len(self.rows) == len(rows)
                and all(a.get('id') == b.get('id') for a, b in zip(self.rows, rows))):
            old = self.rows
            self.rows = rows
            for index, (before, after) in enumerate(zip(old, rows)):
                if before != after:
                    self.dataChanged.emit(self.index(index, 0), self.index(index, len(self.columns)-1))
            return
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class _RowIndicatorDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.column() == 0 and (option.state & QStyle.StateFlag.State_Selected):
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#0F766E'))
            rect = QRectF(option.rect.left() + 2, option.rect.top() + 5, 3, max(8, option.rect.height() - 10))
            painter.drawRoundedRect(rect, 1.5, 1.5)
            painter.restore()


def table(model):
    view = QTableView()
    view.setModel(model)
    view.setItemDelegate(_RowIndicatorDelegate(view))
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.setAlternatingRowColors(False)
    view.setShowGrid(False)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(32)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    view.setWordWrap(False)
    return view
