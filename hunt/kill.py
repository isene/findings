"""The three kills: fault, known, chance. Cheapest first.

A candidate is a dict with period (None for a lone dip), t0, duration, snr and
times (the middle of each dip). Each test returns a reason when it kills, or
None when the candidate lives.
"""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

# Period ratios that count as the same signal: the period itself, twice it,
# half it, three times and a third.
RATIOS = (1.0, 2.0, 0.5, 3.0, 1 / 3)


def fault(
    cand: dict, flags: list[float], gaps: list[tuple], busy: set[int], band: list[float] = ()
) -> str | None:
    """A fault in the telescope, not in the star: most dips sit next to a
    spacecraft event, on points flagged as doubtful, at the edge of a gap, or
    at a time when many stars dip."""
    times = cand["times"]
    if not times:
        return "no dip where there is data"
    half = cand["duration"] / 2
    near_flag = sum(any(abs(x - g) < 0.25 for g in flags) for x in times)
    on_band = sum(any(abs(x - g) < half for g in band) for x in times)
    at_edge = sum(
        any(a - 0.5 < x < a + 0.1 or b - 0.1 < x < b + 0.5 for a, b in gaps) for x in times
    )
    shared = sum(slot(x) in busy for x in times)
    n = len(times)
    if near_flag / n > 0.5:
        return f"{near_flag} of {n} dips next to a spacecraft event"
    if on_band / n > 0.5:
        return f"{on_band} of {n} dips on points flagged as doubtful"
    if at_edge / n > 0.5:
        return f"{at_edge} of {n} dips at the edge of a gap"
    if shared / n > 0.5:
        return f"{shared} of {n} dips at times when many stars dip"
    return None


def slot(x: float) -> int:
    """A fifth of a day: the time bins for 'many stars dip at once'."""
    return math.floor(x * 5)


def busy_slots(all_times: list[list[float]], share: float = 0.01) -> set[int]:
    """The time bins where more than `share` of the stars have a dip: one
    event in the telescope shows in many stars at once."""
    c: Counter[int] = Counter()
    for times in all_times:
        c.update({slot(x) for x in times})
    need = max(3, share * len(all_times))
    return {s for s, n in c.items() if n >= need}


def same_signal(cand: dict, k: dict, any_phase: bool = False) -> bool:
    """True when the candidate repeats at a known period (or a simple ratio of
    it) and dips at the known times, or half way between (a second eclipse).
    With `any_phase` the period alone is enough: on the same star, a pair of
    stars on an oval orbit has its second eclipse anywhere in between."""
    p, kp, kt = cand.get("period"), k.get("period"), k.get("t0")
    if kp is None or kt is None or kp <= 0:
        return False
    width = max(cand["duration"], k.get("duration") or 0.0, 0.1)
    if p is None:
        # A lone dip: does it fall on a known transit or eclipse?
        return any(near_phase(x - kt, kp, width) for x in cand["times"])
    for r in RATIOS:
        if abs(p / (kp * r) - 1) < 0.005:
            if any_phase:
                return True
            base = min(p, kp)
            return near_phase(cand["t0"] - kt, base, width) or (
                r == 1.0 and near_phase(cand["t0"] - kt - kp / 2, kp, width)
            )
    return False


def near_phase(dt: float, period: float, width: float) -> bool:
    ph = dt % period
    return min(ph, period - ph) < width


def known(cand: dict, near: list[dict], star: int | None = None) -> dict | None:
    """The known finding that explains the candidate: on the same star first,
    then on a neighbour within two arcminutes, whose light can leak in."""
    for k in near:
        if same_signal(cand, k, any_phase=k.get("kic") == star):
            return k
    return None


def neighbours(stars: list[dict], catalogue: list[dict], radius: float = 2 / 60) -> dict:
    """For each star, the known findings on it and on stars within `radius` degrees."""
    out: dict[int, list[dict]] = {s["kic"]: [] for s in stars}
    by_kic: dict[int, list[dict]] = {}
    for k in catalogue:
        by_kic.setdefault(k["kic"], []).append(k)
    placed = [k for k in catalogue if k.get("ra") is not None and k.get("dec") is not None]
    ra = np.array([k["ra"] for k in placed])
    dec = np.array([k["dec"] for k in placed])
    for s in stars:
        mine = list(by_kic.get(s["kic"], []))
        if s.get("ra") is not None and s.get("dec") is not None and len(placed):
            dra = (ra - s["ra"]) * math.cos(math.radians(s["dec"]))
            close = np.flatnonzero(np.hypot(dra, dec - s["dec"]) < radius)
            mine += [placed[i] for i in close if placed[i]["kic"] != s["kic"]]
        out[s["kic"]] = mine
    return out


def chance(snr: float, noise: list[float]) -> float:
    """How many signals this strong chance alone gives across all the stars:
    the count of upside-down curves that reach the same signal to noise."""
    return float(np.sum(np.asarray(noise) >= snr))
