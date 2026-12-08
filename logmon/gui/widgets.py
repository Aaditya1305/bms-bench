"""Small reusable widgets: badges, banners, cards, battery icon, thermometer,
sparkline. All colours come from theme tokens."""
from __future__ import annotations

import math

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from .theme import level_colours, tok


class Badge(QtWidgets.QLabel):
    """Pill with a coloured dot: state text is always written out."""

    def __init__(self, text: str = "", level: str = "", parent=None):
        super().__init__(parent)
        self.set_state(level, text)

    def set_state(self, level: str, text: str) -> None:
        fg, bg = level_colours(level)
        self.setText(f"<span style='color:{fg}'>●</span>&nbsp;{text}")
        self.setStyleSheet(f"QLabel {{ background:{bg}; border:1px solid {tok('line')}; border-radius:11px;"
                           f" padding:2px 10px; font-weight:600; font-size:9pt; }}")
        self.setAccessibleName(text)


class ToggleSwitch(QtWidgets.QAbstractButton):
    """Sliding on/off switch. `clicked(bool)` fires only for user input, so
    setChecked() can mirror device state without triggering an action."""

    W, H = 40, 22

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setFixedSize(self.W, self.H)

    def sizeHint(self) -> QtCore.QSize:
        return QtCore.QSize(self.W, self.H)

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.45)
        on = self.isChecked()
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(tok("ok") if on else tok("faint")))
        p.drawRoundedRect(QtCore.QRectF(0, 0, self.W, self.H), self.H / 2, self.H / 2)
        d = self.H - 6
        p.setBrush(QtGui.QColor("#ffffff"))
        p.drawEllipse(QtCore.QRectF(self.W - d - 3 if on else 3, 3, d, d))
        if self.hasFocus():
            p.setBrush(QtCore.Qt.NoBrush)
            p.setPen(QtGui.QPen(QtGui.QColor(tok("accent")), 2))
            p.drawRoundedRect(QtCore.QRectF(1, 1, self.W - 2, self.H - 2), self.H / 2, self.H / 2)


class BannerArea(QtWidgets.QWidget):
    """Stack of keyed banners (one per condition), each dismissable."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lay = QtWidgets.QVBoxLayout(self)
        self.lay.setContentsMargins(12, 4, 12, 0)
        self.lay.setSpacing(4)
        self.items: dict[str, QtWidgets.QFrame] = {}
        self.dismissed: set[tuple[str, str]] = set()

    def show_banner(self, key: str, level: str, text: str) -> None:
        if (key, text) in self.dismissed:
            return
        fg, bg = level_colours(level)
        fr = self.items.get(key)
        if fr is None:
            fr = QtWidgets.QFrame()
            h = QtWidgets.QHBoxLayout(fr)
            h.setContentsMargins(10, 6, 6, 6)
            lab = QtWidgets.QLabel()
            lab.setWordWrap(True)
            btn = QtWidgets.QToolButton()
            btn.setText("✕")
            btn.setAutoRaise(True)
            btn.setToolTip("Dismiss")
            btn.clicked.connect(lambda _=False, k=key: self._dismiss(k))
            h.addWidget(lab, 1)
            h.addWidget(btn)
            fr.label = lab
            self.items[key] = fr
            self.lay.addWidget(fr)
        fr.setStyleSheet(f"QFrame {{ background:{bg}; border:1px solid {fg}; border-radius:8px; }}"
                         f"QLabel {{ color:{fg}; border:none; font-weight:600; }}")
        fr.label.setText(text)
        fr.text = text
        fr.show()

    def hide_banner(self, key: str) -> None:
        fr = self.items.pop(key, None)
        if fr is not None:
            fr.deleteLater()

    def _dismiss(self, key: str) -> None:
        fr = self.items.get(key)
        if fr is not None:
            self.dismissed.add((key, fr.text))
        self.hide_banner(key)


class Card(QtWidgets.QFrame):
    """Rounded panel with an accent strip and a small caps title."""

    def __init__(self, title: str, accent: str | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.outer = QtWidgets.QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.outer.setSpacing(0)
        self.strip = QtWidgets.QFrame()
        self.strip.setFixedHeight(4)
        self.set_accent(accent or tok("line"))
        self.outer.addWidget(self.strip)
        self.body = QtWidgets.QVBoxLayout()
        self.body.setContentsMargins(12, 8, 12, 10)
        self.body.setSpacing(4)
        self.outer.addLayout(self.body)
        self.title = QtWidgets.QLabel(title.upper())
        self.title.setObjectName("cardtitle")
        self.body.addWidget(self.title)

    def set_accent(self, colour: str) -> None:
        self.strip.setStyleSheet(f"background:{colour}; border-top-left-radius:12px; border-top-right-radius:12px;")


class BatteryIcon(QtWidgets.QWidget):
    """Battery outline with an SOC fill (red <= low, amber <= 40, green)."""

    def __init__(self, low_pct: float = 20.0, parent=None):
        super().__init__(parent)
        self.soc: float | None = None
        self.low = low_pct
        self.setMinimumSize(120, 56)
        self.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)

    def set_soc(self, soc: float | None) -> None:
        self.soc = soc if soc is not None and math.isfinite(soc) else None
        self.setAccessibleName("state of charge " + ("unknown" if self.soc is None else f"{self.soc:.1f} %"))
        self.update()

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        body = QtCore.QRectF(2, 4, 106, 48)
        p.setPen(QtGui.QPen(QtGui.QColor(tok("faint")), 2))
        p.setBrush(QtGui.QColor(tok("panel2")))
        p.drawRoundedRect(body, 9, 9)
        p.setBrush(QtGui.QColor(tok("faint")))
        p.setPen(QtCore.Qt.NoPen)
        p.drawRoundedRect(QtCore.QRectF(110, 18, 8, 20), 2, 2)
        if self.soc is not None:
            colour = tok("bad") if self.soc <= self.low else tok("warn") if self.soc <= 40 else tok("soc")
            p.setBrush(QtGui.QColor(colour))
            p.drawRoundedRect(QtCore.QRectF(7, 9, max(0.0, min(96.0, 96 * self.soc / 100)), 38), 5, 5)
        p.setPen(QtGui.QColor(tok("text")))
        f = p.font()
        f.setPointSize(12)
        f.setBold(True)
        p.setFont(f)
        txt = "—" if self.soc is None else (f"{self.soc:.0f} %" if self.soc >= 99.95 else f"{self.soc:.1f} %")
        p.drawText(body, QtCore.Qt.AlignCenter, txt)


class Thermometer(QtWidgets.QWidget):
    """0-60 degC tube; red when hot or cold, amber when warm."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.temp: float | None = None
        self.colour = tok("faint")
        self.setFixedSize(18, 44)

    def set_temp(self, temp: float | None, level: str) -> None:
        self.temp = temp if temp is not None and math.isfinite(temp) else None
        self.colour = {"bad": tok("bad"), "warn": tok("warn")}.get(level, tok("temp"))
        if self.temp is None:
            self.colour = tok("faint")
        self.update()

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtGui.QPen(QtGui.QColor(tok("faint")), 1.5))
        p.setBrush(QtGui.QColor(tok("panel2")))
        p.drawRoundedRect(QtCore.QRectF(5, 2, 8, 32), 4, 4)
        p.drawEllipse(QtCore.QPointF(9, 36), 6, 6)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(self.colour))
        h = 0.0 if self.temp is None else max(0.0, min(28.0, self.temp / 60.0 * 28.0))
        p.drawRoundedRect(QtCore.QRectF(7, 34 - h, 4, h + 2), 2, 2)
        p.drawEllipse(QtCore.QPointF(9, 36), 4, 4)


class Sparkline(QtWidgets.QWidget):
    """Last-N-minutes line with optional min/max band; breaks at gaps."""

    def __init__(self, dashed: bool = False, parent=None):
        super().__init__(parent)
        self.dashed = dashed
        self.x = self.y = self.lo = self.hi = np.zeros(0)
        self.colour = tok("accent")
        self.gap = 5.0
        self.span = 300.0
        self.end = 0.0
        self.setMinimumHeight(34)

    def set_data(self, x, y, colour: str, end: float, span: float, gap: float, lo=None, hi=None):
        self.x, self.y = np.asarray(x, float), np.asarray(y, float)
        self.lo = None if lo is None else np.asarray(lo, float)
        self.hi = None if hi is None else np.asarray(hi, float)
        self.colour, self.end, self.span, self.gap = colour, end, span, gap
        self.update()

    def paintEvent(self, _e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        m = np.isfinite(self.y)
        if m.sum() < 2:
            p.setPen(QtGui.QColor(tok("faint")))
            p.drawText(QtCore.QRectF(0, 0, w, h), QtCore.Qt.AlignVCenter, "collecting readings…")
            return
        x, y = self.x[m], self.y[m]
        lo_v, hi_v = float(y.min()), float(y.max())
        if self.lo is not None and self.hi is not None:
            lo_v = min(lo_v, float(np.nanmin(self.lo[m])))
            hi_v = max(hi_v, float(np.nanmax(self.hi[m])))
        if hi_v - lo_v < 1e-6:
            lo_v, hi_v = lo_v - 1, hi_v + 1
        X = lambda t: (t - (self.end - self.span)) / self.span * w
        Y = lambda v: h - 3 - (v - lo_v) / (hi_v - lo_v) * (h - 6)
        col = QtGui.QColor(self.colour)
        if self.lo is not None and self.hi is not None:
            band = QtGui.QColor(col)
            band.setAlpha(50)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(band)
            for t, a, b in zip(x, self.lo[m], self.hi[m]):
                if math.isfinite(a) and math.isfinite(b):
                    p.drawRect(QtCore.QRectF(X(t) - 0.5, Y(b), 1.5, max(1.0, Y(a) - Y(b))))
        pen = QtGui.QPen(col, 1.3 if self.dashed else 1.8)
        if self.dashed:
            pen.setStyle(QtCore.Qt.DashLine)
        p.setPen(pen)
        path = QtGui.QPainterPath()
        prev = None
        for t, v in zip(x, y):
            if prev is None or t - prev > self.gap:
                path.moveTo(X(t), Y(v))
            else:
                path.lineTo(X(t), Y(v))
            prev = t
        p.drawPath(path)


def hline() -> QtWidgets.QFrame:
    f = QtWidgets.QFrame()
    f.setFrameShape(QtWidgets.QFrame.HLine)
    f.setStyleSheet(f"color:{tok('line')}")
    return f
