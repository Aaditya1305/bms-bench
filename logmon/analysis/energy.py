"""Charge and energy accounting (spec section 6.2).

Sign convention: positive current = charging. Units: s, mA, mV, mAh, Wh.
An interval [t_k, t_k+1] is integrated only when it is *adjacent*
(0 < dt <= gap limit and both currents known); gaps are never bridged.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

UWS_PER_WH = 3.6e9        # mA * mV * s  ->  Wh   (1e-6 W * s / 3600 s/h)


def effective_gap(t, max_gap_s: float) -> float:
    """max(max_gap_s, 1.5 x the median sample spacing)."""
    t = np.asarray(t, dtype=np.float64)
    t = t[np.isfinite(t)]
    if len(t) < 3:
        return float(max_gap_s)
    d = np.diff(t)
    d = d[d > 0]
    if d.size == 0:
        return float(max_gap_s)
    return float(max(max_gap_s, 1.5 * float(np.median(d))))


def split_area(i0: float, i1: float, dt: float) -> tuple[float, float]:
    """Trapezoid area of a linear segment, split into its positive and
    negative parts at the zero crossing. pos - neg == (i0 + i1) / 2 * dt."""
    if dt <= 0:
        return 0.0, 0.0
    if i0 >= 0 and i1 >= 0:
        return (i0 + i1) / 2 * dt, 0.0
    if i0 <= 0 and i1 <= 0:
        return 0.0, -(i0 + i1) / 2 * dt
    hi, lo = max(i0, i1), min(i0, i1)
    span = hi - lo
    return hi * hi * dt / (2 * span), lo * lo * dt / (2 * span)


def split_area_vec(i0, i1, dt):
    """Vectorised split_area. Returns (pos, neg) arrays."""
    i0 = np.asarray(i0, dtype=np.float64)
    i1 = np.asarray(i1, dtype=np.float64)
    dt = np.asarray(dt, dtype=np.float64)
    both_pos = (i0 >= 0) & (i1 >= 0)
    both_neg = (i0 <= 0) & (i1 <= 0) & ~both_pos
    cross = ~(both_pos | both_neg)
    hi, lo = np.maximum(i0, i1), np.minimum(i0, i1)
    span = np.where(cross, hi - lo, 1.0)
    pos = np.where(both_pos, (i0 + i1) / 2 * dt, np.where(cross, hi * hi * dt / (2 * span), 0.0))
    neg = np.where(both_neg, -(i0 + i1) / 2 * dt, np.where(cross, lo * lo * dt / (2 * span), 0.0))
    return pos, neg


def energy_parts(ia, ib, va, vb, dt):
    """Exact integral of I(s)*V(s) for linear I and V on each interval, split
    at the current's zero crossing. Returns (pos, neg) in mA*mV*s."""
    ia, ib, va, vb, dt = (np.asarray(a, dtype=np.float64) for a in (ia, ib, va, vb, dt))
    al, be = ib - ia, vb - va

    def F(s):
        return ia * va * s + (ia * be + al * va) * s * s / 2 + al * be * s ** 3 / 3
    total = F(1.0)
    cross = ((ia > 0) & (ib < 0)) | ((ia < 0) & (ib > 0))
    s_star = np.where(cross, ia / np.where(cross, ia - ib, 1.0), 0.0)
    first = F(s_star)                     # integral over [0, s*]
    second = total - first                # integral over [s*, 1]
    nonneg = (ia >= 0) & (ib >= 0)
    pos = np.where(cross, np.where(ia > 0, first, second), np.where(nonneg, total, 0.0))
    neg = np.where(cross, np.where(ia > 0, -second, -first), np.where(nonneg, 0.0, -total))
    return pos * dt, neg * dt


@dataclass
class EnergyResult:
    charge_mah: float = 0.0
    discharge_mah: float = 0.0
    wh_in: float = 0.0
    wh_out: float = 0.0
    covered_s: float = 0.0
    gap_s: float = 0.0
    period_s: float = 0.0
    samples: int = 0
    first_t: float | None = None
    last_t: float | None = None
    wh_complete: bool = True
    gap_limit_s: float = 0.0

    @property
    def net_mah(self) -> float:
        return self.charge_mah - self.discharge_mah

    @property
    def coverage_pct(self) -> float | None:
        if self.period_s <= 0:
            return None
        return min(100.0, 100.0 * self.covered_s / self.period_s)


def integrate_period(t, i, v, a: float, b: float, max_gap_s: float = 5.0,
                     gap: float | None = None, data_end: float | None = None) -> EnergyResult:
    """Charge and energy over [a, b] with clipped, interpolated edges.

    gap: the gap limit to use (default effective_gap(t, max_gap_s)); pass the
    same value when adding up parts of a period. data_end: the end of the data
    (default the last sample) for the coverage denominator."""
    t = np.asarray(t, dtype=np.float64)
    i = np.asarray(i, dtype=np.float64)
    v = np.asarray(v, dtype=np.float64)
    n = len(t)
    end_of_data = data_end if data_end is not None else (float(t[-1]) if n else a)
    res = EnergyResult(period_s=max(0.0, min(b, end_of_data) - a))
    if n == 0 or b <= a:
        return res
    inside = (t >= a) & (t < b)
    res.samples = int(inside.sum())
    if res.samples:
        res.first_t, res.last_t = float(t[inside][0]), float(t[inside][-1])
    if n < 2:
        return res
    G = effective_gap(t, max_gap_s) if gap is None else float(gap)
    res.gap_limit_s = G
    # only intervals overlapping [a, b] matter: slice before any arithmetic
    lo = max(int(np.searchsorted(t, a, "right")) - 1, 0)
    hi = min(int(np.searchsorted(t, b, "left")) + 1, n)
    t, i, v = t[lo:hi], i[lo:hi], v[lo:hi]
    if len(t) < 2:
        return res
    t0, t1 = t[:-1], t[1:]
    span = t1 - t0
    ca, cb = np.maximum(t0, a), np.minimum(t1, b)
    seg = cb - ca
    overlap = (t1 > a) & (t0 < b) & (seg > 0)
    adj = overlap & (span > 0) & (span <= G) & np.isfinite(i[:-1]) & np.isfinite(i[1:])
    res.gap_s = float(seg[overlap & ~adj].sum())
    if not adj.any():
        return res
    sp = span[adj]
    fa = (ca[adj] - t0[adj]) / sp
    fb = (cb[adj] - t0[adj]) / sp
    I0, I1 = i[:-1][adj], i[1:][adj]
    ia, ib = I0 + (I1 - I0) * fa, I0 + (I1 - I0) * fb
    d = seg[adj]
    pos, neg = split_area_vec(ia, ib, d)
    res.charge_mah = float(pos.sum() / 3600.0)
    res.discharge_mah = float(neg.sum() / 3600.0)
    res.covered_s = float(d.sum())
    V0, V1 = v[:-1][adj], v[1:][adj]
    vok = np.isfinite(V0) & np.isfinite(V1)
    res.wh_complete = bool(vok.all())
    if vok.any():
        va, vb = V0 + (V1 - V0) * fa, V0 + (V1 - V0) * fb
        ep, en = energy_parts(ia[vok], ib[vok], va[vok], vb[vok], d[vok])
        res.wh_in = float(ep.sum() / UWS_PER_WH)
        res.wh_out = float(en.sum() / UWS_PER_WH)
    return res


def cumulative_net_mah(t, i, gap: float):
    """Running net charge (mAh) per sample; adjacent intervals only, a gap
    contributes nothing. Returns (q, segment_id) aligned with t."""
    t = np.asarray(t, dtype=np.float64)
    i = np.asarray(i, dtype=np.float64)
    n = len(t)
    if n == 0:
        return np.zeros(0), np.zeros(0, dtype=np.int64)
    dt = np.diff(t)
    adj = (dt > 0) & (dt <= gap) & np.isfinite(i[:-1]) & np.isfinite(i[1:])
    area = np.where(adj, (np.nan_to_num(i[:-1]) + np.nan_to_num(i[1:])) / 2 * dt, 0.0) / 3600.0
    q = np.concatenate([[0.0], np.cumsum(area)])
    seg = np.concatenate([[0], np.cumsum(~adj)])
    return q, seg
