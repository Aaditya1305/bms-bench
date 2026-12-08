"""Table models: incremental (no full rebuild every second), newest first."""
from __future__ import annotations

from PySide6 import QtCore, QtGui

from .theme import level_colours


class RingTableModel(QtCore.QAbstractTableModel):
    """Columns are (header, getter(row) -> display value). New rows are
    prepended; the oldest fall off beyond max_rows. Selection and scroll
    survive updates because rows are inserted, not reset."""

    def __init__(self, columns, max_rows: int = 2000, severity=None, tooltip=None, parent=None):
        super().__init__(parent)
        self.columns = list(columns)
        self.max_rows = max_rows
        self.rows: list = []
        self.severity = severity          # row -> "high" | "warn" | "info" | None
        self.tooltip = tooltip            # row -> str | None

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=QtCore.Qt.DisplayRole):
        if role == QtCore.Qt.DisplayRole and orientation == QtCore.Qt.Horizontal:
            return self.columns[section][0]
        return None

    def data(self, index, role=QtCore.Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == QtCore.Qt.DisplayRole:
            v = self.columns[index.column()][1](row)
            return "—" if v is None else str(v)
        if role == QtCore.Qt.ForegroundRole and self.severity:
            sev = self.severity(row)
            if sev in ("high", "warn"):
                return QtGui.QBrush(QtGui.QColor(level_colours("bad" if sev == "high" else "warn")[0]))
            if sev == "info":
                return QtGui.QBrush(QtGui.QColor(level_colours("")[0]))
        if role == QtCore.Qt.ToolTipRole and self.tooltip:
            return self.tooltip(row)
        return None

    def prepend(self, items) -> None:
        """Add items (oldest first) at the top, newest row first."""
        items = list(items)[-self.max_rows:]
        if not items:
            return
        self.beginInsertRows(QtCore.QModelIndex(), 0, len(items) - 1)
        self.rows[0:0] = list(reversed(items))
        self.endInsertRows()
        extra = len(self.rows) - self.max_rows
        if extra > 0:
            self.beginRemoveRows(QtCore.QModelIndex(), self.max_rows, len(self.rows) - 1)
            del self.rows[self.max_rows:]
            self.endRemoveRows()

    def replace(self, rows) -> None:
        self.beginResetModel()
        self.rows = list(rows)[: self.max_rows]
        self.endResetModel()

    def row_at(self, index) -> object | None:
        return self.rows[index.row()] if index.isValid() and index.row() < len(self.rows) else None


class TailFeed:
    """Pulls new engine items for one model using Engine.tail()."""

    def __init__(self, name: str, model: RingTableModel):
        self.name, self.model, self.seen = name, model, 0

    def reset(self) -> None:
        self.seen = 0
        self.model.replace([])

    def pull(self, engine) -> int:
        if engine is None:
            return 0
        items, total = engine.tail(self.name, self.seen)
        self.seen = total
        self.model.prepend(items)
        return len(items)
