"""Dashboard cards: one per battery (PinguIn battery card), info cards, and
the battery comparison strip."""
from __future__ import annotations

import numpy as np
from PySide6 import QtCore, QtWidgets

from ..fmt import is_num, num, signed
from .theme import battery_colour, tok
from .widgets import BatteryIcon, Badge, Card, Sparkline, Thermometer


def op_state(current, deadband: float) -> tuple[str, str]:
    """PinguIn opState: the badge comes from current and deadband, never from
    the battery manager's `charging` flag."""
    if not is_num(current):
        return "", "No data"
    if current > deadband:
        return "ok", "⬆ Charging"
    if current < -deadband:
        return "info", "⬇ Discharging"
    return "", "Idle"


def temp_level(temp, cfg) -> tuple[str, str]:
    if not is_num(temp):
        return "", ""
    if temp >= cfg.temp_high_c:
        return "bad", "Too hot"
    if temp <= cfg.temp_low_c:
        return "bad", "Too cold"
    if temp >= cfg.temp_warn_c:
        return "warn", "Warm"
    return "", "Normal"


def gauge_fresh(dev: dict | None) -> bool:
    """A responding gauge with a recent sample (same rule as the FET badges)."""
    age = (dev or {}).get("sample_age_s")
    return bool(dev and dev.get("state") == "ok" and not dev.get("ship_requested")
                and age is not None and age <= max(3.0, 3 * dev.get("sample_interval_s", 1.0)))


HOST_CONTROL_BLOCKS_TIP = ("Host control is ON for this battery: LogMon set CommStat.CHGOff when it was "
                           "enabled, so the BMS keeps charging blocked whatever the heartbeat does.\n"
                           "Turn Host control OFF to give charge control back to the BMS/heartbeat.")


def fet_status(dev: dict | None, field: str) -> tuple[str, str, str]:
    """Show only a recent, responding gauge's measured FET state."""
    label = "Charge FET" if field == "charge_fet_on" else "Discharge FET"
    tip = "Gauge-reported FET state; refreshed each I²C sample. ON does not imply current is flowing."
    age = (dev or {}).get("sample_age_s")
    interval = (dev or {}).get("sample_interval_s", 1.0)
    fresh = (dev and dev.get("state") == "ok" and not dev.get("ship_requested")
             and age is not None and age <= max(3.0, 3 * interval))
    value = ((dev or {}).get("last") or {}).get(field) if fresh else None
    state = "ON" if value is True else "OFF" if value is False else "Unknown"
    return ("ok" if value is True else "info" if value is False else "", f"{label}: {state}", tip)


def termination_status(dev: dict | None) -> tuple[str, str]:
    """Return only a fresh gauge's active termination threshold, in mA."""
    age = (dev or {}).get("sample_age_s")
    fresh = (dev and dev.get("state") == "ok" and not dev.get("ship_requested")
             and age is not None and age <= max(3.0, 3 * dev.get("sample_interval_s", 1.0)))
    value = ((dev or {}).get("last") or {}).get("ichg_term_a") if fresh else None
    tip = ("Live charge-termination threshold read from IChgTerm (0x01E). "
           "This is the configured threshold, not the measured battery current. "
           "RAM-only changes can revert after a gauge reset or NVM recall.")
    text = f"{value * 1000:g} mA" if is_num(value) and value >= 0 else "Unknown"
    return f"Charge termination: {text}", tip


def parallel_status(dev: dict | None, deadband_ma: float, others=()) -> tuple[str, str, str]:
    """(level, badge text, tooltip) for the parallel-charging row of a battery.

    With nPackCfg.ParEn set the gauge keeps its charge FET on only while the
    host sends the heartbeat at least every 1.4 s, so a stopped heartbeat must
    end charging. If current still flows, something else keeps the gauge awake."""
    cc = (dev or {}).get("charge_control") or {}
    hb = (dev or {}).get("heartbeat") or {}
    par = cc.get("parallel_enabled")
    if dev is None:
        return "", "Parallel —", "Needs a live I²C connection to this battery"
    if not gauge_fresh(dev):
        why = "ship requested" if dev.get("ship_requested") else (
            "not responding" if dev.get("state") != "ok" else "no recent sample")
        return "warn", f"Parallel: unknown · gauge {why}", (
            "The gauge is not responding, so its protection state and whether the heartbeat "
            "reaches it are unknown. Values shown elsewhere may be the last known reading.")
    if par is None:
        return "", "Parallel: waiting for gauge", "ParEn is read with the first slow register read."
    fet = fet_status(dev, "charge_fet_on")[1].split(": ", 1)[1].lower()
    override = {True: "enabled", False: "disabled"}.get(cc.get("override_enabled"), "unknown")
    detail = [f"ParEn (parallel charging): {'on' if par else 'off'}",
              f"CmOvrdEn (host FET control): {override}",
              f"CHGOff (host charge-off): {'set' if cc.get('charge_allowed') is False else 'clear'}",
              f"Charge FET (HProtCfg2.CHGs): {fet}",
              f"BlockChg: {'set' if cc.get('block_charge') else 'clear'} · "
              f"ChgWDT (heartbeat watchdog): {'tripped' if cc.get('charge_watchdog') else 'clear'}",
              "Protection state is read about once a minute."]
    if hb.get("age_s") is not None:
        detail.append(f"Last heartbeat from this window: {hb['age_s']:.1f} s ago")
    if not par:
        return "info", "Parallel: OFF", "\n".join(detail + ["Parallel mode is off, so the heartbeat has no effect."])
    if cc.get("override_enabled") and cc.get("charge_allowed") is False:
        return "info", f"Parallel: ON · CHGOff set by host control · FET {fet}", "\n".join(
            detail + [HOST_CONTROL_BLOCKS_TIP])
    if hb.get("on") and not hb.get("sending", True):
        return "warn", "Parallel: ON · heartbeat switched on but not reaching the gauge", "\n".join(
            detail + ["No heartbeat has been sent recently (bus errors?). The gauge blocks charging "
                      "1.4 s after the last one."])
    if hb.get("on"):
        every = hb.get("interval_s") or 0
        return "ok", f"Parallel: ON · heartbeat {every:g} s · FET {fet}", "\n".join(detail)
    cur = ((dev.get("last") or {}).get("current_a"))
    charging = is_num(cur) and cur * 1000.0 > deadband_ma
    off = hb.get("off_s")
    if off is not None and off < 3.0:
        return "warn", "Parallel: ON · heartbeat stopped, FET drops within 1.4 s", "\n".join(detail)
    if charging:
        who = (f"\nOther LogMon process still running (PID {', '.join(str(o['pid']) for o in others)}): "
               "its heartbeat keeps charging allowed.") if others else ""
        return "bad", "Parallel: heartbeat stopped but STILL CHARGING", "\n".join(
            detail + ["The gauge should block charging 1.4 s after the last heartbeat. Something is still "
                      "sending it, or the charger does not go through this gauge's FET." + who])
    return "ok", "Parallel: ON · heartbeat stopped · not charging", "\n".join(detail)


class BatteryCard(Card):
    host_control_requested = QtCore.Signal(int, bool)
    charge_requested = QtCore.Signal(int, bool)

    def __init__(self, battery: int, cfg, parent=None):
        super().__init__(f"Battery {battery}", battery_colour(battery), parent)
        self.b, self.cfg = battery, cfg
        self.title.setText(("● " if battery == 1 else "■ ") + f"BATTERY {battery}")
        self.title.setStyleSheet(f"color:{battery_colour(battery)}")
        head = QtWidgets.QHBoxLayout()
        self.state = Badge("No data")
        head.addWidget(self.state)
        head.addStretch(1)
        self.charge_status = QtWidgets.QLabel("Charge permission: —")
        self.charge_status.setObjectName("muted")
        head.addWidget(self.charge_status)
        self.body.addLayout(head)
        par = QtWidgets.QHBoxLayout()
        self.parallel = Badge("Parallel —")
        par.addWidget(self.parallel)
        par.addStretch(1)
        self.body.addLayout(par)
        fets = QtWidgets.QHBoxLayout()
        self.fet_badges = {}
        for field in ("charge_fet_on", "discharge_fet_on"):
            badge = Badge("")
            self.fet_badges[field] = badge
            fets.addWidget(badge)
        fets.addStretch(1)
        self.body.addLayout(fets)
        self.termination = QtWidgets.QLabel("Charge termination: Unknown")
        self.termination.setObjectName("muted")
        self.termination.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.body.addWidget(self.termination)
        controls = QtWidgets.QHBoxLayout()
        self.host_control_btn = QtWidgets.QPushButton("Host control: Unknown")
        self.host_control_btn.setCheckable(True)
        self.host_control_btn.setToolTip(
            "ON: LogMon controls this battery's charge FET (starts with charging blocked).\n"
            "OFF: the BMS firmware controls the FETs on its own; Allow charging is unavailable.\n"
            "Uses temporary configuration and a firmware restart; no NVM programming.")
        self.host_control_btn.clicked.connect(lambda on: self.host_control_requested.emit(self.b, on))
        self.charge_btn = QtWidgets.QPushButton("Allow charging: Unknown")
        self.charge_btn.setCheckable(True)
        self.charge_btn.setToolTip(self.CHARGE_TIP)
        self.charge_btn.clicked.connect(lambda on: self.charge_requested.emit(self.b, on))
        controls.addWidget(self.host_control_btn)
        controls.addWidget(self.charge_btn)
        self.body.addLayout(controls)
        self.control_note = QtWidgets.QLabel("")
        self.control_note.setWordWrap(True)
        self.control_note.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.body.addWidget(self.control_note)
        self.set_controls(None)
        self.set_fets(None)
        self.set_charge_state(None, "Needs a live I²C connection")
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(14)
        self.icon = BatteryIcon(cfg.soc_low_pct)
        grid.addWidget(self.icon, 0, 0, 2, 1)
        self.v = self._value(grid, 0, 1, "Voltage", "V")
        self.thermo = Thermometer()
        self.t = self._value(grid, 0, 2, "Temperature", "°C", self.thermo)
        self.i = self._value(grid, 1, 1, "Current (positive = charging)", "mA filtered", span=2)
        self.cap = self._value(grid, 2, 1, "Remaining capacity", "mAh", span=2)
        self.body.addLayout(grid)
        self.spark_i = Sparkline()
        self.spark_v = Sparkline(dashed=True)
        self.body.addWidget(self.spark_i)
        self.body.addWidget(self.spark_v)
        cap = QtWidgets.QLabel("last 5 min · current (solid) · voltage (dashed)")
        cap.setObjectName("muted")
        self.body.addWidget(cap)
        self.eta = QtWidgets.QLabel("")
        self.eta.setWordWrap(True)
        self.eta.setObjectName("muted")
        self.body.addWidget(self.eta)

    CHARGE_TIP = ("ON: LogMon sends the charge heartbeat to this battery.\n"
                  "OFF: heartbeat stops; in parallel mode (ParEn=1) the BMS blocks charging within 1.4 s.\n"
                  "With ParEn=0 the heartbeat has no effect and the BMS alone controls charging.\n"
                  "Heartbeat only: no register writes. A manual command stops automatic balancing.")

    def set_controls(self, dev: dict | None, busy: bool = False) -> None:
        cc = (dev or {}).get("charge_control") or {}
        fresh = gauge_fresh(dev)
        override = cc.get("override_enabled") if fresh else None
        self.host_control_btn.setText("Host control: " + ("Unknown" if override is None
                                      else "ON" if override else "OFF"))
        self.host_control_btn.setChecked(override is True)
        self.host_control_btn.setEnabled(fresh and override is not None and not busy)
        hb_on = ((dev or {}).get("heartbeat") or {}).get("on") if fresh else None
        # While host control is ON, CHGOff (set when it was enabled) blocks
        # charging; the heartbeat switch would only pretend to allow it.
        host_blocks = override is True
        self.charge_btn.setEnabled(fresh and hb_on is not None and not busy and not host_blocks)
        self.charge_btn.setChecked(hb_on is True)
        state = ("Unknown" if hb_on is None else "blocked by host control" if host_blocks
                 else "ON" if hb_on else "OFF")
        self.charge_btn.setText(f"Allow charging: {state}")
        self.charge_btn.setToolTip(HOST_CONTROL_BLOCKS_TIP if host_blocks else self.CHARGE_TIP)

    def set_fets(self, dev: dict | None) -> None:
        for field, badge in self.fet_badges.items():
            level, text, tip = fet_status(dev, field)
            badge.set_state(level, text)
            badge.setToolTip(tip)
        text, tip = termination_status(dev)
        self.termination.setText(text)
        self.termination.setToolTip(tip)

    def set_parallel(self, level: str, text: str, tip: str) -> None:
        self.parallel.set_state(level, text)
        self.parallel.setToolTip(tip)

    def set_charge_state(self, allowed: bool | None, note: str = "", enabled: bool | None = None) -> None:
        """Show each gauge's permission independently of the shared switch."""
        state = "—" if allowed is None else "allowed" if allowed else "blocked"
        self.charge_status.setText(f"Charge permission: {state}")
        self.charge_status.setToolTip(note or "Controlled by the shared Allow charging switch")

    def _value(self, grid, row, col, label, unit, extra=None, span=1):
        box = QtWidgets.QVBoxLayout()
        k = QtWidgets.QLabel(label)
        k.setObjectName("muted")
        box.addWidget(k)
        line = QtWidgets.QHBoxLayout()
        if extra is not None:
            line.addWidget(extra)
        val = QtWidgets.QLabel("—")
        val.setObjectName("big")
        line.addWidget(val)
        u = QtWidgets.QLabel(unit)
        u.setObjectName("muted")
        line.addWidget(u, 0, QtCore.Qt.AlignBottom)
        line.addStretch(1)
        box.addLayout(line)
        sub = QtWidgets.QLabel("")
        sub.setObjectName("muted")
        box.addWidget(sub)
        grid.addLayout(box, row, col, 1, span)
        val.sub = sub
        return val

    def update_from(self, row: dict | None, spark=None, eta_text: str | None = None,
                    stale: bool = False) -> None:
        """row: latest committed sample (Engine row) or None.
        spark: (x, current, voltage, end, gap) arrays for the last 5 minutes."""
        p = f"b{self.b}_"
        valid = bool(row) and row.get(p + "available") == 1 and row.get(p + "valid") == 1
        if not valid:
            self.state.set_state("", "Not reporting" if row else "No data")
            self.icon.set_soc(None)
            for w in (self.v, self.t, self.i, self.cap):
                w.setText("—")
                w.sub.setText("")
            self.thermo.set_temp(None, "")
            self.eta.setText("")
            self.set_accent(battery_colour(self.b))
            return
        soc, mv, temp = row.get(p + "soc_pct"), row.get(p + "vcell_mv"), row.get(p + "temp_c")
        inst = row.get(p + "current_ma")
        reported, averaged = row.get(p + "current_rep_ma"), row.get(p + "avg_current_ma")
        rep_cap, full_cap = row.get(p + "rep_cap_mah"), row.get(p + "full_cap_mah")
        # CurrRep is the gauge's low-noise current output. Keep instantaneous
        # Current in the sublabel and in all charge/energy calculations.
        shown = reported if is_num(reported) else averaged if is_num(averaged) else inst
        level, text = op_state(shown, self.cfg.deadband_ma)
        self.state.set_state(level, text + (" · stale" if stale else ""))
        self.icon.set_soc(soc)
        self.v.setText(num(mv / 1000.0, 3) if is_num(mv) else "—")
        pack = row.get(p + "pckp_mv")
        self.v.sub.setText(f"{num(mv)} mV" + (f" · pack {num(pack)} mV" if is_num(pack) else ""))
        tl, tt = temp_level(temp, self.cfg)
        self.t.setText(num(temp, 1))
        self.t.sub.setText(tt)
        self.thermo.set_temp(temp, tl)
        self.i.setText(signed(shown, 2))
        self.i.sub.setText(f"instant {signed(inst, 2)} mA" if is_num(inst) else "")
        self.cap.setText(num(rep_cap, 1))
        self.cap.sub.setText(f"full {num(full_cap, 1)} mAh" if is_num(full_cap) else "")
        alarm = (is_num(soc) and soc <= self.cfg.soc_low_pct) or tl == "bad"
        self.set_accent(tok("bad") if alarm else tok("warn") if tl == "warn" else battery_colour(self.b))
        for w in (self.v, self.t, self.i):
            w.setStyleSheet(f"color:{tok('faint')}" if stale else "")
        if spark is not None:
            x, cur, volt, end, gap = spark
            self.spark_i.set_data(x, cur, battery_colour(self.b), end, 300.0, gap)
            self.spark_v.set_data(x, volt, battery_colour(self.b), end, 300.0, gap)
        self.eta.setText("" if stale else (eta_text or ""))


class InfoCard(Card):
    """A titled card of monospace lines (MCU, modem/RAM, data quality)."""

    def __init__(self, title: str, accent: str, parent=None):
        super().__init__(title, accent, parent)
        self.text = QtWidgets.QLabel("—")
        self.text.setObjectName("mono")
        self.text.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.body.addWidget(self.text)
        self.body.addStretch(1)

    def set_lines(self, lines: list[str]) -> None:
        self.text.setText("\n".join(lines))


class CompareStrip(QtWidgets.QLabel):
    def update_from(self, cmp: dict | None) -> None:
        if not cmp or all(v is None for v in cmp.values()):
            self.hide()
            return
        parts = [f"<span style='color:{battery_colour(1)}'>●</span>"
                 f"<span style='color:{battery_colour(2)}'>■</span> Battery 1 vs 2 (1 − 2)"]
        for label, key, unit, nd in (("voltage Δ", "dv_mv", "mV", 0), ("SOC Δ", "dsoc_pct", "%", 1),
                                     ("temperature Δ", "dtemp_c", "°C", 1), ("combined current", "combined_ma", "mA", 0)):
            if cmp.get(key) is not None:
                parts.append(f"{label} <b>{signed(cmp[key], nd)} {unit}</b>")
        self.setText(" &nbsp;·&nbsp; ".join(parts))
        self.show()


def spark_arrays(view, battery: int, end: float, gap: float, span: float = 300.0):
    """Arrays for the 5-minute sparklines from a StoreView."""
    if view is None or len(view) == 0:
        return None
    sl = view.span(end - span, end)
    x = view.x[sl]
    if x.size == 0:
        return None
    return (x, view.col(f"b{battery}_i")[sl], view.col(f"b{battery}_v")[sl], end, gap)
