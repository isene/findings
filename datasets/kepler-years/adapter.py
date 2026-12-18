"""Kepler over four years: the stars of the kepler dataset, every quarter from
1 to 17 joined into one curve, searched for dips that come once or twice
(hunt/lone.py).

It shares the kepler dataset's folder for the star list, the known findings and
the downloaded files, so nothing is fetched twice.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np

_spec = importlib.util.spec_from_file_location(
    "adapter_kepler_base", Path(__file__).resolve().parent.parent / "kepler" / "adapter.py"
)
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)

KIND = "lone"
WORD = "star"
NAME = "KIC {}"
# The file name stamp of each long-cadence quarter (quarter 0 has ten days
# only and is left out).
STAMPS = {
    1: "2009166043257",
    2: "2009259160929",
    3: "2009350155506",
    4: "2010078095331",
    5: "2010174085026",
    6: "2010265121752",
    7: "2010355172524",
    8: "2011073133259",
    9: "2011177032512",
    10: "2011271113734",
    11: "2012004120508",
    12: "2012088054726",
    13: "2012179063303",
    14: "2012277125453",
    15: "2013011073258",
    16: "2013098041711",
    17: "2013131215648",
}


def base(home: Path) -> Path:
    """The kepler dataset's folder, beside this one."""
    return home.parent / "kepler"


def known(home: Path) -> list[dict]:
    return B.known(base(home))


def papers(home: Path, kic: int) -> list[dict] | None:
    return B.papers(base(home), kic)


def related(stars: list[dict], catalogue: list[dict]) -> dict:
    return B.related(stars, catalogue)


def slices(home: Path, n: int = 200) -> list[dict]:
    """The first n stars of the kepler dataset's 1,000."""
    return B.slices(base(home), 1000)[:n]


def fetch(home: Path, kic: int, again: bool = False) -> dict | None:
    """One star's brightness over every quarter Kepler watched it, each quarter
    divided by its own median, with the start and end of each. A quarter that
    fails to download is left out. There is no second quarter to fetch: the
    second look is another dip in the same four years."""
    if again:
        return None
    parts = []
    for q, stamp in STAMPS.items():
        try:
            path = B.download(base(home), kic, q, stamp)
        except OSError:
            continue
        one = B.read(path) if path else None
        if one:
            parts.append((q, one))
    if not parts:
        return None
    qs = [q for q, _ in parts]
    return {
        "label": f"Quarters {qs[0]} to {qs[-1]}"
        + (f" ({len(qs)} of 17)" if len(qs) < qs[-1] - qs[0] + 1 else ""),
        "time": np.concatenate([p["time"] for _, p in parts]),
        "flux": np.concatenate([p["flux"] for _, p in parts]),
        "flags": [x for _, p in parts for x in p["flags"]],
        "band": [x for _, p in parts for x in p["band"]],
        "quarters": [[q, float(p["time"][0]), float(p["time"][-1])] for q, p in parts],
    }
