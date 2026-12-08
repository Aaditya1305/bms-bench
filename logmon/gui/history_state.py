"""History chart state (no Qt): presets, zoom/pan, follow mode, manual value
scales. The widget only translates gestures into these calls."""
from __future__ import annotations

from ..analysis.viewmath import (Limits, View, box, clamp, make_limits, pan, pan_range,
                                 scale_range, zoom)

RANGES = (("30 min", 1800), ("1 h", 3600), ("12 h", 43200), ("1 day", 86400),
          ("3 days", 259200), ("7 days", 604800), ("14 days", 1209600), ("All", 0))
CHART_IDS = ("v", "soc", "i", "t")


class HistoryState:
    def __init__(self, range_s: int = 3600):
        self.range_s = range_s          # 0 = all data
        self.view: View | None = None   # only set while zoomed
        self.zoomed = False
        self.follow = True
        self.battery = "both"           # "1" | "2" | "both"
        self.y_manual: dict[str, tuple[float, float]] = {}
        self.y_base: dict[str, float] = {}

    # ---- window -------------------------------------------------------------------
    @staticmethod
    def limits(first: float, last: float, now: float | None = None) -> Limits:
        return make_limits(first, last, now)

    def preset_view(self, first: float, end: float) -> View:
        start = first if self.range_s == 0 else end - self.range_s
        return View(start, end)

    def current(self, first: float, last: float, end: float) -> View:
        """The window to draw. `end` is now (live, time axis) or the newest sample."""
        lim = self.limits(first, last, end)
        v = self.view if (self.zoomed and self.view is not None) else self.preset_view(first, end)
        return clamp(v, lim)

    def _set(self, v: View, lim: Limits, end: float) -> View:
        self.view = clamp(v, lim)
        self.zoomed = True
        self.follow = self.view.end >= end - max(90.0, 0.03 * self.view.span)
        return self.view

    def zoom_at(self, cur: View, anchor: float, factor: float, lim: Limits, end: float) -> View:
        return self._set(zoom(cur, anchor, factor, lim), lim, end)

    def pan_by(self, cur: View, delta: float, lim: Limits, end: float) -> View:
        return self._set(pan(cur, delta, lim), lim, end)

    def box_to(self, cur: View, a: float, b: float, lim: Limits, end: float) -> View:
        return self._set(box(cur, a, b, lim), lim, end)

    def scale_x(self, cur: View, factor: float, lim: Limits, end: float) -> View:
        return self._set(zoom(cur, cur.mid, factor, lim), lim, end)

    def set_window(self, v: View, lim: Limits, end: float) -> View:
        return self._set(v, lim, end)

    def select_range(self, seconds: int) -> None:
        self.range_s = seconds
        self.reset_zoom()

    def reset_zoom(self) -> None:
        self.view, self.zoomed, self.follow = None, False, True
        self.y_manual.clear()
        self.y_base.clear()

    def follow_tick(self, dt: float, lim: Limits) -> None:
        """Advance a zoomed window that follows the clock (preset windows
        follow by construction)."""
        if self.zoomed and self.follow and self.view is not None and dt > 0:
            self.view = clamp(View(self.view.start + dt, self.view.end + dt), lim)

    # ---- value axes ---------------------------------------------------------------
    def scale_y(self, chart: str, cur: tuple[float, float], factor: float) -> tuple[float, float]:
        lo, hi = self.y_manual.get(chart, cur)
        base = self.y_base.setdefault(chart, max(hi - lo, 1e-9))
        self.y_manual[chart] = scale_range(lo, hi, factor, base * 0.01, base * 100)
        return self.y_manual[chart]

    def pan_y(self, chart: str, delta: float) -> None:
        if chart in self.y_manual:
            self.y_manual[chart] = pan_range(*self.y_manual[chart], delta)

    def clear_y(self, chart: str) -> None:
        self.y_manual.pop(chart, None)
        self.y_base.pop(chart, None)

    # ---- batteries ----------------------------------------------------------------
    def batteries(self) -> tuple[int, ...]:
        return {"1": (1,), "2": (2,)}.get(self.battery, (1, 2))

    def cycle_battery(self) -> str:
        self.battery = {"both": "1", "1": "2", "2": "both"}[self.battery]
        return self.battery
