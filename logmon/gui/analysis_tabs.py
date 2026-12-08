"""Analysis workspace: Summary, Energy, Predictions, Battery science,
Findings and Compare runs. Tabs only display results; computation happens
in workers (MainWindow) through the pure analysis functions."""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from ..analysis.summary import TIPS
from ..fmt import dur, is_num, num, pct, signed, when
from .history import ClockAxis
from .models import RingTableModel
from .theme import battery_colour, tok

COMPARE_COLOURS = ("#1f6fe0", "#d9480f", "#7c3aed", "#0f766e")


def table(headers, rows, tips=None) -> QtWidgets.QTableWidget:
    t = QtWidgets.QTableWidget(len(rows), len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    t.setAlternatingRowColors(True)
    fill(t, rows)
    if tips:
        for c, h in enumerate(headers):
            if h in tips:
                t.horizontalHeaderItem(c).setToolTip(tips[h])
    t.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
    return t


def fill(t: QtWidgets.QTableWidget, rows) -> None:
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            item = QtWidgets.QTableWidgetItem("—" if val is None else str(val))
            if r == 0 or c > 0:
                item.setTextAlignment(QtCore.Qt.AlignVCenter | (QtCore.Qt.AlignRight if c > 0 else QtCore.Qt.AlignLeft))
            t.setItem(r, c, item)


def small_plot(title: str, x_label: str = "", y_label: str = "") -> pg.PlotWidget:
    w = pg.PlotWidget()
    w.setMenuEnabled(False)
    w.hideButtons()
    w.showGrid(x=True, y=True, alpha=0.18)
    w.setTitle(f"<span style='color:{tok('text')};font-weight:600'>{title}</span>", size="9pt")
    if x_label:
        w.setLabel("bottom", x_label)
    if y_label:
        w.setLabel("left", y_label)
    w.addLegend(offset=(-10, 10))
    return w


def mark_empty(plot: pg.PlotWidget, title: str, empty: bool, reason: str) -> None:
    """Say why a chart is empty instead of showing bare axes."""
    extra = f" <span style='color:{tok('faint')};font-weight:400'>— {reason}</span>" if empty else ""
    plot.setTitle(f"<span style='color:{tok('text')};font-weight:600'>{title}</span>{extra}", size="9pt")


def fine(text: str) -> QtWidgets.QLabel:
    lab = QtWidgets.QLabel(text)
    lab.setWordWrap(True)
    lab.setObjectName("muted")
    return lab


def _range(d, nd=0, key_lo="min", key_hi="max"):
    if not d:
        return "—"
    return f"{num(d[key_lo], nd)} … {num(d[key_hi], nd)}"


# ---- Summary ------------------------------------------------------------------------------
class SummaryTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        self.head = QtWidgets.QLabel("Run an analysis (Analysis → Refresh) or open a run.")
        lay.addWidget(self.head)
        self.tbl = table(["Metric", "● Battery 1", "■ Battery 2"], [])
        lay.addWidget(self.tbl, 1)
        self.balance = fine("")
        lay.addWidget(self.balance)

    def show_report(self, rep: dict) -> None:
        q = rep["quality"]
        self.head.setText(f"<b>{dur(rep['span']['duration_s'])}</b> of data · {rep['span']['samples']} samples · "
                          f"completeness {pct(q['completeness_pct'], 2)} · coverage {pct(q['coverage_pct'], 2)} · "
                          f"gap limit {num(rep['gap_limit_s'], 1)} s · axis {rep['axis_mode']}")
        rows = []

        def add(label, fn):
            rows.append([label] + [fn(rep["batteries"][b]) if b in rep["batteries"] else None for b in (1, 2)])
        S = lambda a: a["summary"] or {}
        add("Charged mAh", lambda a: num(S(a).get("charged_mah"), 1))
        add("Discharged mAh", lambda a: num(S(a).get("discharged_mah"), 1))
        add("Net mAh", lambda a: signed(S(a).get("net_mah"), 1))
        add("Wh in / out", lambda a: f"{num(S(a).get('wh_in'), 3)} / {num(S(a).get('wh_out'), 3)}")
        add("Avg power W", lambda a: signed(S(a).get("avg_power_w"), 3))
        add("Round trip", lambda a: pct(S(a).get("round_trip_pct"), 1))
        add("Equivalent cycles", lambda a: num(S(a).get("equiv_cycles"), 3))
        add("Voltage mV (min … max)", lambda a: _range(S(a).get("v")))
        add("Voltage mV (median)", lambda a: num((S(a).get("v") or {}).get("p50")))
        add("Current mA (min … max)", lambda a: _range(S(a).get("i")))
        add("Current mA (p5 … p95)", lambda a: _range(S(a).get("i"), 0, "p05", "p95"))
        add("Temperature °C (min … max)", lambda a: _range(S(a).get("t"), 1))
        add("SOC % first → last", lambda a: f"{num(S(a).get('soc_first'), 1)} → {num(S(a).get('soc_last'), 1)}")
        for st in ("charging", "discharging", "idle", "gap"):
            add(f"Time {st}", lambda a, st=st: dur((S(a).get("states_s") or {}).get(st)))
        add("Coverage", lambda a: pct(S(a).get("coverage_pct"), 2))
        add("Samples", lambda a: S(a).get("samples"))
        fill(self.tbl, rows)
        bal = rep.get("balance") or {}
        dv, ds, sh = bal.get("dv_mv"), bal.get("dsoc_pct"), bal.get("share_b1")
        self.balance.setText(
            "Balance (battery 1 − 2): ΔV " + (f"{signed(dv['mean'], 1)} mV (p5 {num(dv['p05'], 1)}, p95 {num(dv['p95'], 1)})" if dv else "—")
            + " · ΔSOC " + (f"{signed(ds['mean'], 2)} points" if ds else "—")
            + " · battery 1 share of the combined current " + (pct(100 * sh["mean"], 1) if sh else "—"))


# ---- Energy for a period --------------------------------------------------------------------------
class EnergyTab(QtWidgets.QWidget):
    calculate = QtCore.Signal(float, float)

    HEAD = ["Battery", "Charged mAh", "Discharged mAh", "Net mAh", "Wh in", "Wh out", "Round trip",
            "Avg power W", "Equiv. cycles", "SOC change", "Est. capacity mAh", "Coverage", "Voltage mV",
            "Temp °C", "Samples"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode, self.tz, self.data_range, self.visible = "time", None, None, None
        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.d0, self.d1 = QtWidgets.QDateTimeEdit(), QtWidgets.QDateTimeEdit()
        for d in (self.d0, self.d1):
            d.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
            d.setCalendarPopup(True)
        row.addWidget(QtWidgets.QLabel("From"))
        row.addWidget(self.d0)
        row.addWidget(QtWidgets.QLabel("To"))
        row.addWidget(self.d1)
        go = QtWidgets.QPushButton("Calculate")
        go.setObjectName("accent")
        go.clicked.connect(self._go)
        row.addWidget(go)
        for text, fn in (("Last 6 h", lambda: self.preset(6 * 3600)), ("Today", self.today),
                         ("Visible window", self.use_visible), ("Whole run", self.whole)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.msg = QtWidgets.QLabel("")
        lay.addWidget(self.msg)
        self.tbl = table(self.HEAD, [], TIPS)
        lay.addWidget(self.tbl, 1)
        self.fine = fine("")
        lay.addWidget(self.fine)

    # epoch seconds <-> QDateTime in the configured zone
    def _to_qdt(self, x: float) -> QtCore.QDateTime:
        d = datetime.fromtimestamp(x, self.tz) if self.tz else datetime.fromtimestamp(x)
        return QtCore.QDateTime(QtCore.QDate(d.year, d.month, d.day), QtCore.QTime(d.hour, d.minute, d.second))

    def _from_qdt(self, q: QtCore.QDateTime) -> float:
        d, t = q.date(), q.time()
        return datetime(d.year(), d.month(), d.day(), t.hour(), t.minute(), t.second(), tzinfo=self.tz).timestamp()

    def set_context(self, mode: str, tz, data_range, visible) -> None:
        self.mode, self.tz, self.data_range, self.visible = mode, tz, data_range, visible
        on = mode == "time"
        self.d0.setEnabled(on)
        self.d1.setEnabled(on)
        if not on:
            self.msg.setText("Device clock not trusted: use “Visible window” or “Whole run” (uptime axis).")

    def preset(self, seconds: float):
        if self.data_range:
            end = self.data_range[1]
            self._run(end - seconds, end)

    def today(self):
        if self.data_range and self.mode == "time":
            end = self.data_range[1]
            d = datetime.fromtimestamp(end, self.tz).replace(hour=0, minute=0, second=0, microsecond=0)
            self._run(d.timestamp(), end)

    def use_visible(self):
        if self.visible:
            self._run(*self.visible)

    def whole(self):
        if self.data_range:
            self._run(self.data_range[0], self.data_range[1] + 1e-6)

    def _go(self):
        if self.mode != "time":
            return self.use_visible()
        a, b = self._from_qdt(self.d0.dateTime()), self._from_qdt(self.d1.dateTime())
        if b <= a:
            self.msg.setText("Choose a start before the end.")
            return
        self._run(a, b)

    def _run(self, a: float, b: float):
        if self.mode == "time":
            self.d0.setDateTime(self._to_qdt(a))
            self.d1.setDateTime(self._to_qdt(b))
        self.msg.setText("Calculating…")
        self.calculate.emit(a, b)

    def show_result(self, a: float, b: float, rows: list[dict | None]) -> None:
        body = []
        for s in rows:
            if not s:
                continue
            body.append([f"{'●' if s['battery'] == 1 else '■'} Battery {s['battery']}", num(s["charged_mah"], 1),
                         num(s["discharged_mah"], 1), signed(s["net_mah"], 1), num(s["wh_in"], 3),
                         num(s["wh_out"], 3), pct(s["round_trip_pct"], 0), signed(s["avg_power_w"], 3),
                         num(s["equiv_cycles"], 3),
                         f"{num(s['soc_first'], 1)} → {num(s['soc_last'], 1)} %" if s["soc_first"] is not None else "—",
                         num(s["est_capacity_mah"]), pct(s["coverage_pct"], 1),
                         _range(s["v"]), _range(s["t"], 1), s["samples"]])
        fill(self.tbl, body)
        self.msg.setText("" if body else "No samples in this period.")
        span = f"{when(a, self.mode, self.tz)} → {when(b, self.mode, self.tz)}"
        complete = all(s and s["wh_complete"] for s in rows if s)
        self.fine.setText(
            f"Period {span} ({dur(b - a)}). Integrated from every sample, clipped to the period with the current "
            "interpolated at the cut; each interval is split at the zero crossing so charging and discharging are "
            "kept apart; energy is the exact integral of V·I. Gaps longer than the gap limit are excluded, never "
            "bridged; coverage is the share of the period actually integrated. Round trip only over a full loop; "
            "estimated capacity only when SOC moved ≥ 5 points at ≥ 90 % coverage."
            + ("" if complete else " Some intervals had no voltage: Wh covers the rest only."))


# ---- Predictions -----------------------------------------------------------------------------------
class PredictionsTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        self.eta = table(["Battery", "Prediction", "Range (2/15/60 min windows)", "Current used", "Capacity used"], [])
        self.eta.setMaximumHeight(110)
        lay.addWidget(self.eta)
        self.plot = small_plot("State of charge: history and projection", "", "SOC %")
        self.clock = ClockAxis()
        self.plot.setAxisItems({"bottom": self.clock})
        lay.addWidget(self.plot, 1)
        grid = QtWidgets.QHBoxLayout()
        self.trends = fine("")
        grid.addWidget(self.trends, 1)
        self.cap = table(["Battery", "Segment", "Capacity mAh", "± stderr", "r²", "ΔSOC", "n"], [])
        grid.addWidget(self.cap, 2)
        lay.addLayout(grid, 1)
        self.soh = fine("")
        lay.addWidget(self.soh)
        lay.addWidget(fine("Predictions are estimates from the measured current and the capacity shown. The "
                           "projection cone uses the 10th–90th percentile of 1-minute mean currents over the last "
                           "15 minutes. Trends need r² ≥ 0.6 (voltage) / 0.5 (temperature); otherwise no ETA is given."))

    def show_report(self, rep: dict, forecasts: dict, history: dict, tz) -> None:
        rows, cap_rows, soh_lines, trend_lines = [], [], [], []
        for b, a in rep["batteries"].items():
            e = a["eta"]
            if e is None:
                rows.append([f"Battery {b}", "insufficient data (needs 2 min of recent current and a SOC)", "", "", ""])
            else:
                rng = (f"{dur(e.low_h * 3600)} – {dur(e.high_h * 3600)}" if e.low_h is not None else "—")
                rows.append([f"Battery {b}", e.text().split(" at ")[0], rng, f"{signed(e.current_ma)} mA",
                             f"{num(e.capacity_mah)} mAh ({e.capacity_source})"])
            for k, est in enumerate(a["capacity"]["estimates"], 1):
                cap_rows.append([f"Battery {b}", k, num(est.capacity_mah), num(est.stderr_mah, 1),
                                 num(est.r2, 4), num(est.dsoc, 1), est.n])
            meas = a["capacity"]["measured"]
            if meas:
                cap_rows.append([f"Battery {b}", "measured", num(meas["capacity_mah"]), "", "",
                                 num(meas["dsoc"], 1), ""])
            soh = a["capacity"]["soh"]
            soh_lines.append(f"Battery {b}: {soh['verdict']}"
                             + (f" ({signed(-soh['fade_pct_per_day'], 3)} %/day)" if soh["fade_pct_per_day"] is not None else ""))
            for label, tr, unit in (("cut-off voltage", a["voltage_eta"], "mV"), ("high temperature", a["thermal_eta"], "°C")):
                if tr is None:
                    trend_lines.append(f"B{b} {label}: insufficient data")
                elif tr.eta_s is None:
                    trend_lines.append(f"B{b} {label}: not approaching ({signed(tr.slope_per_h, 2)} {unit}/h, r² {num(tr.r2, 2)})")
                else:
                    trend_lines.append(f"B{b} {label}: ≈ {dur(tr.eta_s)} ({signed(tr.slope_per_h, 2)} {unit}/h, r² {num(tr.r2, 2)})")
        self.clock.set_tz(tz)
        fill(self.eta, rows)
        fill(self.cap, cap_rows)
        self.soh.setText(" · ".join(soh_lines))
        self.trends.setText("<br>".join(trend_lines))
        self.plot.clear()
        self.plot.addLegend(offset=(-10, 10))
        for b, (x, y) in history.items():
            self.plot.plot(x, y, pen=pg.mkPen(battery_colour(b), width=1.6), name=f"Battery {b}", connect="finite")
        for b, f in forecasts.items():
            if f is None:
                continue
            col = battery_colour(b)
            lo = self.plot.plot(f.t, f.lo, pen=pg.mkPen(col, width=0.5))
            hi = self.plot.plot(f.t, f.hi, pen=pg.mkPen(col, width=0.5))
            fill_item = pg.FillBetweenItem(lo, hi, brush=pg.mkBrush(pg.mkColor(col).red(), pg.mkColor(col).green(),
                                                                   pg.mkColor(col).blue(), 40))
            self.plot.addItem(fill_item)
            self.plot.plot(f.t, f.mid, pen=pg.mkPen(col, width=1.6, style=QtCore.Qt.DashLine),
                           name=f"Battery {b} projection")


# ---- Battery science -----------------------------------------------------------------------------
class ScienceTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        grid = QtWidgets.QGridLayout(self)
        self.vq = small_plot("Discharge curves (V vs discharged charge)", "discharged mAh", "mV")
        self.ica = small_plot("Incremental capacity dQ/dV", "mV", "mAh/V")
        self.ocv = small_plot("Open-circuit voltage vs SOC (rest periods)", "SOC %", "mV")
        self.dcir = small_plot("2-s DC internal resistance vs SOC", "SOC %", "mΩ")
        self.dod = small_plot("Depth of discharge per half cycle", "depth (SOC points)", "count")
        self.cc = small_plot("Coulomb-counted SOC vs gauge SOC", "", "SOC %")
        self.clock = ClockAxis()
        self.cc.setAxisItems({"bottom": self.clock})
        for k, w in enumerate((self.vq, self.ica, self.ocv, self.dcir, self.dod, self.cc)):
            grid.addWidget(w, k // 3, k % 3)
        self.note = fine("")
        grid.addWidget(self.note, 2, 0, 1, 3)

    def show_science(self, sci: dict, time_axis: bool, tz=None) -> None:
        if tz is not None:
            self.clock.set_tz(tz)
        for w in (self.vq, self.ica, self.ocv, self.dcir, self.dod, self.cc):
            w.clear()
            w.addLegend(offset=(-10, 10))
        notes = []
        for b, d in sci.items():
            col = battery_colour(b)
            sym = "o" if b == 1 else "s"
            for k, c in enumerate(d["ica"]):
                name = f"B{b}" if k == 0 else None
                self.vq.plot(c.vq_q, c.vq_v, pen=pg.mkPen(col, width=1.4), name=name)
                self.ica.plot(c.v_centers, c.dqdv, pen=pg.mkPen(col, width=1.4), name=name)
            if d["ocv"]:
                self.ocv.plot([p["soc"] for p in d["ocv"] if p["soc"] is not None],
                              [p["ocv_mv"] for p in d["ocv"] if p["soc"] is not None],
                              pen=None, symbol=sym, symbolBrush=col, symbolSize=7, name=f"B{b}")
            dc = d["dcir"]
            if dc.r_mohm.size:
                step = max(1, dc.r_mohm.size // 2000)
                self.dcir.plot(dc.soc[::step], dc.r_mohm[::step], pen=None, symbol=sym, symbolSize=3,
                               symbolBrush=pg.mkBrush(pg.mkColor(col).red(), pg.mkColor(col).green(),
                                                      pg.mkColor(col).blue(), 90), symbolPen=None)
                if dc.by_soc:
                    self.dcir.plot([c for c, _m, _n in dc.by_soc], [m for _c, m, _n in dc.by_soc],
                                   pen=pg.mkPen(col, width=2), name=f"B{b} median")
            hist, edges = d["cycles"]["dod_hist"], d["cycles"]["dod_edges"]
            off = -2.2 if b == 1 else 2.2
            self.dod.addItem(pg.BarGraphItem(x=np.array(edges[:-1]) + 5 + off, height=hist, width=4.2, brush=col))
            x, cc, soc = d["coulomb"]
            if time_axis:
                self.cc.plot(x, soc, pen=pg.mkPen(col, width=1.4), name=f"B{b} gauge", connect="finite")
                self.cc.plot(x, cc, pen=pg.mkPen(col, width=1.2, style=QtCore.Qt.DashLine),
                             name=f"B{b} coulomb", connect="finite")
            notes.append(f"B{b}: {len(d['ica'])} discharge segment(s) ≥ 30 min, {len(d['ocv'])} rest(s) ≥ 10 min, "
                         f"{dc.r_mohm.size} current steps ≥ 100 mA, EFC from SOC {num(d['cycles']['efc_soc'], 2)}")
        has = lambda key: any(len(d[key]) for d in sci.values())
        mark_empty(self.vq, "Discharge curves (V vs discharged charge)", not has("ica"),
                   "needs a steady discharge ≥ 30 min")
        mark_empty(self.ica, "Incremental capacity dQ/dV", not has("ica"), "needs a steady discharge ≥ 30 min")
        mark_empty(self.ocv, "Open-circuit voltage vs SOC (rest periods)", not has("ocv"), "needs a rest ≥ 10 min")
        mark_empty(self.dcir, "2-s DC internal resistance vs SOC",
                   not any(d["dcir"].r_mohm.size for d in sci.values()), "needs current steps ≥ 100 mA")
        mark_empty(self.cc, "Coulomb-counted SOC vs gauge SOC", not time_axis, "needs the time axis")
        self.note.setText(" · ".join(notes) + ".")


# ---- Findings --------------------------------------------------------------------------------------
class FindingsTab(QtWidgets.QWidget):
    jump = QtCore.Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode, self.tz, self.all = "time", None, []
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        self.filter = QtWidgets.QComboBox()
        self.filter.addItems(["All severities", "High only", "High + warnings"])
        self.filter.currentIndexChanged.connect(self._apply)
        top.addWidget(self.filter)
        self.count = QtWidgets.QLabel("")
        top.addWidget(self.count)
        top.addStretch(1)
        lay.addLayout(top)
        self.model = RingTableModel([
            ("Time", lambda f: when(f.start, self.mode, self.tz)),
            ("Severity", lambda f: f.severity), ("Battery", lambda f: f.battery or "device"),
            ("Kind", lambda f: f.kind), ("Detail", lambda f: f.message)],
            max_rows=5000, severity=lambda f: f.severity, tooltip=lambda f: str(f.evidence or ""))
        self.view = QtWidgets.QTableView()
        self.view.setModel(self.model)
        self.view.setAlternatingRowColors(True)
        self.view.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.view.horizontalHeader().setStretchLastSection(True)
        self.view.verticalHeader().hide()
        self.view.doubleClicked.connect(self._open)
        lay.addWidget(self.view, 1)
        lay.addWidget(fine("Double-click a finding to show it on the History charts. Findings are rule-based and "
                           "explainable (see the tooltip for the evidence); they point at data worth checking, not proven faults."))

    def show_findings(self, findings, mode, tz):
        self.mode, self.tz, self.all = mode, tz, list(findings)
        self._apply()

    def _apply(self):
        keep = {0: ("high", "warn", "info"), 1: ("high",), 2: ("high", "warn")}[self.filter.currentIndex()]
        rows = [f for f in self.all if f.severity in keep]
        self.model.replace(rows)
        self.count.setText(f"{len(rows)} of {len(self.all)} findings")
        self.view.resizeColumnsToContents()

    def _open(self, index):
        f = self.model.row_at(index)
        if f is not None:
            self.jump.emit(f.start, f.end)


# ---- Compare runs ---------------------------------------------------------------------------------
class CompareTab(QtWidgets.QWidget):
    compare = QtCore.Signal(list, str)          # run folders, metric

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QHBoxLayout(self)
        side = QtWidgets.QVBoxLayout()
        self.list = QtWidgets.QListWidget()
        side.addWidget(QtWidgets.QLabel("Runs to compare (up to 4)"))
        side.addWidget(self.list, 1)
        add = QtWidgets.QPushButton("Add run folder…")
        add.clicked.connect(self._add)
        rem = QtWidgets.QPushButton("Remove")
        rem.clicked.connect(lambda: self.list.takeItem(self.list.currentRow()))
        self.metric_box = QtWidgets.QComboBox()
        self.metric_box.addItems(["Voltage vs discharged mAh (battery 1)", "SOC vs elapsed hours (battery 1)"])
        go = QtWidgets.QPushButton("Compare")
        go.setObjectName("accent")
        go.clicked.connect(self._go)
        for w in (add, rem, self.metric_box, go):
            side.addWidget(w)
        self.msg = fine("")
        side.addWidget(self.msg)
        lay.addLayout(side, 1)
        self.plot = small_plot("Run comparison")
        lay.addWidget(self.plot, 3)
        self.out_dir = "."

    def _add(self):
        if self.list.count() >= 4:
            return
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose a run folder", str(self.out_dir))
        if d:
            self.list.addItem(d)

    def _go(self):
        runs = [self.list.item(k).text() for k in range(self.list.count())]
        if runs:
            self.msg.setText("Loading runs…")
            self.compare.emit(runs, "vq" if self.metric_box.currentIndex() == 0 else "soc")

    def show_curves(self, curves: list, metric: str):
        self.plot.clear()
        self.plot.addLegend(offset=(-10, 10))
        self.plot.setLabel("bottom", "discharged mAh" if metric == "vq" else "elapsed h")
        self.plot.setLabel("left", "mV" if metric == "vq" else "SOC %")
        for k, (name, x, y) in enumerate(curves):
            self.plot.plot(x, y, pen=pg.mkPen(COMPARE_COLOURS[k % 4], width=1.6), name=name, connect="finite")
        self.msg.setText(f"{len(curves)} run(s) plotted." if curves else "No comparable data (needs a discharge ≥ 30 min).")
