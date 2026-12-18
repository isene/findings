"""Tests on made-up curves: no network, no real data."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run
from hunt import curve as C
from hunt import kill as K
from hunt import search as S
from hunt.power import on_battery
from hunt.sky import neighbours

CADENCE = 29.4 / 60 / 24


def known(c, near, star=None):
    return next((k for k in near if C.same(c, k, star)), None)


def fault(c, flags, gaps, busy, band=()):
    return C.fault(c, {"flags": flags, "gaps": gaps, "band": band}, {"busy": busy})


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
    k = {"id": "K1", "slice": 1, "kind": "planet", "period": 4.0, "t0": 100.0, "duration": 0.1}
    same = {"period": 4.0, "t0": 140.02, "duration": 0.1, "times": [140.02]}
    half = {"period": 2.0, "t0": 142.0, "duration": 0.1, "times": [142.0]}
    double = {"period": 8.0, "t0": 104.0, "duration": 0.1, "times": [104.0]}
    other = {"period": 5.3, "t0": 101.0, "duration": 0.1, "times": [101.0]}
    second = {"period": 4.0, "t0": 102.0, "duration": 0.1, "times": [102.0]}
    lone = {"period": None, "t0": 120.0, "duration": 0.2, "times": [120.0]}
    assert known(same, [k]) is k
    assert known(half, [k]) is k
    assert known(double, [k]) is k
    assert known(other, [k]) is None
    assert known(second, [k]) is k
    assert known(lone, [k]) is k


def test_a_second_eclipse_anywhere_matches_only_on_the_same_star():
    """A pair of stars on an oval orbit has its second eclipse off the half
    way point. On the same star the period is enough; a neighbour needs the phase."""
    eb = {"id": "EB 1", "slice": 1, "kind": "double star", "period": 4.0, "t0": 100.0}
    off = {"period": 4.0, "t0": 101.3, "duration": 0.1, "times": [101.3]}
    assert known(off, [eb], star=1) is eb
    assert known(off, [eb], star=2) is None


def test_fault_kills_flagged_edge_and_crowded_dips():
    gaps = [[-1e9, 500.0], [530.0, 532.0], [590.0, 1e9]]
    c = {"times": [510.0, 520.0], "duration": 0.1}
    assert fault(c, [510.1, 520.2], gaps, set()) is not None
    assert fault({"times": [530.3 - 0.4], "duration": 0.1}, [], gaps, set()) is not None
    assert fault({"times": [532.2], "duration": 0.1}, [], gaps, set()) is not None
    busy = C.busy_slots([[515.0]] * 5 + [[560.0]])
    assert fault({"times": [515.1], "duration": 0.1}, [], gaps, busy) is not None
    assert fault({"times": [560.0, 570.0], "duration": 0.1}, [], gaps, busy) is None


def test_chance_counts_upside_down_curves():
    assert K.chance(10.0, [5, 6, 11, 12]) == 2
    assert K.chance(20.0, [5, 6, 11, 12]) == 0


def test_neighbours_within_two_arcminutes():
    stars = [{"id": 1, "ra": 290.0, "dec": 44.0}]
    cat = [
        {"id": "a", "slice": 1, "ra": 290.0, "dec": 44.0},
        {"id": "b", "slice": 2, "ra": 290.0, "dec": 44.02},
        {"id": "c", "slice": 3, "ra": 290.0, "dec": 44.2},
    ]
    assert [k["id"] for k in neighbours(stars, cat)[1]] == ["a", "b"]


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
    assert C.expected_dips(k, gp) == 8


def test_judge_finds_the_known_planet_again(tmp_path):
    """A whole run on three made-up stars: one known planet, one quiet star,
    one star with an unknown planet, through a fake adapter."""

    class Fake:
        KIND, WORD, NAME = "curve", "star", "KIC {}"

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
            return [{"id": k, "ra": None, "dec": None} for k in (1, 2, 3, 4)][:n]

        def known(self, home):
            return [
                {
                    "id": "K1.01",
                    "slice": 1,
                    "kind": "planet",
                    "period": 3.7,
                    "t0": 501.2,
                    "duration": 0.12,
                    "depth_ppm": 3000.0,
                    "ra": None,
                    "dec": None,
                }
            ]

        def related(self, stars, cat):
            return neighbours(stars, cat)

        def fetch(self, home, kic, again=False):
            return self.curves[(kic, 6 if again else 5)]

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
    one = json.loads((tmp_path / "series" / "1-1.json").read_text())
    assert min(v for v in one["y"] if v is not None) < -2000
    assert (tmp_path / "series" / "3-2.json").exists()
    # The new planet gets three pictures: the quarter, the quarter after, the fold.
    assert [len(e["panels"]) for e in ledger if e["slice"] == 3 and e["kind"] == "transit"] == [3]
    assert ledger[0]["where"] == "KIC 3"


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
    assert fault(c, [], gaps, set(), band=[510.01, 520.02, 530.0]) is not None
    assert fault(c, [], gaps, set(), band=[510.2, 520.3, 545.0]) is None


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
    assert run.verdicts(home, types.SimpleNamespace()) == 1
    assert run.verdicts(home, types.SimpleNamespace()) == 0
    v = json.loads((home / "verdicts.json").read_text())
    assert v["1-t1"]["text"] == "A pair of stars." and "2-t1" not in v


def test_a_curve_with_no_spread_finds_nothing():
    """More than half the points the same value: no spread, no signal, no warning."""
    t, f = curve()
    f[: len(f) * 2 // 3] = 1.0
    assert S.single(t, f)["snr"] == 0.0


def test_the_core_runs_any_kind_of_data(tmp_path, monkeypatch):
    """A made-up kind: each slice is a town's daily counts, and a finding is one
    day far above the rest. Nothing in run.py or kill.py may assume curves."""
    kind = types.ModuleType("hunt.spike")
    kind.KINDS = {"spike": "one day far above the rest"}
    kind.NOISE, kind.NOISE_ALL = "turned around", "turned-around counts"
    kind.GROUPS_BY, kind.GROUPS = "size", ["all"]

    def look(data):
        v = np.array(data["counts"], float)
        z = (v - v.mean()) / v.std()
        i = int(z.argmax())
        return {"best": {"day": i, "snr": float(z[i])}, "low": float(-z.min()), "mean": v.mean()}

    def second_look(e, ad, home, levels, mates):
        e.update(fate="seen again", why="in the other register too")
        e["tests"]["second"] = e["why"]

    kind.look = look
    kind.candidates = lambda r: [dict(r["best"], kind="spike")] if r["best"]["snr"] >= 4 else []
    kind.noise = lambda r: {"spike": r["low"]}
    kind.features = lambda r: {"mean": r["mean"]}
    kind.prepare = lambda rows: {}
    kind.fault = lambda c, r, ctx: None
    kind.same = lambda c, k, sid: k["slice"] == sid and k["day"] == c["day"]
    kind.expected = lambda k, r, sid: ("spike", 99.0) if k["slice"] == sid else None
    kind.group = lambda k: "all"
    kind.entry = lambda c: {"kind": c["kind"], "snr": c["snr"], "day": c["day"]}
    kind.second_look = second_look
    kind.describe = lambda e, ad: e.update(label=f"day {e.get('day')}", numbers=[])
    kind.pictures = lambda home, ad, sid, entries: None
    monkeypatch.setitem(sys.modules, "hunt.spike", kind)

    class Towns:
        KIND, WORD, NAME = "spike", "town", "town {}"

        def slices(self, home, n):
            return [{"id": i} for i in range(1, 6)][:n]

        def fetch(self, home, sid, again=False):
            v = np.random.default_rng(sid).normal(100, 3, 60)
            v[{1: 10, 2: 20}.get(sid, 0)] += 60 if sid in (1, 2) else 0
            return {"counts": v.tolist()}

        def known(self, home):
            return [{"id": "outbreak 1", "slice": 1, "kind": "outbreak", "day": 10}]

        def related(self, slices, cat):
            return {s["id"]: [k for k in cat if k["slice"] == s["id"]] for s in slices}

    ad = Towns()
    run.search_all("towns", ad, tmp_path, 5)
    trust = run.judge("towns", ad, tmp_path, 5)
    assert trust["found_again"] == 1 and trust["findable"] == 1
    ledger = [json.loads(ln) for ln in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    fates = {e["slice"]: e["fate"] for e in ledger}
    assert fates == {1: "known", 2: "seen again"}
    assert ledger[0]["where"] == "town 2" and ledger[0]["label"] == "day 20"


def test_lone_dips_over_years(tmp_path):
    """Two quarters joined: a short-period planet is masked, a known planet on a
    long orbit is found again, and two like dips on an unknown star are a pair."""
    from hunt import lone as L

    def star(seed, planets):
        parts = []
        for q, start in ((1, 500.0), (2, 600.0)):
            t, f = curve(seed=seed + q)
            t = t - 500.0 + start
            for p in planets:
                f = dip(t, f, *p, 3000e-6)
            parts.append((q, t, f))
        return {
            "label": "Quarters 1 to 2",
            "time": np.concatenate([t for _, t, _ in parts]),
            "flux": np.concatenate([f for _, _, f in parts]),
            "flags": [],
            "band": [],
            "quarters": [[q, float(t[0]), float(t[-1])] for q, t, _ in parts],
        }

    stars = {
        1: star(20, [(3.7, 501.2, 0.12), (100.0, 540.0, 0.16)]),
        2: star(30, []),
        3: star(40, [(None, 530.0, 0.16), (None, 650.0, 0.16)]),
        4: star(50, [(None, 530.0, 0.16), (None, 650.0, 0.16)]) | {"flags": [650.0]},
    }

    class Years:
        KIND, WORD, NAME = "lone", "star", "KIC {}"

        def slices(self, home, n=1000):
            return [{"id": k, "ra": None, "dec": None} for k in (1, 2, 3, 4)][:n]

        def known(self, home):
            k = {"slice": 1, "kind": "planet", "depth_ppm": 3000.0, "ra": None, "dec": None}
            return [
                k | {"id": "K1.01", "period": 3.7, "t0": 501.2, "duration": 0.12},
                k | {"id": "K1.02", "period": 100.0, "t0": 540.0, "duration": 0.16},
            ]

        def related(self, stars, cat):
            return neighbours(stars, cat)

        def fetch(self, home, kic, again=False):
            return None if again else stars[kic]

    row = L.look(stars[1])
    assert [round(r["period"], 1) for r in row["repeating"]] == [3.7, 3.7]
    assert sorted(round(d["t0"]) for d in L.candidates(row)) == [540, 640]
    ad = Years()
    run.search_all("years", ad, tmp_path, 4)
    trust = run.judge("years", ad, tmp_path, 4)
    assert trust["findable"] == 1 and trust["found_again"] == 1
    ledger = [json.loads(ln) for ln in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    pair = [e for e in ledger if e["slice"] == 3]
    assert [e["fate"] for e in pair] == ["seen again", "seen again"]
    assert sorted(round(e["partner"]) for e in pair) == [530, 650]
    # A partner the search threw out as a fault does not count.
    four = {round(e["t0"]): e["fate"] for e in ledger if e["slice"] == 4}
    assert four == {530: "not confirmed", 650: "fault"}
    assert len(pair[0]["panels"]) == 3 and pair[0]["panels"][1]["fold"]["half"] == 5.0


def test_a_lone_dip_half_way_is_a_second_eclipse():
    """A pair of stars dims half way between its eclipses too; a planet does not."""
    from hunt import curve as C

    c = {"period": None, "duration": 0.1, "times": [105.0]}
    pair = {"kind": "double star", "period": 10.0, "t0": 0.0, "duration": 0.1}
    assert C.same_signal(c, pair)
    assert not C.same_signal(c, pair | {"kind": "planet"})
    # On an oval orbit the second eclipse comes anywhere, so on the pair's own
    # star a lone dip at any time is the pair's.
    later = {"period": None, "duration": 0.1, "times": [102.0]}
    assert not C.same_signal(later, pair)
    assert C.same_signal(later, pair, any_phase=True)
    assert not C.same_signal(later, pair | {"kind": "planet"}, any_phase=True)


def test_a_slope_after_a_gap_is_no_dip():
    """Light that is still rising after a gap looks like a dip, but its left side
    is lower than the dip itself."""
    from hunt import lone as L

    row, ctx = {"flags": [], "gaps": [], "band": []}, {"busy": set()}
    c = {"times": [700.0], "duration": 0.16, "depth_ppm": 3000.0}
    flat = [0.0] * 25 + [3000.0] * 10 + [0.0] * 25
    assert L.fault(c | {"curve": flat}, row, ctx) is None
    slope = [5000.0] * 25 + [3000.0] * 10 + [0.0] * 25
    assert "slope" in L.fault(c | {"curve": slope}, row, ctx)
    edge = [None] * 25 + [3000.0] * 10 + [0.0] * 25
    assert "too little data" in L.fault(c | {"curve": edge}, row, ctx)


def test_the_answer_on_papers_is_read_from_the_first_line():
    assert run.parse("KNOWN 2011ApJ...729...27B\nKepler-10 b.") == (
        "KNOWN 2011ApJ...729...27B",
        "Kepler-10 b.",
    )
    assert run.parse("**NEW**\nA dip nobody wrote about.")[0] == "NEW"
    assert run.parse("Most likely a planet.\nNEW")[0] is None
    assert run.parse("KNOWN\nno paper named")[0] is None


def test_the_paper_list_sends_few_abstracts():
    papers = [
        {"ref": f"r{i}", "year": 2020, "title": "t", "objects": 3, "abstract": "a"}
        for i in range(run.ABSTRACTS + 5)
    ]
    text = run.listing(papers)
    assert text.count("\n    a") == run.ABSTRACTS
    assert "r34" in text
    assert "could not be fetched" in run.listing(None)


def answer_json(paper):
    """What claude --output-format json prints with a schema."""
    return json.dumps({"result": "", "structured_output": {"paper": paper, "text": "a planet"}})


def test_the_answer_comes_from_the_two_fields():
    out = json.dumps({"structured_output": {"paper": "NEW", "text": "NEW\nA giant star."}})
    assert run.answer(out) == ("NEW", "A giant star.")
    assert run.answer(json.dumps({"result": "KNOWN 2020X\nA planet."}))[0] == "KNOWN 2020X"
    assert run.answer(json.dumps({"result": ""})) == (None, "")
    assert run.answer("A pair of stars.") == (None, "A pair of stars.")


def fake_claude(tmp_path, monkeypatch, body):
    """A claude on PATH that answers from what the prompt holds."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    script = bin_ / "claude"
    script.write_text(f"#!/bin/sh\nprompt=$(cat)\n{body}\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")


def test_a_paper_that_reports_the_candidate_makes_it_known(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "echo '" + answer_json("KNOWN 2019AJ....157..218X") + "'")
    (tmp_path / "card.yaml").write_text("name: test\n")
    alive = {"id": "7-t1", "kind": "transit", "period": 3.5, "t0": 130.0, "slice": 7}
    alive.update(fate="seen again", why="again", strength=2.0, tests={"second": "again"})
    dead = {"id": "8-t1", "kind": "transit", "period": 2.0, "t0": 131.0, "slice": 8}
    dead.update(fate="chance", why="weak", strength=0.0, tests={})
    run.write_ledger(tmp_path, [alive, dead])
    run.write_json(tmp_path / "trust.json", {"fates": {"seen again": 1}})
    asked = []
    ad = types.SimpleNamespace(papers=lambda home, sid: asked.append(sid) or [])

    assert run.verdicts(tmp_path, ad) == 1
    assert asked == [7]
    ledger = [json.loads(ln) for ln in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    e = next(e for e in ledger if e["id"] == "7-t1")
    assert e["fate"] == "known" and e["why"] == "in a paper: 2019AJ....157..218X"
    assert e["tests"]["papers"] == "reported in 2019AJ....157..218X"
    assert json.loads((tmp_path / "trust.json").read_text())["fates"]["known"] == 1
    # Asked once: a second run keeps the answer and the fate.
    assert run.verdicts(tmp_path, ad) == 0
    assert "2019AJ" in (tmp_path / "ledger.jsonl").read_text()
    # A judge from scratch puts the paper's fate back from verdicts.json.
    again = dict(alive, tests={"second": "again"})
    run.apply_papers([again], run.read_json(tmp_path / "verdicts.json"))
    assert again["fate"] == "known"
    # A new search that moves the candidate asks again.
    moved = dict(alive, t0=140.0, tests={})
    run.apply_papers([moved], run.read_json(tmp_path / "verdicts.json"))
    assert moved["fate"] == "seen again"


def test_the_paper_check_is_tested_on_known_and_made_up_dips(tmp_path, monkeypatch):
    # This stand-in knows every real planet here has a 10-day period.
    fake_claude(
        tmp_path,
        monkeypatch,
        f"case \"$prompt\" in *'\"period\": 10.0,'*) echo '{answer_json('KNOWN 2014ApJ.1')}';; "
        f"*) echo '{answer_json('NEW')}';; esac",
    )
    (tmp_path / "card.yaml").write_text("name: test\n")
    planets = [
        {"id": f"K{i}", "slice": i, "kind": "planet", "period": 10.0, "t0": 135.0}
        for i in range(10)
    ]
    planets.append({"id": "EB 1", "slice": 99, "kind": "double star", "period": 1.0, "t0": 0})
    ad = types.SimpleNamespace(
        KIND="curve", NAME="KIC {}", known=lambda home: planets, papers=lambda home, sid: []
    )
    assert run.lookalike(tmp_path, ad, 3) == {"known": [3, 3], "made_up": [3, 3]}
    done = run.read_json(tmp_path / "lookalike.json")
    assert len(done) == 6 and not any(k.startswith("99 ") for k in done)
    assert run.lookalike_score(done) == {"known": [3, 3], "made_up": [3, 3]}


def test_an_answer_made_without_the_paper_list_is_redone_once_it_is_here():
    old = {"stamp": "s", "paper": "NEW", "papers": None}
    assert run.fresh(old, "s", None)
    assert not run.fresh(old, "s", [])
    assert run.fresh(dict(old, papers=4), "s", [])
    assert not run.fresh(dict(old, papers=4), "t", [])
    # A verdict from before the paper check is asked again.
    assert not run.fresh({"stamp": "s", "text": "a planet"}, "s", None)
