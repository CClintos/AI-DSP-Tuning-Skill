# By-ear final voicing (parked SQ vs daily driving)

Use this guide when the tune already tracks a downward-tilted target curve with
clean crossovers, timing, and verified baseline guards — and especially when
new microphone captures are impractical. It translates peer-reviewed
psychoacoustics into safe, reversible voicing moves you can verify by ear.

## Ground rules

1. **Back up and clone first.** Never edit your reference preset in place.
   Store Parked SQ in one memory/preset and Daily Driving in another so you can
   A/B rapidly before ear adaptation resets your judgment.
2. **Make all edits while parked.** On the road, only switch between finished
   presets (or let a passenger switch).
3. **Mute differential rear fill during Steps 1–4** so you isolate front-stage
   imaging, tone, and sub-to-midbass cohesion before adding ambience.
4. **Move symmetrically and broadly.** Use broad filters (`Q <= 1.5`) in
   `0.5–1.0 dB` steps, linked identically across L+R (or sub + midbass together).
   Level-match A/B switches so loudness bias never masquerades as better sound.
5. **ACO vs non-ACO Helix hardware:**
   - On **ACO** processors (VCP / Input EQ / DSP PC-Tool 5–6), apply broad
     voicing shelves on Input EQ or linked VCP Group EQ; optionally use DLC/RTC
     for low-volume ISO 226 compensation.
   - On **non-ACO** processors (for example P SIX DSP MK2 on PC-Tool 4.80b),
     there is no VCP or DLC: copy the exact same broad filter onto both L and R
     output channels (the sub and front midbass output channels from your
     channel map for bass, the tweeter and midbass pairs for the top) and keep
     two stored presets.
     When Slot 0 (`dF=25`) is already occupied by a PEQ, use
     `pipeline.py voice-variants --allow-peq-shelf-fallback` to place one
     shared broad PEQ approximation in a free middle slot across sub and
     midbass together.

## Strict voicing hierarchy

### 1. Centre vocal lock and L/R phase stability (parked, rears muted)
Play dry centre-panned vocals and mono pink noise.
- **Whole voice leans L or R:** trim front L vs R midbass+tweeter together by
  `0.5 dB` steps (rarely more than `1.0 dB`).
- **Chest is centred, sibilants ("s/t") pull to one A-pillar:** trim tweeter
  gain `0.5 dB` on the pulling side before trying `0.02–0.05 ms` tweeter delay.
- **Voice sounds phasey, wide, or "inside your head":** inspect per-channel EQ
  and polarity across `300 Hz–5 kHz` for accidental asymmetric narrow filters
  or polarity inversion.

### 2. Vocal realism, 2-way flare, and better-ear comb rule (parked, rears muted)
Scan natural vocal, piano, and guitar tracks at moderate level (`~75–80 dB`).
- **Thin / papery:** `+1.0 to +1.5 dB` broad bell at `180–220 Hz` (`Q 0.8–1.0`).
- **Boxy / cupped:** `-1.0 to -1.5 dB` broad bell at `320–450 Hz` (`Q 1.0–1.2`).
- **Nasal / honky / recessed:** `-1.0 to -1.5 dB` broad bell at `800–1,100 Hz`
  (`Q 1.0–1.4`; reduces both studio nasality and Blauert's 1 kHz rear bias).
- **Ear-divergent dips (for example ~750 Hz):** if left-ear and right-ear
  sweeps disagree by `4–6+ dB` (`tunelib.better_ear_boost_screen` or
  `binaural`'s `comb_boost_risk_bands`), leave the spatial-average dip
  unboosted. Under the better-ear effect, boosting fills the glass null poorly
  while driving the unaffected ear into a coloration peak. Only audition a
  broad `+0.5 to +1.0 dB` (`Q <= 1.2`) lift if multiple dry vocal tracks sound
  hollow at both ears, and undo it immediately if focus blurs or honk appears.
- **Glare / shout / 2-way directivity flare:** in a 2-way front stage with
  a high mid-to-tweeter crossover, the beaming door woofer hands off to a
  wide-radiating A-pillar
  tweeter right inside the ear canal's `2–5 kHz` sensitivity peak. Try
  `-1.0 to -2.0 dB` broad bell at `2.8–3.5 kHz` (`Q 0.8–1.2`).
- **Veiled / low stage:** try `+0.5 to +1.0 dB` at `3.2–4.0 kHz` (`Q 0.8–1.0`).

### 3. Sibilance vs air (parked, rears muted)
- **Spitting "s/sh/t" or cymbals floating near the headliner:** `-1.0 to
  -2.0 dB` broad bell at `6.5–8.0 kHz` (`Q 1.2–1.5`; addresses sibilance and
  Blauert's elevated 8 kHz band).
- **Whole top end sounds brittle/clinical:** swap separate bells for one
  `-1.0 to -2.0 dB` high shelf at `2.5–3.5 kHz` (`Q 0.6–0.7`).
- **Clean sibilance, muted breath:** `+1.0 to +1.5 dB` high shelf at
  `10–12 kHz` (`Q 0.7`, cap boosts `<= +2 dB`).

### 4. Sub-to-midbass cohesion and upward masking (parked, rears muted)
- **Kick hollow or bass pulling to the boot:** toggle sub polarity (`0°` vs
  `180°`) first; only then sweep relative sub delay in `0.5–1.0 ms` steps over
  a `~6 ms` half-cycle until the kick's chest hit locks onto its `2–4 kHz`
  beater click on the dash. Judge the whole `40–120 Hz` range, not one note: a
  louder crossover note alone can pick a wrong setting. If you have captures,
  use `mmm-align` or `bass-optimize` instead.
- **Bass sits up front when quiet, retreats when loud:** lower sub gain
  `1.0–2.0 dB` to restore the intended acoustic crossover, check `24 dB/oct LR`
  sub low-pass (`70–80 Hz`), and silence boot/parcel-shelf rattles.
- **Thick / slow / one-note boom:** `-1.5 to -2.5 dB` broad cut at `130–180 Hz`
  (`Q 1.0–1.4`) linked across L+R fronts to clear upward spread of masking.
- **Preserve `1–5 kHz` transient attack snap:** kick-drum impact relies on
  transient loudness contrast and binding the `40–80 Hz` fundamental to
  `1–5 kHz` beater/attack harmonics (Fenton & Lee). Over-cutting `1–5 kHz` to
  chase a "relaxed" tone kills perceived bass punch even when the `60 Hz` graph
  is unchanged.

### 5. "Invisible" differential rear fill (parked, rears unmuted)
Use `pipeline.py rear-fill` when isolated front and rear captures exist.
- **Target level:** `-10 to -16 dB` below front (`~-14 to -16 dB` parked SQ;
  `~-11 to -12 dB` for daily driving). Check `peak_rear_minus_front_db` across
  `500–3500 Hz`, not just the broadband mean.
- **Delay window:** keep net extra delay (after physical alignment) inside
  `15–25 ms`. Delays in the `10–15 ms` zone risk Barron's short-delay comb
  coloration; delays above `~30 ms` risk echo/slapback on fast transients.
  Always shift Rear L and Rear R **equally** to preserve their L/R offset.
- **Bandwidth:** keep rear fill band-limited (`HP 250–300 Hz`, `LP <= 3.5–5 kHz`
  or a lower, steeper low-pass plus a gentle `1 kHz` shelf on low-mounted
  rear doors)
  so vocals and cymbals never pull behind your shoulder.

### 6. Daily-driving road-noise & fatigue preset (30–45 min drive)
Highway road noise in a compact hatchback masks `30–250 Hz` heavily while
leaving `2–8 kHz` exposed above a much quieter noise floor.
- **Check road bass boosts against correlated mono (`System Sum Mono`), not just
  uncorrelated stereo:** uncorrelated stereo pink noise under-reports mono-mixed
  bass (`<120 Hz`), typically by about `3 dB`, and drives differential rear fill
  hotter than typical stereo music does. Measure your own car's difference.
  - **Baseline already warm in mono bass (at or above target, especially with a
    physical subwoofer remote knob):** start with a modest `+0.75 to +1.0 dB`
    broad bell around `38–40 Hz` (`Q 0.8`) on the sub only, and leave the upper
    bass alone. Stacked lifts bloat the midbass.
  - **Baseline lean in upper bass on correlated mono:** use linked sub + front
    midbass low shelves (`+1.5 to +2.0 dB` at `90–110 Hz`, `Q ~0.65`).
  - **Engine idle ≠ highway road noise:** stationary engine idle typically sits
    `12–21 dB` below playback across `25–250 Hz` and misses `60–300 Hz`
    tyre/pavement roar; never use an idle capture alone to justify bass boosts.
- **Fatigue shelf (verify against measured treble — never cut `6.2 kHz` blindly):**
  leave treble flat on the first drive. If 30–45 minutes at highway volume still
  feels forward or tiring (after checking overall SPL and amp headroom), check
  your actual measured `2–10 kHz` curve before choosing a cut:
  - Start with a gentle **`-0.5 dB` broad bell at `3.5 kHz` (`Q 0.8`)** (or
    `-0.5 to -1.0 dB` high shelf at `2.5–3.5 kHz`, `Q ~0.65`) only if measured
    `3–4 kHz` is neutral/positive and highway listening actually fatigues.
  - Do **not** blindly substitute a `6.2 kHz` cut on scooped targets — if
    `5–8 kHz` already reads below target, cutting `6.2 kHz` degrades tone across
    passes. Only trim `5.5–6.5 kHz` if a real measured sibilance crest exists.
- **Highway ambience:** optionally raise rear fill `+1.0 to +1.5 dB` so road
  noise does not erase stage depth.

## 5-track ear-based verification protocol (engine idling, ~72–82 dB)

1. **Correlated Mono Pink Noise (`-10 dB`):** phantom-centre ribbon locked tight
   on the dash; differential rear doors silent. Lower warmth leaning left/right
   points to residual `180–250 Hz` ILD asymmetry.
2. **Chris Jones — *"No Sanctuary Here"*:** deep baritone chest (`120–250 Hz`)
   dead-centre and natural — neither hollow nor nasal (`630–850 Hz`).
3. **Eagles — *"Hotel California"* (Hell Freezes Over, live):** kick thump stops
   cleanly without `45–50 Hz` boom overhang and snaps on the front dash; crowd
   applause wraps without pulling centre guitars rearward.
4. **Rebecca Pidgeon — *"Spanish Harlem"*:** plucked upright bass walk stays
   even note-to-note across `70–100 Hz`; vocal intimacy stays open without
   `5–7 kHz` sibilant zing.
5. **Nils Lofgren — *"Keith Don't Go"* (Acoustic Live):** steel-string plucks
   stay pinpoint-centred with zero tweeter glare or strain at `~82–85 dBC`.

## Folklore to skip

- **"Minimum-phase IIR crossover ringing fatigues your ears; switch to
  linear-phase FIR."** Above 500 Hz, LR4 crossover group delay (a
  fraction of a millisecond at a mid-to-tweeter crossover) sits well below
  listening thresholds, while linear-phase FIR
  introduces pre-ringing outside short backward masking (~`5–20 ms`) plus high
  latency. L/R phase symmetry matters; FIR does not.
- **"Boost above 16 kHz for air."** Most adult thresholds climb steeply past
  `15–16 kHz`; ultrasonic boosts waste tweeter headroom and risk downward IMD.
- **"Global absolute polarity transforms musicality."** Relative polarity
  (L vs R, sub vs midbass) matters strongly; global polarity is negligible on
  complex music in car cabins.
- **"750 Hz is a Blauert stage-height band."** Blauert's established bands are
  `400–500 Hz` (front), `~1 kHz` (rear), `~4–5 kHz` (front), and `~8 kHz`
  (overhead) — not `750 Hz`.
