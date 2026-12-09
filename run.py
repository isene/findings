#!/usr/bin/env python3
"""The search step of findings.

    uv run run.py <dataset> [--slices N]  search, then judge and write the ledger
    uv run run.py <dataset> --judge       judge again from what was searched
    uv run run.py <dataset> --show ID     search one slice again and print it
    uv run run.py <dataset> --verdicts    ask Claude about the candidates seen again

One slice at a time; a stopped run goes on where it stopped. Results go to
~/.findings/<dataset>/ (or $FINDINGS_HOME). It refuses to run on a laptop's
battery.

This file is the same for every dataset. A dataset brings an adapter (where
its data and its known findings are), and the adapter names its kind: the
module in hunt/ that knows how to search that shape of data (DESIGN.md).
"""

from __future__ import annotations

import argparse
import importlib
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


def kind_of(ad):
    """The search module for the adapter's shape of data, such as hunt/curve.py."""
    return importlib.import_module(f"hunt.{ad.KIND}")


def write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.rename(path)


def search_all(name: str, ad, home: Path, n: int) -> None:
    kind = kind_of(ad)
    slices = ad.slices(home, n)
    out = home / "searched.jsonl"
    done = set()
    if out.exists():
        done = {json.loads(ln)["slice"] for ln in out.read_text().splitlines()}
    todo = [s for s in slices if s["id"] not in done]
    began = time.time()
    with out.open("a") as fh:
        for i, s in enumerate(todo, 1):
            data = ad.fetch(home, s["id"])
            row = {"slice": s["id"]}
            row.update(kind.look(data) if data else {"missing": True})
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            if i % 25 == 0 or i == len(todo):
                each = (time.time() - began) / i
                end = datetime.fromtimestamp(time.time() + each * (len(todo) - i))
                print(
                    f"{len(done) + i}/{len(slices)} slices, {each:.1f} s each, "
                    f"done about {end:%H:%M}",
                    flush=True,
                )
                write_json(
                    home / "run.json",
                    {
                        "done": len(done) + i,
                        "of": len(slices),
                        "updated": datetime.now(UTC).isoformat(timespec="seconds"),
                    },
                )


def judge(name: str, ad, home: Path, n: int) -> dict:
    """Kill what can be killed, look again at the rest, write the ledger."""
    kind = kind_of(ad)
    slices = {s["id"]: s for s in ad.slices(home, n)}
    rows = [json.loads(ln) for ln in (home / "searched.jsonl").read_text().splitlines()]
    rows = [r for r in rows if r["slice"] in slices and not r.get("missing")]
    related = ad.related([slices[r["slice"]] for r in rows], ad.known(home))
    # Chance is measured on the slices with nothing known on or near them, so
    # a known finding's leftovers do not set the level for everyone.
    quiet = [r for r in rows if not related[r["slice"]]] or rows
    noise = {k: [kind.noise(r)[k] for r in quiet] for k in kind.KINDS}
    # The signal above which chance gives none in this many slices.
    levels = {k: max(v) for k, v in noise.items()}
    ctx = kind.prepare(rows)

    ledger: list[dict] = []
    findable: dict[str, dict] = {}
    found_again: set[str] = set()
    too_faint = 0
    for r in rows:
        sid = r["slice"]
        mine = related[sid]
        for k in mine:
            # Findable: strong enough in this slice to beat chance, as a new
            # finding must. The rest are counted, not held against the search.
            ex = kind.expected(k, r, sid)
            if ex is None:
                continue
            if ex[1] >= levels[ex[0]]:
                findable[k["id"]] = k
            else:
                too_faint += 1
        for j, c in enumerate(kind.candidates(r), 1):
            e = K.judge_one(c, r, mine, noise[c["kind"]], kind, ad, ctx)
            e.update(id=f"{sid}-{c['kind'][0]}{j}", dataset=name, slice=sid)
            # Found again only if it also beats chance, as a new finding must.
            own = kind.noise(r)[c["kind"]]
            strong = K.chance_why(c, own, noise[c["kind"]], kind, ad.WORD) is None
            if e["fate"] == "known" and e["match"] in findable and strong:
                found_again.add(e["match"])
            ledger.append(e)
    ledger += odd_ones(name, rows, related, kind)

    by_slice: dict = {}
    for e in ledger:
        by_slice.setdefault(e["slice"], []).append(e)
    for e in ledger:
        if e["fate"] == "alive":
            kind.second_look(e, ad, home, levels, by_slice[e["slice"]])
    for e in ledger:
        e["strength"] = strength(e, levels.get(e["kind"], 0.0))
        e["show"] = f"uv run run.py {name} --show {e['slice']}"
        e["where"] = ad.NAME.format(e["slice"])
        kind.describe(e, ad)
    ledger.sort(key=lambda e: (ORDER.index(e["fate"]), -e["strength"], -(e.get("snr") or 0)))
    # Each slice's data, for the pictures in the app.
    for sid, entries in by_slice.items():
        kind.pictures(home, ad, sid, entries)

    with (home / "ledger.tmp").open("w") as fh:
        for e in ledger:
            fh.write(json.dumps(e) + "\n")
    (home / "ledger.tmp").rename(home / "ledger.jsonl")

    groups = []
    for g in kind.GROUPS:
        ids = [i for i, k in findable.items() if kind.group(k) == g]
        groups.append([g, sum(i in found_again for i in ids), len(ids)])
    trust = {
        "dataset": name,
        "slices": len(rows),
        "word": ad.WORD,
        "missing": len(slices) - len(rows),
        "findable": len(findable),
        "too_faint": too_faint,
        "found_again": len(found_again),
        "share": round(len(found_again) / len(findable), 3) if findable else None,
        "groups": groups,
        "groups_by": kind.GROUPS_BY,
        "chance": {k: round(v, 1) for k, v in levels.items()},
        "chance_names": kind.KINDS,
        "chance_from": kind.NOISE_ALL,
        "quiet": len(quiet),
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
instrument, not among the known findings on the card, stronger than chance;
and it showed again in a second look.

First do what the card's "verdict" notes say: they tell where to look the
candidate up and what it could be.

Then answer in at most five short lines of plain text, for a reader of 14:
what it most likely is, why, from the numbers and what you found, and the one
check to do next. Name each source you used. No markdown.

The card:
{card}

The candidate:
{cand}
"""


def verdicts(home: Path) -> int:
    """Claude's verdict on each candidate seen again. It sees the card and the
    numbers from the code, never the raw data. Kept in verdicts.json, so a
    candidate is asked about once. Needs claude on PATH."""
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
        skip = ("show", "strength", "label", "numbers", "sketch", "panels")
        cand = {k: v for k, v in e.items() if k not in skip}
        try:
            r = subprocess.run(
                # Only the web: with Bash it sometimes left a task running and
                # ended its turn with no answer.
                [claude, "-p", "--no-session-persistence"]
                + ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"],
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


def odd_ones(name: str, rows: list, related: dict, kind) -> list[dict]:
    """Slices far from all the others on one of their numbers."""
    out: list[dict] = []
    if len(rows) < 30:
        # Too few slices to say what is normal.
        return out
    feats = [kind.features(r) for r in rows]
    keys = list(feats[0])
    for n, k in enumerate(keys, 1):
        v = np.array([f[k] for f in feats])
        mad = 1.4826 * np.median(np.abs(v - np.median(v)))
        if mad <= 0:
            continue
        z = (v - np.median(v)) / mad
        for i in np.flatnonzero(np.abs(z) > 10):
            sid = rows[i]["slice"]
            mine = [m for m in related[sid] if m["slice"] == sid]
            e = {
                "id": f"{sid}-o{n}",
                "dataset": name,
                "slice": sid,
                "kind": "odd",
                "snr": round(float(abs(z[i])), 1),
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


def show(name: str, ad, home: Path, sid) -> None:
    kind = kind_of(ad)
    data = ad.fetch(home, sid)
    if data is None:
        print(f"{name}: no data for {sid}")
        return
    r = kind.look(data)
    for c in kind.candidates(r):
        print(c["kind"], json.dumps({k: v for k, v in c.items() if k != "curve"}))
    print("chance ", json.dumps({k: round(v, 1) for k, v in kind.noise(r).items()}))
    print("numbers", json.dumps(kind.features(r)))


def main() -> int:
    ap = argparse.ArgumentParser(description="The search step of findings.")
    ap.add_argument("dataset")
    ap.add_argument("--slices", type=int, default=1000, help="how many slices (default 1000)")
    ap.add_argument("--judge", action="store_true", help="only judge again")
    ap.add_argument("--show", help="search one slice again and print it")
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
        show(a.dataset, ad, home, int(a.show) if a.show.isdigit() else a.show)
        return 0
    if not a.judge:
        search_all(a.dataset, ad, home, a.slices)
    t = judge(a.dataset, ad, home, a.slices)
    share = f"{t['share']:.0%}" if t["share"] is not None else "none to find"
    print(f"found again {t['found_again']} of {t['findable']} known ({share}); fates {t['fates']}")
    if shutil.which("claude"):
        print(f"asked Claude about {verdicts(home)} candidates")
    return 0


if __name__ == "__main__":
    sys.exit(main())
