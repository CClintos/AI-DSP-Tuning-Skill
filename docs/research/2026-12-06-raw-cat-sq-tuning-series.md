# RAW-CAt "SQ Tuning Session - Start To Finish" (Parts 1-6), vetted

Source: YouTube channel RAW-CAt, six videos uploaded 2026-12-04, a full tune
of the creator's own car (Helix DSP Ultra XT, REW RTA with a UMIK-2, HolmImpulse
with a loopback for timing). Read from the videos' auto-captions, so wording
can be mis-heard. Timestamps are mm:ss into each part.

| Part | Video |
|---|---|
| 1 | https://www.youtube.com/watch?v=ekFO7LqXcks |
| 2 | https://www.youtube.com/watch?v=myigtGt-Onc |
| 3 | https://www.youtube.com/watch?v=M0znvPz9C28 |
| 4 | https://www.youtube.com/watch?v=gZGUyMqCmMk |
| 5 | https://www.youtube.com/watch?v=sdMPCOCISqE |
| 6 | https://www.youtube.com/watch?v=nrO4rx3N7j0 |

Each idea is checked against acoustics fundamentals, REW's own documentation
and what this skill already does. Verdicts: **adopted** (added to the skill),
**covered** (the skill already does this, often more rigorously),
**disputed** (partly right, with a caveat), **rejected**.

## Adopted

| Idea | Where | Added to |
|---|---|---|
| A peak only in the L+R sum, with both solos clean and timing right, is constructive interference: cut it identically on both sides rather than moving delay | P6 08:34-11:22 | methodology §Classify the problem (new "pair-sum excess" class), gated on it holding across the head area |
| Move the head before cutting something heard; if it comes and goes it is interference at that spot | P6 31:27, 40:17 | methodology §Finishing touches |
| Hard-left / hard-right loudness check to decide level or time for a small residual image pull | P6 16:45-20:21 | methodology §Placing the phantom centre, as a tiebreaker confirmed by `imaging` |
| Butterworth vs Linkwitz-Riley low-pass for level at the corner; choose slopes so the skirt falls below target | P3 04:45-06:20, 23:16; P4 00:31, 06:40-08:43 | methodology §Crossover what-ifs, as candidates for `probe` |
| Level-matching from solos: subs need about +6 dB over one side's solo because L+R sum coherently in the bass; start from the weakest link | P4 22:51-30:13 | methodology §Bass is a level decision |

## Disputed

| Idea | Where | Why |
|---|---|---|
| Slow sine sweep by ear to find frequencies that stand out | P6 38:53 | Good for rattles; poor tonal judge (standing waves, ear most sensitive at 2-5 kHz). Added as a caution in §Finishing touches |
| Rectangular RTA window with REW periodic pink noise played from the head unit | P2 00:36 | REW says rectangular for its periodic noise, but its help gives separate windowed settings when output and input are different devices, which a head-unit file is. The skill's capture profile already flags `playback: "file"` |
| Different tweeter high-pass per side (2500/2200 Hz) to match low-end extension | P2 02:40 | Matches magnitude, but a different crossover per side gives the sides different phase in the image band. The skill models it with `probe` and `pairs`, which reports the trade-off |
| Low crossover acceptable where EQ already cuts the region heavily | P3 01:35-04:13 | True for excursion at those frequencies, but EQ cuts are not protection under clipping or a lost preset. `probe` already checks `hpf_excursion_risk` |
| Avoid boosting a sub near its impedance minimum (draws the most power) | P3 25:27 | Physically sound for amplifier current and voice-coil heat, but a small effect next to the boost itself. Left to `peak-budget` |
| Narrow cancellation: try a boost and remove it if the RTA does not react or something buzzes | P4 10:51-11:55 | Right instinct, wrong order: the skill gates boosts before writing (`boost_gate`, `--cancel-check`) |
| Invert polarity in the DSP for a mid that is "probably wired wrong" | P5 16:53 | Works, but fix the wiring: §Polarity belongs to the driver |
| Align tweeters by impulse onset only and ignore phase above | P5 18:30-20:05 | The mid-tweeter junction is decided by phase in the overlap, and a band-limited impulse can lock onto the wrong cycle. Covered by `junction` and `align` |
| Final 2.2 kHz cut of -5 dB "by preference, not RTA" | P6 33:07-35:22 | A voicing choice, not a correction: a blind, level-matched A/B (`voice-variants`) |

## Covered already

- Noise floor before measuring, and the driver 25-30 dB above it (P2 05:48): §The moving-mic noise floor, `--ambient`.
- Re-measure after EQ at a higher level, finding a 45 Hz peak hidden in the noise (P4 16:37-21:41): ambient SNR gating, `capture-audit`.
- All-pass on the midbass helped that pair but worsened the sum with both subs (P6 01:44-05:07): §Three sources below 200 Hz, `bass-optimize`.
- Pair summation check by playing one side and adding the other (P6 00:03): cancel-check triple, `coherence`.
- Phase decides bass alignment and narrow band-passes make impulses look inverted (P5 02:23, 05:46, 10:22): §Reading a junction.
- Re-time after EQ, because EQ moved the delay that fitted (P5 08:41): §Tune order.
- A 180-degree all-pass is not a polarity flip (P5 11:57-13:31): correct (a 2nd-order all-pass is -180 degrees only at its centre, a polarity flip is 180 degrees at every frequency); `probe` and `bass-optimize` already model them separately, so nothing added.
- Moving the image at one frequency band with a broad cut on one side (P6 21:25-25:41): `finish` imaging per instrument, `lr-match --mode image`.
- Net boost against channel headroom rather than per-band boost (P2 20:47-29:46): `headroom_report` with output level, `peak-budget`.

## Rejected

- Unsmoothed 1/48-octave auto-EQ with flatness 1 dB, max boost 9 dB and as many bands as needed, on the grounds that more bands cost nothing (P2 21:17; P3 09:58-12:04). Narrow bands fitted to one capture chase position-specific detail. Against the skill's restraint doctrine and its held-out validation.
- Generic "safe" starting crossovers (midbass 80-90 Hz, mid 300-350 Hz, tweeter 3-4 kHz) (P2 05:17). `first_tune.md` deliberately takes protection from the driver and amplifier makers, not a generic example.
- "Generate measurement from predicted" in place of re-measuring after a crossover change (P3 07:21). Fine for planning; the skill keeps predicted and measured apart (hard rule 7). The creator re-measures later himself (P4 16:37).
