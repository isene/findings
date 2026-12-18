"""Kepler: list the stars, fetch one star's curve, fetch the known findings.

The calls every adapter has: slices, fetch, known and related. Everything is
cached under the data folder, so a second run fetches nothing it already has.
"""

from __future__ import annotations

import csv
import io
import random
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from hunt import simbad
from hunt.sky import neighbours

# The shape of the data: brightness over time, searched by hunt/curve.py.
KIND = "curve"
# What one slice is, and how to name one.
WORD = "star"
NAME = "KIC {}"
UA = "findings/0.1 (+https://github.com/isene/findings)"
TAP = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?format=csv&query="
KOI_URL = TAP + (
    "select+kepid,kepoi_name,koi_disposition,koi_period,koi_time0bk,koi_duration,"
    "koi_depth,ra,dec+from+cumulative"
)
STARS_URL = TAP + (
    "select+kepid,kepmag,ra,dec,st_quarters+from+keplerstellar"
    "+where+st_delivname=%27q1_q17_dr25_stellar%27"
)
EB_URL = "https://keplerebs.villanova.edu/?format=csv"
CURVE_URL = (
    "https://mast.stsci.edu/api/v0.1/Download/file?uri=mast:Kepler/url/missions/kepler/"
    "lightcurves/{kic4}/{kic9}/kplr{kic9}-{stamp}_llc.fits"
)
# The file name stamp of each long-cadence quarter. Q5 is the pilot, Q6 the
# second look.
STAMPS = {5: "2010174085026", 6: "2010265121752"}
# Kepler times are days since this Julian date (BKJD).
BKJD = 2454833.0


def get(url: str, tries: int = 3) -> bytes | None:
    """The body at url, or None when the server says it has no such file."""
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if n == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if n == tries - 1:
                raise
        time.sleep(2 * (n + 1))
    return None


def cached(path: Path, url: str) -> Path | None:
    if not path.exists():
        body = get(url)
        if body is None:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(body)
        tmp.rename(path)
    return path


def num(v: str) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if np.isfinite(x) else None


def known(home: Path) -> list[dict]:
    """Every known finding: Kepler's objects of interest and the double stars."""
    out: list[dict] = []
    koi = cached(home / "known" / "koi.csv", KOI_URL)
    for r in csv.DictReader(io.StringIO(koi.read_text())):
        dur = num(r["koi_duration"])
        out.append(
            {
                "id": r["kepoi_name"],
                "slice": int(r["kepid"]),
                "kind": {
                    "CONFIRMED": "planet",
                    "CANDIDATE": "planet candidate",
                    "FALSE POSITIVE": "false positive",
                }.get(r["koi_disposition"], r["koi_disposition"].lower()),
                "period": num(r["koi_period"]),
                "t0": num(r["koi_time0bk"]),
                "duration": dur / 24 if dur else None,
                "depth_ppm": num(r["koi_depth"]),
                "ra": num(r["ra"]),
                "dec": num(r["dec"]),
            }
        )
    eb = cached(home / "known" / "eb.csv", EB_URL)
    rows = [ln for ln in eb.read_text().splitlines() if ln and not ln.startswith("#")]
    glon, glat, ebs = [], [], []
    for ln in rows:
        f = ln.split(",")
        period, bjd0 = num(f[1]), num(f[3])
        ebs.append(
            {
                "id": f"EB {f[0]}",
                "slice": int(f[0]),
                "kind": "double star",
                "period": period,
                # The catalogue counts days from BJD 2400000.
                "t0": bjd0 + 2400000.0 - BKJD if bjd0 is not None else None,
                "duration": None,
                "depth_ppm": None,
            }
        )
        glon.append(num(f[6]))
        glat.append(num(f[7]))
    radec = galactic_to_radec(glon, glat)
    for e, (ra, dec) in zip(ebs, radec):
        e["ra"], e["dec"] = ra, dec
    return out + ebs


def papers(home: Path, kic: int) -> list[dict] | None:
    """The papers that name the star, for the question "is it new?"."""
    return simbad.papers(NAME.format(kic), home / "papers")


def galactic_to_radec(glon: list, glat: list) -> list[tuple]:
    from astropy import units as u
    from astropy.coordinates import SkyCoord

    ok = [i for i, (l, b) in enumerate(zip(glon, glat)) if l is not None and b is not None]
    out: list[tuple] = [(None, None)] * len(glon)
    if ok:
        c = SkyCoord(
            l=[glon[i] for i in ok] * u.deg, b=[glat[i] for i in ok] * u.deg, frame="galactic"
        ).icrs
        for j, i in enumerate(ok):
            out[i] = (float(c.ra.deg[j]), float(c.dec.deg[j]))
    return out


def slices(home: Path, n: int = 1000, seed: int = 1) -> list[dict]:
    """The stars of the pilot, the same every time: 40% planet hosts, 10% hosts
    of false positives, 50% stars nobody flagged, all watched in quarter 5.
    Each with its place on the sky."""
    path = home / "stars.csv"
    if not path.exists():
        kois = known(home)
        planets = sorted({k["slice"] for k in kois if k["kind"].startswith("planet")})
        flagged = {k["slice"] for k in kois if k["id"].startswith("K")}
        fps = sorted(flagged - set(planets))
        table = cached(home / "known" / "stars.csv", STARS_URL)
        sky = {}
        for r in csv.DictReader(io.StringIO(table.read_text())):
            # st_quarters has one 0 or 1 for each quarter, Q1 to Q17.
            if r["st_quarters"][4:5] == "1":
                sky[int(r["kepid"])] = (num(r["ra"]), num(r["dec"]), num(r["kepmag"]))
        planets = [k for k in planets if k in sky]
        fps = [k for k in fps if k in sky]
        quiet = sorted(k for k, v in sky.items() if k not in flagged and v[2] and v[2] <= 16)
        rnd = random.Random(seed)
        pick = (
            rnd.sample(planets, n * 4 // 10)
            + rnd.sample(fps, n // 10)
            + rnd.sample(quiet, n - n * 4 // 10 - n // 10)
        )
        with path.open("w") as f:
            f.write("kic,ra,dec,kepmag\n")
            for k in sorted(pick):
                ra, dec, mag = sky.get(k, (None, None, None))
                f.write(f"{k},{ra or ''},{dec or ''},{mag or ''}\n")
    return [
        {"id": int(r["kic"]), "ra": num(r["ra"]), "dec": num(r["dec"])}
        for r in csv.DictReader(path.open())
    ][:n]


# Cadences Kepler's own pipeline throws away (lightkurve's default mask):
# attitude tweak, safe mode, coarse point, earth point, desaturation, manual
# exclude, detector anomaly, no data, thruster firing.
CUT = 1 | 2 | 4 | 8 | 32 | 256 | 16384 | 65536 | 1048576
# Spacecraft events: flags set at the same moments on every star (checked on
# 200 stars of quarter 5). A dip near one is suspect.
EVENTS = CUT | 16 | 64 | 4096
# Flags set on one star's own points: impulsive outliers and rolling bands.
# About 4% of a star's points; only a dip that sits on them is suspect.
BAND = 1024 | 131072 | 262144


def related(stars: list[dict], catalogue: list[dict]) -> dict:
    """The known findings on each star and on stars within two arcminutes,
    whose light can leak in."""
    return neighbours(stars, catalogue)


def fetch(home: Path, kic: int, again: bool = False) -> dict | None:
    """One star's brightness for one quarter, cleaned: times, brightness
    divided by its median, the times of spacecraft events, and the times
    of points flagged as doubtful. `again` gives the quarter after, for the
    second look. None when Kepler did not watch the star that quarter."""
    quarter = 6 if again else 5
    path = download(home, kic, quarter, STAMPS[quarter])
    data = read(path) if path else None
    if data:
        data["label"] = f"Quarter {quarter}" + (", three months later" if again else "")
    return data


def download(home: Path, kic: int, quarter: int, stamp: str) -> Path | None:
    """One star's file for one quarter, from the cache or from MAST."""
    k9 = f"{kic:09d}"
    url = CURVE_URL.format(kic4=k9[:4], kic9=k9, stamp=stamp)
    return cached(home / "cache" / f"q{quarter}" / f"{k9}.fits", url)


def read(path: Path) -> dict | None:
    """One quarter's file, cleaned. None when it has too few good points."""
    from astropy.io import fits

    with fits.open(path, memmap=False) as h:
        d = h[1].data
        t = np.array(d["TIME"], dtype=float)
        f = np.array(d["PDCSAP_FLUX"], dtype=float)
        q = np.array(d["SAP_QUALITY"], dtype=np.int64)
    seen = np.isfinite(t)
    good = seen & np.isfinite(f) & ((q & CUT) == 0)
    if good.sum() < 100:
        return None
    events = np.unique(np.round(t[seen & ((q & EVENTS) != 0)], 2))
    band = np.unique(np.round(t[good & ((q & BAND) != 0)], 3))
    return {
        "time": t[good],
        "flux": f[good] / np.median(f[good]),
        "flags": [float(x) for x in events],
        "band": [float(x) for x in band],
    }
