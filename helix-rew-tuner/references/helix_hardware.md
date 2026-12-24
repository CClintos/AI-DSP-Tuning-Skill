# Helix / Audiotec Fischer DSP hardware notes

Reference for filter capabilities and limits. Verified against DSP PC-Tool 4 for
the P SIX DSP MK2; most applies across the Helix DSP line, but confirm limits for
the specific model when in doubt (they're in that model's PC-Tool).

## EQ / filter modes (PC-Tool 4)

Four per-band EQ modes: **Parametric**, **FineEQ**, **Allpass**, **Shelf**.

- **Parametric / FineEQ PEQ**: Q range **0.5–15**.
- **All-pass**: 1st order (90° at corner, no Q) or 2nd order (180° at corner).
  **Q range CORRECTED 2026-07-11**: earlier documentation here claimed a hard
  0.5–2 hardware ceiling — that was wrong. A real PC-Tool screenshot shows Q=9
  accepted and displayed (Band 14, 420 Hz, 2nd order). Don't tell a user a
  high-Q APF is illegal or will get clamped — it won't. High Q is often the
  *correct* choice for a narrow null: it confines the phase rotation to the
  target frequency instead of spilling a broad correction into neighbouring
  bands (a low-Q APF aimed at a narrow null can create a new, broader hole
  elsewhere as its own tradeoff). The real cost of high Q is **group delay /
  transient ringing**, not legality — evaluate that directly (`tunelib.
  group_delay_ms_from_H`, and for an L/R pair `interaural_group_delay_ms` —
  see methodology.md's All-pass cookbook) rather than treating Q itself as the
  risk metric. AF's own guidance that "Q above 1.5 is rarely used" is a style
  note about typical taste, not a hard limit.
- **Shelf**: first band (25 Hz) = low shelf, last band (20 kHz) = high shelf; the
  **Q (0.1–2) IS the slope** (no separate S parameter). Shown green in PC-Tool.

## Hardware gain ceiling

**+6 dB max boost, −15 dB max cut, per band** (applies even in Parametric mode).
`tunelib.validate_peq_band` enforces −15…+6 and Q 0.5–15.

- Stacking multiple bands at the **same** frequency is fine and even recommended for
  deep **cuts** (e.g. killing a resonance), but **never for boosts** — same-frequency
  boosts compound fast into digital clipping. Same-frequency cuts are unproblematic.
- PC-Tool's slider step is 0.25 dB — write gains as clean 0.25 multiples so they
  don't snap on next open.
- Always run `tunelib.headroom_report` on the final per-channel PEQ stack; if the
  cascade peak risks clipping, recommend an output-level trim.

## Crossovers

Butterworth / Bessel / Tschebyscheff / Linkwitz / Self-Define characteristics,
slopes up to −42 dB/oct (64-bit DSP units — internal sample rate varies by model,
see Delay & polarity below). Slope/type/bypass changes remain manual in PC-Tool;
corner frequencies (`F`) on already-engaged Helix `.afpx` crossovers may be
updated only via an explicitly confirmed `crossover_freq` plan edit
(`afpx.write_crossover_freq`), which preserves slope/type/bypass and enforces
driver-`Fs` high-pass protection.

## Delay & polarity

Per-channel delay in samples. Delay writes are lower-risk than all-passes but
should still be **user-initiated for that specific change, every time**, not
auto-written from a search result, and always **verified by re-measure** after.
`afpx.write_delay_samples`/`afpx.verify_delay_write` make the write itself
safe and specific (touches only the one intended value, verified nothing else
moved) — they do not change *when* it's appropriate to write. See
`afpx_format.md` for the write-path details.

**Polarity is `CINV` on `<OC>` — confirmed by controlled diff, not `PM`/`P` on
the delay tag.** (This section previously said the mapping was unverified;
that was resolved and this note was stale — see `afpx_format.md` for the full
account.) `PM`/`P` are not the polarity control. `P` is the channel Phase
control, writable only through the verified Phase-control path in
`afpx_format.md` (which refuses a write unless `PM="4"`); never write either
field as a polarity substitute.

**Sample rate is model-specific — never assume it.** The P SIX DSP MK2 runs at
96 kHz internally, so `delay_ms = samples / 96`. A different Helix model may run at
a different internal rate. Converting a delay computed for one rate into samples at
the wrong rate silently doubles (or halves) the real physical delay and wrecks
alignment — the error won't be obvious from the numbers alone. **Confirm the actual
internal sample rate for the specific unit (from PC-Tool, not assumed) before doing
any delay math**, and use `tunelib.ms_to_samples` / `samples_to_ms` with that
confirmed rate rather than hardcoding 96 kHz. Keep proposals anchored in physical
milliseconds first — that's the number that stays meaningful across models — and
convert to samples last.

## Channel Phase control (PC-Tool "Phase")

Audiotec-Fischer processors offer a per-channel **Phase** setting in PC-Tool
("Phase, Polarity & Time"). **Audiotec Fischer's own knowledge base** (DSP
PC-Tool → Time alignment, audiotec-fischer.de/en/knowledge-base/DSP-PC-Tool/time/)
documents it: a **2nd-order all-pass with a variable corner frequency** that
PC-Tool calculates automatically from the channel's **high-pass** setting so the
dialled shift lands there — on a **subwoofer** channel the **low-pass** is the
reference instead — in **5.625° steps from 0 to 354.375°** (their example: HP at
1008 Hz, 90° → 90° of shift at 1008 Hz). It is not an all-pass you place by
frequency: you dial an ANGLE. The one thing the manufacturer does not publish is
the filter's width; Resonalyze's author measured it on a DSP ULTRA S over ~60
electrical sweeps (github.com/DIMOSUS/Resonalyze,
`docs/tech/dsp-helix-phase-control.md`, MIT) as **Q = 1** — nine ratio curves fit
one RBJ all-pass at 0.11–0.17° rms with Q = 1.0000, corners matching "phase =
setting at the crossover" to 0.2 % (90° at a 5 kHz reference → 7977 Hz corner at
96 kHz; 180° → 5000 Hz; 270° → 3107 Hz). The same PC-Tool calculation serves the
whole range, so the model is used for the P SIX as well.

**Only some channel types have it.** Per the same knowledge-base page, the fine
5.625° control exists only on channels the **IO menu** defines as **subwoofer**
or **mid/high in a fully active system**; channels defined as **"low"** or
**"fullrange"** get polarity only (0°/180°). In `.afpx` the delay tag's `PM`
tracks this: on a real P SIX MK2 tune it read `4` on exactly the High and
Subwoofer channels and `1` on the Low and Full ones. `afpx.channels()` reports
`fine_phase_available` from it, and a `phase_rotation` write on any other channel
is refused — change the channel's type in the IO menu first if a fine phase is
really wanted there.

**Order (manufacturer's advice):** in a fully active system set the phase
relations bottom-up — subwoofer↔woofer first, then woofer↔midrange, then
midrange↔tweeter. Each channel's control acts at its OWN lower crossover, so a
later (higher) adjustment barely disturbs the junctions already set below it.

- **Grid**: 64 steps of 5.625°, 0–354.375° (measured on a subwoofer channel;
  older tool generations reportedly step mid/high channels by 11.25°).
- **Reference is the crossover as configured**, even when that filter is
  bypassed or its slope is OFF. Moving the crossover silently turns the same
  angle into a different filter.
- **Corner ceiling** 3/16 of the processing rate (18 kHz at 96 kHz). On a
  tweeter crossed at 5 kHz the first few steps all give the same filter —
  about 29° minimum.

`tunelib.helix_phase_rotation(angle, reference_hz, sample_rate_hz)` returns the
corner, whether it was capped, and the angle actually delivered;
`helix_phase_rotation_H(...)` gives the complex response to fold into a
prediction (e.g. as a candidate in `junction_phase_score` or a one-sided L/R fix
next to `optimize_allpass`). It costs no EQ slot, which makes it attractive for a
one-sided L+R correction.

**Storage — VERIFIED 2026-10-01.** The P SIX DSP MK2 exposes the control in
PC-Tool 4.80b ("Phase, Polarity & Time"), and `.afpx` stores it as `P` (degrees)
on the channel's delay tag — one controlled diff, one changed attribute (see
`afpx_format.md`). It is writable through a plan's `phase_rotation` edit, which
is **phase-domain**: per-edit confirmation, never in the same plan as EQ, and a
re-measure afterwards like any delay or all-pass.

If a prediction and a re-measure ever disagree about a Phase setting,
`tunelib.phase_control_check(freqs, before, after, angle, reference_hz, fs)` on
two solo captures of ONE driver (Phase 0° and N°, same mic position and timing
reference) fits out timing-reference jitter and tests the Q=1 assumption
directly — optional, not a precondition. If measurements were taken with a Phase
setting active, it is already inside them; `afpx.channels()` shows every
channel's angle.

## Driver excursion safety (optional — only with driver specs)

If the user provides a driver's resonant frequency (Fs), check any high-pass corner
against it with `tunelib.hpf_excursion_risk`: an HPF below roughly 1.1× Fs doesn't
meaningfully restrain excursion at resonance, at any slope. A shallower slope
leaves more drive at resonance, so a tweeter needs a higher corner: about 1.5× Fs
at 18 dB/oct and 2× Fs at 12 dB/oct. Don't rely on 6 dB/oct to protect a tweeter. This is advisory only (no Xmax/thermal
data needed) and should **never fire from an invented or assumed Fs** — only when
the user actually supplies one.

## Measurement setup gotchas (found during real tuning sessions)

**Moving Mic Method (MMM) / RTA captures have no noise rejection — a real dip
can read as falsely filled.** A fixed sweep's deconvolution rejects steady
background noise; a plain RTA/MMM capture just sums whatever's present at
each frequency, cabin noise included. **Confirmed as a real failure on a live
project, not a hypothetical, and independently reconfirmed the same way in a
second live session on the same tune**: a genuine ~8-13 dB electrical PEQ cut
read as a flat, unremarkable response on an engine-running MMM capture, and was
only caught because a later engine-off sweep of the same tune showed the true
depth. **Capture MMM intended for tonal/EQ decisions with the engine off**
(and as quiet a cabin as practical) — there's no way to retroactively tell a
real dip from a noise-masked one from the trace alone, so this is a capture-
time discipline, not a post-hoc fix (same reason `gating_warning` is a
capture-time check rather than a correction). See `methodology.md`'s
"Measurement method selection" section for the fuller sweep-vs-MMM picture —
MMM is still the *preferred* source for tonal/EQ conclusions when captured
correctly, this gotcha is about how to capture it correctly, not a reason to
avoid it.

**Digital Input Activation race condition.** If the DSP's input activation is set
to "Automatic via Signal Detection," the first chirp of an acoustic-timing-reference
measurement can get eaten mid-switchover — the input hasn't finished waking up yet
— producing nonsensical multi-second "delay" results that have nothing to do with
the actual acoustic path. **Fix: set input activation to Manual for the tuning
session**, or pre-warm the input with REW's "Check Levels" for a few seconds before
hitting Start, so the switchover has already happened before the reference chirp
plays.

**Rear-fill matrix routing.** Some installs route rear channels as a stereo-
difference matrix (e.g. Rear L = 0.5×FL − 0.5×FR) instead of a discrete feed. This
has real consequences the crossover-based channel-role inference can't see:
(a) it can't be exercised with mono or dual-mono test content — the difference
signal is literally zero, so a mono sweep/track will show nothing on that channel
even if it's working correctly; (b) it should be **excluded from front-stage tonal-
balance decisions**, since by design it only ever carries the stereo difference,
not a driver's own direct response. **Ask about rear-channel routing during
intake** — it's a routing question, separate from (and not detectable from) the
crossover-based role inference in `afpx.py`.

**Acoustic timing reference vs. XLR/hardware loopback — is it worth buying
loopback hardware?** A hardware loopback only changes *how* the timing reference is
established (electrical correlation instead of acoustic correlation via chirp) —
it changes nothing about the physics being measured, and it does **not** fix
clipping (gain-staging is a separate, orthogonal problem). Its real value is
workflow reliability across many repeated sessions (no chirp-detection failures to
troubleshoot), not incremental tuning accuracy over a clean acoustic-reference
measurement. Useful framing if a user asks whether dedicated measurement hardware
is worth buying: it buys convenience and reliability, not more accurate tuning
data.

**Digital vs. analog signal chain for measurement.** With acoustic timing
reference active, REW's per-sweep correlation absorbs any fixed bulk-latency
difference between playback paths — so a "lower latency" analog+ASIO signal chain
buys no real accuracy advantage over a digital one for tuning purposes. What
actually matters: **measure through the same signal chain used for real
listening**, and avoid switching the DSP's input source between measurement and
listening (this also ties directly into the Digital Input Activation race
condition above — switching the source can retrigger that same switchover delay).

## Other model notes

- Channel count varies by model (P SIX = 6 amplified + digital; DSP.3, M-SIX,
  V-SIX, etc. differ). Read the actual count from the `.afpx` (`afpx.py channels`),
  never assume.
- **Tone Control caveat**: if a connected Director/URC remote has Tone Control
  enabled, PC-Tool reserves band 2 on every channel for its bass/treble control.
  A reserved band 2 looks identical in the file to an unused one — it can't be
  detected from the `.afpx` alone. If band 2 seems stuck, ask the user to check the
  remote's Tone Control setting rather than assuming a bug.
- Internal processing is 64-bit / 96 kHz; a clean digital (optical/coax) source
  avoids an extra A/D stage but isn't required for tuning. Measuring through the
  optical input also gives the same digital level every session. The unit
  switches to optical by itself when it sees a signal there (can be turned off
  in PC-Tool), so keep other optical sources silent while capturing.
- **Two setup memories** (P SIX DSP MK2 manual): hold the control button for one
  second to switch. Used for blind A/B (`ab-make`): X in memory 1, Y in memory 2.
- **Power Save**: the unit powers down after 60 s with no input (delay adjustable
  or off in PC-Tool). Turn it off or keep the noise playing for a capture session,
  and restart RTA averaging once the noise is back.
- **Virtual Channel Processing (VCP)**, where PC-Tool offers it, adds a stage of
  virtual channels (EQ and delay, no crossover) between inputs and outputs. Its
  file layout has not been verified: writes refuse a file whose channel blocks
  (and, for delay and phase, delay tags) are not one per channel
  (`afpx.check_layout`), and a VCP
  file may also need checking by hand. Do not write to a VCP tune until a pair of
  VCP files (VCP on, flat; VCP with one known band and delay on one virtual
  channel) has been compared.
