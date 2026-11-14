# External review, 2026-11-12

Reviewed at v1.27.0 (commit 3707666). Each finding was reproduced by running
the code; the fixes shipped as 1.28.0. Regression tests:
`tests/test_external_review_2026_11.py`.

## Reproduced and fixed

| # | Finding | Evidence at 1.27.0 | Fix |
|---|---|---|---|
| 1 | Single-run MMM `propose` ignored the resolution lens | `--lens resolution` and `--lens erb` gave identical output; a 63 Hz +5 dB Q5 peak came back as 69.2 Hz -2.0 and 55.8 Hz -1.75 | `qkw['q_lim'] = ...` keeps the lens. Now 62.9 Hz Q4 -4.75 |
| 2 | `fit_peq` fitted at the lens but seeded and gated at ERB | `fit_peq(lens='resolution')` returned no band for a 56/71 Hz +/-4 dB pair | Seeds, gate and reported scores use the fitting lens |
| 3 | What was written was never judged on its own | Two-run pair: fitter reported 0.836 to 0.093, the report's own prediction 0.474 to 0.669 | Kept cuts re-sized when their boost is parked; kept set scored on both lenses against writing nothing; both scores reported |
| 4 | The 6% whole-band gate ended the fit early | Real System Sum: one band, then the 626 Hz cut (4.5%) was rejected and the fit ended. `refine_bank` from an empty bank stopped at the same edit. Two runs of that capture through `fit_peq_robust`: no band at all | Local cut gate on MMM captures; a rejected cut blocks its region |
| 5 | `coherence` read a 90-degree handover as "alignment cannot change the tone" | 80 Hz LR4 pair 90 degrees apart: rho 0.0, `power_sum` | `check: quadrature_possible` at 250 Hz and below; meaning text rewritten |
| 6 | `imaging` ignored a phase offset between the sides | Left inverted, equal level and delay: `stable`, spread 0.0 | `phase_offset_deg` per band; verdict `phase_split` |
| 7 | One tilt number misread a response heavy below and bright above | Real capture: -1.71 dB/oct full band ("darker"), +0.28 over 1-10 kHz against a target of -1.42 | `tilt.vs_target` and a note when the readings conflict |
| 8 | Only bass had a level-first rule | Real capture: 3-16 kHz median +3.8 dB, no note | `treble_balance` and notes |

## The real capture (2026-07-14 System Sum)

| Run | 1.27.0 | 1.28.0 |
|---|---|---|
| One run, mids cancel-check | 1 band, ERB score 3.80 to 2.62 | 6 bands, 3.80 to 1.39 |
| One run, no cancel-check | 1 band | 5 cuts and 1 trial boost, 3.80 to 1.97 |
| Two runs (second is the first plus 0.15 dB noise), no cancel-check | no band | 7 cuts and 1 trial boost, 3.80 to 1.85 |

All three 1.28.0 proposals read `improved` on the judge. Before the re-sizing
step the two-run proposal read `regressed`: 1-4 kHz was 0.53 dB worse.

## Held-out probe for finding 4

Twelve synthetic cars per set from the benchmark generator, one MMM run each
(power mean of 24 positions), boosts parked, scored level-free at 8 unseen
positions. "Narrow" adds one to three shared peaks at Q 4-8 to each car.

| Set | Version | Mean gain, dB | Worst car, dB | Worst seat, dB | Seats made worse | Shared-fault gain, dB |
|---|---|---|---|---|---|---|
| Benchmark | 1.27.0 | 0.785 | -0.189 | -0.472 | 8 of 96 | 0.680 |
| Benchmark | 1.28.0 | 0.739 | +0.073 | -0.114 | 4 of 96 | 0.689 |
| Narrow | 1.27.0 | 0.732 | -0.066 | -0.355 | 12 of 96 | 0.701 |
| Narrow | 1.28.0 | 0.905 | +0.180 | -0.291 | 5 of 96 | 0.922 |

1.27.0 here is the fitter as the single-run path called it (ERB lens, 6% gate),
cuts only. 1.28.0 follows `propose` in order: resolution-lens fit with the
local gate, joint lens check, boosts parked, cuts re-sized, set-level check.
On the benchmark set the mean gain is 0.05 dB lower and every safety figure is
better; on the narrow set everything is better. One seed, twelve cars: treat
the 0.05 dB as within noise in either direction.


A per-band final check (drop any band whose removal improves the score) was
tried and rejected: on the benchmark set it cost 0.05 dB of mean gain and made
the worst seat worse. The set-level check replaced it.

## Judgment calls in the fix (confirm by ear)

- A cut below 200 Hz is exempt from the ERB veto. Reasoning, not measurement.
- The local gate is 1 dB and applies to MMM captures only.
- Re-sizing uses the plain fitting-lens score, 0.25 dB steps, floor 1 dB.

## Found, not changed

- The benchmark cannot see the lens: its shared faults are all Q 0.8-3, and
  ERB/12 kHz and resolution/16 kHz both score 0.702 dB unseen gain. It has no
  single-run MMM case either.
- No command builds a per-driver acoustic crossover target (system target
  times the LR slope); `crossover_H` already exists.
- The A/B level match weights bass more than BS.1770 K-weighting: a +2 dB bass
  shelf reads +0.85 dB against +0.60.
- `finish` uses third-octave slices, too narrow for the phase-offset check;
  run `imaging` for it.

## Not reviewed

The `.afpx` writer, `bass-trials`, `mmm-align` internals, the timing
estimators and most of `methodology.md`.
