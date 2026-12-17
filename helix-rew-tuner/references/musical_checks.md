# Musical checks from saved captures

Prefer the newest confirmed preset. Match playback level, seat, mic motion,
stimulus, routing, calibration and DSP state. Use capture-audit, coverage
and repeatability checks first. Never combine unrelated systems or sessions.
Reuse measured data before asking for another test. All results below are
read-only, local to the capture conditions. None independently approves a write.

## 1. Start with what exists

- Even one System Sum can show uneven bass. Read bass_notes in analyze and
  propose. These whole-tone checkpoints average the target error across
  1/6 octave and show how the model changes it. Compare the same supported
  frequencies only. The model in analyze repeats the baseline. Listen across
  several nearby pitches. A smoother range cannot establish faster decay,
  and low readings are never permission to fill nulls.

- L, R and Both MMM with the same mono signal at the original level on each
  input. Run `pipeline.py coherence --a L.txt --b R.txt --together Both.txt --stereo-pair`.
  Supply a matching ambient `--floor` if available. Check the per-band holds.
  The five equal-power gains simulate mono panning through these paths.
  0, 22.5, 45, 67.5 and 90 degrees describe gain ratios, never source location.
  The centre is Both minus 3.01 dB. Each pan_shape_db column removes that
  position's mean across the reported bands. pan_spread_db is the range of
  those five centred values. Compare like band sets only. Listen for broad
  colour changes. Never flatten the spread itself. Reject mismatched inputs,
  extra unmeasured paths or processing that changes with the input signal.
- Two independent L and two R MMM passes through the current PEQ banks plus a
  matching pair capture. Add `--together Both.txt` to stereo-refine. Use only
  unsmoothed captures of exactly those channels. The projection bounds each
  pan's change using complex new/old filter ratios and the unknown imaginary
  cross term. It accounts for variation within each third octave. Missing
  coverage, cancellation, incompatible powers or a bound wider than 1 dB can
  hold the proposal. A narrow bound can still describe an undesirable change.
  Check tone and centre across the pan, every affected junction and system
  sum. Confirm independently after loading. No projection assumes an ear angle.
- One saved bass or full-system sweep with an impulse. Run articulation
  below. For timed alternatives include front, sub and their measured sum
  at each position. A magnitude-only MMM cannot establish time behaviour.
  With only System Sum MMM, use the existing broad tonal analysis, repeat
  checks and shared corrections. Do not synthesise missing solos or delays.

### Choosing a stereo candidate

Give stereo-refine --together the pair alone. Where available also pass
`--rest Rest.txt --system System.txt`. Rest is every other active path playing
together with just these two muted. System is all paths including these two.
All five roles need identical source and level, seat, spatial averaging and
preset, with no altered crossover, routing or automatic gain. Never substitute
the whole system for Both. The selected band must be measured in every
capture. Use only where signal is clear of the noise floor. Do not create a
rest trace by subtracting dB curves. Without these files report narrower scope.

Use the target shape with a fixed baseline median offset for each pan and
the system. Reject unphysical sums, possible local target-error increases
above 0.5 dB at centre, either intermediate pan or system, and prediction
intervals wider than 1 dB. These are conservative engineering limits.
Use one primary tonal comparison, preferring the complete system, then
the measured pair, then solos. Also guard independent stereo power.
See `audible_priorities.md` for eligibility, ranking and replay.
No data are inferred for missing roles. Report the measured scope, margins
and rejection counts. A model within bounds still needs independent MMM,
fixed-mic verification and a matched listening comparison.

For a confirmed signal path, stereo-refine and peak-budget accept
`--routing routes.json` with --afpx and --dsp-rate. For example
`{"0":[1,0],"1":[0,1],"6":[0.5,0.5]}` describes zero-based output indices
mapped to signed linear input coefficients. Include upstream gains in those
coefficients. Supply both selected channels for stereo-refine. Verify the
matrix in PC-Tool. Never invent it from channel labels. Sum absolute gains
for a coherent full-scale bound, then model trim, shelves and PEQ over
20 Hz to 20 kHz. This deliberately takes no credit for crossover attenuation.
A modelled output above 0 dBFS rejects the finalist. Check positive input
bounds separately for internal overload. The calculation cannot certify
processor headroom, true peaks, amplifier power or clean acoustic output.
The routing table is separate from the original speaker-group SPL estimate.

To separate genre preferences, add an optional nonempty `genre` string to
the listening context shared by ab-result and prefs --context. Keep all
other context checks. Use exact matching labels and separate blind trials.
Compare per-context fits and their uncertainty before considering a preset.
Do not transfer a preference across unidentified logs.

## 2. Reuse impulse responses

Run `pipeline.py audible-study --spec study.json --out report.json`.
All sections are optional. Paths resolve beside the manifest. Examples
are placeholders, never default DSP settings.

```json
{"version":1,"articulation":{"positions":[
  {"name":"seat","system":"session.mdat::System"},
  {"name":"centre","sub":"sub.wav","front":"front.wav","together":"sum.wav",
   "shared_time_and_gain":true}],"delays_ms":[-0.5,0,0.5]}}
```

Use actual sweep impulses from .mdat, mono IR WAV or time/amplitude text
with 30-250 Hz support and at least 400 ms after the peak. Do not use
frequency-response text or regular audio recordings. Check adequate SNR,
especially for the sub alone at the higher notes. For relative trials use
the same timing reference, gains, sample rate and position. Disable export
normalisation and independent peak alignment. Use identical time-zero sample
indices for WAV. A paired model must reproduce the sum within 20% complex
relative error over 35-200 Hz. A late 40 ms segment within 25 dB of the
strongest segment blocks trials. These are engineering screens, not hearing
thresholds. Unreliable late levels can be noise.

The synthetic kick compares low and upper bass energy centroids against the
input. A positive shift means the low band has moved later relative to the
upper band. It is not a delay prescription. Note tests use 120 ms bursts
and gaps of 40 and 100 ms. The next note is 6.02 dB quieter at the input.
Compare residual versus first and residual versus next. A quieter second
note alone can raise the latter ratio. Absolute energy is on the IR export
scale. Compare like exports only. Prefer consistent improvements across
positions after matching first note level, without sacrificing tone.
No universal decay target applies. Verify ties by listening to short bass
phrases. Keep the current tune if inconsistent.

### Bass finalist tiebreak

For bass_area using named .mdat sweeps at two or more positions, opt in with
`"impulse_tiebreak":true,"shared_time_and_gain":true,"gains_db":[0],"try_invert":false`.
Use identical timing and gains within each position. Only viable trials
within 0.1 dB of the best worst-position tonal gain enter the comparison.
Supply at most 14 close delays. Align each burst to its correlation peak.
At each position compare the median change in residual energy relative to
the first note, flooring ratios at -50 dB. A worse ratio against any
quieter following note rules out promotion. Change order
only when the worst position improves over the original tonal winner by at
least 0.5 dB and does not worsen versus the current setting. The thresholds
are ranking rules. A failed sum or noise check holds the choice. Listen to
both finalists. The candidate field records the decision and the table
remains sorted by tonal gain.

## 3. Optional evidence for a specific question

```json
{"version":1,
 "vocal_load":{"recording":"fixed.wav","pattern_start_s":3,"fixed_gain_and_mic":true},
 "spatial_contrast":{"blind":true,"trials":[
  {"track":"dry voice","level_difference_db":0.1,"centre":"tie","space":"candidate","head_turn":"baseline"}]},
 "seat_motion":{"same_mount_and_scale":true,"bands":[
  {"hz":63,"baseline_rms":0.1,"candidate_rms":0.12,"baseline_spl_db":80,"candidate_spl_db":80.2}]}}
```

- Vocal under load. Generate `pipeline.py test-signal --kind vocal-load --level-dbfs -24 --wav-out load.wav`.
  Use protected speakers at modest level, a stationary fixed-gain mono
  recorder without AGC and the actual onset time in its recording, including
  lead-in. This fixed ten-second pattern overrides duration and frequency
  options. Voice probes play 0-2 and 4-10 s, bass 2-4 and 5-7 s. Inspect
  repeat gap, loaded change and recovery after the bass stops. Reject drift,
  clipped recordings or unrelated noise. This is a line-level comparison,
  not a sideband or distortion diagnosis. For unexcited bins use workload.
- Spatial contrast. Use four or more blinded paired comparisons over at
  least two tracks within 0.5 dB. Compare a centred voice, spaciousness and
  focus during a small natural head turn separately. Log baseline,
  candidate or tie for each. A centre or stability loss requires review.
- Seat motion. Use RMS acceleration by band, same mount, axis, units,
  sensor, seat load and stimulus. Enter matching acoustic SPL for each
  band. Only compare within 0.5 dB. More vibration is not necessarily better.

## 4. Experimental quadrature for wide overlapping paths

Prefer existing four-capture mmm-align around a narrow junction. For broad
overlap, a test delay of 500/(low Hz + high Hz) ms balances the endpoint
sines within the first half-cycle. Check coverage and the actual delay
before use. For independently addressable paths only, a quadrature stimulus
can avoid delay blind spots. Confirm source separation and right-channel
minus 90 degrees electrically. Avoid mono downmix, derived feeds and upmix.

Generate `pipeline.py test-signal --kind pink-periodic --level-dbfs -24 --wav-out pink.wav`
and repeat with `--kind quadrature --wav-out quad.wav` using the same rate,
seed, FFT, level and frequency range. Start quietly. Do not use signal-analyze.
Use ordinary pink for A, B and Both, then quad for both, then ordinary pink
with a known positive delay on B as an independent fifth capture. Restore
the initial delay. Match REW periodic FFT, power averaging, levels and motion.
Check ambient noise and absence of compression on all five passes.

```json
{"version":1,"quadrature":{"verified_routes":true,"a":"L.txt","b":"R.txt",
 "together":"Both.txt","quadrature":"Q.txt","validation":"Check.txt",
 "validation_delay_ms":1.7,"band_hz":[40,400],"delays_ms":[-0.5,0,0.5]}}
```

The cross spectrum is (Both-A-B + j(A+B-Q))/2 in linear powers. Discard
unphysical and weak bins. Require at least 80% retained bins and enough
phase rotation on the independent capture. Its 90th-percentile discrepancy
must be within 1 dB. These screens do not establish measurement quality.
Trial gains in summed level are descriptive. Remeasure the candidate against
an independent repeat before any decision. No trial recovers absolute arrival.
