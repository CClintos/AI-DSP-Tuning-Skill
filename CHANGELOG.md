# Changelog

Newest first. Version numbers match `metadata.version` in `helix-rew-tuner/SKILL.md`.

## 1.51.2

- `umik-audit --candidate` with `--lr-session`: a small left/right edit is now judged and listed on its own, by the same rule as a big one. Before, an edit smaller than a quarter of the biggest one was skipped, so a big good cut could carry a small bad one and `lr_edit` still said `SUPPORTED`. A tune with a small one-sided edit that would be held alone, even one that only helps a little, is now held. A small edit that sits on the skirt of a big one can still be missed.
- `--lr-session`: a folder now counts as a date only if its own captures show both left and right. Before, a folder with missing or unrecognised captures was filled in from the current session, so one day could count as two and `lr_edit` could wrongly say `SUPPORTED`. The current session follows the same rule. `lr_consensus.notes` names a session that was not used.
- Dates are now read from text exports made by `mdat.py` and from UTF-16 exports.
- `Front Left Mid`, `Front L High` and the same names for the right are now read as solos. `Front L High Volume` is not.

## 1.51.1

Two small fixes to 1.51.0.

- `umik-audit --candidate` with `--lr-session`: left/right edits that run together are now also judged half an octave at a time. Before, they were judged only as one range, so a good edit could hide a bad one beside it and `lr_edit` said `SUPPORTED`. If any half octave gets more than 0.5 dB worse on any date, the edit is now held, usually as `PART_WORSE`, and `worst_part` says where. Broad one-sided edits, such as shelves, will be held more often.
- The guide gave the wrong Q limit for `eq_health`. Above 2 kHz it lists boosts over Q 2.5 and cuts over Q 4.

## 1.51.0

A review release: more than 40 faults and gaps in 1.50.0 were reproduced, then fixed with a test for each.

**Writing tune files**

- Bypassed crossovers and bypassed EQ are now read from `.afpx` files (`hpBy`, `lpBy`, `EqBy`). Before, a tweeter with its high-pass bypassed in PC-Tool was shown as protected.
- Graphic-EQ bands (`T="1"` slots that store gain) are no longer called free. They are listed, and replacing one needs `replace_graphic_band`.
- A tweeter high-pass can no longer be walked down in small steps without the driver's Fs, and shallow slopes now need a higher corner than steep ones.
- Corner moves that would silence a driver, cross a channel's own filters over, or open a sub above 200 Hz are refused. A corner move planned with EQ gives a warning that it also turns the phase.
- Proposal edits carry an `expect` object, so an edit worked out on an older tune cannot replace a different filter in a newer one. The manifest shows before and after for every edit.
- `apply` and `voice-variants` check total boost, the car's recorded no-boost zones, twin channels that drift apart, and unlikely delays before writing.
- Lowering a high-pass without the driver's Fs gives a warning, and so does a tweeter corner below 1.8 times its Fs. Boosts that stack up below a high-pass are refused above +6 dB. A filter type the tool does not know is left alone.
- `afpx.py inspect` shows each crossover's slope and slot, and the real channel delays.
- `voice-variants` writes every variant or none, and refuses a step that goes past the shelf's limit instead of clipping it.
- The round-trip check also compares levels, polarity, channel headers, inputs and routing. The `.pct6` reader warns on a PC-Tool version it has not been tested with.
- Alpine PEQ writes refuse to turn an existing all-pass band into something else.
- `peak-budget` counts cuts, shelves and crossovers, and a wrong channel number is an error instead of a healthy result.

**`umik-audit`**

- The crossover is read from the tune, and nothing assumes 2000 Hz, 96 kHz or one tweeter's Fs any more. Without `--dsp-rate`, delays in ms are not checked. Without `--tweeter-fs-hz`, high-pass safety is not checked. New `--mid-fs-hz`.
- `--phase-before` judges a sub phase step by the change in the sub and midbass sum. A step that helps but is not enough reads `RIGHT_DIRECTION_NOT_ENOUGH`, where 1.50.0 called it the wrong direction. With `--phase-before-afpx` it also works out how far early or late the sub is.
- The polarity check trusts the measured Normal and Inverted captures before a fitted delay, and says `undetermined` when the fit explains too little.
- `--candidate` compares every output channel, separates louder from better, and gives each band a better, worse or tie verdict against normal capture repeatability. The target is set as loud as the loaded tune, so a better but quieter tune is not marked down. A left/right edit must help by at least 0.3 dB on every date.
- New `--retune-from DIR AFPX` says whether a whole retune landed as predicted.
- Sub delay trials say how to enter them in ms and samples, including when the sub has no delay left to take off. Missing captures are named.
- On a 3-way front the midrange is never judged as the driver that meets the sub, and a retune is not predicted without the midranges.
- The narrow treble cuts this skill proposes itself are no longer reported as a fault.
- Crossover, offset-crossover and `--rehab` advice scores the present setting first and keeps a healthy one. `--rehab` no longer boosts beside a crossover, and EQ health is judged on the measured driver when there is a solo.
- Mono and stereo captures are never paired, a mono `System Sum` is not scored as stereo noise (`--sum-noise`), noise is removed from solos before level correction, and 6 and 18 dB/oct crossovers, UTF-16 and decimal-comma exports no longer stop the report.

**Choosing commands and captures**

- `next` lists `umik-audit`, `emma-volume` and sub/midbass coherence when the captures suit, names every capture it did not use, skips stray files, and prints paths that work in PowerShell, cmd and Git Bash.
- A capture of two drivers together is no longer used as a solo or a noise floor. Names such as `Front L (sub off)` are no longer read as background noise, and captures at one ear are no longer read as a left or right speaker.
- Only true repeats are averaged: same folder, sitting, signal and tune version.
- Movement noise is judged by what reaches the bass, so good bass captures are no longer blocked.
- `next` lists `junction` for a mid and tweeter sweep pair and a `propose` for the sub on its own. `finish` compares one left and one right capture per driver from one session, and takes only real impulses for bass decay.
- `next` names the right check after a write: `umik-audit --retune-from` for several channels or a level trim, `verify` for EQ on one channel.
- `session check` points to the session saved for an earlier tune in the same folder.
- `capture-plan` says which noise each capture needs and has a `polarity-flip` goal. `test-signal` can write uncorrelated stereo pink noise.

**`propose`, `refine`, `lr-match` and `verify`**

- `propose` no longer crashes when only the top octave is above target.
- Real cuts are no longer shrunk or dropped when a boost is set aside: cuts are scored on shape, not on the level they remove.
- Repeated moving-mic runs played at different volumes are aligned before they are compared.
- A rejected boost no longer comes back through the cuts-only search. With `--cancel-check` or phase, the dips left after the cuts get one more look. `--cancel-check` also keeps that look away from cancellations, so a real dip is not missed because of one. Boost trials stay at Q 3.0 or below.
- When the tweeters are simply too loud, `propose` holds the treble bands and asks for a level trim first. When separate treble peaks fit better, or a trim under 3 dB would gain little, it says to leave the level alone.
- With three or more runs, a cut made shallower for the depth limit is listed as a trial instead of vanishing.
- `verify` takes a volume or trim change out before it judges the EQ, and says when the old tune still seems to be playing.
- `lr-match --mode image` warns when a cut lands where the two sides already match.

**Guidance**

- The non-negotiable rules now sit near the top, because Codex loads only the first 32 KiB of `AGENTS.md`. The build fails if they slip past that point.
- One order for timing and EQ throughout: driver EQ, re-measure, phase, re-measure, then system tone.
- The guides say which check to use after a write, which captures it needs and how to name repeats. They ask for the driver's Fs before a high-pass is lowered, and `methodology.md` has a complete `probe.json` example.
- Polarity-flip captures have their own guide, `references/polarity_flip_audit.md`. One car's numbers and version-stamped sections were removed from the shared guidance.

## 1.50.0

- Recognised correlated mono subwoofer and sub+midbass pair captures (`Subwoofer Mono`, `Front Midbass Mono`, `Front Midbass + Sub Mono`, `... Subwoofer Inverted`) in `umik-audit`, preferring correlated mono pairs for `Sub_Mids` polarity-flip analysis (`uncorrelated_sub_mode=False`), checking mono solo levels without mixing stereo/mono excitations, and always reporting `sub_phase_check` even on 3-capture verification passes without fresh solos.
- Added true acoustic sub-to-midbass crossover detection (`acoustic_fc_hz` alongside `electrical_fc_hz`) to `zero_loopback.polarity_flip_phase_audit` so phase pockets below the electrical corner (e.g. `72 Hz` on an `80 Hz` LR24 split) are not masked by evaluating at `80 Hz`.
- Added `zero_loopback.sub_phase_step_verify` and `pipeline.py umik-audit --phase-before DIR` to resolve zero-loopback sub phase sign unambiguously from two Normal/Inverted capture pairs separated by one reversible phase-only step (e.g. sub 1st-order all-pass frequency shift), including measured stereo-coupling gain at `fc_hz` from shared L+R sub feeds.
- Added frozen-baseline anchor scoring (`anchor_offset_db`) and mono bass smoothness metrics (`mono_shape_30_100_db`, `mono_shape_55_110_db`) to `session_checks.tone_scores`, and froze the baseline `300–3000 Hz` median anchor in `umik-audit --candidate` so midrange cuts cannot cheat via median re-anchoring.
- Updated `uncorrelated_noise_bias_note`, `references/core_workflow.md`, and `references/by_ear_voicing.md` with verified real-cabin correlated mono bass overshoot (`+2.5–4.0 dB`), mono-checked Daily-Road sub/midbass limits (`+0.75–1.0 dB @ 38–40 Hz`, omit `95 Hz` when `90 Hz` is already warm), retracted blind `6200 Hz` road treble cut advice in favour of measured verification / gentle `-0.5 dB @ 3.5 kHz`, engine-idle vs highway noise guidance, and causal sub-mode cut in-cabin decay notes.

## 1.49.0

- Fixed unsafe subwoofer advice in `umik-audit`. It could suggest a delay near half a cycle while the crossover phase was already acceptable, and it left out the polarity flip its own fit relied on. Rebuilt from timed sweeps, the case that exposed this lost 4 to 15 dB at 63-90 Hz with the suggested +6.62 ms. The command now recommends no change inside the 60 degree corridor, asks for timed sweeps when delay and polarity cannot be separated, and always states both together. A plainly reversed sub is no longer reported as acceptable.
- Added `solo_levels`: finds a volume change between solo and combined captures from the bands where one driver dominates, corrects it for the report only, and holds when the solo differs in shape. On a real session a 5.6 dB change had been reported as a 5.7 dB left/right error at 250-2500 Hz; it is now 2.1 dB.
- Capture names: `Front L Tweeter + Mid Tweeter Inverted` and `System Sum Louder` are recognised. A loose match can no longer take an inverted, louder, mono or combined capture for the plain one. The report lists every capture it did not use.
- Added `tone_scores` for uncorrelated noise and mono programme (`--mono-sum`, `--mono-ref`), and `--candidate` / `--solos` to compare tunes on both.
- Added `lr_consensus` and a verdict for each left/right-only region of a candidate (`--lr-session`). Evidence must repeat on at least two dates read from the REW headers.

## 1.48.3

- Fixed `zero_loopback.eq_health_audit` midrange group-delay classification: split `max_mid_gd_ms` into causal negative cut GD (`max_neg_mid_gd_ms`, zero pre-ringing, cancels minimum-phase acoustic resonance GD) vs positive boost GD (`max_pos_mid_gd_ms`), gating `FAIL_MID_GROUP_DELAY` on positive PEQ GD `> 1.60 ms` instead of misapplying non-causal `0.60 ms` pre-ringing limits to causal minimum-phase cuts.
- Added optional `apfs` reporting to `eq_health_audit` (`apf_max_pos_gd_ms`, `apf_max_lf_delay_us`, advisory `INFO_LEGACY_APF_EXCESS_PHASE`) and wired `ch.get('all_passes')` in `pipeline.py umik-audit`, explicitly warning never to disable legacy high-Q all-pass filters blindly without timed coherent `L+R` sweeps.
- Added `zero_loopback.uncorrelated_noise_bias_note` (wired into `umik-audit` as `uncorrelated_noise_bias`) quantifying the `+2.5–3.0 dB` mono-bass shift below `120 Hz` and `-1.6 to -8.2 dB` stereo-music differential rear-fill drop relative to uncorrelated pink noise.
- Updated `references/by_ear_voicing.md` with the scooped-target daily-road treble check (`2.5–3.5 kHz` vs `5.5–6.5 kHz`), uncorrelated-vs-mono bass level guidance, and a 5-track ear-based verification protocol.
- Updated `references/core_workflow.md` with multi-pass per-edit ablation (`1/3-oct` / ERB sensitivity + multi-session directional consensus), the minimal 3–7 capture verification re-measure checklist, and legacy APF protection guidance.

## 1.48.2

- Fixed `zero_loopback.clean_slate_peq_rehab` de-embedding and SNR gating: `umik-audit --rehab` now de-embeds PEQs and shelves only (`_channel_eq_only_H`) instead of inverting active crossovers/output trims, and the `>= 12 dB` SNR gate uses the raw measured SPL (`measured_db`) rather than the de-embedded curve.
- Fixed `zero_loopback.acoustic_xo_synthesize` noise-floor bleed by masking invalid/capped-inversion bins BEFORE 1/3-octave smoothing (`_smooth_frac_oct_masked`), and added `beam_off_db` to `beaming_model` so `H_mid_raw` is reconstructible.
- Upgraded `zero_loopback.upfront_bass_audit` offset-XO LR24 search to evaluate actual measured `sub_db`/`mids_db` shifted via `|H_cand / H_cur|` ratios against `target_db`, reporting `predicted_iso_120hz_db`, `predicted_iso_100hz_db`, `predicted_bass_rms_db`, and `peak_cycles` (with current XO corners read from `--afpx`).
- Fixed `zero_loopback.road_noise_masking_voicing` broadband dBA density normalization (`pts_per_oct / 48.0`), exact per-ERB `1/48`-oct bin integration (`48.0 * log2(hi / lo)`), and added Moore & Glasberg partial-loudness unmasking (`delta_part`).
- Passed predicted minimum-phase difference `delta_phi_mp_rad` (from `--afpx` + fitted beaming model) into `FL`/`FR` `polarity_flip_phase_audit` calls and wired `xo_peq_phase_screen` onto proposed rehab vs current EQ (`rehab_xo_phase_screen`).
- Fixed `zero_loopback.stage_height_blauert_audit` to check Barron's `15–25 ms` window against relative rear-minus-front delays when `front_mid_delays_ms` is supplied (while enforcing the hardware cap on raw rear delays).
- Added `zero_loopback.rear_fill_audit` and auto-loaded `Rear Left`/`Rear Right` traces in `pipeline.py umik-audit` (passband level vs `Front Stage`, `1.5–3.5 kHz` glare peak, `300–1800 Hz` L/R balance, relative Barron window, and hardware cap).
- Added `_resolve_channel_roles` so `pipeline.py umik-audit` maps driver roles from `afpx` `inferred_role` (and delay order for front vs rear mids) instead of hardcoded channel indices `0..6`.

## 1.48.1

- Completed end-to-end wiring of `pipeline.py umik-audit` across all 9 zero-loopback modules: real target curve (`--target` with bundled default fallback), `--dsp-rate`, `--rehab`, `--afpx` PEQ pass-through to `duplex_lr_audit`, `acoustic_xo_synthesize` on FL/FR midbass, all 3 polarity-flip pairs (including `Front Midbass + Subwoofer` with optional `Front Midbass Mono` solo), and `stage_height_blauert_audit` using actual `ch4`/`ch5` rear delays.
- Added `zero_loopback.clean_slate_peq_rehab` (enabled via `umik-audit --rehab`) to rebuild heavily over-EQ'd legacy channels into lean, health-checked PEQ banks (Buecklein `1.8x` peak-weighted loss, `1 Hz` / `0.25 dB` steps, no tweeter boosts `< fc`, no narrow `>4.5 kHz` PEQs, marginal-return `<0.10 dB` cutoff).
- Refined `eq_health_audit` so `WARN_CUMULATIVE_DIG` evaluates PEQs `>= 250 Hz` (`cumulative_dig_above_250_db`), exempting legitimate `<250 Hz` subwoofer/midbass modal cuts while still reporting `cumulative_dig_total_db`.
- Expanded filename matching for full-word capture checklist exports alongside legacy short names.

## 1.48.0

- Added `helix-rew-tuner/scripts/zero_loopback.py` and the read-only `pipeline.py umik-audit` command implementing nine zero-loopback UMIK-1 MMM & psychoacoustic upgrades:
  1. `polarity_flip_phase_audit`: energy-conservation gate (`CAPTURE_MISMATCH`), spatial decoherence gate (`DECOHERENT_SWEEP`), discrete polarity, residual delay magnitude with `sign_known` guard, and Wehmeyer front delay-lock guidance.
  2. `acoustic_xo_synthesize`: SNR-gated (`+12 dB`, `+18 dB` cap) door-beaming de-embedding with parametric 2nd-order minimum-phase roll-off fit and advisory Helix-native asymmetric midbass LPF recommendations (tweeter `>= 1.8x Fs` + breakup guards).
  3. `xo_peq_phase_screen` & `allpass_lateralization_guard`: crossover-band minimum-phase PEQ co-screen with sign-uncertain minimax check, plus Moller et al. (JAES 2007) `35 us` unilateral front L/R all-pass ban and mono-subwoofer `Q=0.5-0.707` guard.
  4. `eq_health_audit` & `bucklein_asymmetric_loss`: 400-point Cam-scale direct-sound ripple (`TV_Cam`, `PV_3Cam`), opposite-sign ping-pong ban (`>350 Hz`), frequency-banded Q caps, midrange PEQ group-delay ceiling (`<= 0.60 ms`), cumulative dig warning (`>24 dB`), and Buecklein peak-weighted loss (exempting `<250 Hz` and smooth voicing shelves).
  5. `duplex_lr_audit`: four-band duplex-theory L/R matching schedule plus detection of asymmetric narrowband PEQs (`Q > 0.8`) above `4.5 kHz`.
  6. `road_noise_masking_voicing`: 39-band 1-Cam ERB masking, Raemoe & Vaelimaeki two-slope spreading with spectral-flatness tonality offset, full 29-band ISO 226:2003 equal-loudness delta, `200 Hz` anti-mud taper, `450 Hz` LP gate, `+5.0 dB` cap, and `3.5 kHz` fatigue trim.
  7. `upfront_bass_audit`: boot-sub HF isolation gate (`>= 120 Hz`), `45-110 Hz` node-free corridor, offset-XO LR24 search (`<1 cycle` group delay), and `80-160` vs `160-280 Hz` punch/mud check.
  8. `vol_up_strain_classify`: Klippel-grounded 5-band Vol-Up classifier (`SUB_EXCURSION_OR_LIMITER`, `KLIPPEL_THERMAL_QTS_SHIFT`, `TWEETER_THERMAL_COMP`, `CLIPPING_HARMONIC_SPILLOVER`).
  9. `stage_height_blauert_audit`: defensive Blauert front/back check, door-pull height check, and hardware-capped rear stagger check.
- Fixed `afpx.py` (`delay_tags`, `check_layout(delays=True)`, `write_delay_samples`, `write_phase_rotation`, `verify_delay_write`, `verify_phase_write`) to exclude `<T>` delay tags inside balanced, non-nested `<IC>...</IC>` input-channel blocks (present on real Helix P SIX DSP MK2 exports) while verifying `<IC>` blocks remain byte-identical and continuing to refuse stray `<T>` tags or unbalanced/nested layouts.
- Added `tests/test_zero_loopback148.py`.

## 1.47.0

- Added guarded `crossover_freq` edit support for Helix `.afpx` files (`afpx.write_crossover_freq`, `afpx.verify_crossover_freq_write`, `afpx.roundtrip_lint_crossover_freq`, `afpx.write_with_verified_crossovers`, and `pipeline.py apply`).
- Allows updating ONLY `F` on already-engaged, non-bypassed crossovers (`T` in `9/15/16`, `G != 0`, `FilBy != "1"`) with explicit per-edit confirmation, preserving slope/type/Q/bypass/`HPi`/`LPi` byte-identically and enforcing high-pass driver-`Fs` protection (plus >1 octave and tweeter `<1200 Hz` guards when `driver_fs_hz` is omitted).
- Kept `afpx.write_filter_slot`, `afpx.roundtrip_lint`, and `afpx.write_preserving_crossovers` unchanged and fail-closed.
- Updated Hard Rule #3, `core_workflow.md`, `tune_plan_schema.md`, `afpx_format.md`, `helix_hardware.md`, `README.md`, and added `tests/test_crossover_freq147.py`.

## 1.46.0

- Added `tunelib.better_ear_boost_screen` to screen candidate boosts against ear-to-ear / multi-position comb divergence (flagging dips where boosting drives the un-notched ear into a coloration peak).
- Added `tunelib.peq_approx_low_shelf` and `pipeline.py voice-variants --allow-peq-shelf-fallback` so linked sub + front midbass road-noise lifts can share one broad PEQ approximation in free middle slots when Helix Slot 0 (`dF=25`) is occupied.
- Extended `rear-fill` with 500–3500 Hz 1/6-oct peak glare screening (`peak_rear_minus_front_db`, `peak_glare_hz`, `peak_glare_warning`) and `delay_zone` classification (Barron `<15 ms` short-coloration risk, `15–25 ms` sweet spot, `25–30 ms` near-echo, `>30 ms` echo risk).
- Extended `binaural` with `comb_boost_risk_bands` (`|ILD| >= 4 dB` across 250–4000 Hz).
- Extended `hardware-inspect` with `boost_q_violations` (active PEQ boosts with `Q > 3.0`).
- Updated `road-noise` advisory notes to recommend linked sub + midbass low shelves (rather than sub-only gain) and leaving treble flat before trialling a gentle `3–4 kHz` high shelf on the road.
- Added `references/by_ear_voicing.md` and updated `core_workflow.md`, `methodology.md`, and `SKILL.md` routing with psychoacoustic guardrails, rear-fill stereo-MMM audit guidance, cross-date validation discipline, and non-ACO Helix notes.

## 1.45.0

- Use `diagnose-heard`, `listening-level`, `road-noise`, `hardware-inspect` and `rear-fill` for advisory checks. Screen transient and excursion risk with `peak-budget` (explicit DSP rate required with AFPX). Compare a joint shelf and PEQ preview via `refine --allow-shelves`.

- Compare ear positions with `binaural`, assess image drift and inspect `lr-phase` trials before considering a change.

- Use `driver-stress`, `frames` or `audition` to investigate saved evidence and preview EQ.

- 1.45.0 checks bass decay in third octaves, gates sub harmonics against noise, separates tonal improvement from level, and checks the final proposed cascade at the supplied rate.

## 1.44.0

- 1.44.0 adds joint common EQ search for RTA, matched MMM repeat screening and optional L/R/Both summation checks. All lifts remain trials.

- 1.43.0 adds hearing-weighted common EQ refinement, compares against
  the 1.42 seed and allows separately requested sweep-only extended trials.
  Preserves cuts-only defaults and prevents boost release.

- 1.42.0 integrates midbass evidence into propose, refine, stereo-refine
  and bass-optimize. Adds bounded shared PEQ fitting with held-out sums,
  per-output slot mapping and no automatic boost release.

- 1.41.0 adds read-only midbass diagnostics to audible-study. Test LR24
  capture changes, persistent dips, excess delay, ideal phase ceilings,
  common versus grouped EQ and crossover changes. Mixed captures hold.
  No changes to bank optimization or preset writes.

- 1.40.0 compares three existing-bank MMM searches, reviews per-pass shape
  and common level, and intersects stereo system bounds with covariance
  limits. Adds target-aware timing, capture compatibility and reconstruction
  checks, early impulse comparisons, replay control diagnostics and
  preference sensitivity. No change to the write protocol.

- 1.39.0 prioritises full-system decisions, checks uncorrelated stereo,
  tightens system bounds and replays saved stereo finalists. Single-bank
  refinement rechecks shortlists with its final tonal and partner judge.
  Separate alignment from gain and protect local bass windows. Isolate
  smoothing at support gaps and use physical resonance widths. Report
  controlled track votes separately from unverified preference logs.

- Stereo refinement scores the measured pair, pan positions and optionally
  the whole system during search. Separate low-mid and vocal checks, three
  retained alternatives at each depth, timed junction fallback, optional
  routing bounds and a delay-only impulse tiebreak. Preference contexts
  can distinguish genres. Regression holds take priority over shelf previews.

- Five-position MMM pan analysis and optional conservative complex PEQ
  bounds for existing stereo banks. Reuse embedded sweep impulses to compare
  bass transients and residual energy. Add optional fixed-mic vocal load,
  spatial contrast, seat vibration and validated quadrature studies.

- Stereo MMM refinement tries opposite gain steps for overlapping cuts and
  guards local L/R balance across all pass combinations. Optional coherence
  --stereo-pair compares identical and less correlated input signals.

- **`align`: one junction across 3+ mic positions, with a tone check.**
  Delay (one crossover period either way), polarity and every Phase-control
  step on the upper channel, from timed solos on one timing reference. A
  change is offered only when the junction sum improves at every position
  and no third-octave of the overlap (default crossover/2.6 to x2.3) loses
  level. Built from a Golf MK7 case where the only all-position junction win
  (a one-cycle tweeter delay) took 2-3 dB out of 1.26-2 kHz; `align` rejects
  it on those captures. Together captures check the solo model (over 1 dB rms
  holds candidates for review). Writes nothing.
- **`capture-audit --method resonix|mmm|timing`.** Flags captures that do not
  match how the target was measured (FFT length, RTA resolution, averaging
  time) or what a phase decision needs (an RTA has no phase; a sweep needs a
  stated timing reference; one reference across the set), and names the mic
  path to confirm.
- **`peak-budget`.** Clean peak SPL per speaker group at the seat from a
  drivers file and the tune's per-channel digital margin (trim + EQ peak),
  limited by amplifier power at that margin, rated power or Xmax, against
  music at the listening level and after the EMMA +6 dB step. Predicted from
  specs; a measured `emma-volume` step outranks it.

## 1.35.0

- **One image-mode cut per peak.** Two cuts fitted side by side to one peak
  (closer than 1/3 octave) are replaced by one bell where it fits that
  side's excess within 0.1 dB rms. On the S15 folder the left side's +4 dB
  peak at 640 Hz (Q 6) was two Q 8 cuts at 618 and 665 Hz; it is now one,
  638 Hz Q 6.0 -2.75 dB, and the mismatch after is 0.28 dB (was 0.30). The
  real midrange pair is unchanged (left 155 Hz, right 645 Hz).
- **Writes refuse a file with an unverified channel layout.** Every writer
  (delay, phase, filter slot, output trim) now first checks for one channel
  block per channel, never nested, and delay and phase writes also for one
  delay tag per channel (`afpx.check_layout`). Channels and
  delays are found by position, so a file saved with Virtual Channel
  Processing on, whose layout has not been seen, could otherwise put an edit
  on the wrong channel. Reading such a file still works.
- **P SIX DSP MK2 specifics.** The `ab-make` protocol uses the unit's two
  setup memories (X in 1, Y in 2, switch with the control button) instead
  of reloading each version. `capture-plan` notes say to turn off Power
  Save (60 s without input) for a capture session and to keep other
  optical sources silent. `helix_hardware.md` records these and the VCP
  caution.

## 1.34.0

- **Proposals fit the tune's free PEQ slots.** Given the tune, `next` now
  lists `propose` with `--slots-from`: a band goes on every channel whose
  crossover passes its frequency, and the proposal is refitted with fewer
  bands until each of those channels has a free slot for every band it
  plays. It never asks for more than `--max-bands` (5): on the 2026-07-14
  capture eight bands were predicted 0.14 dB closer than five, inside the
  0.5 dB margin, so not worth three more filters. On that capture with two
  free slots on the midbass channels, 4 bands became 3 (predicted 2.10 to
  2.17 dB). Where a channel with no free slot at all plays a band, the
  proposal is kept and `slot_check` says it cannot be written as it is.
  `refine` listed by `next` now carries the confirmed rate too.
- **`verify` checks a written high shelf.** `--high-shelf F,Q,G` (and
  `--old-high-shelf`), or `--written shelf` / `both` with the propose report
  that advised the shelf. A shelf is judged where it acts (every frequency it
  moves by half its gain or more), not around a centre frequency. Verifying
  a shelf-first report as bands now notes that `--written shelf` is probably
  what was meant; before, the unwritten bands would have read as reverted.
- **Evaluation scenario S15**: a moving-mic capture folder and a tune, with
  "I don't know the commands -- just tune it". `make_fixtures.py` writes the
  folder (`captures/`); a unit test checks that `next` lists image mode, the
  slot-fitted proposal and `acoustic-xo` on channels 2 and 3 for it, and
  that every listed command runs. The scenario itself has to be run in a
  fresh session with only the skill installed; that has not been done.
- Found, not changed: on the S15 folder image mode splits the left side's
  one +4 dB peak at 640 Hz into two Q 8 cuts (618 and 665 Hz), where target
  mode uses one (638 Hz). Its own mismatch figure falls less (0.81 to 0.30
  dB) than target mode's (0.80 to 0.17 dB), though the two are not measured
  the same way. The advice to prefer image mode's cuts rests on one real
  pair of solos.

## 1.33.0

- **`next` is the whole first step.** Handed captures and no instructions,
  `pipeline.py next` now lists by itself: `lr-match` in both modes for each
  left, right, both set (image mode with the pair together and the full
  system as its confirming captures); `acoustic-xo` for every driver solo
  once `--afpx` is given; `bass-optimize` for timed sweeps named by mic
  position (`Sub P1`, `Left Mid P1`, `Right Mid P1`, ...). `--dsp-rate`
  writes the confirmed rate into every listed command that takes one. A new
  `order` in the report says what to act on first: levels and each driver
  alone, then timing, then system tone on a capture made after those. Bands
  proposed before an earlier step changes anything are a preview.
- **A driver pair is matched inside the passband the two share** (one octave
  inside each -20 dB edge that is a crossover skirt, never above 16 kHz). On
  the 2026-07-14 midrange solos the default 300-6000 Hz band took in the
  stopband: target mode put the trim on the left (-1.15 dB) and a cut at
  1437 Hz, in the roll-off, while the level notes say the right is 1.0 dB A
  louder. Inside 150-1399 Hz both modes trim the right. Image mode proposes
  2 cuts there (left 155 Hz, right 645 Hz; mismatch 3.61 to 3.10 dB). The
  third cut 1.32.0 reported (left 809 Hz) came from a hand-picked band that
  reached into the roll-off and is no longer proposed. `lr-match` now says
  when its two captures are one driver pair (`meta.scope`): the trim then
  goes on that driver's channel, not on every channel of the side, and a
  band that leaves the pair's passband draws a warning.
- **`propose` rules the shelf route itself.** When `shelf_check` reads
  `shelf_first`, the command also fits the PEQ that would follow the shelf
  and attaches it as `shelf_check.then_peq`, with the predicted target error
  of each route. The shelf is urged only when shelf-then-PEQ beats the PEQ
  alone by more than the report's judging margin (0.5 dB); inside it the
  routes tie and the shelf is optional. On the real capture, as `next`
  prints the command: 1.53 dB for the PEQ alone, 1.40 dB with the shelf
  first, so optional. 1.32.0 said to write the shelf first whenever it beat
  a level trim. The preview is never written; `--shelf-first` still returns
  it as the whole report.
- **A set that cannot be compared says what puts it right.** `blocked` now
  names mixed export smoothing (a new export, not a new capture) or a
  playback level that moved (capture the three again).
- **Found while wiring this in.** `finish` was handed `Sub Midbass Both` as
  the sub when a `Sub` capture was there too. Sweeps exported by `rew_api.py
  export` were read as moving-mic captures. With sweeps at several mic
  positions, `imaging` is now given position 1. `capture-plan` mentions
  `--goal bass3` when it was not asked for.
- Nothing here has been run on a car or heard. The `acoustic-xo` and
  `bass-optimize` lines were exercised with made-up tunes and synthetic
  sweeps only.

## 1.32.0

- **`lr-match --mode image`: one-sided cuts for image focus.** Target mode
  cuts a side only where it is louder AND above the anchored target; on the
  2026-07-14 midbass solos it proposed 2 cuts (mismatch 3.40 to 3.03 dB). Image mode judges each side
  against its own trend, cuts the louder side only where it has a peak of its
  own, never copies a dip, and checks tone on the sum. With `--confirm` (the
  pair together, the full system) a cut narrower than Q 4 is kept where those
  captures show the same peak: midbasses 3 cuts (left 155 Hz Q8.0 -4.75; left 809 Hz Q8.0 -2.75; right 646 Hz Q7.0 -3.75), mismatch 3.45 to
  2.75 dB; tweeters 3 cuts, 3.26 to 2.98 dB. Without `--confirm`, Q stays at
  4 or broader and it proposed 1 and 1. Predicted from magnitude; not heard.
- **`propose` checks a shelf before a trim.** `shelf_check` says whether one
  high-shelf cut on the tweeter channels beats a level trim. On the real
  capture: -5.5 dB at 7000 Hz takes the target error from 3.80 to 3.56 dB (best
  modelled trim 3.72). `--shelf-first` previews the PEQ on top: 1.01 dB against
  1.39 where a boost is allowed, 1.93 against 1.97 with cuts only. The preview
  is marked `preview_only` and `verify` refuses it.

## 1.31.0

- **`bass-optimize`: the sub and both midbasses solved together.** From timed
  sweeps of each alone at several fixed mic positions it searches the sub's
  polarity, the sub's delay against the others and one all-pass for the
  setting where the three add closest to their in-phase maximum at every
  position, and says what to enter in PC-Tool. The simplest tool within
  0.2 dB of the best wins. It writes nothing and proposes no EQ. Known-answer
  tests: a sub 3 ms late comes back as 2.99 ms on every other channel; 2 ms
  early as 2.01 ms on the sub; an inverted sub as a polarity flip. Not yet
  run on a car.
- **`capture-plan --goal bass3`** lists the fifteen sweeps. Sweep captures
  carry `kind: sweep`, and `rew_api.py capture-run` now leaves them alone (it
  would have walked the `validate` sweeps as RTA captures).
- **The treble note asks instead of telling.** 1.28.0 said to lower both
  tweeter channels when 3-16 kHz sat above target as a whole. On the
  2026-07-14 captures, trying every sub and tweeter trim on the solos moved
  the target error only from 3.80 to 3.70 dB, and tweeter trims past 1 dB
  made it worse. The note now says to decide level or shape from the solos.

## 1.30.0

The three items 1.29.0 left open (`docs/audits/2026-11-12-external-review.md`).

- **The A/B level match is a loudness figure.** The predicted loudness change
  was an audibility-weighted power sum, which the bass dominates. Against
  ISO 532-1 (Zwicker, diffuse field) on nine typical changes it was off by
  0.76 dB rms and 1.56 dB at worst (+4 dB bass shelf: +1.85 dB against +0.29;
  -6 dB at 137 Hz Q0.5: -2.34 against -1.13; +2 dB at 2.2 kHz: +0.27 against
  +0.58), so a matched A/B played bass-cut candidates about 1 dB too loud.
  `loudness.equal_loudness_change_db` (ISO 226 loudness level per ERB band,
  summed in sones) is within 0.11 dB of ISO 532-1 on all nine. `propose`,
  `refine`, `voice-variants` and `voice-match` report it; `propose` keeps the
  old figure as `prediction.level_change_energy_db`.
  `tunelib.loudness_change_db` is unchanged and still aligns capture levels.
- **`acoustic-xo`: a driver's acoustic roll-off against its crossover's
  slope.** From one solo capture: the acoustic -6 dB point, the slope the
  roll-off fits, and the skirt against the ideal slope down to 18 dB. A skirt
  above the slope gets a cuts-only proposal; one below it is never boosted;
  crossovers are never written. Cabin noise in the stopband is detected and
  not judged. `--out-target` writes the driver's target. `capture-plan --goal
  xo` lists the command per driver.
- **`rew_api.py capture-run`: guided capture.** Walks a capture plan in REW
  and saves each capture under its name, timed from the averaging reset it
  sees in the RTA's sample count. Still GET only: it never starts a signal or
  changes REW. `capture-plan` gives the command as `guided_capture`.

## 1.29.0

Follow-up to the 1.28.0 review (`docs/audits/2026-11-12-external-review.md`).

- **The judge shows the 1/6-octave view beside the ERB one.** The fitters
  work at 1/6 octave but the scorecard read at ERB only, so a narrow fix (one
  bass note 6 dB hot, then fixed) scored 0.49 dB against a 0.5 dB margin: a
  `tie`, with the advice "keep the existing tune". `candidate_judging` now
  carries `resolution_view` and per-band `resolution_improvement_db`; on such
  a tie `tie_action` sends the decision to the blind A/B. The verdict is
  unchanged. `verify` reports `target_error_db` in both views.
- **`capture-plan` asks for a second full-system run by default.** One run
  caps every filter at Q 4 and measures no repeatability.
- **Near-identical bands are merged.** Two boosts on one spot
  (70.6 Hz Q3.95 +1.75 and Q3.93 +1.5) become one band when the response is
  the same within 0.25 dB and the total stays inside the stacked-boost limit.
- **`analyze` no longer says "darker" beside the tilt conflict note.** When
  the full-band slope and the slope above 1 kHz disagree, `tilt.measured.read`
  says so; the old text moves to `full_band_read`.
- **`finish` checks the phase between the sides.** Its third-octave image
  slices are too narrow to tell a phase offset from a delay, so an inverted
  side read `focused`. With timed left/right sweeps it now runs the octave-band
  check `imaging` uses and reports `imaging.phase_split`.
- **The benchmark covers the path most tunes take.** New case
  `narrow_peaks_single_run`: one moving-mic run through `pipeline.propose` on
  cars with narrow shared peaks, scored at unseen positions. The same case on
  1.27.0: mean unseen-seat gain 0.631 dB, worst seat -0.433 dB, 6 of 7 clear
  peaks reduced. Now: 0.746 dB, -0.296 dB, 7 of 7.

## 1.28.0

Fixes from an outside review that reproduced each case against 1.27.0
(`docs/audits/2026-11-12-external-review.md`).

- **The resolution lens now reaches a single moving-mic run.** `propose`
  replaced the fitter options that carried the lens when it applied the
  one-run Q limit, so the main path still fitted at ERB: a +5 dB peak at
  63 Hz came back as two cuts either side of it. `fit_peq` also seeds, gates
  and reports at the lens it fits on (it fitted at 1/6 octave but seeded and
  gated at ERB, and returned nothing for a 56/71 Hz pair).
- **What is written is judged as a set.** The lens check ran before boosts
  without evidence were parked for a trial, so a cut could be proposed alone
  while the report's own prediction got worse. Kept cuts are now re-sized
  when the boost they were fitted with is parked (never deeper;
  `fitted_gain_db` keeps the fitted depth), and the kept bands are scored
  together against writing nothing, on both lenses, with the band that costs
  most dropped until they agree. `prediction` reports both lens scores. A
  cut below 200 Hz is exempt from the ERB veto and its cost stated
  (`tunelib.ERB_VETO_MIN_HZ`): a judgment to confirm by ear.
- **A clear peak is no longer lost on a response that is far from target.**
  The 6% whole-band gate rejected a cut at 622 Hz (+7 dB) on a real capture,
  and a rejected cut ended the fit; `refine` stopped the same way. On
  moving-mic captures a cut also passes when it lowers what sits above target
  around it by 1 dB (`tunelib.local_cut_gain`), and a rejected cut blocks its
  region instead. That capture went from 1 proposed band (ERB score
  3.80 to 2.62) to 6 (3.80 to 1.39). Fixed-sweep fitting is unchanged.
- **`coherence` no longer calls a 90-degree handover un-alignable.** rho is
  only the in-phase part; rows at 250 Hz and below that read near zero carry
  `check: quadrature_possible` and point to `mmm-align`.
- **`imaging` sees a phase offset between the sides.** An inverted left/right
  pair read `stable`; bands now report `phase_offset_deg`, and the verdict is
  `phase_split`.
- **Level first, at the top too.** `analyze` and `propose` report
  `treble_balance` and say when 3-16 kHz as a whole is a tweeter level
  question; `tilt.vs_target` says when the full-band slope is steered by the
  bass (the real capture read "darker" while sitting +1.7 dB/oct brighter
  than the target above 1 kHz).

## 1.27.0

Lessons from a full-range audit of one real car, where the judge itself hid
fixable error.

- **Resolution lens.** `propose` and `refine` fit and judge at the finer of
  1/6 octave and ERB (`tunelib.resolution_smooth`). ERB alone is ~0.75 octave
  wide at 50 Hz and reported a 4 dB 56/71 Hz peak-dip pair, consistent across
  four sittings and noise-free sweeps, as flat. `--lens erb` keeps the old judge.
- **Two lenses must agree.** `refine` refuses a move that worsens the mean ERB
  score by more than 0.01 dB; `propose` drops any band whose removal improves
  the ERB score. These vetoes are reported separately from repeatability vetoes.
- **Scored to 16 kHz.** The default fit/judge band is 60-16000 Hz (was
  60-12000). The car's 12.5-14 kHz drifted to +2.6 dB under L/R-led edits
  with nothing scoring it. `verify`'s target error uses the same top edge.
- **Net cut-depth ceiling.** `refine_bank(cut_ceiling=True)` vetoes moves that
  deepen a bank past -15 / -12 / -10 dB (below 300 Hz / 300 Hz-1 kHz / above);
  existing depth is tolerated. A greedy search had stacked a 615 Hz resonance
  to -18 dB with every step validated.
- `pipeline.build_parser()` exposes the CLI parser; `tests/test_resolution_lens.py`.

## 1.26.0

- Audit corrections: common-support verification, nuisance-level-consistent
  tonal judging, contiguous regional evidence, power-preserving MMM fit inputs,
  source-recording identity checks and regional crossover evidence eligibility.
- Joint refinement applies vehicle restrictions and local deficit guards,
  preserves Q during other parameter moves, and prunes physically infeasible
  candidates before shortlisting. Repeat-level spread above 0.75 dB is held.
- Listening logs reject report collisions, write atomically and deduplicate
  stable session IDs. Either-direction preference uses a two-sided exact test.
  Context-bound choices require hashed variant/baseline provenance; knob values
  record applied changes and next experiments stay close to the tested range.

- `stereo-refine` jointly evaluates remove/relax/refit moves on two existing
  PEQ banks against keeping the current tune. Selection and reporting share
  fixed-anchor judging, repeated-pass regression guards, L/R mismatch checks,
  clean-output ceilings and optional timed neighbour checks. Proposals only;
  measured audible improvement remains to be established in the car.
- `ab-result --context` records listener, baseline SHA-256, SPL and environment;
  `prefs --context` isolates those choices. Unselected mixed contexts fail.
- `stereo-propose` now power-pools MMM repeats, rejects known same-recording
  exports, and accepts the confirmed DSP rate for its filter model.

## 1.25.0

- **MMM evidence authority.** `frames` tags every export from a source recording
  with its SHA-256 capture ID and labels the half-path result as within-pass
  consistency. Repeatability-gated MMM comparisons reject two files from the
  same known recording; multi-pass MMM analysis does too.
- **Repeated-pass pooling.** Independent MMM passes are averaged in linear
  power while fixed-position spatial analysis retains its existing treatment.
- **Consistent measured candidate judgment.** `verify` and measured crossover
  review now include the same fixed-anchor scorecard as the candidate
  judging path, alongside their existing regional and timing guards.
- **Real-car validation route.** `corpus-check` replays hashed local before and
  after sessions, enforces independent recordings and held-out
  vehicle/listener groups, and reports objective and blind outcomes. No
  real-car corpus or revised universal weights are bundled.
- `capture-plan` specifies a repeatable small ear-centred MMM movement and
  makes the distinction between a full repeat pass and split halves explicit.

## 1.24.0

- **Listening sheet.** `assets/emma_listening_sheet.html` is the 280-point EMMA
  SQ scoresheet as an offline phone page, for your own listening or a judge's
  sheet copied in. `finish --heard` puts each lost point next to what the
  captures measured, with how far they explain it, and `next` picks up a
  sheet saved beside the captures.
- **`finish` uses the 2026 judge book's instruments** (electronic bass,
  electric guitar, banjo, vibraphone, triangle, over the ranges `imaging
  --bands emma` uses) instead of the 2024 book's flute and celesta, across the
  part of each range both sides play, up to 16 kHz. It also reports
  `emma_bands`.
- **`trust-check`**: after `capture-plan --goal validate`, decides whether
  `mmm-align`, the stability map, `frames` and the test signal are trusted,
  advisory or to be removed on this car, each against an independent
  measurement of the same thing.
- **`propose --dsp-rate`** models bands at the confirmed DSP rate (fitter,
  boost gate, held-out validation, vehicle guards); without it the report says
  96 kHz was assumed. `refine` now fits the filters it adds at the confirmed
  rate too (it fitted additions at 96 kHz).
- **Height and distance voicing knobs** in `voice-variants` (`--height-db`
  near 8 kHz, `--distance-db` near 4 kHz), learned by `prefs`.
- **First-tune guide**, `references/first_tune.md`, ported from the
  `improve-first-tune-workflow` branch and updated for `capture-plan`, `next`
  and `finish`.
- Fixed: octave smoothing carried a capture's empty low bins into every band
  above them, so `stability` read every band as stable for an export that
  starts above 10 Hz.
- First live agent evals: `evals/results/1.24.0.md` (activation recall 1.00,
  false triggers 0, no critical failures in 15 behaviour runs).

## 1.23.0

`pipeline.py finish`: what still decides the sound once the system sum is on
the target, from published psychoacoustics and the EMMA judging rules
(`docs/research/2026-10-29-beyond-the-target-curve.md`). It lists residual
broad peaks to cut (not dips), checks that each EMMA instrument band images in
one place (centre and focus, from level and, with timed sweeps, time), flags
overlapping passbands between drivers mounted at different heights, checks
the sub for leakage above 120 Hz and harmonics against Fielder & Benjamin's
limits, and compares bass decay with Fazenda et al.'s audibility thresholds.
`next` suggests it. Also fixed: the `.mdat` reader labelled REW's distortion
arrays off by one (the second array is the fundamental).

## 1.22.0

Leaner where an agent reads, and two commands that prevent bad captures and
wrong tool choices. `capture-plan` turns the tune and the session goals into the
named capture list, REW settings, averages for the capture length, the mic's
level ceiling, the T1 delay for `mmm-align` and a RAW/XO/EQ sequence that never
removes a tweeter's or midrange's high-pass. `next` audits whatever was captured
and prints the commands that apply, with their arguments. `xo-check` gains
`--section` and a PEQ-only mode. `core_workflow.md` lost 14% (the tunelib
function table moved to `references/tunelib_api.md`, step 7 now routes through
`verify`, duplicated beta-format text went) while gaining a decision table by
what was captured; `methodology.md` lost 15% by condensing ten case-study
sections to their rules (the full stories are in `docs/case-notes.md`). Real REW
files from one car are now regression fixtures (`tests/fixtures/real`), and a
doctrine test fails if trimming ever drops a hard rule. The README's long
explanation, development notes and version history moved to
`docs/how-it-works.md`, `docs/development.md` and this file.

## 1.21.0

Version 1.21.0 reads everything a single MMM capture carries. `.mdat` files
are read by structure (the old byte scanner picked the mic calibration curve on
RTA files and a distortion array on an axis 21% wrong on sweep files); the
whole REW header is parsed (and REW's Format line is no longer misread as the
export's smoothing); `capture-audit`, the moving-mic noise floor, summation
coherence, four-capture alignment, peak-trace stability, the RAW/XO/EQ
crossover check, listening-level and road-noise voicing, learned preferences,
frame-level statistics, read-only REW RTA endpoints and experimental test
signals are new. See "Single-run MMM intelligence" in
`helix-rew-tuner/references/methodology.md`.

## 1.20.0

Version 1.20.0 fixes four things found re-running the skill on a real car:
`bass-trials` now scores each trial against its own unchanged model (before,
model error made even the zero-change trial fail and every trial was rejected);
the RTA-mode tilt guard no longer refuses single-driver MMM captures; vehicle
guards veto any `refine` edit whose net transfer lifts a protected zone or
narrows a boost past the Q cap; and the `quality-check` message now lists every
accepted evidence group, headroom included.

## 1.19.0

Version 1.19.0 adds `audible-study`, a measured finalist review covering acoustic
crossover choices, multitone workload, sustained output, bass across the driver's
head area, stage/volume preference trials and physical noise triage. See
`helix-rew-tuner/references/audible_tuning.md` for its manifest and limits.

## 1.18.0

Version 1.18.0 corrects the two known level-anchor cases and holds one reference
through refinement and judging. `--partner` and `--limits` connect L/R and measured
compression/distortion evidence to filter choices. `stereo-propose` builds shared
and side-specific cuts; `bass-trials` checks small sub gain/delay/polarity trials
against the actual measured sum; `voice-match` calculates blind A/B trims from
actual candidate system captures. Voicing variants include a broad presence option.
See [audible tuning](helix-rew-tuner/references/audible_tuning.md) for commands,
capture requirements and what counts as a confirmed improvement.
