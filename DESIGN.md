# Hidden findings: design

A system that looks for findings nobody has reported yet in public raw data.
Idea from Geir, 2026-12-08. Working name: `findings`.

## The hard part

Finding odd things in data is easy. A million rows give thousands of odd rows.
Almost all are faults in the instrument, known things, or chance.
So the system is built around killing candidates, and around one test of itself.

**The test: rediscovery.** Hide the known findings from the system. Run it.
Count how many known findings it finds again.
A system that finds 80% of the known planets again can be trusted on what is left over.
A system that finds 5% cannot, whatever it claims.
This works in every field, because every dataset here comes with known findings.

## What Claude does and does not do

Claude never reads the raw data row by row. It is too much, and Claude would guess.
Claude reads the description and the papers, writes the search code, runs it, and judges the few candidates left.
Every claim about the data must point at a number that code produced.

## One dataset, one card

Each dataset gets one file, `card.yaml`, with the three parts:

- **Raw data:** where it is, how to fetch one slice of it, how big it is.
- **Description:** what was measured, with what, and what each column means.
- **Known findings:** the papers and the catalogues, in a form code can read.

The card has two more lists, which Claude writes from the papers:

- **Looked for:** what the authors searched for, and how.
- **Thrown away:** what they cut out. Rows marked bad, ranges left out, columns nobody used.

The second list is where to look first. Unfound things sit in what was thrown away.

## The steps

1. **Card.** Claude reads the description and the papers and writes the card. A human checks it once.
2. **Adapter.** One small script per dataset with three calls: list the slices, fetch a slice, fetch the known findings. Claude writes it from the card.
3. **Search.** Code runs slice by slice. Three searches, in this order:
   - *What is left over.* Take away everything the known findings explain. Look at the rest.
   - *What was thrown away.* Run the authors' own search on the data they cut.
   - *Plain outliers.* Rows far from all others. The weakest search, so it comes last.
4. **Kill.** Each candidate meets the cheapest test first:
   - Is it a fault? Same pixel, same clock time, edge of the sensor, a listed fault.
   - Is it known? Look it up in the catalogues.
   - Is it chance? Count how many such blips chance alone gives in this many places.
5. **Drill down.** A second source that shares nothing with the first must show the same thing: another survey, another year, another country's register. Without it the candidate stays "not confirmed".
6. **Is it new?** The adapter lists the papers that name the object (SIMBAD for astronomy, with titles and the abstracts of papers on a few objects). Claude reads them with the candidate's numbers and answers "KNOWN <paper>" or "NEW" on the first line; a paper that reports the candidate makes it known. The check has its own trust number: `--lookalike N` hides the catalogue entry of N known findings, puts N made-up dips on other well-studied objects, and counts how many of each the check gets right.
7. **Ledger.** Each survivor gets one entry: what it is, the numbers, the tests it passed, and a script that shows it again.

A human expert in the field reads the ledger. The system proposes; it never announces.

## Score

Two numbers, kept apart:

- **Trust in the system:** the share of hidden known findings it found again, per dataset.
- **Strength of a candidate:** how far from chance, times the number of independent sources that show it. Zero if a paper already has it.

## Shape of the code

Two parts, decided with Geir on 2026-12-08:

- **The search step**, in Python (numpy and astropy). It refuses to start on a laptop's battery,
  so it runs on a server or on a plugged-in laptop.
- **The app**, a Rust TUI in the Fe2O3 suite. It only reads what the search step wrote:
  the datasets, the candidates and the ledger.

```
datasets/<name>/card.yaml      the three parts, and notes for Claude's verdict
datasets/<name>/adapter.py     slices, fetch, known, related; KIND, WORD, NAME
hunt/<shape>.py                one module per shape of data (curve.py: brightness over time)
hunt/kill.py                   fault, known, chance: the same for every shape
hunt/sky.py                    known findings on and near a thing on the sky
run.py <name>                  one slice at a time, can stop and go on
src/main.rs                    the app
~/.findings/<name>/            what a run writes: ledger.jsonl, trust.json, card.yaml, series/
```

The search never sees the known findings; only the kill step does.
So one run gives both numbers: what it found again, and what is left.

### A new field

A field whose data has a shape already covered needs only `card.yaml` and `adapter.py`.
The adapter names the shape in `KIND` (Kepler says `"curve"`), what one slice is called
in `WORD` ("star") and how to print one in `NAME` ("KIC {}").

A new shape of data (counts per day per town, say) also needs a module in `hunt/`.
The core in `run.py` asks it these things, and assumes nothing else:

- **Search:** `look(data)` searches one slice; `candidates(row)` lists what it found;
  `noise(row)` gives the strongest signal the flipped data reaches, one per type of signal;
  `features(row)` gives the numbers that pick out an odd slice.
- **Kills:** `fault(c, row, ctx)` says when the instrument made it; `same(c, k, slice)` says when
  a known finding explains it; `expected(k, row, slice)` says when a known finding is strong
  enough to be found again, which sets the trust number.
- **Ledger:** `entry(c)`, `second_look(e, ad, home, levels, mates)`, `describe(e, ad)` and
  `pictures(...)`. `mates` are the slice's other entries after the kills, so a second look
  can ask whether another finding on the same slice is no fault.
  `describe` gives the label, the numbers and the sketch the app shows;
  `pictures` writes `series/<id>-1.json` and lists the panels to draw.

The app draws any panel from a series file (`start`, `step`, `y`): every point, the zero line,
ticks, marked spans in the candidate's colour, a fitted shape, an average line,
and a fold for a dip close up. So a new shape needs no Rust.
`tests/test_hunt.py` runs the core on made-up town counts to prove it.

## Risks

- **A flood of false finds.** Answer: the kill step, and the chance count.
- **Data already searched by many.** Sloan is. Answer: start in what was thrown away.
- **Claude explains a blip with a nice story.** Answer: no claim without a number from code and a second source.
- **Nobody to tell.** Each field needs a body that takes reports, such as the Minor Planet Center. Name it in the card.

## First pilot

**Kepler's star brightness curves, 1,000 stars, one quarter of a year.**

- Small: one star is a few hundred kilobytes, fetched one by one from the public archive (MAST).
- Rich known findings: the list of planet candidates, the list of double stars, the list of faults.
- The rediscovery test is clean: hide the planet list, count the planets found again.
- People have found things here that the official search missed, so more may be left.

Asteroids on old sky pictures fit the idea better, but pictures need far more code before the first result.
That is pilot two. Pilot three is a field outside astronomy, to prove the cards carry over:
reports of drug side effects (the FDA's public FAERS data) against what the drug labels already say.
