"""The kind "curve": brightness over time, where a finding is a dip.

Kepler is this kind. A kind module gives run.py the parts that depend on the
shape of the data; DESIGN.md lists them. The search maths is in search.py.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

import numpy as np

from hunt import search as S

FLOOR = S.FLOOR
# The kinds of candidate this search makes, and what to call them.
KINDS = {"transit": "repeating dips", "single": "lone dips"}
# How pure noise is made: the same curve turned upside down.
NOISE = "upside down"
NOISE_ALL = "upside-down curves"
# The trust is split by how deep the known dip is.
GROUPS_BY = "how deep the known dip is"
GROUPS = ["over 1000 ppm", "300 to 1000 ppm", "under 300 ppm"]
# Period ratios that count as the same signal: the period itself, twice it,
# half it, three times and a third.
RATIOS = (1.0, 2.0, 0.5, 3.0, 1 / 3)
# The known findings the paper check is tested on: confirmed planets.
REAL = ("planet",)


def gaps(t: np.ndarray) -> list[list[float]]:
    """Where the data stops for more than half a day, with both ends of the run."""
    out = [[-1e9, float(t[0])]]
    jump = np.flatnonzero(np.diff(t) > 0.5)
    out += [[float(t[i]), float(t[i + 1])] for i in jump]
    return out + [[float(t[-1]), 1e9]]


def look(curve: dict) -> dict:
    """Flatten one cleaned curve and run every search on it."""
    t = curve["time"]
    f = S.flatten(t, curve["flux"])
    return {
        "points": len(t),
        "span": float(t[-1] - t[0]),
        "flags": curve["flags"],
        "band": curve.get("band", []),
        "gaps": gaps(t),
        **S.search(t, f),
    }


def candidates(row: dict) -> list[dict]:
    out = [dict(s, kind="transit") for s in row["transits"] if s["snr"] >= FLOOR]
    if row["single"]["snr"] >= FLOOR:
        out.append(dict(row["single"], kind="single", period=None))
    return out


def noise(row: dict) -> dict:
    """The strongest signal on this curve turned upside down, per kind."""
    return {"transit": row["chance_transit"], "single": row["chance_single"]}


def features(row: dict) -> dict:
    """The curve's numbers for the odd-one search, the spread on a log scale."""
    f = dict(row["features"])
    f["scatter_ppm"] = float(np.log10(max(f["scatter_ppm"], 1)))
    return f


def slot(x: float) -> int:
    """A fifth of a day: the time bins for 'many stars dip at once'."""
    return math.floor(x * 5)


def busy_slots(all_times: list[list[float]], share: float = 0.01) -> set[int]:
    """The time bins where more than `share` of the slices have a dip: one
    event in the instrument shows in many at once."""
    c: Counter[int] = Counter()
    for times in all_times:
        c.update({slot(x) for x in times})
    need = max(3, share * len(all_times))
    return {s for s, n in c.items() if n >= need}


def prepare(rows: list[dict]) -> dict:
    """A glitch shows as a lone dip in many curves at once. Repeating dips are
    left out: short periods would fill every slot."""
    return {
        "busy": busy_slots(
            [r["single"]["times"] if r["single"]["snr"] >= FLOOR else [] for r in rows]
        )
    }


def fault(c: dict, row: dict, ctx: dict) -> str | None:
    """A fault in the telescope, not in the star: most dips sit next to a
    spacecraft event, on points flagged as doubtful, at the edge of a gap, or
    at a time when many stars dip."""
    times = c["times"]
    if not times:
        return "no dip where there is data"
    half = c["duration"] / 2
    flags, gp, band = row["flags"], row["gaps"], row.get("band", [])
    near_flag = sum(any(abs(x - g) < 0.25 for g in flags) for x in times)
    on_band = sum(any(abs(x - g) < half for g in band) for x in times)
    at_edge = sum(any(a - 0.5 < x < a + 0.1 or b - 0.1 < x < b + 0.5 for a, b in gp) for x in times)
    shared = sum(slot(x) in ctx["busy"] for x in times)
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


def same(c: dict, k: dict, slice_id) -> bool:
    """True when the known finding k explains the candidate. On the same star
    a pair of stars on an oval orbit has its second eclipse anywhere in
    between, so there the period alone is enough."""
    return same_signal(c, k, any_phase=k.get("slice") == slice_id)


def same_signal(c: dict, k: dict, any_phase: bool = False) -> bool:
    """True when the candidate repeats at a known period (or a simple ratio of
    it) and dips at the known times, or half way between (a second eclipse)."""
    p, kp, kt = c.get("period"), k.get("period"), k.get("t0")
    if kp is None or kt is None or kp <= 0:
        return False
    width = max(c["duration"], k.get("duration") or 0.0, 0.1)
    if p is None:
        # A lone dip: does it fall on a known transit or eclipse? A pair of
        # stars also dims when the other star is hidden: half way between, or
        # anywhere on an oval orbit, so on its own star any lone dip is its.
        pair = not k["kind"].startswith("planet")
        if pair and any_phase:
            return True
        half = kp / 2 if pair else None
        return any(
            near_phase(x - kt, kp, width) or (half and near_phase(x - kt - half, kp, width))
            for x in c["times"]
        )
    for r in RATIOS:
        if abs(p / (kp * r) - 1) < 0.005:
            if any_phase:
                return True
            base = min(p, kp)
            return near_phase(c["t0"] - kt, base, width) or (
                r == 1.0 and near_phase(c["t0"] - kt - kp / 2, kp, width)
            )
    return False


def near_phase(dt: float, period: float, width: float) -> bool:
    ph = dt % period
    return min(ph, period - ph) < width


def expected(k: dict, row: dict, slice_id) -> tuple[str, float] | None:
    """How strong a known planet on this star should look here, or None when
    fewer than three of its dips fall where there is data."""
    planet = k["slice"] == slice_id and k["kind"].startswith("planet") and k.get("period")
    dips = expected_dips(k, row["gaps"]) if planet else 0
    if dips < 3:
        return None
    return "transit", expected_snr(k, row, dips)


def expected_dips(k: dict, gp: list) -> int:
    """How many dips of a known finding fall where this slice has data."""
    p, t0 = k["period"], k["t0"]
    if not p or t0 is None:
        return 0
    first, last = gp[0][1], gp[-1][0]
    holes = gp[1:-1]
    n0 = int(np.ceil((first - t0) / p))
    n1 = int(np.floor((last - t0) / p))
    return sum(not any(a < t0 + m * p < b for a, b in holes) for m in range(n0, n1 + 1))


def expected_snr(k: dict, r: dict, dips: int) -> float:
    """How strong a known planet should look in this slice: its depth against
    the star's spread, over all the points inside its dips."""
    s = (r.get("features") or {}).get("scatter_ppm") or 0.0
    cadence = r.get("cadence") or 0.0
    if s <= 0 or cadence <= 0 or not k.get("depth_ppm") or not k.get("duration"):
        return 0.0
    n = dips * k["duration"] / cadence
    return k["depth_ppm"] / s * float(np.sqrt(n)) / r.get("red", 1.0)


def group(k: dict) -> str:
    d = k.get("depth_ppm") or 0
    return GROUPS[0] if d >= 1000 else GROUPS[1] if d >= 300 else GROUPS[2]


def entry(c: dict) -> dict:
    e = {k: c.get(k) for k in ("kind", "period", "t0", "duration", "depth_ppm", "snr", "curve")}
    e["dips"] = len(c["times"])
    return e


def second_look(e: dict, ad, home: Path, levels: dict, mates: list[dict]) -> None:
    """The same star a quarter later. A real dip comes back; a fault rarely does.
    `mates` (the star's other entries) is not needed here."""
    data = ad.fetch(home, e["slice"], again=True)
    if data is None:
        e.update(fate="not confirmed", why="no data a quarter later")
        e["tests"]["second"] = e["why"]
        return
    save_series(home, e["slice"], data, 2)
    t = data["time"]
    f = S.flatten(t, data["flux"])
    s = S.scatter(f)
    if not s > 0:
        e.update(fate="not confirmed", why="no usable data a quarter later")
    elif e["kind"] == "transit":
        m = S.in_transit(t, e, widen=0.5)
        if m.sum() < 3:
            e.update(fate="not confirmed", why="no dip due where there is data a quarter later")
        else:
            depth = (1 - np.mean(f[m])) * 1e6
            snr = depth / 1e6 * np.sqrt(m.sum()) / s
            ok = snr >= 5 and 0.3 < depth / e["depth_ppm"] < 3
            e.update(
                fate="seen again" if ok else "not confirmed",
                why=f"a quarter later: depth {depth:.0f} ppm, signal {snr:.1f}",
            )
    else:
        lone = S.single(t, f)
        ok = (
            lone["snr"] >= levels["single"]
            and lone["duration"] == e["duration"]
            and 0.5 < lone["depth_ppm"] / e["depth_ppm"] < 2
        )
        e.update(
            fate="seen again" if ok else "not confirmed",
            why=(
                f"a second dip a quarter later, at {lone['t0']:.2f}"
                if ok
                else "no matching dip a quarter later"
            ),
        )
    e["tests"]["second"] = e["why"] + " (same telescope)"


def fmt(v: float) -> str:
    a = abs(v)
    return (
        f"{v:.0f}"
        if a >= 1000
        else f"{v:.1f}" if a >= 100 else f"{v:.2f}" if a >= 10 else f"{v:.4f}"
    )


def lookalike(k: dict, fake: bool) -> dict:
    """A known planet's dips as a candidate. Made up: a dip half as deep, at a
    period no harmonic of the real one, between its transits."""
    c = {
        "kind": "transit",
        "period": k["period"],
        "t0": k["t0"],
        "duration": k.get("duration"),
        "depth_ppm": k.get("depth_ppm"),
    }
    if fake and k["period"] and k["t0"] is not None:
        c.update(
            period=round(k["period"] * 1.37, 5),
            t0=round(k["t0"] + 0.31 * k["period"], 4),
            depth_ppm=round((k.get("depth_ppm") or 400) * 0.5, 1),
        )
    return c


def describe(e: dict, ad) -> None:
    """The words the app shows: a label for the list, the numbers, and a
    small sketch for terminals without pictures."""
    k = e["kind"]
    if k == "transit":
        e["label"] = f"{fmt(e['period']):>8} d"
    elif k == "single":
        e["label"] = "lone dip"
    else:
        e["label"] = f"odd {ad.WORD}"
    nums = []
    if e.get("period"):
        nums.append(f"every {fmt(e['period'])} days")
    if e.get("depth_ppm") is not None:
        nums.append(f"{fmt(e['depth_ppm'])} ppm deep")
    if e.get("duration"):
        nums.append(f"{e['duration'] * 24:.1f} hours")
    if (e.get("dips") or 0) > 1:
        nums.append(f"{e['dips']} dips")
    e["numbers"] = nums
    bins = [v for v in (e.get("curve") or []) if v is not None]
    if bins:
        e["sketch"] = {
            "title": "The dip, three durations each side:",
            "y": [None if v is None else -v for v in e["curve"]],
            "note": f"{max(bins):.0f} ppm below normal at the bottom",
        }


def save_series(home: Path, slice_id, data: dict, n: int, window: float = 1.0) -> dict:
    """One curve, flattened as the search saw it, for the app to draw: parts
    per million from normal, one value per step, null where there is no point."""
    t = data["time"]
    f = S.flatten(t, data["flux"], window)
    keep = S.despike(f)
    step = float(np.median(np.diff(t)))
    idx = np.round((t - t[0]) / step).astype(int)
    y: list[int | None] = [None] * (int(idx[-1]) + 1)
    for i, v, k in zip(idx, f, keep, strict=True):
        if k:
            y[i] = round((v - 1) * 1e6)
    out = home / "series"
    out.mkdir(exist_ok=True)
    meta = {"label": data.get("label", ""), "start": round(float(t[0]), 5), "step": round(step, 7)}
    (out / f"{slice_id}-{n}.json").write_text(
        json.dumps(meta | {"y": y}, separators=(",", ":")) + "\n"
    )
    return meta | {"end": meta["start"] + meta["step"] * (len(y) - 1)}


def dips_between(e: dict, t0: float, t1: float, first: bool) -> list[list[float]]:
    """The span of each of the candidate's dips between t0 and t1. In the
    second look, the dips due at the same period; a lone dip has none there."""
    tc, d, p = e.get("t0"), e.get("duration"), e.get("period")
    if tc is None or not d:
        return []
    if p:
        n0 = math.ceil((t0 - d - tc) / p)
        n1 = math.floor((t1 + d - tc) / p)
        mids = [tc + n * p for n in range(n0, n1 + 1)]
    else:
        mids = [tc] if first else []
    return [[m - d / 2, m + d / 2] for m in mids]


def pictures(home: Path, ad, slice_id, entries: list[dict]) -> None:
    """Save the star's curve and give each entry its panels: the quarter day
    by day, the quarter after when there was a second look, and the dip close up."""
    data = ad.fetch(home, slice_id)
    if data is None:
        return
    one = save_series(home, slice_id, data, 1)
    two_path = home / "series" / f"{slice_id}-2.json"
    two = None
    if two_path.exists():
        m = json.loads(two_path.read_text())
        two = m | {"end": m["start"] + m["step"] * (len(m["y"]) - 1)}
    for e in entries:
        k, depth = e["kind"], e.get("depth_ppm") or 0.0
        reach = [min(-depth * 1.15, -1.0), 1.0]
        hue = {"transit": "its dips in colour", "single": "the lone dip in colour"}.get(k)
        cap = [[f"{one['label']}, day by day" + ("; " if hue else ""), False]]
        if hue:
            cap.append([hue, True])
        panels = [
            {
                "series": f"{slice_id}-1",
                "caption": cap,
                "unit": "ppm",
                "marks": dips_between(e, one["start"], one["end"], True),
                "reach": reach,
                "ticks": 10,
            }
        ]
        if k != "odd" and two is not None:
            cap = [[two["label"] + ("; " if k == "transit" else ""), False]]
            if k == "transit":
                cap.append(["where its dips are due", True])
            panels.append(
                {
                    "series": f"{slice_id}-2",
                    "caption": cap,
                    "marks": dips_between(e, two["start"], two["end"], False),
                    "reach": reach,
                    "ticks": 10,
                }
            )
        if k != "odd" and e.get("t0") is not None and e.get("duration"):
            d = e["duration"]
            what = "The dip folded at its period" if k == "transit" else "The lone dip close up"
            panels.append(
                {
                    "series": f"{slice_id}-1",
                    "caption": [
                        [f"{what}: every point, ", False],
                        ["their average", True],
                        [f", the box {fmt(depth)} ppm deep", False],
                    ],
                    "fold": {"at": e["t0"], "every": e.get("period"), "half": 3 * d},
                    "shape": [
                        [-3 * d, 0],
                        [-d / 2, 0],
                        [-d / 2, -depth],
                        [d / 2, -depth],
                        [d / 2, 0],
                        [3 * d, 0],
                    ],
                    "line": [None if v is None else -v for v in (e.get("curve") or [])],
                    "reach": reach,
                }
            )
        e["panels"] = panels
