"""Small model/view tables populated from indexed summaries."""
from PySide6.QtCore import QAbstractTableModel, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableView, QAbstractItemView, QHeaderView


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
        if role == Qt.ItemDataRole.ForegroundRole and key == 'status':
            if value == '已确认':
                return QColor('#236e68')
            if value in ('待复核', '无法比较', '输入未保存'):
                return QColor('#99541f')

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


def table(model):
    view = QTableView()
    view.setModel(model)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.setAlternatingRowColors(True)
    view.setShowGrid(False)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(38)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    view.setWordWrap(False)
    return view
