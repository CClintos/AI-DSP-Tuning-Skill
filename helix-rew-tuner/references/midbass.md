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
