# findings

Look for what nobody reported in public raw data. Part of the
[Fe₂O₃ suite](https://isene.org/fe2o3/).

Each dataset comes with three things: the raw data, its description, and the
findings already known. findings searches the raw data, kills what is a fault,
already known or chance, and keeps the few candidates left in a ledger for an
expert to read.

It tests itself first. The search never sees the known findings, so the share of
them it finds again is the trust in the rest.

## The pilot: Kepler

1,000 stars from one quarter (90 days) of the Kepler space telescope, checked
against the list of Kepler's planets and double stars.

## Run the search

The search is Python and runs on a server or a plugged-in laptop; it refuses
to start on battery.

```bash
uv sync
uv run run.py kepler            # search, judge, write ~/.findings/kepler/
uv run run.py kepler --judge    # judge again without searching
uv run run.py kepler --show KIC # one star again
uv run pytest
```

The design is in [DESIGN.md](DESIGN.md).

## License

[Unlicense](https://unlicense.org): public domain.
