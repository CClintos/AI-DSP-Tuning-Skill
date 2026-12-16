# Which tune should win?

## Research and validation for Helix REW Tuner 1.39

**Decision.** Keep moving-microphone measurements (MMM) for repeatable tonal work. Choose a single primary tonal observation. Preserve the other observations as evidence against a bad edit. Treat dynamics and imaging as separate questions. This changes which edits can win even when the input files stay the same.

### What two similar graphs conceal

Take two channels that combine to the same measured mono level. One system can achieve it with similar solo levels. Another can have a dominant side and a different amount of cancellation. For an identical mono input the sum power is L + R + 2 Re(C), where L and R denote solo powers and C the cross spectrum. With equal-power, independent input signals the expected cross term is zero. Two systems can agree in the first comparison and diverge in the second. Three matched MMM measurements constrain the real part of C. They cannot determine its imaginary sign. Neither comparison measures the arrival cues at each ear.

As a concrete example, let L = R = 1 and Re(C) = 0. Mono power is 2. With L = 2, R = 0.5 and Re(C) = -0.25, mono power is still 2. The independent-input result has risen from 2 to 2.5, about 0.97 dB, and the solo imbalance is about 6 dB. If that imbalance varies by pitch, listen for instability in vocal placement. A second example is identical steady-state bass at one volume with different decay or compression. A tone correction cannot be credited for resolving either without evidence.

### Evidence translated into decisions

| Evidence | What it changes in practice | Limit |
|---|---|---|
| [Kassier and colleagues, vehicle evaluation, §5.5](https://aes.org/publications/elibrary-page/23423.pdf#page=9) found r = 0.89 across 490 vehicles between overall listener ratings and a composite of spectral, spatial and dynamic ratings. Vehicle artefacts were evaluated separately. | Give tone, placement and transients independent listening questions. Treat rattles as a fault to isolate. | Correlation among listener ratings does not identify acoustic metric weights or prove a preference between nearby EQ settings. |
| [Virtual listener panel](https://aes.org/publications/elibrary/elibrary-page/?id=23419) used 1,177 systems, 237 held out, and predicted timbre distributions. | Report uncertainty and disagreements. Keep an inconclusive outcome. | Even extensive array data here targeted a single attribute. An MMM curve cannot certify overall quality. |
| [Sprinkle, spatial averages](https://www.aes.org/e-lib/download.cfm/22302.pdf?ID=22302#page=6) compared moving and static measurements. The reported moving averages were comparable to averages of 16–32 positions in those rooms, with more variation at low frequencies. [Radlovic, Williamson and Kennedy](https://users.cecs.anu.edu.au/~rod/papers/2000/00841213.pdf) analysed how positional changes degrade inverse correction. | Preserve repeated MMM passes, isolate unsupported gaps and test decisions on the intended head area. | Small-room work cannot determine the required number of points in a car. Repeating the same biased path can reproduce the same bias. |
| [Bücklein](https://aes.org/publications/elibrary-page/?id=10291) found peaks generally more conspicuous than equivalent dips. [Toole and Olive](https://aes.org/publications/elibrary/elibrary-page/?id=4915) found dependence on frequency, Q, stimulus and listening conditions. | Keep an asymmetric peak/dip cost, estimate width at interpolated half height in log frequency and spread the extra penalty across that lobe. Remove the automatic masking discount derived from target residuals. | A local residual measures shape. It does not give the excitation produced by the music. Existing weighting constants remain heuristics. |
| [In-car panning study](https://aes.org/publications/elibrary/elibrary-page/?id=22858) tested real and panned sources. [Off-centre listening study](https://aes.org/publications/elibrary/elibrary-page/?id=23294) examined uncertainty and time/level cues. | Check mono, intermediate pans, L/R mismatch and an independent-input case. Audition a dry voice across pitches. | These are risk checks. A physical centre angle, apparent width or image depth cannot be recovered from a single moving mic. |
| [Mouterde, Epain and Corteel, sound reinforcement](https://www.l-acoustics.com/wp-content/uploads/2025/08/Audience_Effect_in_the_Low-Frequency_Range_Part_2__Impact_on_Time_Alignment_of_Loudspeaker_Systems__doc.pdf) observed changed LF alignment under different occupancy conditions. [Fazenda et al.](https://aes.org/publications/elibrary/elibrary-page/?id=16324) linked preferred modal treatments with faster bass decay in a listening room. | Compare handovers under matched conditions. Separate timing and gain, inspect losses across contiguous notes, use the existing impulse review when comparable sweeps survive. | The live study does not validate a car-specific delay, window width or loss threshold. Magnitude-only RTA exports cannot yield a decay measurement. |
| [Automotive distortion work](https://aes.org/publications/elibrary/elibrary-page/?id=23396) describes the resolution trade-offs of spatial averaging. [Automotive objective measurement review](https://aes.org/publications/elibrary/elibrary-page/?id=22865) covers separate vehicle features. | Reuse matched level-step captures with the existing dynamics check. Keep the commanded level difference intact. A persistent shortfall merits a source, limiter, driver and mic check before more boost. | A shortfall does not identify the component. A single MMM level cannot prove clean output. |
| [In-car preference study](https://aes.org/publications/elibrary-page/?id=17950) found wide listener variation. [Driving condition study](https://aes.org/publications/elibrary/elibrary-page/?id=22639) found repeatable individual preferences under similar conditions. | Keep verified listener, preset, level, environment and optional genre together. Mark uncertain and extrapolated fits. | A group-average bass setting is not a prescription. No automatic taste change from legacy logs. |
| [ITU-R BS.1116-3](https://www.itu.int/dms_pubrec/itu-r/rec/bs/R-REC-BS.1116-3-201502-I%21%21PDF-E.pdf) uses controlled small-impairment comparisons with a hidden reference. [Nielsen et al.](https://www2.imm.dtu.dk/pubdb/edoc/imm6848.pdf) illustrate learning settings from pairwise judgements in another audio domain. | Separate raw votes from verified blind, matched-level comparisons. Let each track contribute one vote and include identical pairs. | This is an informal adaptation. A majority is descriptive, with no statistical significance claim. The hearing-aid study provides no automotive sample-size rule. |

### Selection in this release

- Stereo refinement now gives precedence to a bounded whole-system improvement over the measured pair, then solos. It tries candidates from different shortlists. An edit can win without clearing the solo improvement threshold. Physical and regional rejection checks remain in force. The new second bound is strongest when the rest of the system is quiet. See the workflow reference for the derivation.
- One-bank refinement rechecks up to eight feasible moves each round using the final tonal scorecard, its reference level and partner guard. The untouched bank remains available. A new fit from scratch still uses a separate search objective. A good final veto cannot recover every candidate eliminated by an earlier search.
- The balance exception allows up to 0.25 increase in worst-case primary error only with a strong balance win, solo and independent-input increases no larger than 0.02 and local checks intact. This makes a useful trade visible when phase uncertainty widens with opposed L/R edits. Verify it by listening. The limits and shortlist width are engineering choices.
- At a handover, delay and polarity compete at unchanged gain. An optional gain trial reports timing against the same gain. A sustained sixth-octave loss beyond the confirmation margin excludes the setting. With an existing excess, reduced output can help, so inspect excluded alternatives separately against the target.
- The session replay reads a hashed stereo report, checks the saved eligible shortlist and guard outcomes, then compares the selected edit with the measured before/after session and track votes. It cannot reconstruct data never measured, verify the operator loaded the right preset, or infer the sound of an unplayed alternative.

### Reproducible engineering results

| Stress test | 1.38 | 1.39 |
|---|---:|---:|
| 3 kHz Q15 peak, total score at 48 / 96 / 192 points per octave | 0.785 / 0.655 / 0.577 | 0.616 / 0.612 / 0.606 |
| 78 equal-height peaks, 90th percentile score span over those grids | 0.0394 | 0.0086 |
| Largest score span in the same panel | 0.2212 | 0.0240 |
| Artificial change strictly outside 1–4 kHz support | Rejected | Tie |
| Largest artificial fine-score shift across eight archived exports with only excluded bins changed | 0.2323 | 0 |
| Two-path example, 50–125 Hz | Chose +2.03 dB mean at the cost of 2.53 dB across 50–63 Hz | Hold. Best eligible change was only +0.12 dB |

The direct-function grid test stresses resolution changes. Ordinary import already uses a common grid. Archive testing placed a synthetic 12 dB change outside 250 Hz–4 kHz on every export solely to check boundary handling. That band is not a suggested operating range for those drivers.

In **200 seeded two-path simulations**, 168 highest-mean settings cleared a 0.6 dB gain threshold. Of those, 31 broke the 0.6 dB local-loss limit. The revised search found 21 qualifying alternatives and retained the original in 10. The worst accepted window moved from −4.58 to −0.60 dB after rounding. These are constructed fields with known cross spectra. They test the decision rule, not capture reliability or the prevalence of problems in cars.

In a separate two-filter case the predicted worst-case full-system RMS improved by 0.637 dB with only 0.481 improvement in solo score and unchanged L/R. The new primary rule admitted the edit. Twenty-four seeded complex-field cases checked the tightened bounds against known signal sums. Separate tests hold a flat system, reject a failing junction and preserve the original when no viable edit remains.

The two raw objectives still disagree. Across 2,080 pairwise peak comparisons, reversals moved from 208 to 201. This is why final rescoring matters. It would be misleading to call 201 the number of wrong edits, or to claim that a smaller grid effect sounds better.

### How to get the most out of existing files

| Available data | Strongest practical use |
|---|---|
| Only a system sum | Identify broad target error and neighbouring bass notes. Keep the level reference fixed. No inferred delay. |
| Repeated System sums for two presets | Compare both repeats against both baselines. Use shape for intentional cuts and balanced for handovers with a stable reference band. |
| Repeated L/R and matched Both | Evaluate centre, intermediate pans, independent stereo and regional balance. |
| The above plus Rest and System | Enable the primary system comparison. Rest means all unchanged paths playing with only the edited pair muted. Never subtract dB traces to manufacture it. |
| Four matched timing captures | Compare delay and polarity separately from gain. Verify with an independent repeat. |
| Stored timed sweeps, bass impulses or matched level steps | Reuse them for decay, junction and level-tracking checks. Keep unmatched or missing dimensions unknown. |

For the final choice, keep the original preset, the best supported candidate and at most one credible alternative where the evidence disagrees. Match loudness, conceal labels, rotate order and include a hidden identical pair. Check dry vocals, a bass line crossing the handover, layered stereo and dense transients. Record a tie when unsure. Reserve one track and a separate capture pass for confirmation. Use the same seat, level and operating conditions. Never treat a different car, preset or historical archive as today's baseline.
