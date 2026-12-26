# Polarity-flip captures and `umik-audit`

Read this for three jobs:

- **Did a retune across several channels land?** Go to
  [Did the whole retune land?](#did-the-whole-retune-land). It needs no flipped
  captures.
- **Is the sub or tweeter in phase at its crossover?** That needs a `Normal` and
  an `Inverted` moving-mic capture of the same pair, with one driver's polarity
  flipped.
- **How would a candidate tune score against the loaded one?**

`umik-audit` needs no timing loopback. It reads magnitude only and writes
nothing. Its thresholds are engineering screens, and it was tuned on one
hatchback: trust its physics, not its example numbers.

## Capture

One volume for the whole set, engine off, no smoothing, the same mic path. For
mid/tweeter pairs keep the path compact (12-16 cm along the ear axis). Names
matter: a file the tool cannot place is listed in `captures.not_used` and its
check does not run.

| File name | Signal |
|---|---|
| `Front L Tweeter`, `Front L Mid`, and the same for `R` | either |
| `Front L Tweeter + Mid Normal`, `Front L Tweeter + Mid Tweeter Inverted`, and `R` | either, both files alike |
| `Subwoofer` | the same noise as `System Sum` |
| `Subwoofer Mono`, `Front Midbass Mono` | mono (same noise both sides) |
| `Front Midbass + Subwoofer Mono Normal`, `Front Midbass + Subwoofer Mono Subwoofer Inverted` | mono |
| `System Sum`, `Front Stage`, `System Sum Louder` | stereo uncorrelated noise |
| `System Sum Mono` | mono, same volume as `System Sum` |
| `Ambient`, `Rear L`, `Rear R`, `Road Noise` | generator off / rear only / passenger, on the road |

`Subwoofer` and `Subwoofer Mono` are different captures. The retune check and
the candidate tone score read only `Subwoofer`. Take it even if the plan does
not list it.

`pipeline.py capture-plan --goal polarity-flip` prints the list, and may shorten
`Subwoofer` to `Sub` in the pair names: both are read. `Subwoofer Inverted` or
`Sub Inverted` also works, but only beside a mono `Normal` pair with no stereo
`Normal` pair in the folder. The front midbass and the sub must both be playing.

Export unsmoothed text from REW. Decimal commas, tabs, semicolons, quotes and
UTF-16 are all read. A thousands separator is not.

In a plan without that goal, `System Sum` is mono. Save a mono one as `System Sum Mono`,
or the bass scores read about 3 dB hot. Make the stereo noise with
`test-signal --kind pink-stereo-uncorrelated`. If there is no `System Sum Mono`,
pass `--sum-noise uncorrelated` or `--sum-noise mono` to say what was played.
With `mono` the tone is not scored. Do not cut bass while `tone_scores.warning`
is unresolved. Play the stereo and mono noise from files of matched RMS level
that are longer than the capture, so neither loops mid-average.

To confirm a retune without the whole set, take `System Sum` and the pairs the
change touched. Before moving a sub or midbass crossover corner, or judging the
bass handoff, add the four mono sub and midbass rows above.

## Run

`pipeline.py umik-audit --afpx TUNE --dir FOLDER --dsp-rate <confirmed rate>
--tweeter-fs-hz <data sheet Fs> --mid-fs-hz <data sheet Fs> --out report.json`

- `--afpx` is the tune that was loaded during the captures. The tool cannot
  check that it is the right one.
- The mid/tweeter crossover is read from the tune. Give `--fc-hz` only with no
  tune, when the report says the corners are too far apart, or to plan a new
  crossover.
- Leave out an Fs you do not have. `tweeter_hpf_safe: null` means not checked,
  not safe. Without `--mid-fs-hz` no lower mid high-pass is suggested.
- Without `--dsp-rate`, rear delays are in samples and are not checked in ms.

## Read, in this order

1. `inputs`, `warnings` and `captures`: where each value came from, what was not
   checked, and every skipped file. Tell the user. Check `channel_map` against
   the car. Channels count from 0. On a 3-way front a `Mid` capture could be the
   midbass or the midrange, so front mid crossover and EQ advice is left out and
   `channel_map.warnings` says so. The sub checks there need `Front Midbass
   Mono`: both midbasses, mono noise, midranges and tweeters muted.
2. `solo_levels`: `CORRECTED` means the volume moved and was put back for the
   report only. On `HOLD`, use no L/R, phase or share result built on that solo.
   If `--afpx` or `Ambient` was missing, add it and run again before
   re-measuring. On `NOT_CHECKED`, say L/R results assume the volume
   never moved.
3. `polarity_flip_phase`: follow `Sub_Mids.action`. Each entry in `sub_trials` is
   one trial, not a setting: make it, re-capture the pair, then keep or undo it.
   `within_60_deg_corridor: null` means undetermined, not a pass. If
   `delay_supported` is false, take timed sweeps for `bass-trials` and never
   quote `residual_delay_ms`. Give the user its `how_to_enter`: ms and samples,
   or what to add to every other channel when the sub has no delay left to take
   away.
   `CANNOT_TELL` on a front pair means the tune's crossovers (18 dB/oct slopes,
   for example) put the two drivers about 90 degrees apart, so Normal and
   Inverted read the same. It is not a fault: change neither timing nor
   polarity, and use timed sweeps. Judge the sub at `acoustic_fc_hz`,
   where sub and midbass are equally loud, not at the electrical corner.
   `sub_phase_check` still reports when the solos are missing, but then it uses
   the electrical corner.
4. `tone_scores`: quote noise and mono side by side. The mono score needs
   `System Sum Mono`, or `--mono-ref MONO UNCORRELATED AFPX` from an earlier
   session. A source marked `ROUGH` gives direction only. Bass that is high only in mono is not by itself a
   reason to cut.
5. `candidates` (`--candidate TUNE`, repeatable; needs `System Sum` and a solo of
   every driver, or `--solos DIR TUNE` to borrow the solos): predicted scores on the baseline's fixed 300-3000 Hz anchor. Never
   judge a midrange cut on a re-anchored median: it makes the bands around the
   cut look flatter than they are. `mono_shape_30_100_db` and
   `mono_shape_55_110_db` compare the bass shape. A tune that differs
   in timing, polarity, all-pass, crossover or an unmatched output is
   `NOT_SCORED`. Read `tone_change` before choosing: on a tie, keep the current
   tune. `not judged` means the two tunes are 12 dB or more apart in level, or no
   band had data: check it is the right file. `better` is still a prediction.
   The target is set as loud as the loaded tune, so a quieter or louder tune is
   judged on its shape. **Do not reject a tune on `mixed` alone:** it is closer
   over the whole range, but the band it names gets worse. Fix that band as well,
   or choose by a level-matched listen. `louder_than_baseline_db` is the loudness
   figure `ab-make` needs.
6. `lr_consensus` / `lr_edit` (`--lr-session DIR TUNE`, repeatable): only
   `SUPPORTED` clears a left/right-only edit. It needs the same error on two
   dates; passes from one evening are one date. Each folder needs its own left
   and right: `Front L Normal` and `Front R Normal`, or the four front solos.
   Read `lr_consensus.notes` for any that was not used. `TOO_SMALL`: hold the edit and
   keep the current tune there. Small edits are judged by the same rule as big
   ones, so take out a small one that is held and score the tune again. A change
   under about 0.3 dB, or a small edit on the skirt of a big one, may not be
   listed: check those yourself. `worst_part` names a half octave that gets more
   than 0.5 dB worse on at least one date, often where two neighbouring edits
   run together. `PART_WORSE` means it does so although the region as a whole
   improves. Drop, soften or narrow the filter that acts there and score the
   tune again: another date will not clear it. If `linked_edit_note` appears,
   check the image by ear. A repeatable gap may still be a physical dip: never
   boost the quiet side.

## Other sections of the report

- `eq_health`: `INFO_LARGE_CORRECTION` is not a fault. "Electrical only, not
  judged against the driver" needs a solo before any EQ is removed. Take solos
  with the `--afpx` tune loaded. `Q_LIMIT_VIOLATIONS` is a prompt to check, not
  a fault. Above 2 kHz it lists boosts over Q 2.5 and cuts over Q 4. `propose`
  and `refine` can cut narrower than that, except from a single MMM run. Keep a
  cut that sits on a peak the solo shows.
- `acoustic_xo`: `keep_current` means leave the crossover alone. For
  `change_lpf`, read `assumes_peqs`: with `removed`, never enter the low-pass
  over the present EQ; `not_checked` means the EQ was not supplied. Make one
  trial and re-measure. `MODEL_AT_LIMIT` gives no answer.
- `upfront_bass.xo_search`: only `try_change` is a trial. `at_search_limit` and
  `not_checked` are not recommendations. On `MID_HP_BELOW_FS_FLOOR`, raise the
  high-pass before playing loud.
- `crossover_model`: compare each listed crossover with PC-Tool. If the type
  differs, use no `acoustic_xo` or early/late result for that driver.
- `clean_slate_rehab` (`--rehab`): `NOT_CHECKED` does not mean the driver is OK.
  It does not predict the sum, so re-measure the drivers together.

## Did the whole retune land?

Load the new tune, take `System Sum` again with the same noise as before, then
run `umik-audit --dir NEW_DIR --afpx NEW.afpx --retune-from OLD_DIR OLD.afpx
--dsp-rate <confirmed rate>`.

The old folder needs `System Sum` and a solo of every driver: `Front L Tweeter`,
`Front L Mid`, `Front R Tweeter`, `Front R Mid`, `Subwoofer`, and `Rear L` and
`Rear R` if fitted. If the old solos are missing, take them now through the new
tune and add `--solos NEW_DIR NEW.afpx`. Read `prediction_check`:

- `LANDED`: it fits the prediction. Still check the file name in PC-Tool.
- `NOT_LOADED`: the old tune seems to be playing. Load the new one and
  re-measure. Change no EQ from that capture.
- `CANNOT_TELL` (normal after a small edit) and `NOT_CHECKED` are not a pass.

It does not confirm an equal level change on every channel, or timing,
polarity, all-pass or crossover phase. Use `verify` for a one-channel change.

## Flipping the sub's polarity

The skill cannot write polarity. The user flips it in PC-Tool on every sub
channel, changes nothing else, and saves a new file. Then capture the pair again
in a new folder. `Normal` is now the new setting, and `Inverted` is the old one.
Run with `--phase-before <the earlier folder>` and read the verdicts below.

## Which way is the sub's phase off?

One Normal/Inverted pair gives the size of the phase error, not its sign. Make
ONE reversible phase-only step (a small sub delay, or the corner of a sub
all-pass that is already there), re-capture `Front Midbass + Subwoofer Mono
Normal`, `Front Midbass + Subwoofer Mono Subwoofer Inverted` and `System Sum
Mono` at the same volume (add `System Sum` to see the stereo change), and run
with `--phase-before <the earlier folder>`. Add `--phase-before-afpx <the tune
loaded for the earlier folder>` and the report also gives the signed phase, so
it can say early or late (`signed_phase`). It is a prediction: one trial,
re-captured, before anything is kept. Never bundle EQ into the phase step.

- Raising a first-order all-pass's corner takes lag away (80 to 120 Hz: +22
  degrees at 72 Hz). Lowering it, or adding one, adds lag.

`sub_phase_step_verify` gives the verdict on the step. `sum_change_needed_db` is
how far the sum had to move at the crossover to count. It is larger where the
two cancel, because capture error is larger there.

- `PASS_SIGN_CONFIRMED`: the step raised the sum and the two now add. Keep it.
- `RIGHT_DIRECTION_NOT_ENOUGH`: the step helped, but the two still cancel at the
  crossover. Keep it, take one more step the same way, then re-capture.
- `FAIL_WRONG_DIRECTION`: the step cost level. Go back to the earlier setting.
- `INCONCLUSIVE`: follow `advice`. Either the two already add almost fully, so
  keep the setting you started with, or the change is too small to tell from one
  capture to the next, so repeat the Normal/Inverted pair once.
- `NOT_RUN`: the check did not happen. Tell the user what `advice` asks for.
- The sub is fed by both sides, so a phase fix also moves the stereo sum.

`signed_phase` only says early or late. It never overrules the verdict above: if
the step passed, no more steps are needed. Its advice starts with the way the two
tunes moved the sub. If you moved it the other way, `--afpx` and
`--phase-before-afpx` are swapped.

- `SIGN_RESOLVED`: early or late, with a range and at most one `next_trial`.
- `STEP_TOO_SMALL`, `STEP_NEAR_HALF_CYCLE`: the step cannot show early or late. A
  polarity flip always reads as half a cycle. Only if the join is still weak, use
  a step of 20 to 160 degrees at the crossover.
- `TUNES_DO_NOT_FIT`: no sub phase fits both pairs. Check that each tune is the
  one that was loaded for its pair.
- `SIGN_NOT_RESOLVED`: early and late cannot be told apart. Make no further phase
  change from it.

## Judging bass cuts on group delay

A cut on a real cabin mode shortens the decay in the car even though the
filter's own group delay looks worse. Do not soften it to improve that number,
and stop once the peak is tamed on every pass.
