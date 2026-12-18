#!/usr/bin/env python3
"""The search step of findings.

    uv run run.py <dataset> [--slices N]  search, then judge and write the ledger
    uv run run.py <dataset> --judge       judge again from what was searched
    uv run run.py <dataset> --show ID     search one slice again and print it
    uv run run.py <dataset> --verdicts    ask Claude about the candidates seen again
    uv run run.py <dataset> --lookalike N test the paper check on N known and N made-up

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
import random
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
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


def read_json(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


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
    apply_papers(ledger, read_json(home / "verdicts.json"))
    for e in ledger:
        e["strength"] = strength(e, levels.get(e["kind"], 0.0))
        e["show"] = f"uv run run.py {name} --show {e['slice']}"
        e["where"] = ad.NAME.format(e["slice"])
        kind.describe(e, ad)
    sort_ledger(ledger)
    # Each slice's data, for the pictures in the app.
    for sid, entries in by_slice.items():
        kind.pictures(home, ad, sid, entries)

    write_ledger(home, ledger)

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
        "papers": lookalike_score(read_json(home / "lookalike.json")),
        "judged": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    write_json(home / "trust.json", trust)
    return trust


VERDICT = """You judge one candidate from findings, a search for what nobody
reported in public raw data. Below are the dataset's card (what is known, what
the scientists looked for and what they threw away), the candidate as the
search code measured it, and the papers that name its object. The candidate
passed three tests: no fault in the instrument, not among the known findings
on the card, stronger than chance; and it showed again in a second look.

First decide if a paper already reports this candidate: the same signal on the
same object, at about the same time, period or depth. A paper that names the
object for something else does not count. Read the list below, and fetch a
paper (arXiv or ADS) when its abstract is not enough. Then do what the card's
"verdict" notes say.

Answer in two fields. "paper" is exactly "KNOWN <the paper's code from the
list, or its link>" or exactly "NEW". "text" is at most five short lines of
plain text, for a reader of 14: what it most likely is, why, from the numbers
and what you found, and the one check to do next. Name each source you used.
No markdown.

The card:
{card}

The candidate:
{cand}

The papers that name {where}:
{papers}
"""
# Abstracts sent with the list; Claude fetches any other paper it needs.
ABSTRACTS = 30
# The answer as two fields. Asked for plain text, Claude at a high effort
# sometimes ended its last turn with thinking only, and the answer was lost.
SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {
            "paper": {"type": "string", "description": "KNOWN <paper> or NEW"},
            "text": {"type": "string", "description": "at most five short plain lines"},
        },
        "required": ["paper", "text"],
    }
)


def listing(papers: list[dict] | None) -> str:
    """The paper list as Claude reads it: newest first, abstracts for the
    papers about a few objects."""
    if papers is None:
        return "The list could not be fetched. Search for papers yourself."
    if not papers:
        return "None."
    lines, shown = [], 0
    for p in papers:
        lines.append(f"{p['ref']} ({p['year']}, names {p['objects']} objects) {p['title']}")
        if p.get("abstract") and shown < ABSTRACTS:
            lines.append("    " + p["abstract"][:800])
            shown += 1
    return "\n".join(lines)


def parse(text: str) -> tuple[str | None, str]:
    """("KNOWN <ref>" or "NEW", the rest) from Claude's answer. None when the
    first line is neither: then the answer counts for nothing."""
    first, _, rest = text.strip().partition("\n")
    words = first.strip().strip("*`#").split()
    if words[:1] == ["NEW"]:
        return "NEW", rest.strip()
    if len(words) >= 2 and words[0] == "KNOWN":
        return f"KNOWN {words[1]}", rest.strip()
    return None, text.strip()


def answer(out: str) -> tuple[str | None, str]:
    """The paper answer and the text from claude's JSON output; plain text
    (an older claude, or a stand-in) goes through parse()."""
    try:
        d = json.loads(out)
    except ValueError:
        return parse(out)
    f = d.get("structured_output") if isinstance(d, dict) else None
    if not f:
        return parse(d.get("result") or "") if isinstance(d, dict) else (None, "")
    paper = parse(f.get("paper", ""))[0]
    said, rest = parse(f.get("text", ""))
    # The text sometimes repeats the answer on its first line.
    return paper, rest if said else f.get("text", "").strip()


def ask(claude: str, card: str, cand: dict, papers: list[dict] | None) -> dict | None:
    """Claude's answer on one candidate, or None when it gave none."""
    prompt = VERDICT.format(
        card=card,
        cand=json.dumps(cand, indent=1),
        where=cand.get("where") or "the object",
        papers=listing(papers),
    )
    try:
        r = subprocess.run(
            # Only the web: with Bash it sometimes left a task running and
            # ended its turn with no answer.
            [claude, "-p", "--no-session-persistence"]
            + ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"]
            + ["--output-format", "json", "--json-schema", SCHEMA],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"findings: claude took over 10 minutes on {cand['id']}", file=sys.stderr)
        return None
    paper, text = answer(r.stdout) if r.returncode == 0 else (None, "")
    if not paper and not text:
        why = (r.stderr.strip() or f"exit {r.returncode}, no answer").splitlines()[0]
        print(f"findings: claude gave no answer on {cand['id']}: {why}", file=sys.stderr)
        return None
    return {"paper": paper, "text": text, "papers": None if papers is None else len(papers)}


def stamp(e: dict) -> str:
    """What a verdict was given on: a new search that moves the candidate asks again."""
    return f"{e['kind']} {e.get('period')} {e.get('t0')}"


def checked(e: dict) -> bool:
    """Seen again, or made known by a paper: the candidates the verdict step asks about."""
    return e["fate"] == "seen again" or "papers" in e.get("tests", {})


def apply_papers(ledger: list[dict], said: dict) -> None:
    """A paper that already reports a candidate makes it known (step 6)."""
    for e in ledger:
        v = said.get(e["id"])
        if not v or v.get("stamp") != stamp(e) or e["fate"] != "seen again":
            continue
        n = v.get("papers")
        if v.get("paper") == "NEW":
            e.setdefault("tests", {})["papers"] = (
                f"none of the {n} papers on it reports it" if n is not None else "none found"
            )
        elif v.get("paper"):
            ref = v["paper"].split(maxsplit=1)[1]
            e.setdefault("tests", {})["papers"] = f"reported in {ref}"
            e.update(fate="known", why=f"in a paper: {ref}", strength=0.0)


def sort_ledger(ledger: list[dict]) -> None:
    ledger.sort(key=lambda e: (ORDER.index(e["fate"]), -e["strength"], -(e.get("snr") or 0)))


def write_ledger(home: Path, ledger: list[dict]) -> None:
    with (home / "ledger.tmp").open("w") as fh:
        for e in ledger:
            fh.write(json.dumps(e) + "\n")
    (home / "ledger.tmp").rename(home / "ledger.jsonl")


def fresh(was: dict | None, now: str, papers: list[dict] | None) -> bool:
    """An answer can be kept: same candidate, given after the paper check came
    in (0.5), and not made without the paper list when the list is here now."""
    if not was or was.get("stamp", now) != now or "paper" not in was:
        return False
    return was.get("papers") is not None or papers is None


def verdicts(home: Path, ad) -> int:
    """Claude's verdict on each candidate seen again: first whether a paper
    already reports it, then what it most likely is. It sees the card, the
    numbers from the code and the paper list, never the raw data. Kept in
    verdicts.json, so a candidate is asked about once. Needs claude on PATH."""
    claude = shutil.which("claude")
    path = home / "ledger.jsonl"
    if not claude or not path.exists():
        return 0
    old = read_json(home / "verdicts.json")
    card = (home / "card.yaml").read_text()
    ledger = [json.loads(ln) for ln in path.read_text().splitlines()]
    lookup = getattr(ad, "papers", None)
    new, asked = {}, 0
    for e in filter(checked, ledger):
        papers = lookup(home, e["slice"]) if lookup else None
        if fresh(old.get(e["id"]), stamp(e), papers):
            new[e["id"]] = old[e["id"]]
            continue
        skip = ("show", "strength", "label", "numbers", "sketch", "panels")
        cand = {k: v for k, v in e.items() if k not in skip}
        v = ask(claude, card, cand, papers)
        if v:
            new[e["id"]] = dict(v, stamp=stamp(e))
            asked += 1
    write_json(home / "verdicts.json", new)
    before = [e["fate"] for e in ledger]
    apply_papers(ledger, new)
    if before != [e["fate"] for e in ledger]:
        sort_ledger(ledger)
        write_ledger(home, ledger)
        trust = read_json(home / "trust.json")
        if trust:
            trust["fates"] = {f: sum(e["fate"] == f for e in ledger) for f in ORDER}
            write_json(home / "trust.json", trust)
    return asked


def lookalike(home: Path, ad, n: int) -> dict:
    """The paper check's own trust number. n known findings are dressed as
    candidates, with their catalogue entry hidden: the check should find their
    paper. n made-up dips go on other well-studied objects: the check should
    call them new. Answers are kept in lookalike.json, so a case is asked once."""
    claude = shutil.which("claude")
    kind = kind_of(ad)
    if not claude or not hasattr(kind, "lookalike"):
        print("findings: needs claude on PATH and a kind with lookalike()", file=sys.stderr)
        return {}
    pool = [k for k in ad.known(home) if k["kind"] in kind.REAL]
    random.Random(7).shuffle(pool)
    picked, seen = [], set()
    for k in pool:
        if k["slice"] not in seen:
            seen.add(k["slice"])
            picked.append(k)
        if len(picked) == 2 * n:
            break
    cases = [(k, False) for k in picked[:n]] + [(k, True) for k in picked[n:]]
    path = home / "lookalike.json"
    done = read_json(path)
    card = (home / "card.yaml").read_text()
    lookup = getattr(ad, "papers", None)

    def one(case):
        k, fake = case
        key = f"{k['slice']} {'made-up' if fake else 'known'}"
        papers = lookup(home, k["slice"]) if lookup else None
        if fresh(done.get(key), "", papers):
            return key, done[key]
        cand = dict(kind.lookalike(k, fake), id=f"lookalike-{k['slice']}", slice=k["slice"])
        cand.update(fate="seen again", where=ad.NAME.format(k["slice"]), dataset=home.name)
        cand["tests"] = {
            "fault": "passed",
            "known": "not in the catalogues",
            "chance": "stronger than chance",
            "second": "seen again in a second look",
        }
        v = ask(claude, card, cand, papers)
        return key, (dict(v, fake=fake, truth=None if fake else k["id"]) if v else None)

    with ThreadPoolExecutor(4) as pool_:
        for key, v in pool_.map(one, cases):
            if v:
                done[key] = v
    write_json(path, done)
    score = lookalike_score(done)
    trust = read_json(home / "trust.json")
    if trust:
        trust["papers"] = score
        write_json(home / "trust.json", trust)
    return score


def lookalike_score(done: dict) -> dict | None:
    """{"known": [found, asked], "made_up": [called new, asked]}."""
    if not done:
        return None
    real = [v for v in done.values() if not v["fake"]]
    fake = [v for v in done.values() if v["fake"]]
    return {
        "known": [sum((v["paper"] or "").startswith("KNOWN") for v in real), len(real)],
        "made_up": [sum(v["paper"] == "NEW" for v in fake), len(fake)],
    }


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
    ap.add_argument(
        "--lookalike", type=int, metavar="N", help="test the paper check on N known, N made-up"
    )
    a = ap.parse_args()
    if not (ROOT / "datasets" / a.dataset / "card.yaml").exists():
        print(f"findings: no dataset called {a.dataset}", file=sys.stderr)
        return 2
    if a.verdicts or a.lookalike:
        # Claude's work runs at Anthropic, so these are fine on battery.
        home, ad = home_of(a.dataset), adapter(a.dataset)
        if a.verdicts:
            print(f"asked Claude about {verdicts(home, ad)} candidates")
        if a.lookalike:
            s = lookalike(home, ad, a.lookalike)
            if s:
                print(
                    f"paper check: found {s['known'][0]} of {s['known'][1]} known, called "
                    f"{s['made_up'][0]} of {s['made_up'][1]} made-up ones new"
                )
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
        print(f"asked Claude about {verdicts(home, ad)} candidates")
    return 0


if __name__ == "__main__":
    sys.exit(main())
