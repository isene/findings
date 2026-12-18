"""The shape "lone": years of brightness, where a finding is a dip that comes
once or twice. Kepler over four years has this shape.

Kepler's own search needed three dips, so a planet that passed its star once or
twice in four years was never a candidate there. Here each quarter is searched
for repeating dips first, as in curve.py, and those are masked. Then the whole
curve is searched for every lone dip left. The second look is a second dip of
the same depth and length on the same star.

Everything not named here (the faults, the known findings, the trust groups)
works as in curve.py.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from hunt import curve as C
from hunt import search as S

FLOOR = S.FLOOR
KINDS = {"single": "lone dips"}
NOISE = C.NOISE
NOISE_ALL = C.NOISE_ALL
GROUPS_BY = C.GROUPS_BY
GROUPS = C.GROUPS
REAL = C.REAL
# The most dips kept per star.
MOST = 12
# A planet on a long orbit passes slowly: up to 18 hours. The curve is
# smoothed over 2.5 days, so a dip that long keeps its depth.
DURATIONS = [0.08, 0.16, 0.33, 0.5, 0.75]
WINDOW = 2.5
# Days. A planet with a shorter period dips three times in some quarter, so
# the quarter's repeating search masks it; a longer one leaves lone dips.
LONG = 46.0

features = C.features
same = C.same
group = C.group


def fault(c: dict, row: dict, ctx: dict) -> str | None:
    """The faults of curve.py, and a dip without flat light on both sides: the
    light still rising after a gap, or a dip at the edge of the data."""
    why = C.fault(c, row, ctx)
    if why:
        return why
    curve = c.get("curve") or []
    third = len(curve) // 3
    sides = [[v for v in part if v is not None] for part in (curve[:third], curve[-third:])]
    if sum(v is None for v in curve) > third or not all(sides):
        return "too little data on the two sides of the dip"
    if any(np.mean(side) > c["depth_ppm"] / 2 for side in sides):
        return "the light is low beside the dip too: a slope, not a dip"
    return None


def lone_dips(t: np.ndarray, f: np.ndarray) -> list[dict]:
    """Every lone dip down to the floor, deepest first: find one, cut it out,
    search again."""
    out: list[dict] = []
    keep = np.ones(len(t), bool)
    for _ in range(MOST):
        d = S.single(t[keep], f[keep], DURATIONS)
        if d["snr"] < FLOOR or d["depth_ppm"] <= 0:
            break
        out.append(d)
        keep &= np.abs(t - d["t0"]) >= d["duration"]
    return out


def repeats(t: np.ndarray, f: np.ndarray, s: dict) -> bool:
    """True when a repeating dip still shows with its deepest dip left out. One
    deep lone dip and two empty spots at the same spacing also make a strong
    repeating signal, and masking that would hide the lone dip."""
    m = S.in_transit(t, s, widen=0.5)
    n = np.round((t[m] - s["t0"]) / s["period"]).astype(int)
    if len(set(n.tolist())) < 3:
        return False
    deepest = max(set(n.tolist()), key=lambda k: 1 - f[m][n == k].mean())
    rest = f[m][n != deepest]
    depth = 1 - rest.mean()
    sc = S.scatter(f)
    return sc > 0 and depth > 0.5 * s["depth_ppm"] / 1e6 and depth * np.sqrt(len(rest)) / sc >= 4


def look(data: dict) -> dict:
    """Flatten the whole curve, mask each quarter's repeating dips, then find
    the lone dips, and the same on the curve turned upside down."""
    t0 = data["time"]
    f = S.flatten(t0, data["flux"], WINDOW)
    keep = S.despike(f)
    t, f = t0[keep], f[keep]
    rest = np.ones(len(t), bool)
    repeating = []
    for q, a, b in data["quarters"]:
        m = (t >= a) & (t <= b)
        if m.sum() < 100:
            continue
        for s in S.transits(t[m], f[m], most=2):
            if s["snr"] >= FLOOR and repeats(t[m & rest], f[m & rest], s):
                rest &= ~(m & S.in_transit(t, s))
                repeating.append(
                    {"quarter": q}
                    | {k: round(s[k], 5) for k in ("period", "t0", "duration", "depth_ppm", "snr")}
                )
    dips = lone_dips(t[rest], f[rest])
    for d in dips:
        d["curve"] = S.folded(t, f, d)
    calm = rest & ~S.bright(f)
    ok = rest.sum() >= 100
    return {
        "points": len(t),
        "span": float(t[-1] - t[0]),
        "quarters": [q for q, _, _ in data["quarters"]],
        "flags": data["flags"],
        "band": data.get("band", []),
        "gaps": C.gaps(t0),
        "repeating": repeating,
        "dips": dips,
        "chance_single": S.single(t[calm], 2.0 - f[calm], DURATIONS)["snr"],
        "features": S.features(f[rest] if ok else f),
        "cadence": float(np.median(np.diff(t))) if len(t) > 1 else 0.0,
        "red": S.red(t[rest], f[rest], 0.1, S.scatter(f[rest])) if ok else 1.0,
    }


def candidates(row: dict) -> list[dict]:
    """The dips above the floor (older runs kept weaker ones too)."""
    return [dict(d, kind="single", period=None) for d in row["dips"] if d["snr"] >= FLOOR]


def noise(row: dict) -> dict:
    return {"single": row["chance_single"]}


def prepare(rows: list[dict]) -> dict:
    """A glitch shows as a dip in many stars at once."""
    return {
        "busy": C.busy_slots(
            [[x for d in r["dips"] if d["snr"] >= FLOOR for x in d["times"]] for r in rows]
        )
    }


def expected(k: dict, row: dict, slice_id) -> tuple[str, float] | None:
    """How strong one dip of a known planet on this star should look, for the
    planets with periods long enough to leave lone dips, and at least one dip
    where there is data."""
    p = k.get("period")
    planet = k["slice"] == slice_id and k["kind"].startswith("planet") and p and p > LONG
    if not planet or C.expected_dips(k, row["gaps"]) < 1:
        return None
    return "single", C.expected_snr(k, row, 1)


entry = C.entry


def second_look(e: dict, ad, home: Path, levels: dict, mates: list[dict]) -> None:
    """Another dip on the same star, as long and about as deep, that is no
    fault and no known finding either: the same thing passing again."""
    like = [
        o
        for o in mates
        if o is not e
        and o.get("t0")
        and o["fate"] not in ("fault", "known")
        and o["duration"] == e["duration"]
        and 0.5 < o["depth_ppm"] / e["depth_ppm"] < 2
        and abs(o["t0"] - e["t0"]) > 1
    ]
    if like:
        o = max(like, key=lambda o: o["snr"])
        e["partner"] = round(o["t0"], 4)
        why = f"a second dip like it at day {o['t0']:.1f}, {abs(o['t0'] - e['t0']):.1f} days away"
        e.update(fate="seen again", why=why)
    else:
        e.update(fate="not confirmed", why="the only dip like it in four years")
    e["tests"]["second"] = e["why"]


def lookalike(k: dict, fake: bool) -> dict:
    """One dip of a known planet, or a made-up one between its transits."""
    return dict(C.lookalike(k, fake), kind="single", period=None, dips=1)


def describe(e: dict, ad) -> None:
    C.describe(e, ad)
    if e.get("partner"):
        e["numbers"].append(f"a second dip {abs(e['partner'] - e['t0']):.1f} days away")


def pictures(home: Path, ad, slice_id, entries: list[dict]) -> None:
    """Save the star's four years and give each entry its panels: all of it day
    by day, ten days around the dip, and the dip close up."""
    data = ad.fetch(home, slice_id)
    if data is None:
        return
    one = C.save_series(home, slice_id, data, 1, WINDOW)
    for e in entries:
        depth = e.get("depth_ppm") or 0.0
        reach = [min(-depth * 1.15, -1.0), 1.0]
        if e["kind"] != "single":
            cap = [[f"{one['label']}, day by day", False]]
            e["panels"] = [{"series": f"{slice_id}-1", "caption": cap, "unit": "ppm", "ticks": 100}]
            continue
        t0, d = e["t0"], e["duration"]
        mids = [t0] + ([e["partner"]] if e.get("partner") else [])
        hue = "both dips in colour" if e.get("partner") else "the lone dip in colour"
        e["panels"] = [
            {
                "series": f"{slice_id}-1",
                "caption": [[f"{one['label']}, day by day; ", False], [hue, True]],
                "unit": "ppm",
                "marks": [[m - d / 2, m + d / 2] for m in mids],
                "reach": reach,
                "ticks": 100,
            },
            {
                "series": f"{slice_id}-1",
                "caption": [["Ten days around it; ", False], ["the dip in colour", True]],
                "fold": {"at": t0, "every": None, "half": 5.0},
                "marks": [[-d / 2, d / 2]],
                "reach": reach,
                "ticks": 1,
            },
            {
                "series": f"{slice_id}-1",
                "caption": [
                    ["The lone dip close up: every point, ", False],
                    ["their average", True],
                    [f", the box {C.fmt(depth)} ppm deep", False],
                ],
                "fold": {"at": t0, "every": None, "half": 3 * d},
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
            },
        ]
