"""Range and period summaries (PinguIn range table and energy panel, M11)."""
from __future__ import annotations

import numpy as np

from .energy import effective_gap, integrate_period
from .stats import describe, state_durations, time_weighted_mean

TIPS = {
    "Net mAh": "Charged minus discharged. Positive = the battery gained charge",
    "Round trip": "Energy out ÷ energy in (Wh). Shown only over a full loop: state of charge back "
                  "within 2 points and at least 10 % of the reference capacity charged and discharged",
    "Coverage": "Share of the time that could be integrated. Gaps are excluded, never bridged",
    "Avg power W": "Mean power over the integrated time. Positive = into the battery",
    "Est. capacity mAh": "Net charge ÷ change in state of charge. Shown only when SOC moved at "
                         "least 5 points over at least 90 % coverage",
    "Equiv. cycles": "Discharged mAh ÷ reference capacity",
    "Current mA (peak)": "Lowest … highest current seen",
    "Average current": "Time-weighted signed current over the selected period. Negative means battery consumption; "
                       "gaps are excluded and real wake-current pulses are retained",
    "Samples": "Stored readings in the range",
}


def derive(ch, dis, wh_in, wh_out, covered, span, soc0, soc1, ref) -> dict:
    """PinguIn derive(): net, round-trip efficiency, coverage, capacity estimate."""
    net = ch - dis
    loop = (soc0 is not None and soc1 is not None and abs(soc1 - soc0) <= 2
            and ch >= 0.1 * ref and dis >= 0.1 * ref)
    eff = 100.0 * wh_out / wh_in if loop and wh_in > 0 and wh_out > 0 else None
    cov = min(100.0, 100.0 * covered / span) if span > 0 else None
    cap = None
    if soc0 is not None and soc1 is not None and abs(soc1 - soc0) >= 5 and cov is not None and cov >= 90:
        c = net / ((soc1 - soc0) / 100.0)
        if 0 < c < 1e6:
            cap = c
    return {"net": net, "eff": eff, "cov": cov, "cap": cap}


def _first_last(a):
    f = a[np.isfinite(a)]
    return (float(f[0]), float(f[-1])) if f.size else (None, None)


def range_summary(view, battery: int, a: float, b: float, cfg, gap: float | None = None,
                  data_end: float | None = None) -> dict | None:
    """Everything the range table and the energy panel show for one battery
    over [a, b]. None when the battery has no sample in the range."""
    p = f"b{battery}_"
    t = view.x
    G = effective_gap(t, cfg.max_gap_s) if gap is None else gap
    i, v = view.col(p + "i"), view.col(p + "v")
    sl = view.span(a, b)
    if sl.stop <= sl.start:
        return None
    vt, vi, vv = t[sl], i[sl], v[sl]
    if not (np.isfinite(vi).any() or np.isfinite(vv).any()):
        return None
    e = integrate_period(t, i, v, a, b, gap=G, data_end=data_end)
    soc = view.col(p + "soc")[sl]
    temp = view.col(p + "t")[sl]
    soc0, soc1 = _first_last(soc)
    ref = cfg.reference_capacity_mah
    d = derive(e.charge_mah, e.discharge_mah, e.wh_in, e.wh_out, e.covered_s, e.period_s, soc0, soc1, ref)
    power = None
    if e.covered_s > 0 and e.wh_complete:
        power = (e.wh_in - e.wh_out) / (e.covered_s / 3600.0)
    avg_current = d["net"] / (e.covered_s / 3600.0) if e.covered_s > 0 else None
    iavg = view.col(p + "iavg")[sl]
    return {
        "battery": battery, "a": a, "b": b,
        "charged_mah": e.charge_mah, "discharged_mah": e.discharge_mah, "net_mah": d["net"],
        "wh_in": e.wh_in, "wh_out": e.wh_out, "wh_complete": e.wh_complete,
        "round_trip_pct": d["eff"], "avg_power_w": power,
        "avg_current_ma": avg_current,
        "equiv_cycles": e.discharge_mah / ref if ref > 0 else None,
        "soc_first": soc0, "soc_last": soc1, "est_capacity_mah": d["cap"],
        "coverage_pct": d["cov"], "covered_s": e.covered_s, "gap_s": e.gap_s, "period_s": e.period_s,
        "samples": e.samples, "first_t": e.first_t, "last_t": e.last_t, "gap_limit_s": G,
        "v": describe(vv), "i": describe(vi), "iavg": describe(iavg), "t": describe(temp),
        "soc": describe(soc), "soc_avg_tw": time_weighted_mean(vt, soc, G),
        "states_s": state_durations(vt, vi, cfg.deadband_ma, G),
    }


def compare(row: dict | None) -> dict | None:
    """Battery 1 vs 2 from the latest sample row (1 - 2)."""
    if not row:
        return None
    def d(k):
        a, b = row.get(f"b1_{k}"), row.get(f"b2_{k}")
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a - b
        return None
    c1, c2 = row.get("b1_current_ma"), row.get("b2_current_ma")
    comb = c1 + c2 if isinstance(c1, (int, float)) and isinstance(c2, (int, float)) else None
    return {"dv_mv": d("vcell_mv"), "dsoc_pct": d("soc_pct"), "dtemp_c": d("temp_c"),
            "combined_ma": comb}
