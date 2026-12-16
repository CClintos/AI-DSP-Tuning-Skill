# Ranking audible changes

Prefer matching captures of the active preset. Old measurements remain useful
for testing and for the exact state they describe. Do not project them onto a
different preset or sum unrelated exports.

## Use the strongest evidence

1. Hold a candidate that violates a measured regional limit, repeat, feasible
   bank, junction, pan or routing guard. An unavailable check remains unknown.
2. In `stereo-refine`, read `search.primary`. With matching Both, Rest and
   System, compare the worst-case system target RMS change. Otherwise compare
   worst-case centre with Both, then mean solo score when only solos exist.
   The same tonal benefit never earns three votes. Negative changes improve.
3. A primary win must exceed the larger side's margin (at least 0.5 dB or
   twice repeat noise). A balance win requires overall L/R improvement and
   overall or regional improvement beyond that margin, with solo and independent
   stereo increases at most 0.02 and primary increase at most 0.25. This
   allowance accommodates uncertainty in opposite L/R edits. Show the
   trade-off. Next consider a solo win beyond margin if primary rises at
   most 0.02. Last consider deletions with no increase over
   0.02 in solo, L/R or primary. Otherwise keep current. These are engineering
   thresholds. Scores are proxies and are not calibrated audibility units.
4. Within each class, sort by primary error change, L/R change, intermediate
   pan, solo and edit count. Inspect `search.reviewed`. A null guard outcome
   means the candidate was never reached. Search is bounded and can miss
   combinations. Confirm a winner with a reserved repeat and matched music.
5. For one existing bank, `refine` checks up to eight feasible moves per
   round against the final anchored scorecard and partner veto before
   choosing. The simplicity credit remains. The junction veto still applies
   to the returned bank. Fresh PEQ fitting retains its own search objective.

## Mono, stereo and bass

For equal-power independent stereo inputs the cross term vanishes. The
pair's predicted band power is proportional to the sum of its filtered solo
powers. This extra case guards target-error increases above 0.5 dB even if
mono is excellent. It is a stress test, not the correlation of every song
or an estimate of where the singer appears. Only use matched linear paths
without shared signal leakage between the measured solo roles.

Full-system bounds intersect two expansions. With P the pair, U the rest,
D the difference, h the mean of filter ratios and d half their difference,
the output equals both U+hP+dD and h(P+U)+(1-h)U+dD. The second form bounds
the remainder with the triangle inequality and is useful where U is quiet.
It preserves frequency-dependent filter response on the measured total.
Both require matching power averages and exclude capture uncertainty.

In `mmm-align`, inspect the worst sliding sixth-octave window and the excluded
mean winner. A small band or sparse data can fall back to individual bins.
Only zero-gain trials compete. A loss larger than the confirmation margin
excludes a setting even with good mean gain. A reduction might help an
existing excess, so review it separately against the measured target.
Optional gain trials show gain alone and timing relative to that gain.
Never apply a modelled delay without confirming it. If timed impulses exist,
check bass decay in musical_checks.md. MMM magnitude alone cannot prove it.

## Listening and replay

Listen separately for vocal tone, image position across pitches, attacks,
bass-note evenness and rattles. Randomize labels, match levels independently
of the edited band and reserve tracks. Include identical pairs. Record
whether a difference repeats before recording preference. In `prefs`, use
a verified --context for one listener, baseline, level and environment.
An interval outside tested values calls for more comparisons. A preference
must not override a physical guard. Legacy unverified logs are exploratory.

For two existing measured presets start with `mmm-compare` on matched System
repeats, then repeat by role. Use --objective shape for intentional EQ cuts
and balanced for handovers where level matters. Include a stereo report
only when the second preset implements the recorded selection.

For `corpus-check` add these optional fields to a version 1 session. Keep
the original before/after and target hashes. The report is the unmodified
JSON output of stereo-refine. Assert after_is_proposal only after checking
the applied bank and state yourself.

```json
{
  "stereo_report": {"file": "pair.json", "sha256": "<SHA-256 of report>"},
  "after_is_proposal": true,
  "blind_trials": [
    {"track":"voice","preferred":"after","level_matched":true,"blinded":true},
    {"track":"bass","preferred":"after","level_matched":true,"blinded":true},
    {"track":"control","preferred":"tie","level_matched":true,"blinded":true,"sham":true}
  ]
}
```

Replay recomputes selection from saved eligible metrics and guard outcomes.
It cannot rerun the acoustic search, validate the operator's declaration,
or estimate a rejected edit's sound. Controlled listening gives one vote
per track, requires a strict majority on at least two tracks and treats a
choice on an identical pair as inconclusive. Track counts are descriptive.
Use controlled_listening and stereo_replay separately from raw trial totals.
Keep development and held-out recordings separate. A missing vote is unknown.
