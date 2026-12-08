"""The searches, shared by every dataset of brightness over time.

One star at a time: clean the curve, flatten it, then look for repeating
dips (transits), for one lone dip (single), and the same on the curve turned
upside down, which shows what chance alone gives.
"""

from __future__ import annotations

import itertools

import numpy as np
from astropy.timeseries import BoxLeastSquares

# Transit lengths tried, in days (1.4 to 6 hours).
DURATIONS = [0.06, 0.1, 0.16, 0.25]
# A lone dip may last longer: up to 8 hours.
SINGLE_DURATIONS = [0.08, 0.16, 0.33]
# Below this signal to noise a search stops looking for more signals.
FLOOR = 7.0


def flatten(t: np.ndarray, f: np.ndarray, window: float = 1.0) -> np.ndarray:
    """f divided by its running median over `window` days, so slow changes in
    the star go and short dips stay."""
    out = np.empty_like(f)
    lo = np.searchsorted(t, t - window / 2)
    hi = np.searchsorted(t, t + window / 2)
    for i in range(len(t)):
        out[i] = f[i] / np.median(f[lo[i] : hi[i]])
    return out


def scatter(f: np.ndarray) -> float:
    """The spread of a flattened curve, robust to dips and flares."""
    return float(1.4826 * np.median(np.abs(f - np.median(f))))


def red(t: np.ndarray, f: np.ndarray, d: float, s: float) -> float:
    """How much more the curve wanders over `d` days than plain noise would:
    1 for plain noise, more for a star whose spots or pulses survive the
    flattening. A signal's strength is divided by it, so a wobbling star
    neither makes nor fakes a dip (Pont et al. 2006)."""
    if s <= 0 or len(t) < 100:
        return 1.0
    cadence = float(np.median(np.diff(t)))
    c = np.concatenate([[0.0], np.cumsum(f - np.median(f))])
    lo = np.searchsorted(t, t - d / 2)
    hi = np.searchsorted(t, t + d / 2)
    n = hi - lo
    full = n >= 0.7 * d / cadence
    if full.sum() < 50:
        return 1.0
    z = (c[hi] - c[lo])[full] / np.sqrt(n[full]) / s
    return max(1.0, float(1.4826 * np.median(np.abs(z - np.median(z)))))


def periods(span: float, pmin: float = 0.5, pmax: float | None = None) -> np.ndarray:
    """Trial periods, spaced so a transit drifts at most half the shortest
    duration across the whole span. Short and long periods are covered alike."""
    pmax = pmax or span / 3
    step = 0.5 * DURATIONS[0] / span
    n = int(np.log(pmax / pmin) / np.log1p(step)) + 1
    return pmin * (1 + step) ** np.arange(n)


def transits(t: np.ndarray, f: np.ndarray, most: int = 3) -> list[dict]:
    """Repeating dips, strongest first. After each one its points are taken
    out and the search runs again, so a second planet shows."""
    found: list[dict] = []
    if len(t) < 100:
        return found
    keep = np.ones(len(t), bool)
    span = float(t.max() - t.min())
    grid = periods(span)
    # A few tries more than `most`, since a try can land on a lone dip.
    for _ in range(most + 2):
        if len(found) >= most:
            break
        tt, ff = t[keep], f[keep]
        if len(tt) < 100:
            break
        s = scatter(ff)
        if s <= 0:
            break
        beta = {d: red(tt, ff, d, s) for d in DURATIONS}
        b = BoxLeastSquares(tt, ff, dy=np.full_like(ff, s))
        r = b.power(grid, DURATIONS, objective="likelihood", oversample=5)
        i = int(np.argmax(r.power))
        p = float(r.period[i])
        fine = np.linspace(p * 0.998, p * 1.002, 200)
        r = b.power(fine, DURATIONS, objective="snr", oversample=10)
        i = int(np.argmax(r.power))
        sig = {
            "period": float(r.period[i]),
            "t0": float(r.transit_time[i]),
            "duration": float(r.duration[i]),
            "depth_ppm": float(r.depth[i] * 1e6),
            "snr": float(r.power[i] / beta[min(DURATIONS, key=lambda d: abs(d - r.duration[i]))]),
        }
        sig["times"] = transit_times(sig, tt)
        if sig["snr"] < FLOOR or sig["depth_ppm"] <= 0:
            if not found:
                found.append(sig)
            break
        keep &= ~in_transit(t, sig)
        # One or two dips with data is a lone dip, which `single` looks for.
        if len(sig["times"]) >= 3:
            found.append(sig)
    return found


def transit_times(sig: dict, t: np.ndarray) -> list[float]:
    """The middle of each transit that falls where there is data."""
    p, t0, d = sig["period"], sig["t0"], sig["duration"]
    n0 = int(np.ceil((t.min() - t0) / p))
    n1 = int(np.floor((t.max() - t0) / p))
    out = []
    for n in range(n0, n1 + 1):
        m = t0 + n * p
        if np.any(np.abs(t - m) < d / 2):
            out.append(round(float(m), 4))
    return out


def in_transit(t: np.ndarray, sig: dict, widen: float = 1.0) -> np.ndarray:
    p, t0, d = sig["period"], sig["t0"], sig["duration"]
    phase = (t - t0 + 0.5 * p) % p - 0.5 * p
    return np.abs(phase) < widen * d


def single(t: np.ndarray, f: np.ndarray, durations: list[float] = SINGLE_DURATIONS) -> dict:
    """The deepest lone dip, measured against the curve's own spread."""
    if len(t) < 100 or scatter(f) <= 0:
        return {
            "snr": 0.0,
            "t0": 0.0,
            "duration": durations[0],
            "depth_ppm": 0.0,
            "times": [],
        }
    s = scatter(f)
    cadence = float(np.median(np.diff(t)))
    best = {"snr": 0.0, "t0": float(t[0]), "duration": durations[0], "depth_ppm": 0.0}
    c = np.concatenate([[0.0], np.cumsum(1.0 - f)])
    for d in durations:
        lo = np.searchsorted(t, t - d / 2)
        hi = np.searchsorted(t, t + d / 2)
        n = hi - lo
        full = n >= 0.7 * d / cadence
        if not np.any(full):
            continue
        depth = np.where(full, (c[hi] - c[lo]) / np.maximum(n, 1), 0.0)
        snr = depth * np.sqrt(np.maximum(n, 1)) / s / red(t, f, d, s)
        i = int(np.argmax(snr))
        if snr[i] > best["snr"]:
            best = {
                "snr": float(snr[i]),
                "t0": float(t[i]),
                "duration": d,
                "depth_ppm": float(depth[i] * 1e6),
            }
    best["times"] = [round(best["t0"], 4)]
    return best


def features(f: np.ndarray) -> dict:
    """A few numbers that describe a flattened curve, for the outlier search."""
    s = scatter(f)
    z = (f - np.median(f)) / s if s > 0 else np.zeros_like(f)
    return {
        "scatter_ppm": s * 1e6,
        "skew": float(np.mean(z**3)),
        "flares": float(np.mean(z > 5)),
        "dips": float(np.mean(z < -5)),
    }


def folded(t: np.ndarray, f: np.ndarray, sig: dict, bins: int = 60) -> list[float]:
    """The curve around the dip, in `bins` steps over three durations each
    side, as parts per million below normal. For the picture in the app."""
    d = sig["duration"]
    if sig.get("period"):
        x = (t - sig["t0"] + 0.5 * sig["period"]) % sig["period"] - 0.5 * sig["period"]
    else:
        x = t - sig["t0"]
    edges = np.linspace(-3 * d, 3 * d, bins + 1)
    out = []
    for a, b in itertools.pairwise(edges):
        m = (x >= a) & (x < b)
        out.append(round(float((1 - np.mean(f[m])) * 1e6), 1) if np.any(m) else None)
    return out


def despike(f: np.ndarray) -> np.ndarray:
    """Which points to keep: all but lone one-point spikes, up or down, such
    as a cosmic ray. A real dip lasts several points, so it stays. Dropping
    spikes both ways keeps the upside-down test fair."""
    z = (f - np.median(f)) / max(scatter(f), 1e-12)
    calm = np.abs(z) < 3
    prev = np.concatenate([[True], calm[:-1]])
    nxt = np.concatenate([calm[1:], [True]])
    return ~((np.abs(z) > 5) & prev & nxt)


def bright(f: np.ndarray) -> np.ndarray:
    """Points far above normal, and the point each side: flares and cosmic
    rays. They only ever brighten a star, so turned upside down they would
    make sharp dips that noise alone does not make."""
    z = (f - np.median(f)) / max(scatter(f), 1e-12)
    b = z > 5
    return b | np.roll(b, 1) | np.roll(b, -1)


def search(t: np.ndarray, f: np.ndarray) -> dict:
    """Everything the searches find on one flattened curve. The upside-down
    searches run on what is left after the found dips and the bright spikes
    are taken out, so neither a deep planet nor a flare makes a star look noisy."""
    keep = despike(f)
    t, f = t[keep], f[keep]
    found = transits(t, f)
    rest = np.ones(len(t), bool)
    for s in found:
        if s["snr"] >= FLOOR:
            rest &= ~in_transit(t, s)
    lone = single(t[rest], f[rest])
    for s in found:
        s["curve"] = folded(t, f, s)
    lone["curve"] = folded(t, f, lone)
    calm = rest & ~bright(f)
    tr, up = t[calm], 2.0 - f[calm]
    return {
        "transits": found,
        "single": lone,
        "chance_transit": max((x["snr"] for x in transits(tr, up, most=1)), default=0.0),
        "chance_single": single(tr, up)["snr"],
        # A star in a close double can be all dip; then describe the whole curve.
        "features": features(f[rest] if rest.sum() >= 100 else f),
        # For the judge: how strong a known planet should look in this curve.
        "cadence": float(np.median(np.diff(t))) if len(t) > 1 else 0.0,
        "red": red(t[rest], f[rest], 0.1, scatter(f[rest])) if rest.sum() >= 100 else 1.0,
    }
