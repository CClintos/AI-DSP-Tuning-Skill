# Tuning changes with an audible purpose

Start with [musical checks](musical_checks.md) for saved captures and optional
listening, quadrature, vibration and vocal-load tests.

## Measured finalist study

`pipeline.py audible-study --spec study.json --out study-report.json` joins the
next set of audible decisions in one version-1 manifest. It reads files beside
the manifest, reports JSON only, and never writes a tune. Supply only the
sections you have measured. A missing section is unknown, not a passing test.

```json
{
  "version": 1,
  "workload": {"trials": [{"name": "xo-a", "baseline": "base-multitone.txt",
    "candidate": "xo-a-multitone.txt", "unexcited_hz": [400, 410, 420, 430, 440, 450, 460, 470],
    "baseline_fundamental": "base-output.txt", "candidate_fundamental": "xo-a-output.txt",
    "noise_floor_db": -80, "band_hz": [400, 470]}]},
  "stability": {"trials": [{"name": "xo-a", "cold": "cold.txt",
    "warm": "warm.txt", "recovered": "recovered.txt", "band_hz": [40, 10000]}]},
  "crossovers": {"baseline": "base-system.txt", "target": "default",
    "candidates": [{"name": "xo-a", "measurement": "xo-a-system.txt",
      "probe_report": "probe.json", "variant": "xo-a",
      "quality_report": "xo-a-quality.json"}]},
  "bass_area": {"positions": [
    {"sub": "sub-centre.txt", "front": "front-centre.txt", "together": "sum-centre.txt"},
    {"sub": "sub-offset.txt", "front": "front-offset.txt", "together": "sum-offset.txt"}]},
  "stage": {"trials": [
    {"track": "vocal-a", "preferred": "candidate", "level_difference_db": 0.1},
    {"track": "vocal-b", "preferred": "candidate", "level_difference_db": 0.1},
    {"track": "vocal-a", "preferred": "baseline", "level_difference_db": 0.1},
    {"track": "vocal-b", "preferred": "candidate", "level_difference_db": 0.1}]},
  "volume": {"levels": [{"name": "quiet", "trials": []},
                         {"name": "normal", "trials": []}]},
  "rattles": {"events": [{"excitation_hz": 80, "repeat_confirmed": true,
    "suspected_location": "left door"}]}
}
```

The multitone captures must use **identical native frequency bins**, and
`unexcited_hz` must name real, unexcited bins in both exports. Keep the source,
stimulus spectrum, crest factor, mic, route and output level fixed. The
two fundamental/output captures provide the level difference over the common
100-1000 Hz portion and must be within 1 dB; compare residuals only after
that level correction. At least 80% of bins must
resolve 10 dB above it. A 3 dB median residual change is a conservative
engineering decision margin, not a universal distortion audibility threshold.
REW's dual-tone/multitone RTA exports can supply the spectra.

For `stability`, measure cold, after an explicitly recorded playback duration,
and recovered at the **same input and fixed mic**. The report flags a median
loss greater than 0.5 dB as a time-dependent change. Check source/DSP limiting
before attributing it to voice-coil heat. Do not assume a single sweep proves
sustained output stability.

For `crossovers`, first make bounded variants in `probe` with all affected
junctions and local head positions. Manually load each candidate crossover in
PC-Tool and capture the actual full-system response. The skill changes a
crossover only through a confirmed `crossover_freq` edit, never by disabling or
re-typing one. Provide a matching `quality-check` report with measured compression
or distortion evidence. The candidate is held when any probe position trades
off/rejects, measured clean-output evidence is missing or holds it, the measured
tone gain is below 0.25 dB, or a supplied multitone/warm-output trial with
the same name regresses. The 0.25 dB is a ranking margin, not proof of
audibility. Confirm the survivor by blind, matched-level listening.

`bass_area` runs the existing timed sub/front/together prediction at each
listed point around the *same driver's head*, with identical trial settings.
It selects by the worst position's score gain; every position must improve by
more than 0.25 dB with no veto. Repeat MMM after loading the trial. Do not
average solo phase or imply the predicted sum is a measurement.

`stage` records at least four blinded, matched-level preferences across at
least two tracks; `volume` repeats that protocol at named listening levels.
Use `voice-match` on actual system captures for each preset/level before trials
and verify the match by ear. A 3-of-4 result is a practical repeat check,
not statistical proof. The report does not calculate a binaural image angle.

`rattles` triages **repeat-confirmed** excitation frequencies to a physical
inspection and repeat recording/listening after one reversible intervention.
The event can be a trim buzz, enclosure leak or driver problem. No ordinary
THD export is represented as specialist rub-and-buzz detection. A mechanical
symptom takes priority over another EQ filter.

## Choose the correction path

- **An existing tune:** start with `refine`. Add `--partner other_side.txt` for
  target-supported L/R constraints, and `--limits quality-report.json` for
  measured clean-output limits from this driver, preset and playback level.
- **Shared front-system voicing plus different side faults:** use
  `stereo-propose`. It proposes a common bank plus limited side-specific cuts.
- **Bass handover:** use `bass-trials` with timed solos and an actual together
  measurement. It ranks small relative changes by tonal fit, not maximum output.
- **Final preference:** create small bass, presence or treble alternatives with
  `voice-variants`, capture their actual system responses, then use `voice-match`
  before a blind listening comparison.

All proposal/trial commands produce reviewable JSON and write no tune. Existing
plan/apply confirmation, original preservation and phase/EQ separation still apply.
None of these scores establishes an audible improvement without loaded-tune
measurements and matched-level listening.

## One reference through fitting and verification

`validated_anchor_offset` keeps the usual mid-band anchor unless independent
100-250 Hz and 4-10 kHz bands support a bounded correction. Each needs at least
24 trusted bins and a 10th-90th percentile spread no greater than 1.5 dB; their
levels must agree within 0.75 dB. Only an anchor discrepancy of 0.5-3 dB can be
corrected. These are conservative engineering guards, not a universal acoustic
model. If references disagree, are rolled off or unsupported, the old anchor is
retained. Broad bass/treble preference therefore cannot freely move the anchor.

This fixes the two known-answer cases (compensating boosts and a missed 500 Hz
cut). It also handles a mid-band over-cut when both references agree. A solo
whose judged band lies outside the session reference still anchors inside its
own passband. Pipeline refinement freezes that baseline anchor for every
candidate and the final judging report. The low-level `refine_bank` API retains
legacy shape-only behaviour unless `fixed_anchor=True` is selected.

Never interpret the nuisance reference as an actual output-gain adjustment.
Channel level remains a separate, measured decision. Apply any real gain change
explicitly and include it in subsequent system measurements.

## Joint L/R correction

For an existing tune, use `stereo-refine` to assess both banks together:

```text
pipeline.py stereo-refine --afpx current.afpx --left-channel 0 --right-channel 1 --left L1.txt L2.txt --right R1.txt R2.txt --dsp-rate 96000 --band 700 5000 --out joint.json
```

Channels and rate are placeholders. Each selected channel needs its own
left/right solo measurement through that exact bank; do not use a whole
half-system capture to justify editing one driver. Each side needs at least
two independent full MMM passes at identical playback level and mic coverage.
A left/right-only cut from one date is a trial: say so, or confirm the same
error on a second date first.
Known same-source IDs and duplicate traces are rejected; unknown provenance
requires operator confirmation. Repeats are pooled in power without separate
left/right normalization. Fixed-position phase data remains separate.

This bounded search considers keeping, removing, relaxing, and small frequency,
Q or gain refits of existing bells, including paired moves. It uses the same
fixed-anchor scorecards for selection and reporting. Every pass must avoid
regional regression. The default searches the measured part of 200-5000 Hz
at least a third octave inside both electrical crossovers. Explicit --band
still controls the search. Check 200-700 and 700-5000 Hz separately where
supported, with an additional local check across the whole fit band. Changes must beat measured repeat disagreement and a 0.5 dB decision
floor; neutral removals have a 0.02 dB simplicity tolerance. These are engineering
margins. Search is limited to eight edits, six ordinary moves per side
and opposite gain trials on overlapping cuts. Retain three alternative banks
per edit count. Small steps can combine, but compare the completed candidate
against the original. Check supplied timed junctions on finalists in order.
If one fails, try the next. This is a bounded search with no global guarantee.
Without Both or both junction reports, hold edits for review.

For existing overlapping cuts, try splitting the local signed L/R residual
between the channels, and a smaller step, capped at 1.5 dB per side in
quarter-dB increments. Both edits count. No fixed relaxation percentage.
Every candidate, including ordinary single moves, must keep the increase in
absolute ERB-smoothed L/R difference within 0.5 dB at every frequency in the
fit band for every combination of passes. Report worst_local_lr_increase_db
and peak_mean_solo_change_db. The latter is the maximum absolute change of
mean solo dB, not the coherent sum. Keep paired edits together. Verify the
actual pair and system sum independently.

### Sensitivity to the stereo mix

After confirming matching MMM path, gain, stimulus, routing and equal
per-channel excitation with identical signals together, run for L/R only:

```text
pipeline.py coherence --a L.txt --b R.txt --together Both.txt --stereo-pair --floor ambient.txt
```

Read stereo_delta_db as modelled change from the measured pair for equal
input powers and real input correlation c of 0 or 0.5. In linear powers
P(c) = L + R + c (Both - L - R). At c=1 this is the measured pair.
The two trim probes simulate lowering A or B alone by 1 dB on the original
identical signal. With g = 10^(-1/20), the A trial has power
g^2 L + R + g (Both - L - R). A trim can increase a cancelling sum.
These probes are not recommendations. PEQ also changes phase, so never use
trim estimates to predict PEQ skirts.
Do not use on crossover partners, mixed mono feeds or different presets.
A missing floor leaves noise uncertain. Missing or mismatched smoothing,
impossible sums and incomplete passbands withhold estimates. If a broad dip
disappears on independent input, hold any EQ aimed at that dip and compare a
centred voice with wide stereo material at matched level. Do not flatten the
difference, infer arrival time, or infer image position. The actual recording
can have unequal levels and complex correlation. The mix report is descriptive. Stereo refinement separately uses the
measured pair to protect centred and intermediate pan positions.

Supply `--left-limits` and `--right-limits` for measured clean-output ceilings.
Without them additional gain, including removing cuts, is capped at 3 dB.
Use `--left-junction-spec` and `--right-junction-spec` with the existing timed
neighbour schema and matching DSP rate. Each side's incremental transfer is
checked separately, conservatively; supplied evidence only covers named
junctions. Missing or failing evidence yields `hold_for_review`. The report
names channel and slot for every edit and writes no tune. Review edits through
plan/apply. Then remeasure left, right and both playing and compare mono vocals
at matched level through normal head movements.

`stereo-propose --dsp-rate` also accepts the confirmed rate and uses power
pooling/provenance checks for repeated MMM passes.

```text
pipeline.py stereo-propose --left left1.txt left2.txt --right right1.txt right2.txt --target target.txt --out stereo.json
pipeline.py refine --afpx current.afpx --channels 0 --dsp-rate 96000 --positions left1.txt left2.txt --capture mmm --target target.txt --partner right.txt --limits left-quality.json --out left-refine.json
```

The rate and channel above are placeholders: use confirmed hardware values.
Capture both sides on the same level scale and with the same mic coverage.
Do not normalize one side independently. Each stereo output bank consists of
`common_bands` plus that side's `side_bands`; check available hardware slots.

A robust broadband level difference is first offered as an explicit attenuation
trim on the louder side. The target reference is then fixed for evaluating that
gain change and the remaining tonal corrections. A pure level offset should not
produce compensating PEQs. `lr-match` exposes raw and post-trim mismatch separately.
Common cuts address excess present on both sides. Side cuts must improve target
fit without increasing L/R mismatch materially or digging a new deficit greater
than 0.5 dB. A tonal/L/R score change inside the decision margin recommends `keep_current`.
Filter predictions declare their model sample rate; confirm it for the hardware.
Filters stay broad (Q <= 4) and do not boost a weak side to match an
excess, or cut a healthy side to copy a cancellation dip. `--partner` connects
matching to single/robust fitting and refinement; its post-fit guard vetoes an
L/R mismatch increase greater than 0.25 dB over 700 Hz-5 kHz. Small score changes
inside measured repeat variation remain unproven.

The paired magnitude mean is a per-side objective. It is NEVER the coherent
combined response. Remeasure each side and both together; use timed sweeps for
junction analysis and listen to mono vocals through normal head movements.
Existing filters are part of the measured baseline; use refine for edits or
removals rather than treating a residual stereo proposal as a replacement bank.

### Crossover-neighbour guard

Propose/refine also accept `--junction-spec junctions.json`. Use the existing
probe schema (`dsp_sample_rate_hz`, `drivers` or `positions`, `junctions`, optional
`pairs`) plus `apply_to`, a list of the driver names receiving this correction.
Paths resolve beside the spec. Each affected junction needs explicitly timed,
phase-valid data over its full one-octave neighbourhood on either side.

The guard evaluates the additional filter cascade, including the inverse of the
old bank for refinement. A rejected/tradeoff result at any supplied position
holds the proposal and withholds refinement plan edits. A common identical filter
on both neighbours should preserve alignment; a one-sided tonal correction can
change it. Missing neighbour evidence remains unknown. Include every junction
and L/R pair touched by the selected channels, then confirm the full system by
measurement. This guard does not authorise a phase or crossover write.

## Measured clean-output limits change the fit

Pass a `quality-check` report using `--limits` on propose, refine or bass-trials.
A measured compression band forbids additional gain there. Candidate fitting
penalizes the complete additional-gain transfer; final quantized banks are checked
again (0.1 dB tolerance). Removing an existing cut also raises output, so it is
subject to the same ceiling. Cuts elsewhere remain available.

For harmonic comparisons, quality manifests may add `distortion_reference`, with
the same `fundamental`, `harmonics` mapping and `noise` fields as `distortion`.
Use captures with the same calibration, mic position, routing and preset context.
Comparison requires fundamental levels matched within 1 dB over 90% of the band,
and at least 80% resolved harmonic coverage above the supplied noise floor. An
absolute harmonic rise exceeding 3 dB becomes a no-additional-boost region.
This is a conservative change detector, not a universal THD audibility threshold.
Unmatched levels and unresolved harmonics remain unknown; they do not prove stress.

Limits apply relative to the preset and playback level used for those captures.
They must belong to the driver/route being fitted. They are not driver power
ratings and do not certify amplifier, transient or higher-volume headroom.
Recreate the evidence after material preset, routing or listening-level changes.

## Sub/front trials

```text
pipeline.py bass-trials --sub sub.txt --front fronts.txt --together fronts_sub.txt --target target.txt --band 40 200 --delays-ms -0.5 0 0.5 --gains-db -1 0 1 --try-invert --out bass-trials.json
```

Solo sweeps must explicitly record a shared timing reference. The captures must
cover the requested band plus a 500-2000 Hz reference. Their predicted solo sum
must match the actual together capture within 1.5 dB RMS WITHOUT automatic level
alignment. Otherwise the search refuses to invent a precise recommendation.

A fixed baseline reference ranks target error, vetoes newly worsened local
features greater than 2 dB, and rejects a reference-band shift greater than
0.25 dB. Every trial is compared with the model's own UNCHANGED prediction
(`baseline_score_db`), not with the measured capture
(`measured_baseline_score_db`): otherwise the permitted model error is counted
as part of every change, and even the zero-change trial fails the guards. A trial must improve the score by more than 0.25 dB to be offered.
These margins are engineering heuristics; no candidate is called measured proof.
Search is bounded to 100 candidates, relative +/-10 ms and +/-6 dB. Negative
relative delay is only feasible where the existing allocation permits it.

Confirm the specific trial before writing a delay or gain change. Polarity is
still a manual PC-Tool trial. Keep phase-domain and EQ-domain writes separate.
Capture fronts+sub again with repeated MMM and use `mmm-compare` for tonal
confirmation. This checks one bass junction; any additional junction touched
by a shared channel must also be checked with `probe`.

## Preference at matched loudness

Keep a context JSON beside the A/B logs, for example:

```json
{"listener":"driver","baseline_sha256":"replace with 64 lowercase hex characters","level_db":80,"environment":"parked"}
```

The hash identifies the unchanged baseline tune; `level_db` is the listening
SPL used for the session, and environment is `parked` or `driving`. Pass the
same file to `ab-result --context context.json` when recording choices and
`prefs --context context.json` when learning preferences. Use a new context
for a changed baseline, listener, level or environment. Context selection
requires an exact match and excludes legacy/unlabelled entries. Mixed contexts
without an explicit selection fail rather than pool preferences. Legacy-only
logs remain usable with unverified scope. This extends the existing voicing
learner; it does not predict how preferences transfer between contexts.

Context-bound entries also require the generated variant manifest to record
matching baseline and candidate SHA-256 hashes. Older unbound context entries
are skipped when learning a selected context. Fresh A/B keys carry a persistent
run ID: recording one key twice is idempotent; use a fresh key for a new session.
The log is written atomically, and report output cannot replace it. The exact
two-sided preference test assumes a fixed number of choices; exploratory or
repeatedly inspected choices do not establish that statistical interpretation.
Variant metadata records the applied gain after hardware limits; unequal
effective changes across channels require separate variants.

Joint refinement also applies recorded per-channel vehicle restrictions and
limits newly deepened ERB deficits to 0.5 dB. A repeat playback-level spread
above 0.75 dB requires resolving level or microphone coverage first. Candidate
feasibility is checked before the shortlist. The original Q is preserved for
gain-only and frequency-only moves.

`voice-variants` now also accepts `--presence-db -1 1 --presence-channels ...`
(default 2.2 kHz broad PEQ). It requires a free PEQ slot. Existing bass/treble
variants remain available. Avoid adding a preference filter just to improve a
technical score.

```text
pipeline.py voice-match --baseline current_system.txt --candidates warm=warm_system.txt clear=clear_system.txt --out level-matches.json
```

Measure the same broadband test signal, source gain and mic method for every
actual system preset, with common 40 Hz-16 kHz coverage. The returned measured
loudness change supplies `ab-make --loudness-db` and the attenuation of the louder
copy. This weighted-energy estimate still needs a listening check; it is not
program-specific loudness or a preference prediction. It replaces the assumption
that a shelf applied to selected channels changes the whole system identically.

Retain a variant only if the blind, matched-level preference repeats across
several familiar tracks at the volume the tune is intended for.

One MMM run can support a large provisional trial, but repeatability fields remain
null/`unverifiable` until independent repeats exist. A legacy assumed-noise option
in a comparison command does not turn missing repeat captures into measured certainty.
