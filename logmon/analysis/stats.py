"""Descriptive statistics, regression and run detection used everywhere."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


def describe(a) -> dict | None:
    """n, mean, std, min, p05, p50, p95, max of the finite values (None if none)."""
    x = np.asarray(a, dtype=np.float64)
    x = x[np.isfinite(x)]
    if x.size == 0:
        return None
    p05, p50, p95 = np.percentile(x, [5, 50, 95])
    return {"n": int(x.size), "mean": float(x.mean()), "std": float(x.std(ddof=1)) if x.size > 1 else 0.0,
            "min": float(x.min()), "p05": float(p05), "p50": float(p50), "p95": float(p95),
            "max": float(x.max())}


def adjacent(t, gap: float, *ys) -> np.ndarray:
    """Bool per interval k -> k+1: 0 < dt <= gap and every given y finite at both ends."""
    t = np.asarray(t, dtype=np.float64)
    if len(t) < 2:
        return np.zeros(0, dtype=bool)
    dt = np.diff(t)
    ok = (dt > 0) & (dt <= gap)
    for y in ys:
        y = np.asarray(y, dtype=np.float64)
        ok &= np.isfinite(y[:-1]) & np.isfinite(y[1:])
    return ok


def time_weighted_mean(t, y, gap: float) -> float | None:
    """Trapezoid mean over adjacent intervals (gaps excluded)."""
    t = np.asarray(t, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    ok = adjacent(t, gap, y)
    if not ok.any():
        finite = y[np.isfinite(y)]
        return float(finite.mean()) if finite.size else None
    dt = np.diff(t)[ok]
    area = ((y[:-1] + y[1:]) / 2)[ok] * dt
    return float(area.sum() / dt.sum())


def state_durations(t, i, deadband: float, gap: float) -> dict:
    """Seconds spent charging / discharging / idle (state of the interval's
    start sample) and in gaps (not integrable)."""
    t = np.asarray(t, dtype=np.float64)
    i = np.asarray(i, dtype=np.float64)
    out = {"charging": 0.0, "discharging": 0.0, "idle": 0.0, "gap": 0.0}
    if len(t) < 2:
        return out
    dt = np.diff(t)
    ok = adjacent(t, gap, i)
    i0 = i[:-1]
    out["charging"] = float(dt[ok & (i0 > deadband)].sum())
    out["discharging"] = float(dt[ok & (i0 < -deadband)].sum())
    out["idle"] = float(dt[ok & (np.abs(i0) <= deadband)].sum())
    out["gap"] = float(dt[~ok & (dt > 0)].sum())
    return out


@dataclass
class Fit:
    slope: float
    intercept: float
    r2: float
    slope_stderr: float
    n: int

    def at(self, x: float) -> float:
        return self.intercept + self.slope * x


def ols(x, y) -> Fit | None:
    """Ordinary least squares y = a + b x on the finite pairs (None if < 3
    points or x has no spread)."""
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    m = np.isfinite(x) & np.isfinite(y)
    x, y = x[m], y[m]
    n = x.size
    if n < 3:
        return None
    xm, ym = x.mean(), y.mean()
    sxx = float(((x - xm) ** 2).sum())
    if sxx <= 0:
        return None
    sxy = float(((x - xm) * (y - ym)).sum())
    b = sxy / sxx
    a = ym - b * xm
    resid = y - (a + b * x)
    sse = float((resid ** 2).sum())
    syy = float(((y - ym) ** 2).sum())
    r2 = 1.0 - sse / syy if syy > 0 else 1.0
    se = math.sqrt(sse / (n - 2) / sxx) if n > 2 else float("inf")
    return Fit(b, float(a), r2, se, int(n))


def mask_runs(t, mask, gap: float, min_duration: float = 0.0) -> list[tuple[int, int]]:
    """Index ranges [k0, k1] (inclusive) where mask holds on consecutive rows
    no more than `gap` apart, lasting at least min_duration seconds."""
    t = np.asarray(t, dtype=np.float64)
    mask = np.asarray(mask, dtype=bool)
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return []
    brk = np.ones(idx.size, dtype=bool)
    brk[1:] = (np.diff(idx) != 1) | (np.diff(t[idx]) > gap)
    starts = np.flatnonzero(brk)
    ends = np.append(starts[1:], idx.size) - 1
    out = []
    for s, e in zip(starts, ends):
        k0, k1 = int(idx[s]), int(idx[e])
        if t[k1] - t[k0] >= min_duration:
            out.append((k0, k1))
    return out


def block_means(t, y, block_s: float) -> np.ndarray:
    """Means of y over consecutive time blocks of block_s seconds (finite only)."""
    t = np.asarray(t, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    m = np.isfinite(t) & np.isfinite(y)
    t, y = t[m], y[m]
    if t.size == 0:
        return np.zeros(0)
    key = np.floor((t - t[0]) / block_s).astype(np.int64)
    new = np.empty(t.size, dtype=bool)
    new[0] = True
    new[1:] = key[1:] != key[:-1]
    idx = np.flatnonzero(new)
    cnt = np.diff(np.append(idx, t.size))
    return np.add.reduceat(y, idx) / cnt


def moving_average(y, n: int) -> np.ndarray:
    """Centred moving average of odd width n; edges use the available points."""
    y = np.asarray(y, dtype=np.float64)
    if n <= 1 or y.size == 0:
        return y.copy()
    n = n if n % 2 else n + 1
    k = np.ones(n)
    num = np.convolve(np.nan_to_num(y), k, mode="same")
    den = np.convolve(np.isfinite(y).astype(float), k, mode="same")
    with np.errstate(invalid="ignore", divide="ignore"):
        out = num / den
    out[den == 0] = np.nan
    return out
