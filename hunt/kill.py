"""The three kills, cheapest first: fault, known, chance.

The same for every kind of data. The kind module says what a fault is, when a
known finding explains a candidate, and how strong pure noise gets. Each test
gives a reason when it kills, or None when the candidate lives.
"""

from __future__ import annotations

import numpy as np


def chance(snr: float, noise: list[float]) -> float:
    """How many slices of pure noise reach this signal: the count of noise
    values (one per quiet slice) at or above it."""
    return float(np.sum(np.asarray(noise) >= snr))


def chance_why(c: dict, own: float, noise: list[float], kind, word: str) -> str | None:
    """Why chance could have made the candidate, or None: the slice's own
    noise, or any quiet slice's, reaches the same signal."""
    if own >= c["snr"]:
        return f"this {word} {kind.NOISE} reaches {own:.1f}"
    n = chance(c["snr"], noise)
    if n >= 1:
        return f"{n:.0f} of {len(noise)} quiet {word}s {kind.NOISE} reach this signal"
    return None


def judge_one(c: dict, r: dict, mine: list, noise: list, kind, ad, ctx) -> dict:
    """Run the three kills on one candidate and give its ledger entry."""
    word = ad.WORD
    tests: dict[str, str] = {}
    e = kind.entry(c)
    e["match"] = None
    why = kind.fault(c, r, ctx)
    tests["fault"] = why or "passed"
    if why:
        e.update(fate="fault", why=why, tests=tests)
        return e
    k = next((k for k in mine if kind.same(c, k, r["slice"])), None)
    if k:
        where = (
            f"same {word}"
            if k["slice"] == r["slice"]
            else f"neighbour {ad.NAME.format(k['slice'])}"
        )
        tests["known"] = f"{k['id']} ({k['kind']}, {where})"
        e.update(fate="known", why=tests["known"], match=k["id"], tests=tests)
        return e
    tests["known"] = "not in the catalogues"
    why = chance_why(c, kind.noise(r)[c["kind"]], noise, kind, word)
    tests["chance"] = why or f"stronger than all {len(noise)} {kind.NOISE_ALL}"
    if why:
        e.update(fate="chance", why=why, tests=tests)
        return e
    e.update(fate="alive", why="", tests=tests)
    return e
