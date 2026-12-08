#!/usr/bin/env python3
"""The search step of findings.

    uv run run.py <dataset> [--stars N]   search, then judge and write the ledger
    uv run run.py <dataset> --judge       judge again from what was searched
    uv run run.py <dataset> --show ID     search one slice again and print it
    uv run run.py <dataset> --verdicts    ask Claude about the candidates seen again

One slice at a time; a stopped run goes on where it stopped. Results go to
~/.findings/<dataset>/ (or $FINDINGS_HOME). It refuses to run on a laptop's
battery.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from hunt import kill as K
from hunt import search as S
from hunt.power import on_battery

ROOT = Path(__file__).resolve().parent
ORDER = ["seen again", "not confirmed", "known", "chance", "fault"]


def home_of(name: str) -> Path:
    base = Path(os.environ.get("FINDINGS_HOME", Path.home() / ".findings"))
    return base / name


def adapter(name: str):
    path = ROOT / "datasets" / name / "adapter.py"
    spec = importlib.util.spec_from_file_location(f"adapter_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


def write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.rename(path)


def search_all(name: str, ad, home: Path, n: int) -> None:
    stars = ad.slices(home, n)
    out = home / "searched.jsonl"
    done = set()
    if out.exists():
        done = {json.loads(ln)["slice"] for ln in out.read_text().splitlines()}
    todo = [s for s in stars if s["kic"] not in done]
    began = time.time()
    with out.open("a") as fh:
        for i, s in enumerate(todo, 1):
            curve = ad.fetch(home, s["kic"])
            row = {"slice": s["kic"]}
            row.update(look(curve) if curve else {"missing": True})
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            if i % 25 == 0 or i == len(todo):
                each = (time.time() - began) / i
                end = datetime.fromtimestamp(time.time() + each * (len(todo) - i))
                print(
                    f"{len(done) + i}/{len(stars)} slices, {each:.1f} s each, "
                    f"done about {end:%H:%M}",
                    flush=True,
                )
                write_json(
                    home / "run.json",
                    {
                        "done": len(done) + i,
                        "of": len(stars),
                        "updated": datetime.now(UTC).isoformat(timespec="seconds"),
                    },
                )


def judge(name: str, ad, home: Path, n: int) -> dict:
    """Kill what can be killed, look again at the rest, write the ledger."""
    stars = {s["kic"]: s for s in ad.slices(home, n)}
    rows = [json.loads(ln) for ln in (home / "searched.jsonl").read_text().splitlines()]
    rows = [r for r in rows if r["slice"] in stars and not r.get("missing")]
    catalogue = ad.known(home)
    near = K.neighbours([stars[r["slice"]] for r in rows], catalogue)
    # Chance is measured on the stars with nothing known on or near them, so a
    # double star's leftovers do not set the level for everyone.
    quiet = [r for r in rows if not near[r["slice"]]] or rows
    noise_t = [r["chance_transit"] for r in quiet]
    noise_s = [r["chance_single"] for r in quiet]
    # The signal to noise above which chance gives none in this many stars.
    level_t, level_s = max(noise_t), max(noise_s)
    # A glitch in the telescope shows as a lone dip in many stars at once.
    # Repeating dips are left out: short periods would fill every slot.
    busy = K.busy_slots(
        [r["single"]["times"] if r["single"]["snr"] >= S.FLOOR else [] for r in rows]
    )

    ledger: list[dict] = []
    findable: dict[str, dict] = {}
    found_again: set[str] = set()
    too_faint = 0
    for r in rows:
        kic = r["slice"]
        mine = near[kic]
        for k in mine:
            planet = k["kic"] == kic and k["kind"].startswith("planet") and k.get("period")
            dips = expected_dips(k, r["gaps"]) if planet else 0
            if dips < 3:
                continue
            # Findable: strong enough in this slice to beat chance, as a new
            # finding must. The rest are counted, not held against the search.
            if expected_snr(k, r, dips) >= level_t:
                findable[k["id"]] = k
            else:
                too_faint += 1
        cands = [dict(s, kind="transit") for s in r["transits"] if s["snr"] >= S.FLOOR]
        if r["single"]["snr"] >= S.FLOOR:
            cands.append(dict(r["single"], kind="single", period=None))
        for j, c in enumerate(cands, 1):
            noise = noise_t if c["kind"] == "transit" else noise_s
            entry = judge_one(c, r, mine, busy, noise)
            entry.update(id=f"{kic}-{c['kind'][0]}{j}", dataset=name, slice=kic)
            # Found again only if it also beats chance, as a new finding must.
            strong = chance_why(c, r, noise) is None
            if entry["fate"] == "known" and entry["match"] in findable and strong:
                found_again.add(entry["match"])
            ledger.append(entry)
    ledger += odd_ones(name, rows, near)

    for e in ledger:
        if e["fate"] == "alive":
            second_look(e, ad, home, level_t, level_s)
    for e in ledger:
        level = level_t if e["kind"] == "transit" else level_s
        e["strength"] = strength(e, level)
        e["show"] = f"uv run run.py {name} --show {e['slice']}"
    ledger.sort(key=lambda e: (ORDER.index(e["fate"]), -e["strength"], -(e.get("snr") or 0)))
    # Each star's curve, day by day, for the pictures in the app.
    for kic in {e["slice"] for e in ledger}:
        curve = ad.fetch(home, kic)
        if curve is not None:
            save_curve(home, kic, curve, 5)

    with (home / "ledger.tmp").open("w") as fh:
        for e in ledger:
            fh.write(json.dumps(e) + "\n")
    (home / "ledger.tmp").rename(home / "ledger.jsonl")

    trust = {
        "dataset": name,
        "slices": len(rows),
        "missing": len(stars) - len(rows),
        "findable": len(findable),
        "too_faint": too_faint,
        "found_again": len(found_again),
        "share": round(len(found_again) / len(findable), 3) if findable else None,
        "by_depth": by_depth(findable, found_again),
        "chance_snr": {"transit": round(level_t, 1), "single": round(level_s, 1)},
        "chance_stars": len(quiet),
        "fates": {f: sum(e["fate"] == f for e in ledger) for f in ORDER},
        "missed": sorted(set(findable) - found_again),
        "judged": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    write_json(home / "trust.json", trust)
    return trust


VERDICT = """You judge one candidate from findings, a search for what nobody
reported in public raw data. Below are the dataset's card (what is known, what
the scientists looked for and what they threw away) and the candidate as the
search code measured it. The candidate passed three tests: no fault in the
telescope, not in the catalogues on the card, stronger than chance; and it
came back three months later. "curve" is the dip, folded, in parts per million
below normal: 60 steps over three durations each side.

First look the star up by its KIC number in SIMBAD and the NASA Exoplanet
Archive (ExoFOP), and in any other catalogue that may name it.

Then answer in at most five short lines of plain text, for a reader of 14:
what it most likely is (a planet, a pair of stars, a spot on the star, a fault,
or something else), why, from the numbers and what you found, and the one
check to do next. Name each source you used. No markdown.

The card:
{card}

The candidate:
{cand}
"""


def verdicts(home: Path) -> int:
    """Claude's verdict on each candidate that came back a quarter later. It
    sees the card and the numbers from the code, never the raw data. Kept in
    verdicts.json, so a candidate is asked about once. Needs claude on PATH."""
    claude = shutil.which("claude")
    ledger = home / "ledger.jsonl"
    if not claude or not ledger.exists():
        return 0
    path = home / "verdicts.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    card = (home / "card.yaml").read_text()
    new, asked = {}, 0
    for e in map(json.loads, ledger.read_text().splitlines()):
        if e["fate"] != "seen again":
            continue
        stamp = f"{e['kind']} {e.get('period')} {e.get('t0')}"
        if old.get(e["id"], {}).get("stamp") == stamp:
            new[e["id"]] = old[e["id"]]
            continue
        cand = {k: v for k, v in e.items() if k not in ("show", "strength")}
        try:
            r = subprocess.run(
                [claude, "-p", "--no-session-persistence", "--allowedTools", "WebSearch,WebFetch"],
                input=VERDICT.format(card=card, cand=json.dumps(cand, indent=1)),
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
        except subprocess.TimeoutExpired:
            print(f"findings: claude took over 10 minutes on {e['id']}", file=sys.stderr)
            continue
        if r.returncode == 0 and r.stdout.strip():
            new[e["id"]] = {"stamp": stamp, "text": r.stdout.strip()}
            asked += 1
        else:
            why = (r.stderr.strip() or f"exit {r.returncode}, no answer").splitlines()[0]
            print(f"findings: claude gave no verdict on {e['id']}: {why}", file=sys.stderr)
    tmp = home / "verdicts.tmp"
    tmp.write_text(json.dumps(new, indent=1))
    tmp.replace(path)
    return asked


def save_curve(home: Path, kic: int, curve: dict, quarter: int) -> None:
    """One star's flattened curve, as the search saw it, for the app to draw:
    parts per million from normal, one value per 29.4 minutes, null where
    there is no point."""
    t = curve["time"]
    f = S.flatten(t, curve["flux"])
    keep = S.despike(f)
    step = float(np.median(np.diff(t)))
    idx = np.round((t - t[0]) / step).astype(int)
    ppm: list[int | None] = [None] * (int(idx[-1]) + 1)
    for i, v, k in zip(idx, f, keep, strict=True):
        if k:
            ppm[i] = round((v - 1) * 1e6)
    out = home / "curves"
    out.mkdir(exist_ok=True)
    data = {"quarter": quarter, "start": round(float(t[0]), 5), "step": round(step, 7), "ppm": ppm}
    (out / f"{kic}-q{quarter}.json").write_text(json.dumps(data, separators=(",", ":")) + "\n")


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


def judge_one(c: dict, r: dict, mine: list, busy: set, noise: list) -> dict:
    tests: dict[str, str] = {}
    e = {k: c.get(k) for k in ("kind", "period", "t0", "duration", "depth_ppm", "snr", "curve")}
    e["dips"] = len(c["times"])
    e["match"] = None
    why = K.fault(c, r["flags"], r["gaps"], busy, r.get("band", []))
    tests["fault"] = why or "passed"
    if why:
        e.update(fate="fault", why=why, tests=tests)
        return e
    k = K.known(c, mine, r["slice"])
    if k:
        where = "same star" if k["kic"] == r["slice"] else f"neighbour KIC {k['kic']}"
        tests["known"] = f"{k['id']} ({k['kind']}, {where})"
        e.update(fate="known", why=tests["known"], match=k["id"], tests=tests)
        return e
    tests["known"] = "not in the catalogues"
    why = chance_why(c, r, noise)
    tests["chance"] = why or f"stronger than all {len(noise)} upside-down curves"
    if why:
        e.update(fate="chance", why=why, tests=tests)
        return e
    e.update(fate="alive", why="", tests=tests)
    return e


def chance_why(c: dict, r: dict, noise: list) -> str | None:
    """Why chance could have made the candidate, or None: the star's own curve
    turned upside down, or any quiet star's, reaches the same signal."""
    own = r["chance_transit"] if c["kind"] == "transit" else r["chance_single"]
    if own >= c["snr"]:
        return f"this star upside down reaches {own:.1f}"
    n = K.chance(c["snr"], noise)
    if n >= 1:
        return f"{n:.0f} of {len(noise)} quiet stars upside down reach this signal"
    return None


def second_look(e: dict, ad, home: Path, level_t: float, level_s: float) -> None:
    """The same star a quarter later. A real dip comes back; a fault rarely does."""
    curve = ad.fetch(home, e["slice"], 6)
    if curve is None:
        e.update(fate="not confirmed", why="no data a quarter later")
        e["tests"]["second"] = e["why"]
        return
    save_curve(home, e["slice"], curve, 6)
    t = curve["time"]
    f = S.flatten(t, curve["flux"])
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
            lone["snr"] >= level_s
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


def odd_ones(name: str, rows: list, near: dict) -> list[dict]:
    """Stars far from all the others on one of the curve's numbers."""
    out: list[dict] = []
    if len(rows) < 30:
        # Too few stars to say what is normal.
        return out
    keys = ["scatter_ppm", "skew", "flares", "dips"]
    vals = {k: np.array([r["features"][k] for r in rows]) for k in keys}
    vals["scatter_ppm"] = np.log10(np.maximum(vals["scatter_ppm"], 1))
    for k in keys:
        v = vals[k]
        mad = 1.4826 * np.median(np.abs(v - np.median(v)))
        if mad <= 0:
            continue
        z = (v - np.median(v)) / mad
        for i in np.flatnonzero(np.abs(z) > 10):
            r = rows[i]
            mine = [m for m in near[r["slice"]] if m["kic"] == r["slice"]]
            e = {
                "id": f"{r['slice']}-o{keys.index(k) + 1}",
                "dataset": name,
                "slice": r["slice"],
                "kind": "odd",
                "period": None,
                "t0": None,
                "duration": None,
                "depth_ppm": None,
                "snr": round(float(abs(z[i])), 1),
                "curve": None,
                "dips": 0,
                "match": None,
                "tests": {"outlier": f"{k} {z[i]:+.0f} spreads from the rest"},
            }
            if mine:
                e.update(
                    fate="known", why=f"{mine[0]['id']} ({mine[0]['kind']})", match=mine[0]["id"]
                )
            else:
                e.update(fate="not confirmed", why=e["tests"]["outlier"])
            out.append(e)
    return out


def strength(e: dict, level: float) -> float:
    if e["fate"] in ("known", "fault"):
        return 0.0
    if e["kind"] == "odd":
        return round(e["snr"] / 10, 2)
    sources = 2 if e["fate"] == "seen again" else 1
    return round(e["snr"] / level * sources, 2) if level > 0 else 0.0


def by_depth(findable: dict, found: set) -> list[list]:
    """Found again, split by how deep the known dip is."""
    out = []
    for lo, hi, label in (
        (1000, 1e9, "over 1000 ppm"),
        (300, 1000, "300 to 1000 ppm"),
        (0, 300, "under 300 ppm"),
    ):
        ids = [i for i, k in findable.items() if lo <= (k.get("depth_ppm") or 0) < hi]
        out.append([label, sum(i in found for i in ids), len(ids)])
    return out


def show(name: str, ad, home: Path, kic: int) -> None:
    curve = ad.fetch(home, kic)
    if curve is None:
        print(f"{name}: no data for {kic}")
        return
    r = look(curve)
    for s in r["transits"]:
        s.pop("curve")
        print("transit", json.dumps(s))
    r["single"].pop("curve")
    print("single ", json.dumps(r["single"]))
    print("chance  transit", round(r["chance_transit"], 1), "single", round(r["chance_single"], 1))
    print("numbers", json.dumps(r["features"]))


def main() -> int:
    ap = argparse.ArgumentParser(description="The search step of findings.")
    ap.add_argument("dataset")
    ap.add_argument("--stars", type=int, default=1000, help="how many slices (default 1000)")
    ap.add_argument("--judge", action="store_true", help="only judge again")
    ap.add_argument("--show", type=int, help="search one slice again and print it")
    ap.add_argument("--verdicts", action="store_true", help="ask Claude about the survivors")
    a = ap.parse_args()
    if not (ROOT / "datasets" / a.dataset / "card.yaml").exists():
        print(f"findings: no dataset called {a.dataset}", file=sys.stderr)
        return 2
    if a.verdicts:
        # Claude's work runs at Anthropic, so this one is fine on battery.
        print(f"asked Claude about {verdicts(home_of(a.dataset))} candidates")
        return 0
    if on_battery():
        print("findings: on battery; plug in, or run it on the server", file=sys.stderr)
        return 3
    home = home_of(a.dataset)
    home.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "datasets" / a.dataset / "card.yaml", home / "card.yaml")
    ad = adapter(a.dataset)
    if a.show:
        show(a.dataset, ad, home, a.show)
        return 0
    if not a.judge:
        search_all(a.dataset, ad, home, a.stars)
    t = judge(a.dataset, ad, home, a.stars)
    share = f"{t['share']:.0%}" if t["share"] is not None else "none to find"
    print(
        f"found again {t['found_again']} of {t['findable']} known ({share}); " f"fates {t['fates']}"
    )
    if shutil.which("claude"):
        print(f"asked Claude about {verdicts(home)} candidates")
    return 0


if __name__ == "__main__":
    sys.exit(main())
