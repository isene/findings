# Changelog

## 0.5.0 (2026-12-18)

- Is it new? The verdict step now gives Claude the papers that name the star, from SIMBAD
  (no key needed), and Claude's first line is "KNOWN <paper>" or "NEW". A paper that reports
  the candidate makes it known. Answers made while SIMBAD is down are asked again once it is up.
- Claude answers in two JSON fields. Asked for plain text at a high effort, it sometimes ended
  with thinking only: all 21 calls of the first look-alike run came back empty.
- `--lookalike N` tests that check: N known planets with their catalogue entry hidden, and N
  made-up dips on other planet stars. The score goes to trust.json and the app's trust page.
- New dataset `kepler-years`: quarters 1 to 17 joined, searched for dips that come once or
  twice in four years (`hunt/lone.py`). The first 200 stars are done.
- A lone dip's partner must pass the fault and known tests itself. In the first run all
  7 pairs had a partner the search had already thrown out.
- A lone dip half way between a known double star's eclipses counts as that double star.
- A lone dip needs flat light on both sides. Light still rising after a gap is a fault.
- On a known star pair's own star, any lone dip counts as the pair: on an oval orbit the
  second eclipse comes anywhere. Both pairs left in the 1,000 stars were such eclipses.
- The verdict step gives Claude only the web tools. With Bash it sometimes ended with no answer.

## 0.4.0 (2026-12-08)

findings is now general: the core knows nothing about stars.
- The search, the three kills and the ledger work on any shape of data. Each shape
  has one module in `hunt/` (Kepler's is `curve.py`), named by the adapter's `KIND`.
- The search step writes the pictures as panels: which series, which spans to mark,
  the fold. The app draws any panel, so a new shape of data needs no Rust.
- The card gets a `verdict` section with notes for Claude's verdict.
- `--slices` replaces `--stars`. Pictures read `series/` instead of `curves/`.
- A test runs the core on made-up counts per town.
- The top bar and the trust page count stars, not "slices": the adapter names the word.

Run 3 gives the same 672 entries and the same trust (48 of 79) as before.

## 0.3.0 (2026-12-08)

The third Kepler run found 48 of the 79 findable known planets again (61%).

Fixes from the second Kepler run, which found 17 of 378 known planets again:
- A star that wobbles over hours no longer looks like strong dips: each signal is
  divided by how much more the curve wanders than plain noise (red noise).
  One such star had set the chance bar for all 1,000.
- A second signal at the period of a known pair of stars, on the same star, is that
  pair's other eclipse, wherever it falls. All five "seen again" were such eclipses.
- Findable planets are those strong enough in the quarter to beat chance; the rest
  are counted as too faint.

New: Claude's verdict on each candidate seen again (`--verdicts`, and after every run
where `claude` is on PATH). It looks the star up in SIMBAD and the Exoplanet Archive
and says what it most likely is; the app shows it under the tests.

Also: the folded line of a short lone dip steps over empty bins instead of
vanishing, the strongest candidates come first within each fate, and a lone-dip
search on a curve with no spread returns nothing without a warning.

## 0.2.0 (2026-12-08)

The days in pictures, where the terminal shows images (through glow):
- The quarter day by day, with the candidate's dips in its colour.
- The quarter after, with the days its dips were due.
- The dip folded at its period: every point, their average and the fitted box.
- The search saves each ledger star's curve to `curves/` for the app.

Fixes from the first full Kepler run, which found 0 of 378 known planets again:
- Rolling-band and outlier flags count only when a dip sits on them; before,
  a window around each one covered half of every curve.
- "Many stars dip at once" counts lone dips only, since short periods filled every slot.
- Flares and cosmic rays are taken out before a curve is turned upside down.
- Chance is measured on the stars with nothing known, and on the star's own curve.

## 0.1.0 (2026-12-08)

- The search step: Kepler brightness curves, repeating dips, lone dips and odd stars,
  the three kills (fault, known, chance) and a second look a quarter later.
- The rediscovery test: what share of the known planets the search finds again.
- The app: each dataset's ledger, a candidate's tests and its curve, the card and the
  trust test; Ctrl+A asks Claude about the candidate on screen.
