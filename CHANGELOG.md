# Changelog

## Unreleased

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
