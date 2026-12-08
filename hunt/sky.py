"""For datasets of things on the sky: which known findings sit on or near each one."""

from __future__ import annotations

import math

import numpy as np


def neighbours(slices: list[dict], catalogue: list[dict], radius: float = 2 / 60) -> dict:
    """For each slice, the known findings on it and on things within `radius`
    degrees, whose light can leak in. A slice and a finding each have ra and dec."""
    out: dict = {s["id"]: [] for s in slices}
    by_slice: dict = {}
    for k in catalogue:
        by_slice.setdefault(k["slice"], []).append(k)
    placed = [k for k in catalogue if k.get("ra") is not None and k.get("dec") is not None]
    ra = np.array([k["ra"] for k in placed])
    dec = np.array([k["dec"] for k in placed])
    for s in slices:
        mine = list(by_slice.get(s["id"], []))
        if s.get("ra") is not None and s.get("dec") is not None and len(placed):
            dra = (ra - s["ra"]) * math.cos(math.radians(s["dec"]))
            close = np.flatnonzero(np.hypot(dra, dec - s["dec"]) < radius)
            mine += [placed[i] for i in close if placed[i]["slice"] != s["id"]]
        out[s["id"]] = mine
    return out
