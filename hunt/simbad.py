"""The papers that name an object in the sky, from SIMBAD.

SIMBAD lists every paper that names a star, with its title and abstract, and
needs no key. An astronomy adapter hands this to the verdict step, which asks
Claude if one of the papers already reports the candidate (DESIGN.md, step 6).
"""

from __future__ import annotations

import csv
import io
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

# The Harvard copy first: the main one in Strasbourg was down in December 2026.
HOSTS = ("simbad.harvard.edu", "simbad.cds.unistra.fr")
# A paper on a few objects is about this one; a catalogue names thousands.
FEW = 20
# Papers keep coming, so a list older than this is fetched again.
MAX_AGE = 30 * 86400
# Set when SIMBAD gave no answer, so the rest of a run does not wait on it.
down = False


def tap(query: str) -> list[dict] | None:
    """The rows of one query, from the first host that answers; None if none does."""
    data = urllib.parse.urlencode(
        {"request": "doQuery", "lang": "adql", "format": "csv", "query": query}
    ).encode()
    for attempt in range(3):
        for host in HOSTS:
            req = urllib.request.Request(
                f"https://{host}/simbad/sim-tap/sync",
                data=data,
                headers={"User-Agent": "findings"},
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    text = r.read().decode("utf-8", "replace")
            except OSError:
                continue
            # A busy or broken host answers with a page or an XML error, not a table.
            if text.lstrip().startswith("<"):
                continue
            return list(csv.DictReader(io.StringIO(text)))
        if attempt < 2:
            time.sleep(10)
    return None


def papers(name: str, cache: Path) -> list[dict] | None:
    """Every paper SIMBAD lists for the object, newest first; None if SIMBAD
    cannot be reached. The abstract is kept only for papers on a few objects."""
    global down
    path = cache / f"{name.replace(' ', '_')}.json"
    if path.exists() and time.time() - path.stat().st_mtime < MAX_AGE:
        return json.loads(path.read_text())
    if down:
        return None
    safe = name.replace("'", "''")
    ids = tap(f"SELECT oidref FROM ident WHERE id='{safe}'")
    if ids is None:
        down = True
        return None
    out: list[dict] = []
    if ids:
        # Two small queries: the join on the name in one query times out.
        rows = tap(
            'SELECT r.bibcode, r.nbobject, r."year" AS yr, r.title, r.abstract '
            "FROM has_ref AS h JOIN ref AS r ON r.oidbib = h.oidbibref "
            f"WHERE h.oidref = {int(ids[0]['oidref'])}"
        )
        if rows is None:
            down = True
            return None
        for r in rows:
            n = int(r["nbobject"] or 0)
            out.append(
                {
                    "ref": r["bibcode"],
                    "year": int(r["yr"] or 0),
                    "title": " ".join(r["title"].split()),
                    "objects": n,
                    "abstract": " ".join(r["abstract"].split()) if n <= FEW else "",
                }
            )
        out.sort(key=lambda p: -p["year"])
    cache.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out))
    tmp.rename(path)
    return out
