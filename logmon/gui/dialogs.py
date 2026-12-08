"""Settings, saved-runs browser and keyboard-shortcut help."""
from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from PySide6 import QtCore, QtWidgets

from ..config import Config, check_tz, save_config
from ..fmt import dur
from ..runs import list_runs
from .. import projects

# (field, label, minimum, maximum, step/decimals) per page; tooltips explain the effect
PAGES = {
    "Recording": [("out_dir", "Project folder"), ("write_files", "Persist compact project sessions"),
                  ("replay_write_files", "Write a run folder when replaying a log"),
                  ("forensic_log", "Also capture raw/CSV/JSONL forensic logs"),
                  ("max_file_mb", "Rotate files at (MB)", 1, 2000, 1), ("tz", "Time zone"),
                  ("history", "Table rows kept in memory", 50, 100000, 0),
                  ("plot_points", "Samples kept for charts", 10000, 5_000_000, 0),
                  ("i2c_interval_s", "I²C register read interval (s)", 0.1, 60, 1)],
    "Supervision": [("group_timeout_s", "Incomplete sample group after (s)", 1, 120, 1),
                    ("heartbeat_timeout_s", "MCU heartbeat timeout (s)", 1, 120, 1),
                    ("sample_deadline_ms", "Sampler stalled after (ms)", 500, 600000, 0),
                    ("main_stall_ms", "Main path stalled after (ms)", 500, 600000, 0),
                    ("auto_reset", "Auto reset the target on silence"),
                    ("reset_on_silence_s", "Silence before an auto reset (s)", 30, 86400, 0),
                    ("elf", "zephyr.elf for crash symbols"), ("addr2line", "addr2line tool")],
    "Analysis": [("max_gap_s", "Gap limit (s)", 1, 3600, 1), ("deadband_ma", "Idle deadband (mA)", 0, 1000, 1),
                 ("persistence_s", "Minimum event duration (s)", 0, 3600, 1),
                 ("gap_event_s", "Report gaps longer than (s)", 1, 86400, 0),
                 ("open_grace_s", "Event counts as ongoing within (s)", 1, 3600, 0),
                 ("reference_capacity_mah", "Reference capacity (mAh)", 1, 1_000_000, 0),
                 ("cutoff_mv", "Cut-off voltage for predictions (mV)", 2000, 5000, 0),
                 ("rest_min_s", "Rest needed for an OCV point (s)", 60, 86400, 0),
                 ("dcir_min_step_ma", "Current step for DCIR (mA)", 10, 10000, 0),
                 ("ica_dv_mv", "dQ/dV voltage bin (mV)", 1, 100, 1)],
    "Alerts": [("temp_warn_c", "Warm at (°C)", -40, 120, 1), ("temp_high_c", "Too hot at (°C)", -40, 120, 1),
               ("temp_low_c", "Too cold at (°C)", -40, 120, 1), ("soc_low_pct", "Low SOC at (%)", 0, 100, 1),
               ("balance_dv_mv", "Imbalance ΔV above (mV)", 1, 2000, 0),
               ("balance_dsoc_pct", "Imbalance ΔSOC above (points)", 1, 100, 1),
               ("notify", "Windows notifications for serious conditions")],
}
TIPS = {
    "max_gap_s": "Samples further apart than this are never integrated or joined by a line "
                 "(the effective limit is never below 1.5 x the sample spacing).",
    "deadband_ma": "Currents within ± this value count as idle (events, ETA).",
    "reference_capacity_mah": "Used for equivalent cycles and as the fallback capacity for predictions.",
    "reset_on_silence_s": "Only after this much silence since the last health record, boot or reset.",
    "plot_points": "About 700 000 keeps 16 days at one sample every 2 s.",
    "i2c_interval_s": "Read the connected MAX17332 fast registers at this interval. "
                      "Failed reads use exponential backoff instead.",
}


class SettingsDialog(QtWidgets.QDialog):
    applied = QtCore.Signal()

    def __init__(self, cfg: Config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.cfg = cfg
        self.widgets: dict[str, QtWidgets.QWidget] = {}
        lay = QtWidgets.QVBoxLayout(self)
        tabs = QtWidgets.QTabWidget()
        types = {f.name: type(getattr(cfg, f.name)) for f in fields(Config)}
        for page, items in PAGES.items():
            w = QtWidgets.QWidget()
            form = QtWidgets.QFormLayout(w)
            for spec in items:
                name, label = spec[0], spec[1]
                cur = getattr(cfg, name)
                if types[name] is bool:
                    ed = QtWidgets.QCheckBox()
                    ed.setChecked(cur)
                elif types[name] is int:
                    ed = QtWidgets.QSpinBox()
                    ed.setRange(int(spec[2]), int(spec[3]))
                    ed.setValue(cur)
                elif types[name] is float:
                    ed = QtWidgets.QDoubleSpinBox()
                    ed.setRange(spec[2], spec[3])
                    ed.setDecimals(int(spec[4]) if len(spec) > 4 else 1)
                    ed.setValue(cur)
                elif name == "tz":
                    ed = QtWidgets.QComboBox()
                    ed.setEditable(True)
                    try:
                        from zoneinfo import available_timezones
                        ed.addItems(sorted(available_timezones()))
                    except Exception:
                        pass
                    ed.setCurrentText(cur)
                else:
                    ed = QtWidgets.QLineEdit(str(cur))
                    if name in ("out_dir", "elf", "addr2line"):
                        row = QtWidgets.QHBoxLayout()
                        row.addWidget(ed, 1)
                        btn = QtWidgets.QPushButton("Browse…")
                        btn.clicked.connect(lambda _=False, e=ed, n=name: self._browse(e, n))
                        row.addWidget(btn)
                        holder = QtWidgets.QWidget()
                        holder.setLayout(row)
                        row.setContentsMargins(0, 0, 0, 0)
                        form.addRow(label, holder)
                        self.widgets[name] = ed
                        ed.setToolTip(TIPS.get(name, ""))
                        continue
                ed.setToolTip(TIPS.get(name, ""))
                form.addRow(label, ed)
                self.widgets[name] = ed
            tabs.addTab(w, page)
        appearance = QtWidgets.QWidget()
        af = QtWidgets.QFormLayout(appearance)
        self.theme = QtWidgets.QComboBox()
        self.theme.addItems(["light", "dark"])
        self.theme.setCurrentText(cfg.theme)
        af.addRow("Theme", self.theme)
        tabs.addTab(appearance, "Appearance")
        lay.addWidget(tabs)
        self.error = QtWidgets.QLabel("")
        self.error.setStyleSheet("color:#dc2626")
        lay.addWidget(self.error)
        note = QtWidgets.QLabel("Recording and supervision settings apply at the next Connect / Open; "
                                "analysis, alerts and appearance apply immediately.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _browse(self, edit, name):
        if name == "out_dir":
            p = QtWidgets.QFileDialog.getExistingDirectory(self, "Output folder", edit.text())
        else:
            p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Choose file", edit.text())
        if p:
            edit.setText(p)

    def values(self) -> dict:
        out = {}
        for name, w in self.widgets.items():
            if isinstance(w, QtWidgets.QCheckBox):
                out[name] = w.isChecked()
            elif isinstance(w, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
                out[name] = w.value()
            elif isinstance(w, QtWidgets.QComboBox):
                out[name] = w.currentText().strip()
            else:
                out[name] = w.text().strip()
        out["theme"] = self.theme.currentText()
        return out

    def _save(self):
        vals = self.values()
        err = check_tz(vals["tz"])
        if err:
            self.error.setText(err)
            return
        if not (vals["temp_low_c"] < vals["temp_warn_c"] <= vals["temp_high_c"]):
            self.error.setText("Temperatures must satisfy: too cold < warm ≤ too hot.")
            return
        for name, v in vals.items():
            cur = getattr(self.cfg, name)
            setattr(self.cfg, name, Path(v) if isinstance(cur, Path) else type(cur)(v))
        try:
            save_config(self.cfg)
        except OSError as exc:
            self.error.setText(f"Could not save settings: {exc}")
            return
        self.applied.emit()
        self.accept()


class RunsDialog(QtWidgets.QDialog):
    """Saved runs in the output folder; open one (fast) or reprocess its raw.log."""
    open_run = QtCore.Signal(str)
    reprocess = QtCore.Signal(str)

    def __init__(self, out_dir, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Saved runs")
        self.resize(900, 420)
        self.out_dir = Path(out_dir)
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        self.path = QtWidgets.QLabel(str(self.out_dir))
        top.addWidget(self.path, 1)
        b = QtWidgets.QPushButton("Other folder…")
        b.clicked.connect(self._pick)
        top.addWidget(b)
        lay.addLayout(top)
        self.tbl = QtWidgets.QTableWidget(0, 7)
        self.tbl.setHorizontalHeaderLabels(["Run", "Started", "Duration", "Samples", "Incidents", "Crashes", "Size MB"])
        self.tbl.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.tbl.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl.verticalHeader().hide()
        self.tbl.doubleClicked.connect(self._open)
        lay.addWidget(self.tbl, 1)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        rep = QtWidgets.QPushButton("Reprocess raw.log")
        rep.setToolTip("Re-derive everything from the forensic raw.log (slower; writes nothing)")
        rep.clicked.connect(self._reprocess)
        op = QtWidgets.QPushButton("Open")
        op.setObjectName("accent")
        op.clicked.connect(self._open)
        row.addWidget(rep)
        row.addWidget(op)
        lay.addLayout(row)
        self.runs = []
        self.refresh()

    def refresh(self):
        self.runs = list_runs(self.out_dir)
        self.path.setText(str(self.out_dir.resolve()))
        self.tbl.setRowCount(len(self.runs))
        for r, info in enumerate(self.runs):
            vals = [info.name, info.started_at or "—", dur(info.duration_s), info.samples, info.incidents,
                    info.crashes, f"{info.size_bytes / 1e6:.1f}"]
            for c, v in enumerate(vals):
                self.tbl.setItem(r, c, QtWidgets.QTableWidgetItem(str(v)))
        self.tbl.resizeColumnsToContents()

    def _pick(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Folder with run_* folders", str(self.out_dir))
        if d:
            self.out_dir = Path(d)
            self.refresh()

    def _selected(self):
        r = self.tbl.currentRow()
        return self.runs[r] if 0 <= r < len(self.runs) else None

    def _open(self, *_):
        info = self._selected()
        if info is not None:
            self.open_run.emit(str(info.path))
            self.accept()

    def _reprocess(self):
        info = self._selected()
        if info is not None and info.has_raw:
            self.reprocess.emit(str(info.path / "raw.log"))
            self.accept()


class ProjectBrowserDialog(QtWidgets.QDialog):
    """Project/session browser used for viewing old data and selecting resume targets."""
    view_session = QtCore.Signal(str)
    select_session = QtCore.Signal(str)

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.setWindowTitle("BMS Bench projects")
        self.resize(900, 480)
        self.root = Path(root)
        self.projects = []
        self.sessions = []
        lay = QtWidgets.QVBoxLayout(self)
        split = QtWidgets.QSplitter()
        self.project_list = QtWidgets.QListWidget()
        self.session_list = QtWidgets.QListWidget()
        split.addWidget(self.project_list)
        split.addWidget(self.session_list)
        split.setSizes([300, 580])
        lay.addWidget(split, 1)
        self.details = QtWidgets.QLabel("")
        self.details.setObjectName("muted")
        lay.addWidget(self.details)
        row = QtWidgets.QHBoxLayout()
        new_project = QtWidgets.QPushButton("New project")
        new_project.clicked.connect(self._new_project)
        row.addWidget(new_project)
        row.addStretch(1)
        self.view_btn = QtWidgets.QPushButton("View")
        self.view_btn.clicked.connect(self._view)
        row.addWidget(self.view_btn)
        self.resume_btn = QtWidgets.QPushButton("Resume / select")
        self.resume_btn.setObjectName("accent")
        self.resume_btn.clicked.connect(self._resume)
        row.addWidget(self.resume_btn)
        self.new_session_btn = QtWidgets.QPushButton("New session")
        self.new_session_btn.clicked.connect(self._new_session)
        row.addWidget(self.new_session_btn)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        lay.addLayout(row)
        self.project_list.currentRowChanged.connect(self._project_changed)
        self.session_list.currentRowChanged.connect(lambda _i: self._update_buttons())
        self.refresh()

    def refresh(self):
        self.projects = projects.list_projects(self.root)
        self.project_list.clear()
        for p in self.projects:
            self.project_list.addItem(f"{p.name}\n{p.path}")
        if self.projects:
            self.project_list.setCurrentRow(0)
        else:
            self.session_list.clear()
            self.details.setText(f"No projects in {self.root}")
            self._update_buttons()

    def _selected_project(self):
        i = self.project_list.currentRow()
        return self.projects[i] if 0 <= i < len(self.projects) else None

    def _selected_session(self):
        i = self.session_list.currentRow()
        return self.sessions[i] if 0 <= i < len(self.sessions) else None

    def _project_changed(self, _row):
        p = self._selected_project()
        self.sessions = projects.list_sessions(p.path) if p else []
        self.session_list.clear()
        for s in self.sessions:
            self.session_list.addItem(f"{s.name}   [{s.state}]\n{s.updated_at}")
        if self.sessions:
            self.session_list.setCurrentRow(0)
        self.details.setText(str(p.path) if p else "")
        self._update_buttons()

    def _update_buttons(self):
        enabled = self._selected_session() is not None
        self.view_btn.setEnabled(enabled)
        self.resume_btn.setEnabled(enabled)
        self.new_session_btn.setEnabled(self._selected_project() is not None)

    def _new_project(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "Create project", "Project name:")
        if not ok or not name.strip():
            return
        projects.create_project(self.root, name.strip())
        self.refresh()

    def _new_session(self):
        p = self._selected_project()
        if p is None:
            return
        s = projects.create_session(p.path)
        self.select_session.emit(str(s.path))
        self.accept()

    def _view(self):
        s = self._selected_session()
        if s is not None:
            self.view_session.emit(str(s.path))
            self.accept()

    def _resume(self):
        s = self._selected_session()
        if s is not None:
            self.select_session.emit(str(s.path))
            self.accept()


class FirstRunSetupDialog(QtWidgets.QDialog):
    """Required first-launch setup before the first project can be recorded."""

    def __init__(self, default_root, ports=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("BMS Bench first-time setup")
        self.setModal(True)
        self.resize(560, 360)
        ports = list(ports or [])
        lay = QtWidgets.QVBoxLayout(self)
        title = QtWidgets.QLabel("<h2>Set up LogMon</h2>")
        lay.addWidget(title)
        intro = QtWidgets.QLabel("Create the first project. You can add more projects and sessions later.")
        intro.setWordWrap(True)
        intro.setObjectName("muted")
        lay.addWidget(intro)
        form = QtWidgets.QFormLayout()
        self.project_name = QtWidgets.QLineEdit()
        self.project_name.setPlaceholderText("Example: Battery Rig A")
        form.addRow("Project name", self.project_name)
        self.storage = QtWidgets.QLineEdit(str(default_root))
        browse = QtWidgets.QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        holder = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(holder)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.storage, 1)
        h.addWidget(browse)
        form.addRow("Projects folder", holder)
        self.port = QtWidgets.QComboBox()
        self.port.setEditable(True)
        self.port.addItems([p[0] if isinstance(p, tuple) else str(p) for p in ports])
        form.addRow("Serial port", self.port)
        self.baud = QtWidgets.QComboBox()
        self.baud.setEditable(True)
        self.baud.addItems(["115200", "230400", "460800", "921600", "1000000"])
        self.baud.setCurrentText("115200")
        form.addRow("Baud rate", self.baud)
        self.forensic = QtWidgets.QCheckBox("Keep raw/CSV/JSONL forensic copies")
        self.forensic.setToolTip("Normally LogMon stores only compact session data.")
        form.addRow("Logging", self.forensic)
        lay.addLayout(form)
        self.error = QtWidgets.QLabel("")
        self.error.setStyleSheet("color:#dc2626")
        lay.addWidget(self.error)
        lay.addStretch(1)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Cancel)
        self.create_btn = bb.addButton("Create project", QtWidgets.QDialogButtonBox.AcceptRole)
        self.create_btn.setObjectName("accent")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _browse(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Projects folder", self.storage.text())
        if path:
            self.storage.setText(path)

    def _accept(self):
        if not self.project_name.text().strip():
            self.error.setText("Enter a project name.")
            self.project_name.setFocus()
            return
        if not self.storage.text().strip():
            self.error.setText("Choose a projects folder.")
            self.storage.setFocus()
            return
        try:
            int(self.baud.currentText().strip())
        except ValueError:
            self.error.setText("Baud rate must be a whole number.")
            self.baud.setFocus()
            return
        self.accept()

    def values(self) -> dict:
        return {"project_name": self.project_name.text().strip(),
                "storage": self.storage.text().strip(),
                "port": self.port.currentText().strip(),
                "baud": int(self.baud.currentText().strip()),
                "forensic_log": self.forensic.isChecked()}


SHORTCUTS = [("Ctrl+O", "Open a saved run"), ("Ctrl+L", "Open a log file"), ("Ctrl+E", "Export the visible window as CSV"),
             ("Ctrl+P", "Export the report"), ("Ctrl+,", "Settings"), ("F5", "Refresh serial ports"),
             ("Ctrl+M or M", "Annotate at the cursor time"), ("1 … 8", "Range presets (30 min … All)"),
             ("B", "Cycle Battery 1 / 2 / Both"), ("Home / double-click", "Reset zoom"),
             ("Ctrl+wheel", "Zoom at the cursor"), ("Drag", "Pan"), ("Shift/Ctrl+drag", "Zoom to the dragged span"),
             ("Alt+drag", "Measure Δt, change and average"), ("Shift+wheel", "Pan sideways"),
             ("Drag the time axis", "Stretch or compress time"), ("Drag a value axis", "Scale that chart (manual)"),
             ("Double-click a value axis", "Automatic scale again"), ("+ − ← → ↑ ↓", "Zoom, pan and value scale"),
             ("Esc", "Clear the ruler")]


def shortcuts_dialog(parent=None) -> QtWidgets.QDialog:
    d = QtWidgets.QDialog(parent)
    d.setWindowTitle("Keyboard and mouse")
    lay = QtWidgets.QVBoxLayout(d)
    t = QtWidgets.QTableWidget(len(SHORTCUTS), 2)
    t.setHorizontalHeaderLabels(["Keys", "Action"])
    t.verticalHeader().hide()
    for r, (k, a) in enumerate(SHORTCUTS):
        t.setItem(r, 0, QtWidgets.QTableWidgetItem(k))
        t.setItem(r, 1, QtWidgets.QTableWidgetItem(a))
    t.resizeColumnsToContents()
    t.horizontalHeader().setStretchLastSection(True)
    lay.addWidget(t)
    d.resize(560, 600)
    return d
