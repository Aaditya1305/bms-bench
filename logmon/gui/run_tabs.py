"""Run tabs: Events, MCU health, Threads & modules, Crashes, Report."""
from __future__ import annotations

import json
from html import escape

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ..analysis.binning import bin_series, line_arrays
from ..fmt import dur, num, pct, when
from .analysis_tabs import fill, fine, small_plot, table
from .history import ClockAxis
from .models import RingTableModel, TailFeed
from .theme import battery_colour, tok


def table_view(model) -> QtWidgets.QTableView:
    v = QtWidgets.QTableView()
    v.setModel(model)
    v.setAlternatingRowColors(True)
    v.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    v.horizontalHeader().setStretchLastSection(True)
    v.verticalHeader().hide()
    v.verticalHeader().setDefaultSectionSize(22)
    return v


# ---- Events -----------------------------------------------------------------------------------------
class EventsPanel(QtWidgets.QWidget):
    """Operating events list (PinguIn): newest first, ongoing marked."""
    jump = QtCore.Signal(float, float)

    def __init__(self, compact: bool = False, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("<b>Operating events</b>")
        top.addWidget(title)
        top.addStretch(1)
        self.scope = QtWidgets.QComboBox()
        self.scope.addItems(["Last 24 h", "Visible window", "Whole run"])
        top.addWidget(self.scope)
        lay.addLayout(top)
        self.list = QtWidgets.QTreeWidget()
        self.list.setHeaderLabels(["Event", "Start", "Duration", "Detail"])
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        self.list.itemDoubleClicked.connect(self._open)
        lay.addWidget(self.list, 1)
        if not compact:
            lay.addWidget(fine("Double-click an event to show it on the charts. A run breaks on a state change or "
                               "a gap; runs shorter than the persistence time are not listed."))

    def show_events(self, events, mode, tz, now: float):
        self.list.clear()
        if not events:
            QtWidgets.QTreeWidgetItem(self.list, ["No events in this scope", "", "", ""])
            return
        for e in events[:500]:
            sub = []
            if e.battery:
                sub.append(f"Battery {e.battery}")
            if e.mah is not None:
                sub.append(f"{num(e.mah, 1)} mAh")
            if e.mean_ma is not None:
                sub.append(f"avg {num(e.mean_ma)} mA")
            if e.detail.get("donor"):
                sub.append(f"Battery {e.detail['donor']} → Battery {e.detail['recipient']} · charger {e.detail['charger']}")
            if e.start_gap_s is not None and e.start_gap_s > 1.5 * 2:
                sub.append(f"start ±{num(e.start_gap_s)} s (no data just before)")
            label = f"{e.icon} {e.label}" + (" · ongoing" if e.end is None else "")
            item = QtWidgets.QTreeWidgetItem(self.list, [label, when(e.start, mode, tz), dur(e.duration(now)),
                                                         " · ".join(sub)])
            item.setData(0, QtCore.Qt.UserRole, (e.start, e.end if e.end is not None else now))
            if e.detail.get("note"):
                item.setToolTip(0, e.detail["note"])
            if e.battery:
                item.setForeground(0, pg.mkColor(battery_colour(e.battery)))
            if e.kind == "cross_charge_suspected":
                item.setForeground(3, pg.mkColor(tok("warn")))
        for c in range(4):
            self.list.resizeColumnToContents(c)

    def _open(self, item, _col):
        rng = item.data(0, QtCore.Qt.UserRole)
        if rng:
            self.jump.emit(*rng)


class IncidentsTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        box = QtWidgets.QWidget()
        bl = QtWidgets.QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("<b>Incidents</b> (engine detections, newest first)"))
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText("Filter by type or detail…")
        self.search.textChanged.connect(self._filter)
        top.addWidget(self.search, 1)
        bl.addLayout(top)
        self.inc_model = RingTableModel([
            ("PC wall time", lambda i: i.get("wall_time")), ("MCU log s", lambda i: i.get("mcu_log_time_s")),
            ("Type", lambda i: i.get("type")), ("Severity", lambda i: i.get("severity")),
            ("Boot", lambda i: i.get("boot_id")),
            ("Detail", lambda i: json.dumps(i.get("detail"), default=str)[:300])],
            max_rows=5000, severity=lambda i: i.get("severity"),
            tooltip=lambda i: json.dumps(i, default=str, indent=1)[:2000])
        self.proxy = QtCore.QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.inc_model)
        self.proxy.setFilterKeyColumn(-1)
        self.proxy.setFilterCaseSensitivity(QtCore.Qt.CaseInsensitive)
        self.inc_view = table_view(self.proxy)
        bl.addWidget(self.inc_view)
        split.addWidget(box)
        self.trn_model = RingTableModel([
            ("Host monotonic s", lambda r: round(r[0], 1)), ("Kind", lambda r: r[1]), ("Change", lambda r: r[2])], 500)
        split.addWidget(table_view(self.trn_model))
        lay.addWidget(split)
        self.feeds = [TailFeed("incidents", self.inc_model), TailFeed("transitions", self.trn_model)]

    def _filter(self, text):
        self.proxy.setFilterFixedString(text)

    def reset(self):
        for f in self.feeds:
            f.reset()

    def pull(self, engine) -> int:
        return sum(f.pull(engine) for f in self.feeds)


# ---- MCU health ---------------------------------------------------------------------------------------
HEALTH_CHARTS = (("main_age_ms", "Main loop age", "ms"), ("sample_age_ms", "Sample age", "ms"),
                 ("watchdog_remaining_ms", "Watchdog margin", "ms"), ("idle_cpu", "Idle CPU", "%"),
                 ("stack_max_pct", "Max stack use", "%"), ("rssi", "Modem RSSI", "dBm"))


class HealthTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        grid = QtWidgets.QGridLayout()
        self.plots, self.curves, self.clocks = {}, {}, []
        for k, (col, title, unit) in enumerate(HEALTH_CHARTS):
            p = small_plot(f"{title} ({unit})")
            clock = ClockAxis()
            p.setAxisItems({"bottom": clock})
            self.clocks.append(clock)
            self.curves[col] = p.plot(pen=pg.mkPen(tok("accent"), width=1.4), connect="finite")
            self.plots[col] = p
            grid.addWidget(p, k // 3, k % 3)
        lay.addLayout(grid, 3)
        bottom = QtWidgets.QHBoxLayout()
        self.stats = table(["Metric", "Value"], [])
        bottom.addWidget(self.stats, 1)
        self.model = RingTableModel([
            ("PC time", lambda r: r.get("host_time")), ("MCU log s", lambda r: r.get("mcu_log_time_s")),
            ("Uptime ms", lambda r: r.get("uptime_ms")),
            ("Activity", lambda r: r.get("activity")), ("Top thread", lambda r: r.get("top_thread")),
            ("CPU %", lambda r: num(r["top_cpu_x100"] / 100, 1) if r.get("top_cpu_x100") is not None else None),
            ("Idle %", lambda r: num(r["idle_cpu_x100"] / 100, 1) if r.get("idle_cpu_x100") is not None else None),
            ("Wdg ms", lambda r: r.get("watchdog_remaining_ms")), ("Main age", lambda r: r.get("main_age_ms")),
            ("Suspect", lambda r: r.get("suspect"))], 600)
        bottom.addWidget(table_view(self.model), 2)
        lay.addLayout(bottom, 2)
        self.feed = TailFeed("health", self.model)

    def show_view(self, hview, tz, gap: float):
        for c in self.clocks:
            c.set_tz(tz)
            c.clock.mode = hview.mode
        if len(hview) == 0:
            for c in self.curves.values():
                c.setData([], [])
            return
        for col, curve in self.curves.items():
            b = bin_series(hview.x, hview.cols[col], hview.seg, hview.x[0], hview.x[-1], 1200, gap)
            x, y = line_arrays(b)
            curve.setData(x, y, connect="finite")

    def show_stats(self, mcu: dict):
        rows = [["Health rows", mcu.get("rows")]]
        for col, title, unit in HEALTH_CHARTS:
            d = mcu.get(col)
            if d:
                rows.append([f"{title} {unit} (p50 / p95 / max)", f"{num(d['p50'])} / {num(d['p95'])} / {num(d['max'])}"])
        d = mcu.get("watchdog_remaining_ms")
        if d:
            rows.append(["Smallest watchdog margin ms", num(d["min"])])
        for key, label in (("idle_zero_pct", "Rows with idle CPU = 0"), ("registered_pct", "Modem registered"),
                           ("mqtt_active_pct", "MQTT active")):
            rows.append([label, pct(mcu.get(key), 1)])
        rows.append(["Flash failures (Δ over run)", num(mcu.get("flash_failures_delta"))])
        for name, share in (mcu.get("activity_pct") or {}).items():
            rows.append([f"Activity {name}", pct(share, 1)])
        fill(self.stats, rows)


# ---- Threads / Crashes / Report ------------------------------------------------------------------
class ThreadsTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        self.tbl = table(["Thread", "Stack used B", "Stack size B", "Free B", "Used %", "CPU %"], [])
        lay.addWidget(self.tbl, 2)
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setReadOnly(True)
        lay.addWidget(self.text, 1)
        self._last = None

    def show_threads(self, threads: dict, modules: dict):
        key = (json.dumps(threads, default=str, sort_keys=True), json.dumps(modules, default=str, sort_keys=True))
        if key == self._last:
            return
        self._last = key
        fill(self.tbl, [[n, t.get("stack_used_b"), t.get("stack_size_b"), t.get("stack_free_b"),
                         t.get("stack_used_pct"), t.get("cpu_lifetime_pct")] for n, t in threads.items()])
        self.text.setPlainText("\n".join(f"{k}: {v}" for k, v in modules.items()) or "No module records yet.")


class CrashesTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QHBoxLayout(self)
        self.list = QtWidgets.QListWidget()
        self.list.currentRowChanged.connect(self._show)
        lay.addWidget(self.list, 1)
        self.view = QtWidgets.QTextBrowser()
        lay.addWidget(self.view, 3)
        self.items: list[dict] = []
        self._keys = None

    def set_crashes(self, analyses: list[dict]):
        keys = [json.dumps(a, default=str, sort_keys=True) for a in analyses]
        if keys == self._keys:
            return
        self._keys = keys
        self.items = analyses
        self.list.clear()
        for a in analyses:
            e = a["evidence"]
            self.list.addItem(f"boot {e['previous_boot_id']} · {e['fatal_reason_text']}")
        if analyses:
            self.list.setCurrentRow(0)
        else:
            self.view.setHtml("<p>No crash records (MCU_CRASH_V1) in this run.</p>")

    def _show(self, row):
        if not 0 <= row < len(self.items):
            return
        a = self.items[row]
        e, s = a["evidence"], a["symbols"]
        ops = "".join(f"<li>{escape(str(o))}</li>" for o in e["open_flow_operations"]) or "<li>none</li>"
        self.view.setHtml(
            f"<h3>Evidence (from the log)</h3><table>"
            f"<tr><td>Previous boot</td><td>{escape(str(e['previous_boot_id']))}</td></tr>"
            f"<tr><td>Fatal reason</td><td>{escape(str(e['fatal_reason']))} — {escape(e['fatal_reason_text'])}</td></tr>"
            f"<tr><td>Fatal thread</td><td>{escape(str(e['fatal_thread']))}</td></tr>"
            f"<tr><td>PC / LR / xPSR</td><td>{escape(str(e['pc_raw']))} / {escape(str(e['lr_raw']))} / {escape(str(e['xpsr_raw']))}</td></tr>"
            f"<tr><td>Last scheduled</td><td>{escape(str(e['last_scheduled_thread']))}</td></tr>"
            f"<tr><td>Last completed flow</td><td>{escape(str(e['last_completed_flow']))}</td></tr></table>"
            f"<p>Open operations at the crash:</p><ul>{ops}</ul>"
            f"<h3>Symbols (addr2line)</h3><p>PC: {escape(s['pc'])}<br>LR: {escape(s['lr'])}<br>"
            f"<i>{escape(s['note'])}</i></p>"
            f"<h3>Inference</h3><p style='color:{tok('warn')}'>{escape(a['inference'] or 'None — the evidence does not support one.')}</p>")


class ReportTab(QtWidgets.QWidget):
    export = QtCore.Signal(str)        # "html" | "json" | "pdf" | "txt"
    refresh = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        ref = QtWidgets.QPushButton("Refresh analysis")
        ref.clicked.connect(self.refresh.emit)
        row.addWidget(ref)
        for kind, text in (("html", "Export HTML…"), ("pdf", "Export PDF…"), ("json", "Export JSON…"),
                           ("txt", "Export text…")):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(lambda _=False, k=kind: self.export.emit(k))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setStyleSheet("font-family: 'Cascadia Mono', Consolas, monospace; font-size: 9pt;")
        lay.addWidget(self.text, 1)

    def show_text(self, text: str):
        if text != self.text.toPlainText():
            bar = self.text.verticalScrollBar()
            pos = bar.value()
            self.text.setPlainText(text)
            bar.setValue(pos)
