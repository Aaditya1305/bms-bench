"""History charts (PinguIn "trading chart" behaviour on the desktop).

Four stacked single-metric charts share one time axis. Gestures:
  Ctrl+wheel zoom at cursor · drag pan · Shift/Ctrl+drag box zoom · Alt+drag
  measure · Shift+wheel pan · drag the time axis to stretch · drag a value
  axis to scale (manual scale) · Ctrl+wheel on a value axis · double-click a
  value axis = auto scale · double-click a chart / Home = preset ·
  + - ← → ↑ ↓ keys · overview strip (drag window or edges, click to centre).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from ..analysis.binning import (LodCache, bin_auto, band_arrays, binned_mean_in, binned_nearest,
                                binned_value_at, line_arrays)
from ..analysis.energy import effective_gap
from ..analysis.viewmath import (TICK_FORMATS, View, auto_y_range, axis_factor, nice_ticks,
                                 tick_kind, wheel_factor)
from ..config import get_tz
from ..fmt import dur, num, signed, uptime
from .history_state import CHART_IDS, RANGES, HistoryState
from .theme import battery_colour, tok

CHARTS = {
    "v": ("Voltage", "mV", 0, None, None),
    "soc": ("State of charge", "%", 1, 0.0, 100.0),
    "i": ("Current · positive = charging", "mA", 0, None, None),
    "t": ("Temperature", "°C", 1, None, None),
}
CTRL = QtCore.Qt.ControlModifier | QtCore.Qt.MetaModifier
RANGE_KEYS = {secs: n for n, (_text, secs) in enumerate(RANGES, start=1)}


class TimeAxis(pg.AxisItem):
    """Ticks on round local times (or uptime); dragging stretches the window."""

    def __init__(self, panel, show_values: bool = True):
        super().__init__("bottom")
        self.panel = panel
        self._span = 1.0
        self.setStyle(showValues=show_values)

    def tickValues(self, minVal, maxVal, size):
        self._span = max(maxVal - minVal, 1e-9)
        n = max(3, min(10, int(size // 90)))
        off = self.panel.offset_at if self.panel.mode == "time" else None
        return [(1.0, nice_ticks(minVal, maxVal, n, off))]

    def tickStrings(self, values, scale, spacing):
        if self.panel.mode == "time":
            fmt = TICK_FORMATS[tick_kind(self._span)]
            return [datetime.fromtimestamp(v, self.panel.tz).strftime(fmt) for v in values]
        return [uptime(v) for v in values]

    def mouseDragEvent(self, ev):
        if ev.button() != QtCore.Qt.LeftButton:
            ev.ignore()
            return
        ev.accept()
        if ev.isStart():
            self.panel.begin_gesture()
        self.panel.scale_x(axis_factor(ev.scenePos().x() - ev.lastScenePos().x()))
        if ev.isFinish():
            self.panel.end_gesture()

    def mouseClickEvent(self, ev):
        ev.ignore()


def zone_offset(tz, t: float) -> float:
    try:
        return tz.utcoffset(datetime.fromtimestamp(t, tz)).total_seconds()
    except (OverflowError, OSError, ValueError):
        return 0.0


class ClockAxis(TimeAxis):
    """Zone-aware time axis for plots outside the history panel (no gestures)."""

    def __init__(self, tz=None):
        self.clock = SimpleNamespace(mode="time", tz=tz or timezone.utc, offset_at=None)
        self.clock.offset_at = lambda t: zone_offset(self.clock.tz, t)
        super().__init__(self.clock)

    def set_tz(self, tz) -> None:
        self.clock.tz = tz
        self.picture = None
        self.update()

    def mouseDragEvent(self, ev):
        ev.ignore()


class ValueAxis(pg.AxisItem):
    """Drag up/down or Ctrl+wheel to scale the chart's values; double-click = auto."""

    def __init__(self, panel, cid: str):
        super().__init__("left")
        self.panel, self.cid = panel, cid
        self.setWidth(58)

    def mouseDragEvent(self, ev):
        if ev.button() != QtCore.Qt.LeftButton:
            ev.ignore()
            return
        ev.accept()
        if ev.isStart():
            self.panel.begin_gesture()
        self.panel.scale_y(self.cid, axis_factor(ev.lastScenePos().y() - ev.scenePos().y()))
        if ev.isFinish():
            self.panel.end_gesture()

    def mouseClickEvent(self, ev):
        if ev.double():
            self.panel.clear_y(self.cid)
            ev.accept()
        else:
            ev.ignore()

    def wheelEvent(self, ev):
        if ev.modifiers() & CTRL:
            self.panel.scale_y(self.cid, wheel_factor(-ev.delta() / 120.0 * 100.0))
            ev.accept()
        else:
            ev.ignore()


class GestureViewBox(pg.ViewBox):
    def __init__(self, panel, cid: str):
        super().__init__(enableMenu=False)
        self.panel, self.cid = panel, cid
        self.setMouseEnabled(x=False, y=False)
        self._mode = None
        self._x0 = 0.0

    def wheelEvent(self, ev, axis=None):
        dy = -ev.delta() / 120.0 * 100.0
        mods = ev.modifiers()
        if mods & CTRL:
            self.panel.zoom_at(self.mapSceneToView(ev.scenePos()).x(), wheel_factor(dy))
            ev.accept()
        elif mods & QtCore.Qt.ShiftModifier:
            self.panel.pan_px(-dy)
            ev.accept()
        else:
            ev.ignore()

    def mouseDragEvent(self, ev, axis=None):
        if ev.button() != QtCore.Qt.LeftButton:
            ev.ignore()
            return
        ev.accept()
        p = self.mapSceneToView(ev.scenePos())
        if ev.isStart():
            mods = ev.modifiers()
            self._mode = ("box" if mods & (QtCore.Qt.ShiftModifier | CTRL)
                          else "measure" if mods & QtCore.Qt.AltModifier else "pan")
            self._x0 = self.mapSceneToView(ev.buttonDownScenePos()).x()
            self.panel.begin_gesture()
        if self._mode == "pan":
            last = self.mapSceneToView(ev.lastScenePos())
            self.panel.pan_by(last.x() - p.x(), self.cid, last.y() - p.y())
        elif self._mode == "box":
            self.panel.show_box(self.cid, self._x0, p.x())
        elif self._mode == "measure":
            self.panel.show_measure(self.cid, self._x0, p.x())
        if ev.isFinish():
            if self._mode == "box":
                far = abs(ev.scenePos().x() - ev.buttonDownScenePos().x()) > 8
                self.panel.finish_box(self._x0, p.x(), far)
            self._mode = None
            self.panel.end_gesture()

    def mouseClickEvent(self, ev):
        if ev.button() == QtCore.Qt.LeftButton:
            if ev.double():
                self.panel.reset_zoom()
            else:
                self.panel.clear_measure()
            ev.accept()
        else:
            ev.ignore()


class OverviewBox(pg.ViewBox):
    """Overview strip: click outside the window to centre it there."""

    def __init__(self, panel):
        super().__init__(enableMenu=False)
        self.panel = panel
        self.setMouseEnabled(x=False, y=False)

    def mouseClickEvent(self, ev):
        if ev.button() == QtCore.Qt.LeftButton:
            self.panel.centre_at(self.mapSceneToView(ev.scenePos()).x())
            ev.accept()

    def mouseDragEvent(self, ev, axis=None):
        ev.ignore()

    def wheelEvent(self, ev, axis=None):
        ev.ignore()


class HistoryPanel(QtWidgets.QWidget):
    """compact=True: dashboard mini-history (no toolbar, overview or table)."""
    windowChanged = QtCore.Signal(float, float)      # debounced, for the range table
    annotateRequested = QtCore.Signal(float)
    exportRequested = QtCore.Signal()
    axisChanged = QtCore.Signal(str)                 # "auto" | "time" | "uptime"

    def __init__(self, cfg, compact: bool = False, parent=None):
        super().__init__(parent)
        self.cfg, self.compact = cfg, compact
        self.tz = get_tz(cfg.tz)
        self.state = HistoryState(3600)
        self.mode = "time"
        self.axis_choice = "auto"
        self.view_data = None
        self.live_now = None
        self.annotations: list[dict] = []
        self.caches: dict[str, LodCache] = {}
        self.binned: dict = {}
        self.gesturing = False
        self.hover_x = None
        self.hover_chart = "v"
        self.show_band = True
        self._gap = (None, cfg.max_gap_s)
        self._yr: dict[str, tuple[float, float]] = {}
        self._win = None
        self._lim = None
        self._end = 0.0
        self._ann_items: list = []
        self._syncing = False
        self._last_follow = time.monotonic()
        self._build()
        self._render_timer = QtCore.QTimer(self, singleShot=True, interval=16)
        self._render_timer.timeout.connect(self.render)
        self._emit_timer = QtCore.QTimer(self, singleShot=True, interval=300)
        self._emit_timer.timeout.connect(self._emit_window)
        self._follow_timer = QtCore.QTimer(self, interval=10_000)
        self._follow_timer.timeout.connect(self._follow)
        self._follow_timer.start()

    # ---- construction -----------------------------------------------------------------
    def _build(self):
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        if not self.compact:
            lay.addLayout(self._toolbar())
        self.glw = pg.GraphicsLayoutWidget()
        self.glw.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.glw.ci.layout.setVerticalSpacing(2)
        # The charts are not x-linked: render() gives all four the same window exactly (a pyqtgraph
        # link re-derives it from screen geometry and drifts by a fraction of a pixel).
        self.plots, self.curves, self.bands, self.measure, self.boxes, self.cross = {}, {}, {}, {}, {}, {}
        for row, cid in enumerate(CHART_IDS):
            title, unit, _nd, _lo, _hi = CHARTS[cid]
            last = row == len(CHART_IDS) - 1
            vb = GestureViewBox(self, cid)
            p = self.glw.addPlot(row=row, col=0, viewBox=vb,
                                 axisItems={"bottom": TimeAxis(self, show_values=last),
                                            "left": ValueAxis(self, cid)})
            p.hideButtons()
            p.setMenuEnabled(False)
            p.showGrid(x=True, y=True, alpha=0.18)
            p.setTitle(f"<span style='color:{tok('text')};font-weight:600'>{title}</span> "
                       f"<span style='color:{tok('muted')}'>{unit}</span>", justify="left", size="9pt")
            for b in (1, 2):
                c = pg.PlotDataItem(pen=pg.mkPen(battery_colour(b), width=1.8), connect="finite",
                                    symbol=None)
                p.addItem(c)
                self.curves[(cid, b)] = c
                if cid == "i":
                    col = QtGui.QColor(battery_colour(b))
                    col.setAlpha(70)
                    band = pg.PlotDataItem(pen=pg.mkPen(col, width=1), connect="pairs")
                    p.addItem(band)
                    band.setZValue(-5)
                    self.bands[b] = band
            if cid == "i":
                zero = pg.InfiniteLine(0, angle=0, pen=pg.mkPen(tok("faint"), width=1.4))
                p.addItem(zero, ignoreBounds=True)
            line = pg.InfiniteLine(angle=90, pen=pg.mkPen(tok("faint"), width=1, style=QtCore.Qt.DashLine))
            line.hide()
            p.addItem(line, ignoreBounds=True)
            self.cross[cid] = line
            mreg = pg.LinearRegionItem(movable=False, brush=pg.mkBrush(10, 116, 185, 40),
                                       pen=pg.mkPen(tok("accent")))
            mreg.hide()
            p.addItem(mreg, ignoreBounds=True)
            mtext = pg.TextItem("", color=tok("text"), fill=pg.mkBrush(tok("panel")), border=pg.mkPen(tok("line")),
                                anchor=(0, 0))
            mtext.hide()
            p.addItem(mtext, ignoreBounds=True)
            self.measure[cid] = (mreg, mtext)
            breg = pg.LinearRegionItem(movable=False, brush=pg.mkBrush(10, 116, 185, 60))
            breg.hide()
            p.addItem(breg, ignoreBounds=True)
            self.boxes[cid] = breg
            self.plots[cid] = p
        self.glw.scene().sigMouseMoved.connect(self._mouse_moved)
        self.glw.installEventFilter(self)
        lay.addWidget(self.glw, 1)
        self.tip = QtWidgets.QLabel(self.glw)
        self.tip.setStyleSheet(f"background:{tok('tooltip_bg')}; color:{tok('tooltip_text')}; border-radius:6px;"
                               f" padding:6px 8px; font-family:'Cascadia Mono',Consolas; font-size:9pt;")
        self.tip.hide()
        self.tip.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.message = QtWidgets.QLabel("Connect to a port or open a run.", self.glw)
        self.message.setAlignment(QtCore.Qt.AlignCenter)
        self.message.setObjectName("muted")
        if not self.compact:
            self.overview = pg.PlotWidget(viewBox=OverviewBox(self))
            self.overview.setFixedHeight(70)
            self.overview.hideAxis("left")
            self.overview.setMenuEnabled(False)
            self.overview.hideButtons()
            self.overview.setAxisItems({"bottom": TimeAxis(self)})
            self.ov_curves = {b: self.overview.plot(pen=pg.mkPen(battery_colour(b), width=1.2), connect="finite")
                              for b in (1, 2)}
            self.region = pg.LinearRegionItem(brush=pg.mkBrush(10, 116, 185, 35), pen=pg.mkPen(tok("accent"), width=2))
            self.overview.addItem(self.region, ignoreBounds=True)
            self.region.sigRegionChanged.connect(self._region_moved)
            lay.addWidget(self.overview)
        self.note = QtWidgets.QLabel("")
        self.note.setObjectName("muted")
        lay.addWidget(self.note)

    def _toolbar(self):
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(4)
        self.batt_group = QtWidgets.QButtonGroup(self)
        self.batt_buttons = {}
        for key, text in (("1", "● Battery 1"), ("2", "■ Battery 2"), ("both", "Both")):
            btn = QtWidgets.QPushButton(text)
            btn.setCheckable(True)
            btn.setChecked(key == "both")
            btn.setToolTip("Which batteries to draw (key B cycles)")
            btn.clicked.connect(lambda _=False, k=key: self._from_toolbar(self.set_battery, k))
            self.batt_group.addButton(btn)
            self.batt_buttons[key] = btn
            bar.addWidget(btn)
        bar.addSpacing(10)
        self.range_group = QtWidgets.QButtonGroup(self)
        self.range_buttons = {}
        for text, secs in RANGES:
            btn = QtWidgets.QPushButton(text)
            btn.setCheckable(True)
            btn.setChecked(secs == 3600)
            btn.clicked.connect(lambda _=False, s=secs: self._from_toolbar(self.select_range, s))
            self.range_group.addButton(btn)
            self.range_buttons[secs] = btn
            bar.addWidget(btn)
        bar.addSpacing(10)
        self.band_box = QtWidgets.QCheckBox("min/max band")
        self.band_box.setChecked(True)
        self.band_box.setToolTip("Shaded band under the current: lowest and highest reading in each point")
        self.band_box.toggled.connect(self._toggle_band)
        bar.addWidget(self.band_box)
        self.axis_box = QtWidgets.QComboBox()
        self.axis_box.addItems(["Auto", "Time", "Uptime"])
        self.axis_box.setToolTip("Time = device UTC clock; Uptime = device uptime (always available)")
        self.axis_box.currentTextChanged.connect(self._axis_changed)
        bar.addWidget(self.axis_box)
        self.reset_btn = QtWidgets.QPushButton("Reset zoom")
        self.reset_btn.setToolTip("Back to the selected range (Home or double-click a chart)")
        self.reset_btn.clicked.connect(lambda: self._from_toolbar(self.reset_zoom))
        self.reset_btn.hide()
        bar.addWidget(self.reset_btn)
        csv = QtWidgets.QPushButton("CSV")
        csv.setToolTip("Export the visible window (Ctrl+E)")
        csv.clicked.connect(self.exportRequested.emit)
        bar.addWidget(csv)
        for w in (*self.batt_buttons.values(), *self.range_buttons.values(), self.reset_btn, csv, self.band_box):
            w.setFocusPolicy(QtCore.Qt.TabFocus)     # a click keeps the keyboard on the chart
        bar.addStretch(1)
        self.zoom_info = QtWidgets.QLabel("")
        self.zoom_info.setObjectName("muted")
        bar.addWidget(self.zoom_info)
        return bar

    def _from_toolbar(self, action, *args):
        action(*args)
        self.glw.setFocus()

    def _sync_ranges(self, lim):
        """Highlight the active preset only while it is what the charts show, and disable
        presets the recording cannot fill (they would all look like "All")."""
        data_span = lim.hi - lim.lo
        self.range_group.setExclusive(False)
        for secs, btn in self.range_buttons.items():
            btn.setChecked(not self.state.zoomed and secs == self.state.range_s)
            fits = secs == 0 or secs < data_span
            btn.setEnabled(fits)
            text = btn.text()
            btn.setToolTip((f"Show the last {text}" if secs else "Show all data")
                           + (f" (key {RANGE_KEYS[secs]})" if fits else " — the recording is shorter"))
        self.range_group.setExclusive(True)

    # ---- data in ------------------------------------------------------------------------
    def set_data(self, view, live_now: float | None = None, annotations: list | None = None):
        self.view_data = view
        self.live_now = live_now
        if annotations is not None and annotations != self.annotations:
            self.annotations = list(annotations)
            self._draw_annotations()
        self.request_render()

    def set_timezone(self, tz_name: str):
        self.tz = get_tz(tz_name)
        self.request_render()

    def request_render(self):
        if not self._render_timer.isActive():
            self._render_timer.start()

    def offset_at(self, t: float) -> float:
        return zone_offset(self.tz, t)

    def _gap_limit(self) -> float:
        v = self.view_data
        key = (v.version, v.mode)
        if self._gap[0] != key:
            self._gap = (key, effective_gap(v.x, self.cfg.max_gap_s))
        return self._gap[1]

    def window(self):
        v = self.view_data
        first, last = float(v.x[0]), float(v.x[-1])
        end = max(self.live_now, last) if (self.live_now is not None and v.mode == "time") else last
        return self.state.current(first, last, end), self.state.limits(first, last, end), end

    # ---- rendering ----------------------------------------------------------------------
    def render(self):
        v = self.view_data
        if v is None or len(v) == 0:
            for c in self.curves.values():
                c.setData([], [])
            for band in self.bands.values():
                band.setData([], [])
            skipped = getattr(v, "skipped", 0) if v is not None else 0
            self.message.setText("No samples with trusted UTC time — choose Axis: Uptime." if skipped
                                 else "Waiting for the first complete sample…" if v is not None
                                 else "Connect to a port or open a run.")
            self.message.resize(self.glw.size())
            self.message.show()
            return
        self.message.hide()
        self.mode = v.mode
        win, lim, end = self.window()
        self._win, self._lim, self._end = win, lim, end
        gap = self._gap_limit()
        width = self.plots["v"].vb.width() or 800
        max_pts = int(min(1500, max(300, width)))
        off = self.offset_at(win.mid) if v.mode == "time" else 0.0
        shown = self.state.batteries()
        for cid in CHART_IDS:
            vals = []
            for b in (1, 2):
                curve = self.curves[(cid, b)]
                if b not in shown:
                    curve.setData([], [])
                    self.binned.pop((cid, b), None)
                    if cid == "i":
                        self.bands[b].setData([], [])
                    continue
                name = f"b{b}_{cid}"
                cache = self.caches.setdefault(name, LodCache())
                bb = bin_auto(cache, v.x, v.cols[name], v.seg, win.start, win.end, max_pts, gap,
                              off, key=v.mode)
                self.binned[(cid, b)] = bb
                lx, ly = line_arrays(bb)
                curve.setData(lx, ly, connect="finite")
                if len(bb) <= 3:
                    curve.setSymbol("o" if b == 1 else "s")
                    curve.setSymbolSize(6)
                    curve.setSymbolBrush(battery_colour(b))
                else:
                    curve.setSymbol(None)
                vals.append(bb.mean)
                if cid == "i":
                    if self.show_band and bb.bin_s > 0:
                        bx, by = band_arrays(bb)
                        self.bands[b].setData(bx, by, connect="pairs")
                        vals += [bb.lo, bb.hi]
                    else:
                        self.bands[b].setData([], [])
            p = self.plots[cid]
            p.setXRange(win.start, win.end, padding=0)
            _t, _u, _nd, lo_c, hi_c = CHARTS[cid]
            yr = self.state.y_manual.get(cid) or auto_y_range(
                np.concatenate(vals) if vals else np.zeros(0), lo_c, hi_c) or (0.0, 1.0)
            p.setYRange(yr[0], yr[1], padding=0)
            self._yr[cid] = yr
        self._render_overview(win, lim, gap)
        self._update_info(win, v)
        self._emit_timer.start()

    def _render_overview(self, win, lim, gap):
        if self.compact:
            return
        v = self.view_data
        for b in (1, 2):
            if b not in self.state.batteries():
                self.ov_curves[b].setData([], [])
                continue
            cache = self.caches.setdefault(f"ov_b{b}", LodCache())
            bb = bin_auto(cache, v.x, v.cols[f"b{b}_soc"], v.seg, lim.lo, lim.hi, 600, gap, key=v.mode)
            lx, ly = line_arrays(bb)
            self.ov_curves[b].setData(lx, ly, connect="finite")
        self.overview.setXRange(lim.lo, lim.hi, padding=0)
        self._syncing = True
        self.region.setRegion((win.start, win.end))
        self._syncing = False

    def _update_info(self, win, v):
        bins = [b.bin_s for b in self.binned.values()]
        per = max(bins) if bins else 0
        detail = f" · {dur(per)} per point" if per else " · every sample"
        if not self.compact:
            if self.state.zoomed:
                self.zoom_info.setText(f"Zoomed: {dur(win.span)} window{detail}")
            else:
                self.zoom_info.setText(f"{dur(win.span)}{detail}")
            self.reset_btn.setVisible(self.state.zoomed or bool(self.state.y_manual))
            self._sync_ranges(self._lim)
        note = (f"Time axis: {self.cfg.tz}" if v.mode == "time"
                else "Uptime axis (device clock not trusted) — latest boot only")
        if v.skipped and v.mode == "time":
            note += f" · {v.skipped} samples without trusted UTC not plotted"
        if self.state.y_manual:
            note += " · manual value scale on " + ", ".join(CHARTS[c][0] for c in self.state.y_manual)
        self.note.setText(note)

    def _emit_window(self):
        if self._win is not None:
            self.windowChanged.emit(self._win.start, self._win.end)

    def _draw_annotations(self):
        for p, item in self._ann_items:
            p.removeItem(item)
        self._ann_items = []
        for a in self.annotations:
            for cid, p in self.plots.items():
                line = pg.InfiniteLine(a["x"], angle=90, movable=False,
                                       pen=pg.mkPen(tok("info"), width=1.2, style=QtCore.Qt.DotLine),
                                       label=a["text"] if cid == "v" else None,
                                       labelOpts={"position": 0.92, "color": tok("info"), "fill": tok("panel")})
                line.setToolTip(a["text"])
                p.addItem(line, ignoreBounds=True)
                self._ann_items.append((p, line))

    # ---- gestures (called by the view boxes and axes) ----------------------------------------
    def _data_per_px(self) -> float:
        w = self.plots["v"].vb.width() or 1.0
        return (self._win.span if self._win else 1.0) / max(w, 1.0)

    def begin_gesture(self):
        self.gesturing = True
        self._hide_hover()

    def end_gesture(self):
        self.gesturing = False

    def _ready(self) -> bool:
        """True when a window exists; renders once on demand so navigation
        (e.g. jumping to a finding) works before the first timed render."""
        if self.view_data is None or len(self.view_data) == 0:
            return False
        if self._win is None:
            self.render()
        return self._win is not None

    def zoom_at(self, anchor: float, factor: float):
        if self._ready():
            self._win = self.state.zoom_at(self._win, anchor, factor, self._lim, self._end)
            self.request_render()

    def pan_by(self, dx: float, cid: str | None = None, dy: float = 0.0):
        if not self._ready():
            return
        if dx:
            self._win = self.state.pan_by(self._win, dx, self._lim, self._end)
        if dy and cid in self.state.y_manual:
            self.state.pan_y(cid, dy)
        self.request_render()

    def pan_px(self, px: float):
        self.pan_by(px * self._data_per_px())

    def scale_x(self, factor: float):
        if self._ready():
            self._win = self.state.scale_x(self._win, factor, self._lim, self._end)
            self.request_render()

    def scale_y(self, cid: str, factor: float):
        if self._ready() and cid in self._yr:
            self.state.scale_y(cid, self._yr[cid], factor)
            self.request_render()

    def clear_y(self, cid: str):
        self.state.clear_y(cid)
        self.request_render()

    def show_box(self, cid: str, a: float, b: float):
        reg = self.boxes[cid]
        reg.setRegion((min(a, b), max(a, b)))
        reg.show()

    def finish_box(self, a: float, b: float, far_enough: bool):
        for reg in self.boxes.values():
            reg.hide()
        if far_enough and self._ready():
            self._win = self.state.box_to(self._win, a, b, self._lim, self._end)
            self.request_render()

    def measure_text(self, cid: str, t0: float, t1: float) -> str:
        t0, t1 = min(t0, t1), max(t0, t1)
        _title, unit, nd, _lo, _hi = CHARTS[cid]
        lines = [f"Δt {dur(t1 - t0)}"]
        for b in self.state.batteries():
            bb = self.binned.get((cid, b))
            if bb is None:
                continue
            a, c = binned_value_at(bb, t0), binned_value_at(bb, t1)
            if a is None or c is None:
                continue
            avg = binned_mean_in(bb, t0, t1)
            lines.append(f"B{b}: {num(a, nd)} → {num(c, nd)} {unit} ({signed(c - a, nd)})"
                         + (f" · avg {num(avg, nd)}" if avg is not None else ""))
        return "\n".join(lines)

    def show_measure(self, cid: str, a: float, b: float):
        self.clear_measure()
        reg, text = self.measure[cid]
        reg.setRegion((min(a, b), max(a, b)))
        reg.show()
        text.setText(self.measure_text(cid, a, b))
        lo, hi = self._yr.get(cid, (0, 1))
        text.setPos(min(a, b), hi)
        text.show()

    def clear_measure(self):
        for reg, text in self.measure.values():
            reg.hide()
            text.hide()

    def reset_zoom(self):
        self.state.reset_zoom()
        self.clear_measure()
        self.request_render()

    def select_range(self, seconds: int):
        self.state.select_range(seconds)
        if not self.compact and seconds in self.range_buttons:
            self.range_buttons[seconds].setChecked(True)
        self.request_render()

    def set_battery(self, key: str):
        self.state.battery = key
        if not self.compact:
            self.batt_buttons[key].setChecked(True)
        self.request_render()

    def centre_at(self, x: float):
        if self._ready():
            half = self._win.span / 2
            self._win = self.state.set_window(View(x - half, x + half), self._lim, self._end)
            self.request_render()

    def show_window(self, start: float, end: float):
        """Zoom to [start, end] (used by events and findings)."""
        if self._ready():
            pad = max((end - start) * 0.1, 30.0)
            self._win = self.state.set_window(View(start - pad, end + pad), self._lim, self._end)
            self.request_render()

    def _region_moved(self):
        if self._syncing or not self._ready():
            return
        a, b = self.region.getRegion()
        self._win = self.state.set_window(View(a, b), self._lim, self._end)
        self.request_render()

    def _toggle_band(self, on: bool):
        self.show_band = on
        self.request_render()

    def _axis_changed(self, text: str):
        self.axis_choice = text.lower()
        self.state.reset_zoom()
        self.axisChanged.emit(self.axis_choice)

    def _follow(self):
        now = time.monotonic()
        dt, self._last_follow = now - self._last_follow, now
        if self.gesturing or self.hover_x is not None or not self._ready():
            return
        if self.live_now is not None:
            self.state.follow_tick(dt, self._lim)
            self.request_render()

    # ---- hover ------------------------------------------------------------------------------------
    def _mouse_moved(self, pos):
        if self.gesturing or not self._ready():
            return
        for cid, p in self.plots.items():
            if p.vb.sceneBoundingRect().contains(pos):
                x = p.vb.mapSceneToView(pos).x()
                self.hover_x, self.hover_chart = x, cid
                for line in self.cross.values():
                    line.setPos(x)
                    line.show()
                self._show_tip(x, pos)
                return
        self._hide_hover()

    def tooltip_text(self, x: float) -> str:
        span = self._win.span if self._win else 0
        if self.mode == "time":
            fmt = "%a %d %b %H:%M:%S" if span <= 1800 else "%a %d %b %H:%M"
            head = datetime.fromtimestamp(x, self.tz).strftime(fmt)
        else:
            head = "up " + uptime(x)
        bins = [b.bin_s for b in self.binned.values()]
        if bins and max(bins) >= 120:
            head += f" · average of {dur(max(bins))}"
        lines = [head]
        for b in self.state.batteries():
            parts = []
            for cid in CHART_IDS:
                bb = self.binned.get((cid, b))
                _t, unit, nd, _lo, _hi = CHARTS[cid]
                k = binned_nearest(bb, x) if bb is not None else -1
                val = bb.mean[k] if k >= 0 and abs(bb.x[k] - x) <= max(bb.bin_s, self._gap[1]) else None
                parts.append(f"{num(val, nd)} {unit}")
            lines.append(f"{'●' if b == 1 else '■'} B{b}  " + "  ".join(parts))
        return "\n".join(lines)

    def _show_tip(self, x, scene_pos):
        self.tip.setText(self.tooltip_text(x))
        self.tip.adjustSize()
        pt = self.glw.mapFromScene(scene_pos)
        px = min(pt.x() + 16, self.glw.width() - self.tip.width() - 4)
        py = min(pt.y() + 16, self.glw.height() - self.tip.height() - 4)
        self.tip.move(max(px, 4), max(py, 4))
        self.tip.show()

    def _hide_hover(self):
        self.hover_x = None
        self.tip.hide()
        for line in self.cross.values():
            line.hide()

    # ---- keyboard / events ------------------------------------------------------------------------------
    def eventFilter(self, obj, ev):
        if obj is self.glw:
            if ev.type() == QtCore.QEvent.Leave:
                self._hide_hover()
            elif ev.type() == QtCore.QEvent.KeyPress and self.handle_key(ev.key(), ev.text()):
                return True
            elif ev.type() == QtCore.QEvent.Resize:
                self.message.resize(self.glw.size())
                self.request_render()
        return super().eventFilter(obj, ev)

    def handle_key(self, key, text: str = "") -> bool:
        if not self._ready():
            return False
        K = QtCore.Qt
        if text in ("+", "="):
            self.zoom_at(self._win.mid, 1.5)
        elif text in ("-", "_"):
            self.zoom_at(self._win.mid, 1 / 1.5)
        elif key == K.Key_Left:
            self.pan_px(-60)
        elif key == K.Key_Right:
            self.pan_px(60)
        elif key == K.Key_Up:
            self.scale_y(self.hover_chart, 1.25)
        elif key == K.Key_Down:
            self.scale_y(self.hover_chart, 0.8)
        elif key == K.Key_Home:
            self.reset_zoom()
        elif key == K.Key_Escape:
            self.clear_measure()
        elif text.lower() == "b" and not self.compact:
            self.set_battery(self.state.cycle_battery())
        elif text.isdigit() and 1 <= int(text) <= len(RANGES) and not self.compact:
            secs = RANGES[int(text) - 1][1]
            if self.range_buttons[secs].isEnabled():
                self.select_range(secs)
        elif key == K.Key_M and self.hover_x is not None:
            self.annotateRequested.emit(self.hover_x)
        else:
            return False
        return True

    def current_window(self):
        return self._win
