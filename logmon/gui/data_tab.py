"""Data tab: browse every recorded row (all columns) of the run database and
export the complete CSV. The table is virtual: rows are read in pages from
SQLite, so millions of rows scroll smoothly with constant memory."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from ..exporting import EXCEL_ROWS, KINDS, ExportJob, RowReader, cell
from ..fmt import NULL

KEY_COLUMNS = {
    "samples": ["seq", "local_time", "boot_id", "uptime_ms", "charger_present", "failed_reads",
                "b1_valid", "b1_vcell_mv", "b1_current_ma", "b1_avg_current_ma", "b1_soc_pct", "b1_temp_c",
                "b2_valid", "b2_vcell_mv", "b2_current_ma", "b2_avg_current_ma", "b2_soc_pct", "b2_temp_c"],
    "health": ["host_time", "mcu_log_time_s", "boot_id", "health_seq", "uptime_ms", "activity", "main_age_ms",
               "sample_age_ms", "watchdog_remaining_ms", "top_thread", "top_cpu_x100", "idle_cpu_x100",
               "stack_max_pct", "rssi", "suspect"],
    "flow": ["host_time", "mcu_log_time_s", "boot_id", "seq", "uptime_ms", "thread", "event", "status", "arg", "pair_ms"],
    "incidents": ["wall_time", "mcu_log_time_s", "boot_id", "type", "severity", "detail"],
}
LABELS = {"samples": "Samples", "health": "MCU health", "flow": "Flow events", "incidents": "Incidents",
          "i2c": "MAX17332 I2C", "i2c_events": "I2C source events",
          "i2c_controls": "I2C charge controls", "bridge_frames": "BLE binary frames",
          "bridge_damaged": "BLE binary damaged (sampled)"}


class RowsModel(QtCore.QAbstractTableModel):
    """Qt model over a RowReader. Rows are only ever appended (live growth)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.reader: RowReader | None = None
        self.fields: list[str] = []
        self._n = 0

    def set_reader(self, reader: RowReader | None) -> None:
        self.beginResetModel()
        if self.reader is not None:
            self.reader.close()
        self.reader = reader
        # `is not None`: an empty reader (a run that just started) has len() == 0
        self.fields = list(reader.fields) if reader is not None else []
        self._n = len(reader) if reader is not None else 0
        self.endResetModel()

    def grow(self) -> int:
        """Pick up rows written since the last call (live recording)."""
        if self.reader is None:
            return 0
        n = self.reader.refresh()
        if n > self._n:
            self.beginInsertRows(QtCore.QModelIndex(), self._n, n - 1)
            self._n = n
            self.endInsertRows()
        return n

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else self._n

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.fields)

    def headerData(self, section, orientation, role=QtCore.Qt.DisplayRole):
        if role != QtCore.Qt.DisplayRole:
            return None
        if orientation == QtCore.Qt.Horizontal:
            return self.fields[section]
        return str(section + 1)

    def data(self, index, role=QtCore.Qt.DisplayRole):
        if not index.isValid() or self.reader is None:
            return None
        if role in (QtCore.Qt.DisplayRole, QtCore.Qt.ToolTipRole):
            v = cell(self.reader.row(index.row()).get(self.fields[index.column()]))
            return NULL if v == "" else str(v)
        if role == QtCore.Qt.TextAlignmentRole:
            return QtCore.Qt.AlignVCenter | QtCore.Qt.AlignRight
        return None


class DataTab(QtWidgets.QWidget):
    chartExportRequested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_dir: Path | None = None
        self.tz = None
        self.job: ExportJob | None = None
        lay = QtWidgets.QVBoxLayout(self)
        bar = QtWidgets.QHBoxLayout()
        self.kind = QtWidgets.QComboBox()
        for k in KINDS:
            self.kind.addItem(LABELS[k], k)
        self.kind.currentIndexChanged.connect(lambda _i: self._open_reader())
        bar.addWidget(self.kind)
        self.count = QtWidgets.QLabel("")
        bar.addWidget(self.count)
        bar.addSpacing(12)
        self.cols = QtWidgets.QComboBox()
        self.cols.addItems(["Key columns", "All columns"])
        self.cols.setToolTip("Which columns to show (export always contains every column)")
        self.cols.currentIndexChanged.connect(lambda _i: self._apply_columns())
        bar.addWidget(self.cols)
        bar.addSpacing(12)
        self.seq = QtWidgets.QSpinBox()
        self.seq.setRange(0, 2_000_000_000)
        self.seq.setPrefix("seq ")
        bar.addWidget(self.seq)
        go_seq = QtWidgets.QPushButton("Go")
        go_seq.clicked.connect(self.goto_seq)
        bar.addWidget(go_seq)
        self.when = QtWidgets.QDateTimeEdit()
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.when.setCalendarPopup(True)
        bar.addWidget(self.when)
        go_t = QtWidgets.QPushButton("Go to time")
        go_t.clicked.connect(self.goto_time)
        bar.addWidget(go_t)
        self.follow = QtWidgets.QCheckBox("Follow newest")
        self.follow.setToolTip("Keep the newest row in view while recording")
        bar.addWidget(self.follow)
        bar.addStretch(1)
        self.split = QtWidgets.QCheckBox("Split for Excel")
        self.split.setToolTip(f"Write parts of {EXCEL_ROWS:,} rows (Excel opens at most 1,048,576 rows)")
        bar.addWidget(self.split)
        self.export_btn = QtWidgets.QPushButton("Export complete CSV…")
        self.export_btn.setObjectName("accent")
        self.export_btn.setToolTip("Every row and every column of the selected data, as recorded")
        self.export_btn.clicked.connect(self.export)
        bar.addWidget(self.export_btn)
        self.folder_btn = QtWidgets.QPushButton("Open run folder")
        self.folder_btn.clicked.connect(self.open_folder)
        bar.addWidget(self.folder_btn)
        lay.addLayout(bar)
        self.model = RowsModel(self)
        self.view = QtWidgets.QTableView()
        self.view.setModel(self.model)
        self.view.setAlternatingRowColors(True)
        self.view.verticalHeader().setDefaultSectionSize(22)
        self.view.horizontalHeader().setDefaultSectionSize(110)
        self.view.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.view.setWordWrap(False)
        lay.addWidget(self.view, 1)
        row = QtWidgets.QHBoxLayout()
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setMaximumWidth(260)
        self.progress.hide()
        row.addWidget(self.progress)
        self.cancel_btn = QtWidgets.QPushButton("Cancel export")
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(self.cancel_export)
        row.addWidget(self.cancel_btn)
        self.status = QtWidgets.QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextBrowserInteraction)
        self.status.setOpenExternalLinks(True)
        row.addWidget(self.status, 1)
        self.chart_btn = QtWidgets.QPushButton("Export chart data (CSV)…")
        self.chart_btn.clicked.connect(self.chartExportRequested.emit)
        self.chart_btn.hide()
        row.addWidget(self.chart_btn)
        lay.addLayout(row)
        self.timer = QtCore.QTimer(self, interval=200)
        self.timer.timeout.connect(self._export_tick)
        self.set_source(None)

    # ---- source --------------------------------------------------------------------------
    def kind_key(self) -> str:
        return self.kind.currentData()

    def set_source(self, run_dir, tz=None) -> None:
        self.tz = tz
        new = Path(run_dir) if run_dir else None
        if new == self.run_dir and self.model.reader is not None:
            return
        self.run_dir = new
        self._open_reader()

    def _open_reader(self) -> None:
        ok = self.run_dir is not None and (self.run_dir / "telemetry.sqlite3").is_file()
        for w in (self.export_btn, self.folder_btn, self.split, self.seq, self.when, self.follow):
            w.setEnabled(ok)
        self.chart_btn.setVisible(not ok)
        if not ok:
            self.model.set_reader(None)
            self.count.setText("")
            self.status.setText("This source has no run database, so only chart data can be exported. "
                                "Record with files on (Settings → Recording) or open a saved run to browse "
                                "and export every row.")
            return
        self.model.set_reader(RowReader(self.run_dir, self.kind_key()))
        self._apply_columns()
        self._update_count()
        first = self.model.reader.row(0).get("utc_ms") if self.model.rowCount() else None
        if isinstance(first, (int, float)):
            d = datetime.fromtimestamp(first / 1000.0, self.tz)
            self.when.setDateTime(QtCore.QDateTime(QtCore.QDate(d.year, d.month, d.day),
                                                   QtCore.QTime(d.hour, d.minute, d.second)))
        self.status.setText(f"Run folder: {self.run_dir}")

    def _apply_columns(self) -> None:
        keep = set(KEY_COLUMNS.get(self.kind_key(), [])) if self.cols.currentIndex() == 0 else None
        for c, name in enumerate(self.model.fields):
            self.view.setColumnHidden(c, keep is not None and name not in keep)

    def _update_count(self) -> None:
        self.count.setText(f"{self.model.rowCount():,} rows · {len(self.model.fields)} columns")

    def poll(self) -> None:
        """Called by the main window while this tab is visible."""
        if self.model.reader is None:
            if self.run_dir is not None and (self.run_dir / "telemetry.sqlite3").is_file():
                self._open_reader()
            return
        before = self.model.rowCount()
        if self.model.grow() != before:
            self._update_count()
            if self.follow.isChecked():
                self.view.scrollToBottom()

    # ---- navigation --------------------------------------------------------------------------
    def _show_row(self, k) -> bool:
        if k is None or self.model.reader is None:
            self.status.setText("Not found.")
            return False
        idx = self.model.index(k, 0)
        self.view.scrollTo(idx, QtWidgets.QAbstractItemView.PositionAtTop)
        self.view.selectRow(k)
        return True

    def goto_seq(self) -> bool:
        return self._show_row(self.model.reader.find_seq(self.seq.value()) if self.model.reader else None)

    def goto_time(self) -> bool:
        if self.model.reader is None:
            return False
        q = self.when.dateTime()
        d, t = q.date(), q.time()
        ts = datetime(d.year(), d.month(), d.day(), t.hour(), t.minute(), t.second(), tzinfo=self.tz).timestamp()
        return self._show_row(self.model.reader.find_utc(ts * 1000.0))

    # ---- export ------------------------------------------------------------------------------
    def export(self, path: str | None = None) -> bool:
        if self.run_dir is None or self.job is not None:
            return False
        kind = self.kind_key()
        if path is None:
            default = str(Path.home() / "Documents" / f"{self.run_dir.name}_{kind}.csv")
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export complete CSV", default, "CSV (*.csv)")
            if not path:
                return False
        self.job = ExportJob(self.run_dir, kind, path, EXCEL_ROWS if self.split.isChecked() else None).start()
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_btn.show()
        self.export_btn.setEnabled(False)
        self.status.setText(f"Exporting {LABELS[kind].lower()}…")
        self.timer.start()
        return True

    def cancel_export(self) -> None:
        if self.job is not None:
            self.job.cancel_evt.set()

    def _export_tick(self) -> None:
        job = self.job
        if job is None:
            self.timer.stop()
            return
        self.progress.setValue(int(job.progress * 1000))
        if not job.done:
            return
        self.timer.stop()
        self.job = None
        self.progress.hide()
        self.cancel_btn.hide()
        self.export_btn.setEnabled(True)
        if job.error:
            self.status.setText(f"Export failed: {job.error}")
        else:
            folder = Path(job.files[0]).parent
            names = ", ".join(Path(f).name for f in job.files)
            note = " (cancelled — the file holds the rows written so far)" if job.cancelled else ""
            self.status.setText(f"Exported to {names}{note} · <a href='{QtCore.QUrl.fromLocalFile(str(folder)).toString()}'>"
                                f"open folder</a>")

    def open_folder(self) -> None:
        if self.run_dir is not None:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(self.run_dir)))

    def shutdown(self) -> None:
        if self.job is not None:
            self.job.stop()
        self.model.set_reader(None)
