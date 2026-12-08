"""Tests on made-up curves: no network, no real data."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run
from hunt import kill as K
from hunt import search as S
from hunt.power import on_battery

CADENCE = 29.4 / 60 / 24


def curve(seed: int = 0, noise: float = 300e-6, days: float = 90.0):
    rnd = np.random.default_rng(seed)
    t = np.arange(0, days, CADENCE) + 500.0
    return t, 1 + rnd.normal(0, noise, len(t))


def dip(t, f, period, t0, duration, depth):
    ph = (t - t0 + 0.5 * period) % period - 0.5 * period if period else t - t0
    f = f.copy()
    f[np.abs(ph) < duration / 2] -= depth
    return f


def test_finds_a_planet_and_a_second_one():
    t, f = curve()
    f = dip(t, f, 3.7, 501.2, 0.12, 1500e-6)
    f = dip(t, f, 11.3, 505.0, 0.2, 800e-6)
    found = S.transits(t, S.flatten(t, f))
    assert abs(found[0]["period"] - 3.7) < 0.01
    assert abs(found[1]["period"] - 11.3) < 0.05
    assert found[0]["snr"] > 20


def test_quiet_star_finds_nothing_strong():
    t, f = curve(seed=3)
    r = S.search(t, S.flatten(t, f))
    assert r["transits"][0]["snr"] < 9
    assert r["chance_transit"] < 9


def test_finds_a_lone_dip():
    t, f = curve(seed=1)
    f = dip(t, f, None, 540.0, 0.3, 2000e-6)
    lone = S.single(t, S.flatten(t, f))
    assert abs(lone["t0"] - 540.0) < 0.1
    assert lone["snr"] > 15


def test_period_grid_covers_long_periods_finely():
    g = S.periods(90.0)
    ratio = g[1:] / g[:-1] - 1
    # A transit drifts at most half the shortest duration across 90 days.
    assert np.all(ratio * 90 <= S.DURATIONS[0] / 2 + 1e-9)
    assert g[0] == 0.5 and g[-1] <= 30.0


def test_known_matches_harmonics_and_second_eclipse():
    k = {"id": "K1", "kic": 1, "kind": "planet", "period": 4.0, "t0": 100.0, "duration": 0.1}
    same = {"period": 4.0, "t0": 140.02, "duration": 0.1, "times": [140.02]}
    half = {"period": 2.0, "t0": 142.0, "duration": 0.1, "times": [142.0]}
    double = {"period": 8.0, "t0": 104.0, "duration": 0.1, "times": [104.0]}
    other = {"period": 5.3, "t0": 101.0, "duration": 0.1, "times": [101.0]}
    second = {"period": 4.0, "t0": 102.0, "duration": 0.1, "times": [102.0]}
    lone = {"period": None, "t0": 120.0, "duration": 0.2, "times": [120.0]}
    assert K.known(same, [k]) is k
    assert K.known(half, [k]) is k
    assert K.known(double, [k]) is k
    assert K.known(other, [k]) is None
    assert K.known(second, [k]) is k
    assert K.known(lone, [k]) is k


def test_a_second_eclipse_anywhere_matches_only_on_the_same_star():
    """A pair of stars on an oval orbit has its second eclipse off the half
    way point. On the same star the period is enough; a neighbour needs the phase."""
    eb = {"id": "EB 1", "kic": 1, "kind": "double star", "period": 4.0, "t0": 100.0}
    off = {"period": 4.0, "t0": 101.3, "duration": 0.1, "times": [101.3]}
    assert K.known(off, [eb], star=1) is eb
    assert K.known(off, [eb], star=2) is None


def test_fault_kills_flagged_edge_and_crowded_dips():
    gaps = [[-1e9, 500.0], [530.0, 532.0], [590.0, 1e9]]
    c = {"times": [510.0, 520.0], "duration": 0.1}
    assert K.fault(c, [510.1, 520.2], gaps, set()) is not None
    assert K.fault({"times": [530.3 - 0.4], "duration": 0.1}, [], gaps, set()) is not None
    assert K.fault({"times": [532.2], "duration": 0.1}, [], gaps, set()) is not None
    busy = K.busy_slots([[515.0]] * 5 + [[560.0]])
    assert K.fault({"times": [515.1], "duration": 0.1}, [], gaps, busy) is not None
    assert K.fault({"times": [560.0, 570.0], "duration": 0.1}, [], gaps, busy) is None


def test_chance_counts_upside_down_curves():
    assert K.chance(10.0, [5, 6, 11, 12]) == 2
    assert K.chance(20.0, [5, 6, 11, 12]) == 0


def test_neighbours_within_two_arcminutes():
    stars = [{"kic": 1, "ra": 290.0, "dec": 44.0}]
    cat = [
        {"id": "a", "kic": 1, "ra": 290.0, "dec": 44.0},
        {"id": "b", "kic": 2, "ra": 290.0, "dec": 44.02},
        {"id": "c", "kic": 3, "ra": 290.0, "dec": 44.2},
    ]
    assert [k["id"] for k in K.neighbours(stars, cat)[1]] == ["a", "b"]


def test_battery_gate(tmp_path):
    def supply(name, kind, online=None):
        d = tmp_path / name
        d.mkdir()
        (d / "type").write_text(kind + "\n")
        if online is not None:
            (d / "online").write_text(online + "\n")

    supply("BAT0", "Battery")
    supply("AC", "Mains", "0")
    assert on_battery(tmp_path)
    (tmp_path / "AC" / "online").write_text("1\n")
    assert not on_battery(tmp_path)
    assert not on_battery(tmp_path / "missing")


def test_expected_dips_skips_gaps():
    k = {"period": 10.0, "t0": 505.0}
    gp = [[-1e9, 500.0], [520.0, 530.0], [590.0, 1e9]]
    # Dips at 505, 515, ... 585; the one at 525 falls in the gap.
    assert run.expected_dips(k, gp) == 8


def test_judge_finds_the_known_planet_again(tmp_path):
    """A whole run on three made-up stars: one known planet, one quiet star,
    one star with an unknown planet, through a fake adapter."""

    class Fake:
        def __init__(self):
            self.curves = {}
            planets = {1: (3.7, 501.2, 0.12), 3: (5.1, 502.0, 0.15)}
            for kic, seed in ((1, 10), (2, 11), (3, 12)):
                for q, shift in ((5, 0.0), (6, 92.0)):
                    t, f = curve(seed=seed + q)
                    t = t + shift
                    if kic in planets:
                        f = dip(t, f, *planets[kic], 3000e-6)
                    self.curves[(kic, q)] = {"time": t, "flux": f, "flags": []}

        def slices(self, home, n=1000):
            return [{"kic": k, "ra": None, "dec": None} for k in (1, 2, 3)][:n]

        def known(self, home):
            return [
                {
                    "id": "K1.01",
                    "kic": 1,
                    "kind": "planet",
                    "period": 3.7,
                    "t0": 501.2,
                    "duration": 0.12,
                    "depth_ppm": 3000.0,
                    "ra": None,
                    "dec": None,
                }
            ]

        def fetch(self, home, kic, quarter=5):
            return self.curves[(kic, quarter)]

    ad = Fake()
    run.search_all("fake", ad, tmp_path, 3)
    trust = run.judge("fake", ad, tmp_path, 3)
    assert trust["findable"] == 1 and trust["found_again"] == 1
    ledger = [json.loads(ln) for ln in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    fates = {(e["slice"], e["kind"]): e["fate"] for e in ledger}
    assert fates[(1, "transit")] == "known"
    assert fates[(3, "transit")] == "seen again"
    assert ledger[0]["slice"] == 3
    # The curves the app draws: every star with a candidate, and the second look.
    q5 = json.loads((tmp_path / "curves" / "1-q5.json").read_text())
    assert q5["quarter"] == 5 and min(v for v in q5["ppm"] if v is not None) < -2000
    assert (tmp_path / "curves" / "3-q6.json").exists()


def test_deep_planet_does_not_make_its_star_look_noisy():
    """The upside-down test once ran on the whole curve, so a 1% planet gave
    its star a chance level of 300 and would have killed every candidate."""
    t, f = curve(seed=5)
    f = dip(t, f, 2.47, 500.5, 0.08, 0.011)
    r = S.search(t, S.flatten(t, f))
    assert r["transits"][0]["snr"] > 100
    assert r["chance_transit"] < 10


def test_lone_spikes_go_and_dips_stay():
    _, f = curve(seed=6)
    f[100] += 0.01
    f[200] -= 0.01
    f[300:303] -= 0.01
    keep = S.despike(f)
    assert not keep[100] and not keep[200]
    assert keep[300:303].all()


def test_a_curve_that_is_all_dip_does_not_crash():
    """A close double star with a 0.5 day period: the found signal covers
    every point, so nothing is left for the lone-dip search."""
    t, f = curve(seed=7)
    f = dip(t, f, 0.5, 500.1, 0.25, 0.01)
    r = S.search(t, S.flatten(t, f))
    assert r["single"]["snr"] == 0.0
    assert S.transits(t[:0], f[:0]) == []


def test_rolling_band_kills_only_dips_that_sit_on_it():
    gaps = [[-1e9, 500.0], [590.0, 1e9]]
    c = {"times": [510.0, 520.0, 530.0], "duration": 0.1}
    assert K.fault(c, [], gaps, set(), band=[510.01, 520.02, 530.0]) is not None
    assert K.fault(c, [], gaps, set(), band=[510.2, 520.3, 545.0]) is None


def test_a_short_flare_does_not_look_like_chance():
    """A two-point flare, turned upside down, once gave a quiet star a chance
    level of 88 and would have hidden every lone dip below it."""
    t, f = curve(seed=8)
    f[2000:2002] += 0.01
    r = S.search(t, S.flatten(t, f))
    assert r["chance_single"] < 10
    assert r["chance_transit"] < 10


def test_a_wobbling_star_does_not_make_strong_dips():
    """Plain noise has a red-noise factor near 1. A star that wobbles over
    hours gets a bigger one, so its wobbles do not count as strong dips."""
    t, f = curve(seed=3)
    s = S.scatter(f)
    assert S.red(t, f, 0.1, s) < 1.2
    wobble = f + 600e-6 * np.sin(2 * np.pi * t / 0.7)
    flat = S.flatten(t, wobble)
    assert S.red(t, flat, 0.1, S.scatter(flat)) > 2
    assert S.single(t, flat)["snr"] < S.FLOOR * 2


def test_claude_is_asked_once_about_each_candidate_seen_again(tmp_path, monkeypatch):
    """A stand-in claude answers; the second run asks nothing new."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "claude"
    fake.write_text("#!/bin/sh\ncat > /dev/null\necho 'A pair of stars.'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    home = tmp_path / "kepler"
    home.mkdir()
    (home / "card.yaml").write_text("title: test\n")
    rows = [
        {"id": "1-t1", "kind": "transit", "period": 3.0, "t0": 1.0, "fate": "seen again"},
        {"id": "2-t1", "kind": "transit", "period": 4.0, "t0": 1.0, "fate": "chance"},
    ]
    (home / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    assert run.verdicts(home) == 1
    assert run.verdicts(home) == 0
    v = json.loads((home / "verdicts.json").read_text())
    assert v["1-t1"]["text"] == "A pair of stars." and "2-t1" not in v


def test_a_curve_with_no_spread_finds_nothing():
    """More than half the points the same value: no spread, no signal, no warning."""
    t, f = curve()
    f[: len(f) * 2 // 3] = 1.0
    assert S.single(t, f)["snr"] == 0.0
