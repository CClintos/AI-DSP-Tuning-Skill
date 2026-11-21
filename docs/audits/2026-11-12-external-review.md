# External review, 2026-11-12

Reviewed at v1.27.0 (commit 3707666). Each finding was reproduced by running
the code; the fixes shipped as 1.28.0, with a follow-up in 1.29.0 (below).
Regression tests:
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

| Run | 1.27.0 | 1.28.0 and 1.29.0 |
|---|---|---|
| One run, mids cancel-check | 1 band, ERB score 3.80 to 2.62 | 6 bands, 3.80 to 1.39 |
| One run, no cancel-check | 1 band | 5 cuts and 1 trial boost, 3.80 to 1.97 |
| Two runs (second is the first plus 0.15 dB noise), no cancel-check | no band | 6 cuts and 1 trial boost, 3.80 to 1.84 |

All three proposals read `improved` on the judge, in both views (re-run on
the 1.29.0 tree). Before the re-sizing step the two-run proposal read
`regressed`: 1-4 kHz was 0.53 dB worse. In the two-run proposal a seventh
cut (1335 Hz) is re-sized down to the 1 dB floor and dropped.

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

## Follow-up, 1.29.0 (2026-11-14)

| # | Gap left by 1.28.0 | Evidence | Fix |
|---|---|---|---|
| 9 | The judge read at ERB only | One bass note 6 dB hot, then fixed: ERB gain 0.49 dB against a 0.5 dB margin, verdict `tie`, advice "keep the existing tune"; the 1/6-octave view improves 2.08 dB in the sub band | `resolution_view` beside the verdict; `tie_action` sends such a tie to the blind A/B; `verify` reports both views |
| 10 | A repeat run was opt-in | `capture-plan` listed `System Sum 2` only under the `repeat` goal; one run caps Q at 4 | Listed in the tone plan |
| 11 | Two bands on one spot | 70.6 Hz Q3.95 +1.75 and Q3.93 +1.5 as separate trial boosts | `tunelib.merge_near_duplicates` in `propose` |
| 12 | Old tilt text beside the new note | `tilt.measured.read` still said "darker, consider less downward tilt" | Replaced on conflict; old text kept as `full_band_read` |
| 13 | `finish` could not see a phase offset | Left side inverted: every instrument band `focused` | Octave-band check; `imaging.phase_split` |
| 14 | The benchmark could not see findings 1-4 | Shared faults all Q 0.8-3; no single-run MMM case | New case `narrow_peaks_single_run` |

A first version of fix 11 merged any pair up to the +6 dB hardware limit. Two
+3 dB boosts on one dip then became one +6 dB band, which the stacked-boost
limit refused whole, and three existing tests failed. The merge now stops at
what that limit allows the cascade (+3.25 dB).

### End to end: `narrow_peaks_single_run`

The same benchmark code run against both trees (8 cars, one MMM run each
through `pipeline.propose`, kept bands scored level-free at 8 unseen
positions; a "clear" peak is one the capture shows 4 dB or more above target).

| Version | Mean gain, dB | Worst car, dB | Worst seat, dB | Clear peaks reduced |
|---|---|---|---|---|
| 1.27.0 | 0.631 | +0.000 | -0.433 | 6 of 7 |
| 1.29.0 | 0.746 | +0.132 | -0.296 | 7 of 7 |

On 16 cars (measured before the last change to fix 11): 1.27.0 mean 0.718,
worst car -0.021, worst seat -0.508, 16 of 19 peaks; patched 0.805, 0.000,
-0.330, 18 of 19. This end-to-end figure supersedes the fitter-only probe
above, which used up to 8 bands where `propose` defaults to 5.

## Follow-up, 1.30.0 (2026-11-14): the three open items

### A/B level match

Reference: ISO 532-1 (Zwicker stationary loudness, diffuse field), computed
with the MoSQITo library for pink programme through the default in-car target
at 80 dB overall. Each figure is the dB by which the changed tune is louder.

| Change | 1.29.0 power sum | K-weighted | 1.30.0 model | ISO 532-1 |
|---|---|---|---|---|
| Bass shelf +2 dB at 100 Hz | +0.85 | +0.60 | +0.08 | +0.13 |
| Bass shelf -2 dB at 100 Hz | -0.70 | -0.47 | -0.07 | -0.12 |
| Bass shelf +4 dB at 100 Hz | +1.85 | +1.33 | +0.18 | +0.29 |
| Treble shelf +2 dB at 6 kHz | +0.09 | +0.24 | +0.27 | +0.29 |
| Presence +2 dB at 2.2 kHz Q1 | +0.27 | +0.44 | +0.64 | +0.58 |
| Cut 137 Hz Q0.5 -6 dB | -2.34 | -1.71 | -1.02 | -1.13 |
| Cut 63 Hz Q4 -4.25 dB | -0.54 | -0.37 | -0.04 | -0.09 |
| Cut 2.5 kHz Q3 -3 dB | -0.12 | -0.21 | -0.39 | -0.32 |
| Cut 636 Hz Q4 -5.25 dB | -0.21 | -0.19 | -0.43 | -0.39 |

Error against ISO 532-1: power sum 0.76 dB rms, 1.56 dB worst; K-weighted
0.46 and 1.04; the 1.30.0 model 0.07 and 0.11. Between 70 and 90 dB the model
moves by 0.1 dB or less. Free field and diffuse field differ by 0.05 dB or
less on these cases. Not checked by ear, and the reference assumes stationary
pink programme.

### acoustic-xo

Known-answer cases (synthetic driver = house curve plus slopes, LR 24 dB/oct
at 80 Hz and 3 kHz intended):

| Driver | Verdict | Detail |
|---|---|---|
| Exactly on its slopes | `on_slope` twice | measured -6 dB at 80 and 3000 Hz; no filter |
| Low-pass rolls off at 12 dB/oct | `shallow_skirt` | fits LR 12; skirt +7.0 dB at 4.8 kHz; one cut 4595 Hz Q3.6 -6.5 leaves +1.5 |
| Driver adds its own 12 dB/oct from 2.2 kHz | `falls_faster` | -6 dB at 2184 Hz (-0.46 oct); no filter |
| 6 dB peak at 4.5 kHz on the skirt | `shallow_skirt` | one cut 4492 Hz Q2.9 -5.75 leaves +0.2 |
| Noise 12 dB under the passband | `noise_limited` | before the plateau check: `shallow_skirt`, +9.2 dB, two cuts |

Run on the real 2026-07-14 solos only with GUESSED corners (no tune file
for that session is in the repo), so those results say nothing about the car.
Not yet run on a real driver with known crossover settings.

### capture-run

Tested with a scripted RTA only (sample count that grows, drops on reset, or
is absent). Not run against REW: the `sampleCount` field name in
`/rta/captured-data` is read defensively, as the existing reader does, and
if REW does not send it the run falls back to timing from Enter with no
`capture_id`. First use should be watched.

### Still open

- `fit_peq_robust`'s local gate has one test (two runs of the real capture).
- acoustic-xo judges one driver at a time; it does not yet pair the two
  drivers at a junction.

## Follow-up, 1.31.0 (2026-11-14)

### What the existing 2026-07-14 captures say without re-measuring

Magnitude-only MMM captures, read with 1.30.0.

| Finding | Evidence |
|---|---|
| The 636 Hz peak is mostly the right midbass | +10.0 dB in the right solo, +3.3 dB in the left; the right is 4.4 dB louder in that band |
| The 114 Hz hump is the right midbass too | +3.9 dB right, a 3.1 dB dip left |
| "Bass heavy" is the midbasses, not the sub | at 100 Hz the midbasses are 11 dB above the sub |
| Level trims alone do little | every sub trim to -10 dB and tweeter trim to -8 dB tried on the solos: target error 3.80 to 3.70 dB (sub -10, tweeters -1); the power sum of the solos matches System Sum to 0.6 dB rms |
| Sub and midbasses do not add in phase | 2.2 dB below the in-phase maximum at 50 Hz (rho +0.15), 1.3 dB at 62 Hz (rho +0.49) |
| Left and right midbass do not either, 200-500 Hz | 1.4 to 2.1 dB below the maximum (rho 0.23 to 0.43) |
| Low-frequency noise moved between captures | the right tweeter solo reads 41 dB at 50 Hz, the left 27 dB |

The second row of the level finding is why the 1.28.0 treble note was
softened. Above about 600 Hz a moving mic averages two separated sources to a
power sum whatever their alignment, so rho there says nothing (reasoning, not
a measurement).

### bass-optimize: known-answer scenes

Sub = LR 24 dB/oct low-pass at 80 Hz, midbasses = the matching high-pass, five
mic positions with up to 0.25 ms of path difference and 1 dB of level between
them. Each scene runs in under a second.

| Scene | Recommended | Score before to after, dB |
|---|---|---|
| Aligned | leave as is | 0.20 |
| Sub 3 ms late | 2.99 ms on every other channel | 3.90 to 0.20 |
| Sub 2 ms early | 2.01 ms on the sub | 1.79 to 0.20 |
| Sub inverted | polarity flip | 16.49 to 0.20 |
| Late and inverted | polarity flip and 2.99 ms on every other channel | 4.08 to 0.20 |
| Midbasses carry an extra all-pass (90 Hz, Q 0.7) | 4.96 ms on the sub; the all-pass rung scores 0.11 dB better and loses the tie to the simpler tool | 13.52 to 0.31 |

Not run on a car: the repo holds no timed sweeps. The score weights and the
0.2 dB "simpler tool wins" margin are judgement calls.

The hole measure first compared the response with the target's shape as it
stood. Against the house curve's bass shelf a flat sum then read as a 2 dB
hole, and a crossover gap that tilted the bass the target's way scored best.
Level and tilt are now taken out before holes are counted: a 6 dB gap reads
2.17 dB with or without a tilt, a tilt alone 0.00, a 3 dB hump 0.54.

### Still open

- `lr-match` and `stereo-propose` still call the fitter without the
  1/6-octave lens or the local cut gate.
- acoustic-xo judges one driver at a time.
- No two-run benchmark case; nothing in the benchmark covers acoustic-xo,
  the loudness match or bass-optimize.

## Follow-up, 1.32.0 (2026-11-15)

### lr-match image mode on the 2026-07-14 solos

Mismatch is the weighted rms of left minus right at 1/6 octave, after each
mode's broadband trim, before and after its cuts (the same measure for every
row).

| Solos | Mode | Cuts proposed | Mismatch, dB | Sum roughness, dB |
|---|---|---|---|---|
| Midbasses, 150-2000 Hz | target (1.31.0) | left 153 Hz Q4.2 -4.00; right 270 Hz Q6.4 -2.50 | 3.40 to 3.03 | |
| | image, no `--confirm` | left 808 Hz Q4.0 -1.75 | 3.45 to 3.31 | 2.31 to 2.30 |
| | image, `--confirm` pair and full system | left 155 Hz Q8.0 -4.75; left 809 Hz Q8.0 -2.75; right 646 Hz Q7.0 -3.75 | 3.45 to 2.75 | 2.31 to 1.97 |
| Tweeters, 3000-16000 Hz | target (1.31.0) | none | 3.26 to 3.26 | |
| | image, no `--confirm` | left 5824 Hz Q4.0 -1.00 | 3.26 to 3.24 | 1.64 to 1.56 |
| | image, `--confirm` pair and full system | left 8492 Hz Q7.2 -3.00; left 5827 Hz Q6.7 -1.50; right 10931 Hz Q6.4 -2.25 | 3.26 to 2.98 | 1.64 to 1.38 |

Left over after the confirmed run: midbasses 7 quiet_side_dip, 2 loud_side_peak, 0 broad_balance; tweeters 5 quiet_side_dip, 1 loud_side_peak, 2 broad_balance. Most of what
remains is a dip on one side, which no cut can fix.

Known-answer cases (both sides on the target otherwise): a +8 dB peak on the
right alone is cut on the right at its own frequency; a dip on the left
draws no cut and is classed `quiet_side_dip`; the same peak on both sides and
a 3 dB level offset draw no cut; a narrow (Q 8) peak is cut narrower than Q 4
only when a confirming capture shows it.

Three things changed during the build, each because the first version failed
on the real solos: the trend window went from 1.5 to 3 octaves (a 0.7-octave
hump was being read as trend, and the cut beside it as digging); the cut is
now shaped by the side's own peak and scaled to the mismatch (bin by bin it
landed 4% above the peak, in the dip beside it); and `--max-q` became
`--confirm`, so a narrow cut rests on evidence instead of a setting.

Not heard, and not re-measured: every figure here is a prediction from
magnitude captures.

### propose shelf check on the 2026-07-14 System Sum

| Move | Target error, dB |
|---|---|
| As measured | 3.80 |
| High shelf -5.5 dB at 7000 Hz (Q 0.7), modelled on the system response | 3.56 |
| Best tweeter level trim, modelled as a shelf at 3 kHz (-1.5 dB) | 3.72 |
| Tweeter trim -4 dB, computed from the solos (1.31.0 analysis) | 4.06 |
| PEQ as measured, 6 bands, cancel check on the midbasses | 1.39 |
| Shelf first, then PEQ (`--shelf-first` preview), 8 bands | 1.01 |
| PEQ as measured, cuts only | 1.97 |
| Shelf first, then PEQ, cuts only | 1.93 |

The shelf's gain over a trim is clear; its gain in the final result depends
on whether a boost at 2-2.5 kHz is allowed. A first version let one narrow
peak at 8 kHz draw a shelf; the cut is now limited by the lower-quartile
excess of the range it lowers in full, and that case reads `not_needed`.

### Still open

- `stereo-propose` and `lr-match` target mode still call the fitter without
  the 1/6-octave lens or the local cut gate.
- `verify` cannot check a shelf; a shelf written alone is confirmed by
  running `propose` on the new capture (the check should read `not_needed`).
- The shelf check covers the top end only, and models a level trim.
- acoustic-xo judges one driver at a time.

## Follow-up, 1.33.0 (2026-11-15)

The newer tools were reachable only by someone who knew their names. `next`
now lists them, `propose` attaches the shelf preview by itself, and the
report carries the order to act in.

### What `next` lists for the 2026-07-14 folder

| Given | Listed and run as printed |
|---|---|
| The folder alone | analyze, propose, listening-level, coherence (midranges), lr-match target and image (midranges, 150-1399 Hz), finish |
| Plus a tune and `--dsp-rate` | the same, and acoustic-xo for the four left/right solos and the sub; refine waits for `<channels>` |

The tune in the second row was made up for the test (two-way and a sub, with
crossovers the real car may not have), so its acoustic-xo verdicts say
nothing about the car. The tweeter set is not compared at all: one of the
three files was exported with 1/48-octave smoothing. `blocked` now says so,
and that a new export is enough.

### The band a driver pair is matched in

| Midrange solos | Band | Trim | Cuts | Mismatch, dB |
|---|---|---|---|---|
| target mode (1.32.0 line) | 300-6000 Hz, the default | left -1.15 dB | right 1437 Hz Q6.6 -4.00; right 309 Hz Q6.7 -2.50 | 2.78 to 2.58 |
| target mode (1.33.0 line) | 150-1399 Hz | right -0.71 dB | right 271 Hz Q5.9 -2.25 | 3.09 to 3.02 |
| image mode (1.33.0 line) | 150-1399 Hz | right -1.22 dB | left 155 Hz Q8.0 -4.75; right 645 Hz Q7.5 -3.50 | 3.61 to 3.10 |

REW's level notes put the right midrange 1.0 dB A above the left (59.2
against 58.2). The default band reaches past 3 kHz, where both are in
their stopband, and the trim came out on the other side. The mismatch
figures are not comparable between rows: each is taken over its own band
after its own trim.

Correction to 1.32.0. The three image-mode cuts reported then (3.45 to
2.75 dB) used a 150-2000 Hz band chosen by hand. The third, left 809 Hz Q 8,
was kept because the confirming captures showed that peak by 1.4 dB against
a trend that ran into the roll-off. With the band ending at 1700 Hz they
show it by 0.9 dB and at 1399 Hz by 0.3 dB, under the 1.0 dB a narrow cut
needs. Two cuts remain.

### The shelf route on the real capture

| Route, predicted target error in dB | As `next` prints it (5 bands) | `--max-bands 8` (the 1.32.0 figures) |
|---|---|---|
| As measured | 3.80 | 3.80 |
| PEQ alone | 1.53 | 1.39 |
| Shelf alone | 3.56 | 3.56 |
| Shelf, then PEQ | 1.40 | 1.01 |
| Gain of the shelf route | 0.13 | 0.38 |
| `route` | `peq_alone` | `peq_alone` |

Both gains are inside the 0.5 dB margin the report judges candidates by, so
the shelf is reported as optional. 1.32.0's note said to write it first. A
first version of this release used a 0.1 dB floor and called 0.13 dB "the
better route"; that floor is what `mmm-compare` uses only once repeatability
has been measured, and one run resolves 0.5 dB. The route goes to the shelf
when the band budget is short: with two bands, two peaks and a top end 6 dB
hot, 1.29 dB against 0.30 dB.

### Found on the way

- `finish --sub` was given `Sub Midbass Both` when a `Sub` capture existed
  as well (it came first in the list). It is now given the sub alone, or
  nothing.
- `lr-match` told the reader to put the trim on every channel of the louder
  side even when its two captures were one driver's solos. It now reports
  `meta.scope` and says the trim is that driver's; a band that leaves the
  pair's passband draws a warning.
- A sweep exported by `rew_api.py export` has no Format line and was listed
  as a moving-mic capture. It is now known by its stated timing reference.
- With sweeps at several mic positions, `imaging` took the last one
  listed. It now takes position 1.

### Still open

- Nothing in this release has been run on a car or heard.
- `bass-optimize` and `acoustic-xo` are listed from names. A capture named
  outside the plan's pattern is not placed, and the channel is a guess
  unless the name carries it or the tune leaves no choice.
- Preferring image mode's cuts over target mode's rests on one pair of
  solos.
- `next` does not set the band budget: `propose` runs at its default five
  bands whatever the tune has free.
- The list is run by the agent, one command at a time. There is no single
  command that runs it all and merges the findings.

## Follow-up, 1.34.0 (2026-11-16)

Three items left over from 1.33.0, done on a synthetic folder and the
2026-07-14 capture. Nothing was run on a car.

### Proposals fitted to the tune's free slots

`propose --slots-from <tune>`, listed by `next` whenever a tune is given.
On the 2026-07-14 System Sum (no cancel check), with a made-up tune whose
midbass channels (80 Hz-3 kHz) have the free middle slots shown:

| Free slots on ch0/ch1 | Bands | Predicted target error, dB | `slot_check` |
|---|---|---|---|
| 8 | 4 (114, 315, 636 Hz, 11.4 kHz) | 2.10 | writable, the same proposal as without `--slots-from` |
| 2 | 3 (127, 633 Hz, 11.4 kHz) | 2.17 | writable, refitted with `--max-bands 3` |
| 0 | 4, unchanged | 2.10 | not writable: fewer bands cannot help a channel with no free slot |

The budget is never raised above `--max-bands`: eight bands against five
was 1.39 against 1.53 dB on the same capture with the cancel check, inside
the 0.5 dB margin.

### `verify` and a written shelf

A synthetic capture with the top end 6 dB hot above 7 kHz, re-captured
with a -5.5 dB shelf at 7 kHz (Q 0.7) loaded: the shelf row reads
`confirmed`, error under 0.5 dB, level aligned below the shelf. Re-captured
without loading it: `reverted_recommended`. Given the shelf-first report
that advised it, `--written shelf` takes the shelf from `shelf_check`.
Checked as bands instead, the report now says `--written shelf` is probably
what was meant.

### S15

`evals/scenarios.json` S15 and `make_fixtures.py`'s `captures/`: seven
moving-mic captures named as `capture-plan` names them. `next` with the
tune and a rate lists ten commands; the nine without a placeholder all run.
The scenario has not been run with a fresh agent.

### Still open

- S15 needs a run in a fresh session with only the skill installed.
- Image mode split one synthetic peak into two narrow cuts where target
  mode used one (see the changelog). The image-mode preference rests on one
  real pair.
- The slot rule (a band goes on every channel whose crossover passes it) is
  conservative near a crossover and counts every channel unless
  `--channels` is given.
- The earlier lists still apply: nothing heard or measured on a car;
  `bass-optimize` and `capture-run` not run against real sweeps or REW.

## Follow-up, 1.35.0 (2026-11-21)

- Image mode's split cut (found in 1.34.0) is fixed: on the S15 folder one
  peak at 640 Hz Q 6 gets one cut (638 Hz, Q 6.0, -2.75 dB; mismatch 0.81
  to 0.28 dB) instead of two Q 8 cuts. The real midrange result is
  unchanged.
- Writers refuse files whose channel blocks (and, for delay and phase
  writes, delay tags) are not one per channel. This is a guard, not VCP support: a VCP file whose virtual
  channels look like ordinary channel blocks would pass it, so VCP tunes
  stay off-limits until a pair of VCP files has been compared.
- The two setup memories, Power Save and optical auto-switching are taken
  from the P SIX DSP MK2 operation manual; none was tried on the unit.

## Not reviewed

The `.afpx` writer, `bass-trials`, `mmm-align` internals, the timing
estimators and most of `methodology.md`.
