"""Dependency-free SVG line charts for HTML reports (no Qt needed)."""
from __future__ import annotations

import math
from html import escape

import numpy as np

from .binning import bin_series, line_arrays
from .viewmath import nice_ticks


def nice_step(raw: float) -> float:
    if raw <= 0 or not math.isfinite(raw):
        return 1.0
    e = math.floor(math.log10(raw))
    f = raw / 10 ** e
    n = 1 if f <= 1 else 2 if f <= 2 else 5 if f <= 5 else 10
    return n * 10 ** e


def value_ticks(lo: float, hi: float, n: int = 4) -> list[float]:
    st = nice_step((hi - lo) / n)
    t = math.ceil(lo / st) * st
    out = []
    while t <= hi + 1e-9 and len(out) < 12:
        out.append(round(t, 10))
        t += st
    return out


def line_chart(series, title: str, x_fmt, width: int = 900, height: int = 200,
               max_gap_s: float = 5.0, offset_at=None, zero_line: bool = False) -> str:
    """series: list of (label, colour, x, y). x_fmt(x, span) -> tick label."""
    L, R, T, B = 58, 12, 26, 26
    pw, ph = width - L - R, height - T - B
    xs_all = [np.asarray(x, dtype=np.float64) for _, _, x, _ in series if len(x)]
    if not xs_all:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
                f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" class="muted">'
                f'{escape(title)}: no data</text></svg>')
    x0 = min(float(np.nanmin(x)) for x in xs_all)
    x1 = max(float(np.nanmax(x)) for x in xs_all)
    if x1 <= x0:
        x1 = x0 + 1.0
    lines, vals = [], []
    for label, colour, x, y in series:
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        if not len(x):
            continue
        b = bin_series(x, y, np.zeros(len(x), dtype=np.int32), x0, x1, 600, max_gap_s)
        lx, ly = line_arrays(b)
        lines.append((label, colour, lx, ly))
        vals.append(ly[np.isfinite(ly)])
    allv = np.concatenate(vals) if vals else np.zeros(0)
    if allv.size == 0:
        lo, hi = 0.0, 1.0
    else:
        lo, hi = float(allv.min()), float(allv.max())
        pad = (hi - lo) * 0.08 or max(abs(lo) * 0.01, 1.0)
        lo, hi = lo - pad, hi + pad
    sx = lambda v: L + (v - x0) / (x1 - x0) * pw
    sy = lambda v: T + ph - (v - lo) / (hi - lo) * ph
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
           f'width="100%" role="img" aria-label="{escape(title)}">',
           f'<text x="{L}" y="16" class="ct">{escape(title)}</text>',
           f'<rect x="{L}" y="{T}" width="{pw}" height="{ph}" class="frame"/>']
    for v in value_ticks(lo, hi):
        y = sy(v)
        out.append(f'<line x1="{L}" x2="{L + pw}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                   f'<text x="{L - 6}" y="{y + 4:.1f}" text-anchor="end" class="tick">{v:g}</text>')
    if zero_line and lo < 0 < hi:
        out.append(f'<line x1="{L}" x2="{L + pw}" y1="{sy(0):.1f}" y2="{sy(0):.1f}" class="zero"/>')
    for v in nice_ticks(x0, x1, 8, offset_at):
        x = sx(v)
        out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{T}" y2="{T + ph}" class="grid"/>'
                   f'<text x="{x:.1f}" y="{height - 8}" text-anchor="middle" class="tick">'
                   f'{escape(x_fmt(v, x1 - x0))}</text>')
    lx_legend = L + pw
    for label, colour, lx, ly in reversed(lines):
        out.append(f'<text x="{lx_legend}" y="16" text-anchor="end" fill="{colour}" class="lg">'
                   f'■ {escape(label)}</text>')
        lx_legend -= 9 * len(label) + 30
    for label, colour, lx, ly in lines:
        pts, segs = [], []
        for x, y in zip(lx, ly):
            if not (math.isfinite(x) and math.isfinite(y)):
                if pts:
                    segs.append(pts)
                pts = []
                continue
            pts.append(f"{sx(x):.1f},{sy(y):.1f}")
        if pts:
            segs.append(pts)
        for s in segs:
            if len(s) == 1:
                cx, cy = s[0].split(",")
                out.append(f'<circle cx="{cx}" cy="{cy}" r="1.6" fill="{colour}"/>')
            else:
                out.append(f'<polyline points="{" ".join(s)}" fill="none" stroke="{colour}" '
                           f'stroke-width="1.6" stroke-linejoin="round"/>')
    out.append("</svg>")
    return "".join(out)
