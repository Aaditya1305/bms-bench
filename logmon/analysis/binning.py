"""Render-path decimation (spec section 6.4): time bins aligned to local time,
mean/min/max per bin, plotted at the middle of the part of the bin with data,
lines broken only where readings are really missing."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .viewmath import gap_limit

BIN_STEPS = (2, 4, 10, 20, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200,
             10800, 21600, 43200, 86400)


@dataclass
class Binned:
    x: np.ndarray        # plot x per point
    mean: np.ndarray
    lo: np.ndarray       # band low (min) per point
    hi: np.ndarray       # band high (max) per point
    count: np.ndarray    # samples per point
    breaks: np.ndarray   # bool, len(x) - 1: True = no line from k to k + 1
    bin_s: float         # 0 = raw samples

    def __len__(self) -> int:
        return len(self.x)


def _empty() -> Binned:
    z = np.zeros(0)
    return Binned(z, z, z, z, np.zeros(0, dtype=np.int64), np.zeros(0, dtype=bool), 0.0)


def choose_bin(span_s: float, n_points: int, max_points: int) -> float:
    if n_points <= max_points:
        return 0.0
    return float(next((s for s in BIN_STEPS if span_s / s <= max_points), BIN_STEPS[-1]))


def bin_series(x, y, seg, start: float, end: float, max_points: int, max_gap_s: float,
               offset_s: float = 0.0, y_lo=None, y_hi=None) -> Binned:
    """Decimate rows of (x, y) visible in [start, end].

    x must be sorted. seg (boot index) changes break lines and bins. One row
    on each side of the window is kept so lines run to the edges. y_lo/y_hi
    are optional band sources (default: y itself)."""
    x = np.asarray(x, dtype=np.float64)
    n = len(x)
    if n == 0 or end <= start:
        return _empty()
    i0 = max(int(np.searchsorted(x, start, "left")) - 1, 0)
    i1 = min(int(np.searchsorted(x, end, "right")) + 1, n)
    xs = x[i0:i1]
    ys = np.asarray(y[i0:i1], dtype=np.float64)
    sg = np.asarray(seg[i0:i1])
    lo_src = ys if y_lo is None else np.asarray(y_lo[i0:i1], dtype=np.float64)
    hi_src = ys if y_hi is None else np.asarray(y_hi[i0:i1], dtype=np.float64)
    ok = np.isfinite(ys) & np.isfinite(xs)
    if not ok.all():
        xs, ys, sg, lo_src, hi_src = xs[ok], ys[ok], sg[ok], lo_src[ok], hi_src[ok]
    if len(xs) == 0:
        return _empty()
    lo_src = np.fmin(lo_src, ys)
    hi_src = np.fmax(hi_src, ys)
    w = choose_bin(end - start, len(xs), max_points)
    if w == 0.0:
        limit = max_gap_s
        bx, bm, bl, bh = xs, ys, lo_src, hi_src
        bc = np.ones(len(xs), dtype=np.int64)
        starts, bseg = xs, sg
    else:
        limit = gap_limit(w, max_gap_s)
        key = np.floor((xs + offset_s) / w).astype(np.int64)
        new = np.empty(len(xs), dtype=bool)
        new[0] = True
        new[1:] = (key[1:] != key[:-1]) | (sg[1:] != sg[:-1])
        idx = np.flatnonzero(new)
        bc = np.diff(np.append(idx, len(xs)))
        bm = np.add.reduceat(ys, idx) / bc
        bl = np.minimum.reduceat(lo_src, idx)
        bh = np.maximum.reduceat(hi_src, idx)
        starts = key[idx] * w - offset_s
        data_end = xs[-1]
        bx = np.where(data_end > starts, starts + np.minimum(w, data_end - starts) / 2, starts)
        bseg = sg[idx]
    if len(bx) > 1:
        breaks = (np.diff(starts) > limit) | (bseg[1:] != bseg[:-1])
    else:
        breaks = np.zeros(0, dtype=bool)
    return Binned(np.asarray(bx, dtype=np.float64), bm, bl, bh, bc, breaks, w)


def line_arrays(b: Binned):
    """(x, y) for a line plot with NaN inserted at every break (pyqtgraph
    connect='finite', SVG polyline splitting)."""
    if len(b) == 0:
        return b.x, b.mean
    pos = np.flatnonzero(b.breaks) + 1
    if pos.size == 0:
        return b.x, b.mean
    return np.insert(b.x, pos, np.nan), np.insert(b.mean, pos, np.nan)


def band_arrays(b: Binned):
    """(x, y) pairs for vertical min..max segments (connect='pairs')."""
    if len(b) == 0:
        return b.x, b.mean
    return np.repeat(b.x, 2), np.column_stack([b.lo, b.hi]).ravel()


BASE_S = 60.0


class LodCache:
    """Level-of-detail cache for one series: 60-s base aggregates (sum, count,
    min, max per base bin). Wide windows are re-binned from the base bins
    instead of the raw rows. When rows were only appended, just the last base
    bin and the new rows are recomputed."""

    def __init__(self, base_s: float = BASE_S):
        self.base_s = base_s
        self.key = None
        self.n = 0
        self.first_x = self.last_x = None
        self.data_end = None
        z = np.zeros(0)
        self.bstart, self.sum, self.cnt, self.min, self.max = z, z, z, z, z
        self.seg = np.zeros(0, dtype=np.int64)
        self.row0 = np.zeros(0, dtype=np.int64)       # first row of each base bin

    def _aggregate(self, x, y, seg, lo, hi, offset_s, row_offset):
        if x.size == 0:
            z = np.zeros(0)
            return z, z, z, z, z, np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
        key = np.floor((x + offset_s) / self.base_s).astype(np.int64)
        new = np.empty(x.size, dtype=bool)
        new[0] = True
        new[1:] = (key[1:] != key[:-1]) | (seg[1:] != seg[:-1])
        idx = np.flatnonzero(new)
        ok = np.isfinite(y)
        s = np.add.reduceat(np.where(ok, y, 0.0), idx)
        c = np.add.reduceat(ok.astype(np.float64), idx)
        mn = np.fmin.reduceat(np.where(ok, np.fmin(lo, y), np.nan), idx)
        mx = np.fmax.reduceat(np.where(ok, np.fmax(hi, y), np.nan), idx)
        return (key[idx] * self.base_s - offset_s, s, c, mn, mx,
                np.asarray(seg[idx], dtype=np.int64), idx.astype(np.int64) + row_offset)

    def update(self, x, y, seg, offset_s: float = 0.0, y_lo=None, y_hi=None, key=None):
        x = np.asarray(x, dtype=np.float64)
        n = x.size
        cache_key = (key, offset_s, self.base_s)
        incremental = (cache_key == self.key and self.n > 0 and n >= self.n
                       and x[0] == self.first_x and x[self.n - 1] == self.last_x)
        if incremental and n == self.n:
            return
        start_row, keep = (int(self.row0[-1]), self.row0.size - 1) if incremental and self.row0.size else (0, 0)
        y = np.asarray(y[start_row:], dtype=np.float64)
        lo = y if y_lo is None else np.asarray(y_lo[start_row:], dtype=np.float64)
        hi = y if y_hi is None else np.asarray(y_hi[start_row:], dtype=np.float64)
        agg = self._aggregate(x[start_row:], y, np.asarray(seg[start_row:]), lo, hi, offset_s, start_row)
        old = (self.bstart, self.sum, self.cnt, self.min, self.max, self.seg, self.row0)
        (self.bstart, self.sum, self.cnt, self.min, self.max, self.seg, self.row0) = (
            np.concatenate([o[:keep], a]) for o, a in zip(old, agg))
        self.key, self.n = cache_key, n
        self.first_x, self.last_x = (float(x[0]), float(x[-1])) if n else (None, None)
        fin = np.flatnonzero(np.isfinite(np.asarray(y)))
        if fin.size:
            self.data_end = float(x[start_row + fin[-1]])

    def query(self, start: float, end: float, w: float, max_gap_s: float, offset_s: float = 0.0) -> Binned:
        """Bins of width w (a multiple of base_s) covering [start, end]."""
        if self.bstart.size == 0 or end <= start:
            return _empty()
        # whole w-bins overlapping [start, end] plus one neighbour on each side,
        # so lines run to the edges of the window
        k0 = math.floor((start + offset_s) / w) - 1
        k1 = math.floor((end + offset_s) / w) + 1
        i0 = int(np.searchsorted(self.bstart, k0 * w - offset_s - 1e-6, "left"))
        i1 = int(np.searchsorted(self.bstart, (k1 + 1) * w - offset_s - 1e-6, "left"))
        bs, s, c = self.bstart[i0:i1], self.sum[i0:i1], self.cnt[i0:i1]
        mn, mx, sg = self.min[i0:i1], self.max[i0:i1], self.seg[i0:i1]
        has = c > 0
        bs, s, c, mn, mx, sg = bs[has], s[has], c[has], mn[has], mx[has], sg[has]
        if bs.size == 0:
            return _empty()
        key = np.floor((bs + offset_s + 1e-6) / w).astype(np.int64)
        new = np.empty(bs.size, dtype=bool)
        new[0] = True
        new[1:] = (key[1:] != key[:-1]) | (sg[1:] != sg[:-1])
        idx = np.flatnonzero(new)
        cnt = np.add.reduceat(c, idx)
        mean = np.add.reduceat(s, idx) / cnt
        lo = np.fmin.reduceat(mn, idx)
        hi = np.fmax.reduceat(mx, idx)
        starts = key[idx] * w - offset_s
        end_x = self.data_end if self.data_end is not None else float(bs[-1] + self.base_s)
        bx = np.where(end_x > starts, starts + np.minimum(w, end_x - starts) / 2, starts)
        bseg = sg[idx]
        limit = gap_limit(w, max_gap_s)
        breaks = ((np.diff(starts) > limit) | (bseg[1:] != bseg[:-1])) if bx.size > 1 else np.zeros(0, bool)
        return Binned(bx, mean, lo, hi, cnt.astype(np.int64), breaks, w)


def bin_auto(cache: LodCache | None, x, y, seg, start: float, end: float, max_points: int,
             max_gap_s: float, offset_s: float = 0.0, y_lo=None, y_hi=None, key=None) -> Binned:
    """bin_series for narrow windows; the LOD cache for windows needing bins
    of 60 s or more. Same results in the interior of the window."""
    x = np.asarray(x, dtype=np.float64)
    if cache is None or x.size == 0:
        return bin_series(x, y, seg, start, end, max_points, max_gap_s, offset_s, y_lo, y_hi)
    i0 = int(np.searchsorted(x, start, "left"))
    i1 = int(np.searchsorted(x, end, "right"))
    w = choose_bin(end - start, i1 - i0, max_points)
    if w < cache.base_s:
        return bin_series(x, y, seg, start, end, max_points, max_gap_s, offset_s, y_lo, y_hi)
    cache.update(x, y, seg, offset_s, y_lo, y_hi, key)
    return cache.query(start, end, w, max_gap_s, offset_s)


def binned_nearest(b: Binned, t: float) -> int:
    """Index of the plotted point closest to t (-1 when empty)."""
    if len(b) == 0:
        return -1
    k = int(np.searchsorted(b.x, t, "left"))
    if k >= len(b):
        return len(b) - 1
    if k > 0 and t - b.x[k - 1] <= b.x[k] - t:
        return k - 1
    return k


def binned_value_at(b: Binned, t: float):
    """Interpolated plotted value at t; None outside the data or across a break."""
    if len(b) == 0 or t < b.x[0] or t > b.x[-1]:
        return None
    k = int(np.searchsorted(b.x, t, "left"))
    if b.x[k] == t:
        return float(b.mean[k])
    if b.breaks[k - 1]:
        return None
    x0, x1, y0, y1 = b.x[k - 1], b.x[k], b.mean[k - 1], b.mean[k]
    return float(y0 + (y1 - y0) * (t - x0) / (x1 - x0))


def binned_mean_in(b: Binned, t0: float, t1: float):
    """Sample-weighted mean of the plotted points with t0 <= x <= t1."""
    if len(b) == 0:
        return None
    m = (b.x >= min(t0, t1)) & (b.x <= max(t0, t1))
    if not m.any():
        return None
    w = b.count[m].astype(np.float64)
    return float((b.mean[m] * w).sum() / w.sum())
