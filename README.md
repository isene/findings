# findings

Look for what nobody reported in public raw data. Part of the
[Fe₂O₃ suite](https://isene.org/fe2o3/).

Each dataset comes with three things: the raw data, its description, and the
findings already known. findings searches the raw data, kills what is a fault,
already known or chance, and keeps the few candidates left in a ledger for an
expert to read.

It tests itself first. The search never sees the known findings, so the share of
them it finds again is the trust in the rest.

The core knows nothing about stars. A new field needs a card and an adapter, and a
new shape of data needs one Python module; the app draws whatever the search step
describes. `DESIGN.md` has the details.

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
uv run run.py kepler --slices 200 # the first 200 stars only
uv run run.py kepler --verdicts  # Claude on the survivors: in a paper already, or new?
uv run run.py kepler --lookalike 10 # test that check on 10 known and 10 made-up dips
uv run pytest
```

## The app

`findings` reads `~/.findings/` and shows each dataset's ledger: the candidates,
the tests each one passed or failed, and its curve.

Where the terminal shows images (kitty, glass, WezTerm, sixel), the curve is
drawn in real pixels: the star's brightness over the quarter's 90 days with
its dips in colour, the quarter after with the days its dips were due, and
the dip folded close up. Elsewhere the dip is drawn in braille.

| Key | Does |
|---|---|
| ↑ ↓ PgUp PgDn | move in the list |
| ← → | open, known, chance, fault or all |
| Tab | next dataset |
| c | the dataset's card |
| t | the trust test |
| Ctrl+A | ask Claude about the candidate on screen |
| ? | help |
| q | quit |

Get it from [the releases](https://github.com/isene/findings/releases), or build it
with `cargo build --release`.

The design is in [DESIGN.md](DESIGN.md).

## License

[Unlicense](https://unlicense.org): public domain.
