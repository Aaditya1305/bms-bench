"""Chart view maths, ported from PinguIn web/chartzoom.js (times in seconds).

All functions are pure. A View is a visible x-window; Limits bound where a
view may go (the data, plus a margin) and how narrow it may get.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

MIN_SPAN_S = 30.0
TICK_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200,
              10800, 21600, 43200, 86400, 2 * 86400, 3 * 86400, 7 * 86400)


@dataclass(frozen=True)
class View:
    start: float
    end: float

    @property
    def span(self) -> float:
        return self.end - self.start

    @property
    def mid(self) -> float:
        return (self.start + self.end) / 2


@dataclass(frozen=True)
class Limits:
    lo: float
    hi: float
    min_span: float = MIN_SPAN_S


def make_limits(first: float, last: float, now: float | None = None,
                margin: float = 60.0, min_span: float = MIN_SPAN_S) -> Limits:
    """Limits around the data [first, max(last, now)] plus a margin, never
    narrower than min_span (a single sample still gets a usable window)."""
    lo = first - margin
    hi = max(last, now if now is not None else last) + margin
    if hi - lo < min_span:
        c = (hi + lo) / 2
        lo, hi = c - min_span / 2, c + min_span / 2
    return Limits(lo, hi, min_span)


def clamp(v: View, lim: Limits) -> View:
    """Keep the span (within [min_span, whole range]) and slide inside the limits."""
    want = v.end - v.start
    span = min(max(want, lim.min_span), lim.hi - lim.lo)
    start = v.start + (want - span) / 2
    end = start + span
    if end > lim.hi:
        end = lim.hi
        start = end - span
    if start < lim.lo:
        start = lim.lo
        end = start + span
    return View(start, end)


def zoom(v: View, anchor: float, factor: float, lim: Limits) -> View:
    """Zoom by `factor` (>1 zooms in) keeping `anchor` at the same screen place."""
    span = v.end - v.start
    nxt = span / factor
    frac = (anchor - v.start) / span if span > 0 else 0.5
    start = anchor - frac * nxt
    return clamp(View(start, start + nxt), lim)


def pan(v: View, delta: float, lim: Limits) -> View:
    return clamp(View(v.start + delta, v.end + delta), lim)


def box(v: View, a: float, b: float, lim: Limits) -> View:
    return clamp(View(min(a, b), max(a, b)), lim)


def tick_kind(span_s: float) -> str:
    if span_s > 5 * 86400:
        return "date"
    if span_s > 20 * 3600:
        return "day"
    if span_s > 3 * 60:
        return "minute"
    return "second"


TICK_FORMATS = {"date": "%d %b %H:00", "day": "%a %H:%M", "minute": "%H:%M", "second": "%H:%M:%S"}


def nice_ticks(lo: float, hi: float, max_ticks: int, offset_at=None) -> list[float]:
    """Ticks on round local times. offset_at(t) is the zone's UTC offset in
    seconds at t (None = UTC / uptime)."""
    span = hi - lo
    if not span > 0:
        return [lo]
    step = next((s for s in TICK_STEPS if span / s <= max_ticks), TICK_STEPS[-1])
    off = offset_at((lo + hi) / 2) if offset_at else 0.0
    k = math.ceil((lo + off) / step)
    out = []
    while True:
        t = k * step - off
        if t > hi + 1e-9:
            break
        out.append(t)
        k += 1
    return out


def plot_x(start: float, bin_s: float, data_end: float) -> float:
    """A bin is drawn at the middle of the part of it that has data."""
    if bin_s > 0 and data_end > start:
        return start + min(bin_s, data_end - start) / 2
    return start


def gap_limit(bin_s: float, max_gap_s: float | None = 5.0) -> float:
    """Lines break only where readings are really missing."""
    return max(bin_s * 1.5, 5.0 if max_gap_s is None else max_gap_s)


def axis_factor(d: float) -> float:
    """Dragging an axis by d px scales by exp(0.006 d)."""
    return math.exp(d * 0.006)


def wheel_factor(dy: float) -> float:
    """Browser-style wheel delta (100 per mouse notch) to a zoom factor."""
    return math.exp(-dy * (0.01 if abs(dy) < 40 else 0.002))


def scale_range(lo: float, hi: float, factor: float, min_span: float, max_span: float):
    mid = (lo + hi) / 2
    span = min(max((hi - lo) / factor, min_span), max_span)
    return mid - span / 2, mid + span / 2


def pan_range(lo: float, hi: float, delta: float):
    return lo + delta, hi + delta


def region(area, width: float, height: float, x: float, y: float):
    """'plot', 'xaxis', 'yaxis' or None for a point in a chart widget.
    area has left, right, top, bottom in pixels."""
    left, top, bottom = area["left"], area["top"], area["bottom"]
    if x >= left and top <= y <= bottom:
        return "plot"
    if bottom < y <= height and x >= left:
        return "xaxis"
    if x < left and top <= y <= bottom:
        return "yaxis"
    return None


def nearest_index(xs: np.ndarray, t: float) -> int:
    if len(xs) == 0:
        return -1
    k = int(np.searchsorted(xs, t, "left"))
    if k >= len(xs):
        return len(xs) - 1
    if k > 0 and t - xs[k - 1] <= xs[k] - t:
        return k - 1
    return k


def value_at(xs: np.ndarray, ys: np.ndarray, t: float):
    """Linear interpolation that refuses to bridge a gap (NaN) or extrapolate."""
    if len(xs) == 0 or t < xs[0] or t > xs[-1]:
        return None
    k = int(np.searchsorted(xs, t, "left"))
    if xs[k] == t:
        return None if math.isnan(ys[k]) else float(ys[k])
    a = k - 1
    if a < 0 or math.isnan(ys[a]) or math.isnan(ys[k]) or math.isnan(xs[a]) or math.isnan(xs[k]):
        return None
    return float(ys[a] + (ys[k] - ys[a]) * (t - xs[a]) / (xs[k] - xs[a]))


def mean_in(xs: np.ndarray, ys: np.ndarray, t0: float, t1: float):
    if len(xs) == 0:
        return None
    m = (xs >= t0) & (xs <= t1) & np.isfinite(ys)
    return float(ys[m].mean()) if m.any() else None


def auto_y_range(values, lo_clamp: float | None = None, hi_clamp: float | None = None):
    """[min - pad, max + pad] with an 8 % pad; a flat signal gets max(1 % of
    its value, 1). None when there is nothing finite to show."""
    a = np.asarray(values, dtype=np.float64)
    a = a[np.isfinite(a)]
    if a.size == 0:
        return None
    lo, hi = float(a.min()), float(a.max())
    pad = (hi - lo) * 0.08 or max(abs(lo) * 0.01, 1.0)
    lo, hi = lo - pad, hi + pad
    if lo_clamp is not None:
        lo = max(lo, lo_clamp)
    if hi_clamp is not None:
        hi = min(hi, hi_clamp)
    if hi <= lo:
        hi = lo + 1.0
    return lo, hi
