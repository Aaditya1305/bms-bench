"""Predictions (spec section 5.2). Every prediction states the data and the
model it rests on; gates return None ("insufficient data") instead of a
guess.

Sign convention: positive current = charging.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .battery import CapacityEstimate, combined_capacity
from .energy import integrate_period
from .stats import block_means, ols

ETA_WINDOWS_S = (120.0, 900.0, 3600.0)      # the 2-min window is PinguIn's method
ETA_CAP_H = 99.0


def regime_start(t, i, now: float, deadband: float, gap: float, block_s: float = 30.0,
                 lookback_s: float = 7200.0) -> float:
    """Start of the current operating regime (charging / discharging / idle).
    Walking back from `now` over 30-s block means, the regime ends at the
    first block in another state, an empty block, or a gap between samples.
    Pulsed loads stay one regime because block means smooth single pulses."""
    t = np.asarray(t, dtype=np.float64)
    i = np.asarray(i, dtype=np.float64)
    m = (t >= now - lookback_s) & (t <= now) & np.isfinite(i)
    tt, ii = t[m], i[m]
    if tt.size == 0:
        return now
    kb = np.floor((now - tt) / block_s).astype(np.int64)
    nb = int(kb.max()) + 1
    cnt = np.bincount(kb, minlength=nb)
    sums = np.bincount(kb, weights=ii, minlength=nb)
    first = np.full(nb, np.inf)
    np.minimum.at(first, kb, tt)
    with np.errstate(invalid="ignore", divide="ignore"):
        means = sums / cnt
    state = np.where(means > deadband, 1, np.where(means < -deadband, -1, 0))
    start, cur = now, None
    for b in range(nb):
        if cnt[b] == 0:
            break
        if cur is None:
            cur = state[b]
        if state[b] != cur:
            break
        start = first[b]
    after = tt[tt >= start]
    if after.size > 1:
        jumps = np.flatnonzero(np.diff(after) > gap)
        if jumps.size:
            start = after[jumps[-1] + 1]
    return float(start)


def window_mean_current(t, i, now: float, window_s: float, gap: float):
    """Time-weighted mean current over [now - window_s, now] from the
    integrated net charge (gaps excluded). None when nothing is covered."""
    r = integrate_period(t, i, np.full(len(t), np.nan), now - window_s, now, gap=gap)
    if r.covered_s <= 0:
        return None, 0.0
    return (r.charge_mah - r.discharge_mah) * 3600.0 / r.covered_s, r.covered_s


@dataclass
class Eta:
    kind: str                  # "empty" | "full" | "idle"
    hours: float | None        # main estimate (longest regime-limited window)
    low_h: float | None        # range over the 2 / 15 / 60 min windows
    high_h: float | None
    current_ma: float          # mean current used for the main estimate
    capacity_mah: float
    capacity_source: str       # "estimated" | "reference"
    windows: dict              # window_s -> mean current
    capped: bool = False

    def text(self) -> str:
        from ..fmt import dur
        if self.kind == "idle":
            return f"idle ({self.current_ma:+.0f} mA, inside the deadband)"
        main = "> 99 h" if self.capped else dur(self.hours * 3600)
        rng = ""
        if self.low_h is not None and self.high_h is not None and self.high_h - self.low_h > 0.05:
            rng = f" (range {dur(self.low_h * 3600)} – {dur(self.high_h * 3600)})"
        return (f"≈ {main} to {self.kind}{rng} at {self.current_ma:+.0f} mA, "
                f"{self.capacity_source} capacity {self.capacity_mah:.0f} mAh")


def choose_capacity(estimates: list[CapacityEstimate], reference_mah: float):
    """Use the regression estimate only when it is precise (stderr <= 10 %)
    and rests on >= 20 SOC points in total; otherwise the reference."""
    comb = combined_capacity(estimates)
    if comb is not None:
        cap, se = comb
        if cap > 0 and se / cap <= 0.10 and sum(e.dsoc for e in estimates) >= 20:
            return cap, "estimated"
    return reference_mah, "reference"


def _hours(soc: float, current: float, cap: float) -> float:
    frac = soc / 100.0 if current < 0 else (100.0 - soc) / 100.0
    return frac * cap / abs(current)


def eta(t, i, soc_now: float | None, now: float, gap: float, deadband: float,
        capacity_mah: float, capacity_source: str = "reference") -> Eta | None:
    if soc_now is None or not np.isfinite(soc_now) or capacity_mah <= 0:
        return None
    # every window is limited to the current operating regime (at least 60 s),
    # so a recent switch from discharging to charging does not blur the estimate
    regime = max(now - regime_start(t, i, now, deadband, gap), 60.0)
    windows = {}
    for w in ETA_WINDOWS_S:
        eff = min(w, regime)
        m, cov = window_mean_current(t, i, now, eff, gap)
        if m is not None and cov >= eff * 0.5:
            windows[w] = m
    if ETA_WINDOWS_S[0] not in windows:
        return None
    # main estimate: the longest regime-limited window (it averages pulsed
    # loads); the range shows how far the 2 / 15 / 60 min windows disagree
    cur = windows[max(windows)]
    if abs(cur) <= deadband:
        return Eta("idle", None, None, None, cur, capacity_mah, capacity_source, windows)
    kind = "empty" if cur < 0 else "full"
    hours = _hours(soc_now, cur, capacity_mah)
    same_dir = [w for w, m in windows.items() if abs(m) > deadband and (m < 0) == (cur < 0)]
    hs = [_hours(soc_now, windows[w], capacity_mah) for w in same_dir]
    capped = hours > ETA_CAP_H
    return Eta(kind, min(hours, ETA_CAP_H), min(hs) if hs else None, max(hs) if hs else None,
               cur, capacity_mah, capacity_source, windows, capped)


@dataclass
class Forecast:
    t: np.ndarray
    mid: np.ndarray
    lo: np.ndarray
    hi: np.ndarray
    current_ma: float
    current_p10: float
    current_p90: float
    capacity_mah: float


def soc_forecast(t, i, soc_now: float | None, now: float, gap: float, capacity_mah: float,
                 lookback_s: float = 900.0, horizon_s: float = 48 * 3600.0,
                 points: int = 200, deadband: float = 20.0) -> Forecast | None:
    """Projected SOC cone: mean current over the lookback for the centre line,
    p10/p90 of 60-s block-mean currents for the band. Clipped to 0..100 and
    stopped at empty/full or the horizon."""
    if soc_now is None or not np.isfinite(soc_now) or capacity_mah <= 0:
        return None
    t = np.asarray(t, dtype=np.float64)
    i = np.asarray(i, dtype=np.float64)
    lookback_s = min(lookback_s, max(now - regime_start(t, i, now, deadband, gap), 120.0))
    mean, cov = window_mean_current(t, i, now, lookback_s, gap)
    if mean is None or cov < lookback_s * 0.5:
        return None
    m = (t >= now - lookback_s) & (t <= now)
    blocks = block_means(t[m], i[m], 60.0)
    if blocks.size >= 3:
        p10, p90 = (float(x) for x in np.percentile(blocks, [10, 90]))
    else:
        p10 = p90 = mean
    rate = lambda cur: 100.0 * cur / (3600.0 * capacity_mah)        # % per s
    r_mid, r_lo, r_hi = rate(mean), rate(min(p10, p90)), rate(max(p10, p90))
    if r_mid != 0:
        to_edge = (soc_now if r_mid < 0 else 100.0 - soc_now) / abs(r_mid)
        span = min(horizon_s, max(60.0, 1.25 * to_edge))
    else:
        span = horizon_s
    tau = np.linspace(0.0, span, points)
    clip = lambda a: np.clip(a, 0.0, 100.0)
    a, b = clip(soc_now + r_lo * tau), clip(soc_now + r_hi * tau)
    return Forecast(now + tau, clip(soc_now + r_mid * tau), np.minimum(a, b), np.maximum(a, b),
                    mean, p10, p90, capacity_mah)


@dataclass
class TrendEta:
    slope_per_h: float
    r2: float
    value_now: float
    limit: float
    eta_s: float | None          # None when not heading to the limit or gate failed
    gated: bool                  # True when the fit quality gate passed


def trend_eta(t, y, now: float, window_s: float, limit: float, direction: str,
              min_r2: float) -> TrendEta | None:
    """Linear trend over the last window; time until `limit` when moving
    towards it ("down" or "up") and r^2 >= min_r2."""
    t = np.asarray(t, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    m = (t >= now - window_s) & (t <= now) & np.isfinite(y)
    if m.sum() < 10:
        return None
    fit = ols(t[m] - now, y[m])
    if fit is None:
        return None
    v_now = fit.intercept
    slope_h = fit.slope * 3600.0
    gated = fit.r2 >= min_r2
    heading = fit.slope < 0 if direction == "down" else fit.slope > 0
    before = v_now > limit if direction == "down" else v_now < limit
    eta_s = None
    if gated and heading and before and fit.slope != 0:
        eta_s = (limit - v_now) / fit.slope
    return TrendEta(slope_h, fit.r2, v_now, limit, eta_s, gated)


def voltage_cutoff_eta(t, v, now, cutoff_mv: float, window_s: float = 900.0):
    return trend_eta(t, v, now, window_s, cutoff_mv, "down", 0.6)


def thermal_eta(t, temp, now, limit_c: float, window_s: float = 600.0):
    return trend_eta(t, temp, now, window_s, limit_c, "up", 0.5)


def soh_trend(estimates: list[CapacityEstimate], nominal_mah: float) -> dict:
    """State of health per capacity estimate and a fade rate when the evidence
    supports one (>= 3 estimates and a slope larger than its standard error)."""
    pts = [(e.t_end, 100.0 * e.capacity_mah / nominal_mah) for e in estimates if nominal_mah > 0]
    out = {"points": pts, "fade_pct_per_day": None, "stderr_pct_per_day": None,
           "verdict": "insufficient evidence (needs 3 or more capacity estimates)"}
    if len(pts) < 3:
        return out
    x = np.array([p[0] for p in pts]) / 86400.0
    y = np.array([p[1] for p in pts])
    fit = ols(x, y)
    if fit is None:
        return out
    out["fade_pct_per_day"] = -fit.slope
    out["stderr_pct_per_day"] = fit.slope_stderr
    if abs(fit.slope) <= fit.slope_stderr:
        out["verdict"] = "no significant trend (slope within its standard error)"
    else:
        out["verdict"] = "fading" if fit.slope < 0 else "rising (gauge learning or temperature)"
    return out
