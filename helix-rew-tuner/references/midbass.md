# Midbass evidence before EQ or delay

Run `python scripts/pipeline.py audible-study --spec review.json --out report.json`.
Paths resolve relative to the manifest. Keep matching routes, gain and mic
position for timed measurements. Use a separate manifest per state and
driver. Example with illustrative capture numbers and bands in Hz:

```json
{
  "version": 1,
  "midbass": {
    "bands": [[135,165],[175,205],[215,250]],
    "stages": {"raw":"left-raw.txt","xo":"left-xo.txt","eq":"left-eq.txt"},
    "sums": ["front.txt","repeat.txt"],
    "groups": {"mb":["a.mdat::#1","a.mdat::#2"],"mid":["a.mdat::#3","a.mdat::#4"]},
    "shared_time_and_gain": true,
    "pair": {"group":"mb","capture":"a.mdat::#5","band":[45,125],"corners":["hp",55,65]},
    "bells": [[190,5,1.5]],
    "lr24": [["mid","hp",270,210]],
    "invert": ["mid"]
  }
}
```

- Supply three disjoint bands in order, low shoulder, dip, high shoulder.
  Choose shoulders inside useful acoustic output. Depth is the mean of
  shoulder dB values minus the middle value, using mean power on a log grid.
  At least 3 dB in all three stages flags a recurring depression within
  the chosen region. Inspect the minima. Broad tilt or passband edges can
  mimic this. Never infer a particular reflecting surface.
- For MMM alone use stages and/or sums. Omit groups, shared_time_and_gain,
  pair, lr24 and invert. Use matching repeat system sums to check common
  filters. A solo dip cannot authorize a boost.
- Groups require referenced MDAT impulses on a common clock, same timing
  reference, mic, level, routing and linear processing. Check these yourself
  before confirming. Sum each source once. Use every relevant contributor.
  With partial groups the model covers only those sources.
- Pair is optional. If present the named group should reproduce its measured
  combination. Choose a test span at least 1.6x wide with both hypothetical
  corners inside, reliable signal and no deep null. On failure, hold timing.
  The detector fits a shared LR24 high-pass or low-pass change on alternating
  frequency blocks, checks the remaining blocks and verifies phase. These
  are related bins in one recording. Optional corners test an independent
  hypothesis [hp or lp, solo Hz, pair Hz]. A fit suggests settings to check.
  It cannot certify a preset. Never replace measured data with the fit.
- Excess delay is the slope of excess phase in each band, from a real
  cepstrum at a -60 dB magnitude floor with a -45 dB sensitivity check.
  A rise over 5 ms at both floors or over 3 ms sensitivity holds boosts.
  Avoid interpreting slopes in weak stopbands. The phase ceiling assumes
  arbitrary perfect alignment at each frequency for unchanged magnitudes.
  No physical delay can exceed it for the modeled sum.
- Bells [Hz,Q,dB] compare one common filter with the same filter on each
  group separately. LR24 rows [group,hp or lp,old Hz,new Hz] replace only
  that electrical filter. Verify the family first. These are low-frequency
  analog approximations. All trials are independent. Positive depth reduction
  fills the dip relative to shoulders. Inspect all three band deltas.
- All cutoffs are screening choices. Reports never clear a boost, approve a
  timing edit or change a preset. Verify excursion, measured headroom,
  repeats, both neighboring junctions and matched-level listening before
  adopting any trial. Missing evidence means keep current.
- Local RMS compares the region to the line in log frequency between the
  two original shoulder levels, clamped outside the centres. This is a
  local shape proxy, not a preference target. Report both depth and RMS.
  Hold shallow baselines (under 2 dB), overshoot beyond 0.5 dB, loss of
  middle-band output, losses over 1 dB in adjacent bands, or no improvement
  in either metric. With multiple sums read the worst RMS reduction and
  union of hold reasons in across_sums. Empty trial flags never override
  the excess delay guard, mixed capture status or missing release evidence.

## Applying the findings in 1.42

Pass the original version 1 manifest containing just the midbass section
via `--midbass-spec review.json` to propose, refine, stereo-refine, mmm-align,
bass-optimize or common-eq. Use evidence from the same system state, bands,
level and route. The commands recalculate the checks. Inconsistent or
unresolved pairs stop fitting and timing. Persistent dips, excess-delay
warnings or a shallow measured shoulder comparison constrain added gain in
the middle band in ordinary fitting, including gain from undoing cuts in
refine and stereo-refine (0.1 dB numerical allowance). This is a veto only.
A report never grants headroom. A phase ceiling belongs to its measured
group and band. Do not apply it to another junction or treat it as delay.

For a sum measured through the current tune, optimize an identical transfer
across all contributing paths. Start with cuts only. For example:

~~~text
python scripts/pipeline.py common-eq --sums sum1.txt --verify-sums sum2.txt --dsp-rate 96000 --target default --band 80 320 --windows 135 165 175 205 215 250 --max-bands 2 --out shared.json
~~~

Use the confirmed DSP rate. The numbers above illustrate the defaults for a
midbass depression. Set windows for the actual low shoulder, middle and high
shoulder. Cover the fit range plus skirts (low/1.35 to high×1.35). Supply
separate unsmoothed captures with fixed settings. Choose verification files
before fitting. Use repeat MMM runs for moving-mic work. For spatial sweeps
fit the central sum and reserve other positions. File identity checks alone
cannot prove independence. Never combine unrelated sessions.

- The optimiser adds up to three digital bells to the existing measured
  response. It evaluates worst-pass target RMS using a fixed median anchor
  per capture. It checks local quarter-octave losses, common shift, ERB and
  resolution scores. The initial single RTA fit caps Q at 4. No edit is an option.
- The optional `--trial-lift` allows one shared lift up to 1.5 dB in the
  middle window, only for a target-relative depth of at least 2 dB on each
  fit trace. Sweep phase blocks remove lifts before fitting. MMM has no
  phase. A lift stays a trial with empty plan_edits. Use --midbass-spec
  with matching evidence to suppress lifts before search. Supply --limits
  for measured constraints. The fit target differs from the diagnostic
  shoulder-only reference. Thresholds are engineering choices.
- Use --afpx plus --channels for the complete set of parallel contributing
  outputs. Each receives the identical transfer in free slots. Preserve
  their different existing banks. No subset, cascaded double application,
  adaptive paths or partial transfer. Only attest --signal-path linear and
  --all-paths after checking them. Supply --routing as for refine. Positive
  trials, missing verification, overload or incomplete evidence hold edits.
  trial_slots only shows placement. Review plan_edits through the usual
  confirmation workflow. Never write candidate slots directly.
- Verify the frozen filters on independent sums. Check each error, the worst
  local loss, and stability at listening level. Re-measure the combined
  system and compare level-matched before retaining an edit.

## Comparing hearing-weighted candidates in 1.43

Use the same common-eq command. Cuts remain the default. The 1.42 search
runs first. See search.hearing_search.seed and moves for changes made by
1.43. The second pass revisits each selected bell once, in order, with
the other bells in place. Frequency moves up to 1/12 octave either way.
The objective is the worst fit capture's reduction in a blend of ERB
(50%), finer resolution (25%) and unsmoothed (25%) target RMS. These
engineering weights are provisional. Compare each metric individually.
The three correlated scores do not constitute independent listening tests.

Changes must improve the blend by 0.01 dB, with at most 0.02 dB loss
relative to the seed on each metric per fit capture. Quarter-octave
losses are checked at both the legacy 24 positions and every log-grid
offset (dense_loss_db). Replacements reserve margin on the fit data
(0.275 dB on the legacy grid, within 0.05 dB of the incumbent, 0.30 dB
on the dense grid). A loss above 0.35 dB holds a result on either scan.
The reported steps belong to the initial search. Use filters for the
final candidates. Review verification separately, never fit on its scores.

The default --trial-lift ceiling stays 1.5 dB. For the sweep branch, when
testing unsmoothed system sweeps, add --trial-max-db 2, 2.5 or 3 to
explore narrower positive bells up to Q8 within that ceiling. Changes
above 1.5 dB or Q5 require a trusted phase band and an ALLOW verdict
without low-confidence flags on each fitting sweep. A missing objection
cannot rule out cancellation. The extended trial always has empty
plan_edits. For RTA use the separate 1.44 checks below.
The operator must check that paths are common and linear, verify clean
headroom, and test independent repeats at matched listening level.

## MMM-only common EQ in 1.44

Measure the complete system with its current DSP active. Use periodic pink noise,
octave RTA, power averaging (Forever), fixed input and generator gain, no SPL
alignment and no smoothing. Reset averaging before each independent walk over
the same head volume. Keep the seat, doors, mic calibration and route fixed.
Use 1/24 or finer and aim for at least 32 averages. Reserve walk C in advance.
With only A, use the result for diagnosis. With A and B use B for verification.

~~~text
python scripts/pipeline.py common-eq --sums A.txt B.txt --verify-sums C.txt --dsp-rate 96000 --mmm-pair L.txt R.txt Both.txt --out cuts.json
~~~

Substitute the actual DSP rate. Omit the pair option without three valid
captures. For the contributing pair, mute other sources and play the same
correlated signal per side at the original per-channel level, left alone,
right alone and together. Use identical averaging and motion. In each
window the tool integrates linear powers L, R and B. It reports
10 log10(B/(L+R)) and (B-L-R)/(2 sqrt(LR)). Missing headers, a normalized
term outside ±1 in any window, a middle deficit of 1 dB or more, or a middle
side imbalance above 10 dB veto lifts. Check capture matching first. Neither
sign of the relative phase nor a delay follows from those powers. The two
projected changes use measured B and modelled independent L+R respectively.

The shared filter multiplies every contributing path once. In a linear system
it scales spatial power by the same squared magnitude at each frequency,
approximately for finite RTA bins. It cannot change the summation ratio at
a frequency. Never use this projection for a change to one driver.

The joint search compares one or two bells with the previous fit using the
same scoring and loss limits. It retains a three-bell incumbent unless beaten.
With confirmed export resolution of 1/24 or finer, at least 16 averages,
unsmoothed dense data and matching format fields, cuts may reach Q6 and
3.5 dB. Beyond the initial Q or 2.5 dB, every fit pass must show excess
over at least 75% of the bell core and mean excess of at least 70% of the cut.
Read mmm_cut_q_max separately from the seed fit_q_max. Where coverage permits,
shift the measured response by ±1/24 octave against frozen filters and target.
A dense loss above 0.35 dB rejects a replacement or holds the incumbent.
A null mmm_shift_loss_db means insufficient extended coverage. These are
engineering sensitivity checks. Only independent measurements verify a fit.

To compare an experimental lift, add --trial-lift. For a larger trial add
--matched-mmm --trial-max-db 3 only after confirming independent full walks
and the unchanged linear setup above. Requires the same data quality as
precise cuts, two or more fitting walks with distinct shapes, at least 3 dB
depth on every pass and RMS of the pointwise range after anchoring no more
than 0.8 dB across the band and 0.6 dB in the dip. Check mmm_repeat for vetoes.
Above 1.5 dB or the seed Q limit, the core must average at least the requested
bell gain below target on every pass and its pointwise range must stay within
1.25 dB. Maximum Q7 for these lifts. All positive trials remain held even with
good verification. Compare at matched loudness and remeasure any actual change.
