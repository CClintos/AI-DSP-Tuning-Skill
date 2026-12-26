# AI DSP Tuning Skill

Turn your REW measurements into a more informed car audio tune. Give the skill to an AI assistant, tell it what you hear and what you want to improve, and it can work through the measurements with you.

[Download the skill](helix-rew-tuner.skill) (currently `1.51.2`). Older versions and release notes are on the [releases page](https://github.com/CClintos/AI-DSP-Tuning-Skill/releases).

## How it helps

Your car, speakers, listening position and musical preferences all affect the result. The skill gives a capable AI assistant a tuning workflow and tools to examine that context alongside your measurements.

It can help you improve the overall balance, investigate bass that sounds weak or uneven, check the left and right sides, and work towards a more centred soundstage. It can also examine an existing tune, suggest practical changes and compare fresh measurements after you try them.

## Why this beats simple auto-EQ / graph-matching apps

Many automatic EQ apps take one microphone curve and apply greedy filters until the line looks flat. That can be a handy rough start, but a prettier single-mic graph does not guarantee a better-sounding car — and in several common car-audio traps it actively makes the sound worse.

| Real-world car-audio trap | Simple auto-EQ / graph matcher | AI DSP Tuning Skill |
|---|---|---|
| **Ear-divergent cabin combs** (e.g. side-glass reflection near 750 Hz) | Boosts the spatial-average dip, driving the unaffected ear into a nasal coloration peak. | Screens multi-position and ear-to-ear spread (`better_ear_boost_screen`, `binaural`) and leaves comb dips unboosted. |
| **Phase cancellations vs real tonal faults** | Burns amplifier headroom trying to fill destructive crossover or L/R nulls. | Checks interference, excess phase, and crossover summation before allowing any boost. |
| **Differential (`L−R`) rear fill** | Invisible on mono sweeps, so rear glare and vocal pull go unnoticed. | Checks isolated rear-vs-front level, 500–3500 Hz peak glare, bandwidth, and Barron delay zones (`15–25 ms`). |
| **Parked SQ vs highway driving** | Turning up the sub knob drags bass into the boot as the acoustic crossover shifts upward. | Models road-noise masking and applies linked sub + midbass low shelves (with a PEQ fallback when Helix Slot 0 is full) so bass stays on the dash. |
| **Overfitting & fighting filter stacks** | Stacks narrow opposing filters onto one short mic pass or tweaks one band at a time. | Uses repeatability floors, cross-date validation, joint cluster refinement, and treats "stop" as a valid win. |
| **Hardware safety & file integrity** | Overwrites presets or quietly alters crossovers, sample rates, or L/R pairs. | Never modifies the source tune, guards crossover edits to confirmed corner-frequency moves (`crossover_freq`) that preserve slope/type and enforce tweeter Fs limits, flags inherited `Q > 3` boosts and headroom limits, and round-trip lints every `.afpx` write. |

## Why a frontier AI model + deterministic scripts matters

A car DSP tune is a judgment problem built on top of strict maths. Neither a standalone chatbot nor a blind auto-EQ script solves both halves well on its own:

- **Deterministic Python scripts handle the maths and file safety.** Exact biquads at your confirmed DSP sample rate, phase/coherence/repeatability checks, multi-position leave-one-out validation, loudness matching, and binary `.afpx` round-trip verification all run in tested code. The AI never guesses filter bytes or calculates frequency responses in its head.
- **The frontier model handles engineering judgment.** It reads your car's real context (LHD/RHD seating, 2-way directivity jump, rear-fill routing, ACO vs non-ACO Helix limits), weighs conflicting captures across dates, translates what you hear into targeted checks, pushes back when the data is weak, and guides you through blind level-matched A/B and by-ear voicing when recapturing isn't practical.

## What the skill can do

- **Measurement & capture intelligence:** Plan REW sweeps or MMM passes (`capture-plan`), audit existing `.mdat` sessions or text exports (`capture-audit`, `next`), check repeatability across passes, and detect dynamic/loudness-contour head units (`source-audit`).
- **Tone, EQ & bass/crossover analysis:** Jointly propose and refine PEQ banks (`propose`, `refine`, `stereo-refine`), solve sub and front midbasses together (`bass-optimize`, `mmm-align`), check acoustic crossover roll-offs (`acoustic-xo`), flag ringing and driver stress (`finish`, `driver-stress`), and screen clean-output headroom (`peak-budget`).
- **Imaging, binaural & rear-fill diagnostics:** Track frequency-dependent phantom centre pull (`imaging`), compare left/right ear sweeps (`binaural`) and L/R phase options (`lr-phase`), and audit differential rear-fill level, peak glare, and delay zones (`rear-fill`).
- **Real-world voicing (parked SQ vs daily driving):** Separate voicing taste from measurement correction (`voice-variants`, `--allow-peq-shelf-fallback`), estimate ISO 226 level shifts (`listening-level`) and road-noise masking (`road-noise`), build blind level-matched A/B tests (`ab-make`, `ab-result`), preview EQ on WAV clips (`audition`), and follow a science-backed by-ear protocol (`references/by_ear_voicing.md`).
- **Zero-loopback UMIK-1 MMM & psychoacoustic suite (`umik-audit`):** Recover polarity, residual delay magnitude, and spatial coherence from Normal/Inverted MMM pairs (with energy-conservation and decoherence gates), synthesize advisory asymmetric acoustic-LR24 crossovers for door beaming, screen crossover-band minimum-phase PEQ rotation and block unilateral front L/R all-pass edits (`>35 us`), audit Cam-scale direct-sound ripple/ping-pong/group delay, enforce duplex-theory frequency-segmented L/R matching, compute measured road-noise ERB-masking + ISO 226 daily voicing, audit up-front bass isolation and offset-XO options, classify Klippel Vol-Up strain, and run defensive Blauert stage-height checks.
- **Session evidence checks (`umik-audit`):** Find and correct a volume change between captures, list every capture that was not used, score candidate tunes for uncorrelated noise and mono programme, and require left/right-only edits to repeat on separate dates.
- **Safe DSP file verification:** Read-only hardware inspection including inherited `Q > 3` boost audits (`hardware-inspect`), strict `plan` → per-edit confirmation → `apply` writes that never alter the source tune or crossovers (with P SIX DSP MK2 `<IC>` input delay tags properly excluded from `<OC>` delay checks), and before/after verification on fresh captures (`verify`).

## Moving microphone measurements

If you tune with the moving mic method (MMM), you can use your REW RTA measurements to analyse and optimise EQ. Repeated captures help the skill find changes that hold up across measurements. Left, right and combined captures can help it investigate midbass summation.

MMM shows the averaged frequency response. Timed sweeps are still needed for phase and delay analysis.

## New in v1.51

- **Safer file writes.** The skill now sees crossovers and EQ that are bypassed in PC-Tool, and graphic-EQ bands it used to call empty slots. Tweeter high-passes cannot be walked down in small steps, and every write shows what was there before.
- **Works from your car's own settings.** `umik-audit` reads the crossover from your tune instead of assuming one. If it does not know your sample rate or tweeter resonance, it says so and leaves that check out.
- **Clearer sub timing.** A phase step that helps but is not enough is no longer called the wrong direction. Give it the tune from before the step and it works out how early or late the sub is.
- **Fewer false alarms.** It scores your present crossover and EQ first, and tells you to keep them when nothing better is found. A better but quieter tune is no longer scored down for being quiet. Good bass captures are no longer blocked because the microphone moved.
- **Did the retune land?** `umik-audit --retune-from` compares a new session with what your last set of changes should have done. It needs `System Sum` and each driver on its own from before the change, with the sub saved as `Subwoofer`.
- **Better cuts.** Real peaks are cut to the depth they need, even when a boost nearby was set aside, and sessions played at different volumes can be used together. When the tweeters are simply too loud, it asks for a level trim before any treble EQ.
- **`next` uses what you captured.** It lists more of the checks your captures can run, and names any capture it did not use.

## New in v1.50

- **Zero-loopback sub phase-sign proof (`--phase-before`).** When a sub-to-midbass phase pocket shows up without timed sweeps, taking one reversible phase-only step (such as moving a sub 1st-order all-pass) and comparing 3 quick correlated mono captures before vs after proves the phase direction directly — and accounts for shared L+R sub coupling into stereo too.
- **Acoustic sub crossover detection & full mono capture support.** `umik-audit` now picks up correlated mono sub/midbass captures (`Subwoofer Mono`, `Front Midbass + Sub Mono`, and inverted pairs), checks the phase corridor at the *true acoustic crossover* (`Sub ≈ Mids`) rather than just the electrical corner, and reports crossover phase even on 3-capture check passes without fresh solos.
- **Frozen-anchor candidate scoring & mono smoothness.** Candidate tunes are scored against the baseline's fixed `300–3000 Hz` anchor (blocking the median re-anchor illusion) alongside correlated mono bass shape RMS (`30–100` and `55–110 Hz`).
- **Mono-checked daily-driving voicing.** Updated `references/by_ear_voicing.md` and `core_workflow.md` to check road-noise bass lifts against real correlated mono bass (`+2.5–4.0 dB` hotter than uncorrelated pink noise), avoid blind `6.2 kHz` treble cuts when treble already reads low, and separate stationary engine idle from highway tyre noise.

## New in v1.49

- **Safer subwoofer timing advice.** The skill recommends no change when the sub and midbass already line up at the crossover. When moving-mic captures cannot separate a delay from a polarity flip, it asks for timed sweeps instead of guessing.
- **Catches a volume change mid-session.** Speaker-alone captures are checked against the combined captures. A changed playback level is corrected in the report, so it no longer looks like a left/right fault.
- **No silent skips.** The report lists every capture it did not use, and more file names are recognised.
- **Scores mono music too.** Bass and lead vocals are mostly mono, so candidate tunes can be compared on both uncorrelated noise and mono programme. The mono score needs one extra mono capture.
- **Left/right edits must repeat.** A side-specific EQ change is only marked as supported when the same error shows up on at least two separate dates.

## New in v1.48

- **Tuning checks without a loopback.** `umik-audit` works from a set of USB-mic captures. It checks polarity, EQ health, left/right matching, rear fill, bass isolation and signs of strain at higher volume. It is read-only.
- **Clean-slate EQ proposals.** `umik-audit --rehab` suggests a leaner EQ bank for channels that have collected too many filters.
- **Helix delay fix.** Delay writes now handle the input-channel blocks found in real P SIX DSP MK2 files.

## New in v1.47

- **Guarded crossover corner-frequency writes (`crossover_freq`).** Already-engaged, non-bypassed Helix `.afpx` crossovers can now update their corner frequency (`F`) through `pipeline.py apply` with explicit per-edit confirmation while keeping slope (`G`), type (`T`), `Q`, `FilBy`, and `<OC>` header indices (`HPi`/`LPi`) byte-identical and enforcing high-pass driver-`Fs` protection. Ordinary `filter_slot` writes, `roundtrip_lint`, and `write_preserving_crossovers` remain unchanged and fail closed.

## New in v1.46

- **Better-ear comb boost screening.** `tunelib.better_ear_boost_screen` and `binaural` (`comb_boost_risk_bands`) flag ear-divergent bands where boosting a spatial-average dip risks pushing the un-notched ear into a coloration peak.
- **Rear-fill glare & delay-zone checks.** `rear-fill` now screens 500–3500 Hz 1/6-oct peak spikes hidden by the broadband mean and classifies net rear delay into short-coloration risk (`<15 ms`), sweet spot (`15–25 ms`), near-echo (`25–30 ms`), and echo risk (`>30 ms`).
- **Baseline boost-Q audit.** `hardware-inspect` reports active PEQ boosts with `Q > 3.0` (`boost_q_violations`) inherited from stock or legacy tunes.
- **Linked daily driving shelf fallback.** `voice-variants --allow-peq-shelf-fallback` fits one shared broad PEQ into a free middle slot across sub and front midbass channels when Slot 0 (`dF=25`) is already occupied, keeping the crossover locked on the dash.
- **By-ear final voicing guide.** New `references/by_ear_voicing.md` distils a safe, science-backed parked-vs-daily voicing protocol without needing new microphone captures, separating real psychoacoustics from audiophile folklore.

## New in v1.45

- **More reliable MMM tuning.** Repeated passes and variation within a saved recording help the skill judge whether an EQ change is bigger than the measurement noise. With repeated passes it can preview a broad shelf alongside narrower EQ cuts.
- **Find out why bass sounds slow or uneven.** Timed REW sweeps can reveal ringing in individual bass bands, harmonics that make a subwoofer easier to localise, and signs that a driver is struggling at the measured level.
- **Check what moves the soundstage.** Compare measurements near each ear or at several head positions to investigate vocals that pull sideways, lose focus or change height with pitch. Phase trials use timed sweeps.
- **Start with what you hear.** Describe muddy vocals, sharp S sounds or weak kick. The skill checks which measurements support each explanation and suggests up to two level-matched listening comparisons. It can also preview EQ changes on a WAV clip over headphones.
- **Check everyday listening and playback limits.** Estimate what road noise masks, compare voicing at different levels, and use verified routing and speaker specs to screen for peak overload and excessive cone travel. Rear-fill checks and read-only DSP inspection help review more complex setups.

## Get started

Ask an AI assistant with access to your files and code execution:

```text
Install and use the car audio DSP tuning skill from https://github.com/CClintos/AI-DSP-Tuning-Skill
```

You can also download [helix-rew-tuner.skill](helix-rew-tuner.skill) for Claude. Claude Code can use the [skill folder](helix-rew-tuner/) in its skills directory. Codex can use the repository's `AGENTS.md` when working in the checkout. The analysis tools need Python 3.10 or later, NumPy and SciPy.

## What to give it

- Your car's make, model and year, plus the listening seat you want to tune for.
- Your audio equipment, including the DSP, amplifiers, speakers, subwoofer and source unit.
- Where the speakers and subwoofer are installed and which DSP channels drive them. Photos or a simple description can help.
- Your current DSP tune file and any relevant details about the setup, such as active or passive crossovers, sound treatment and amplifier settings.
- REW measurements as an `.mdat` session or text exports, along with how and where they were taken. Include isolated speakers and combined captures from the same preset and playback level when available. For timing or distortion questions, include the original timed sweeps.
- A target curve, if you have one. A default is included.
- What you listen to, what you like about the sound and what you want to improve.

For MMM, mention which files are left, right and both playing, whether they are separate repeat passes, whether the noise was stereo or mono, and whether the tune or measurement settings changed between them. The assistant can then judge which captures can be compared.

The more relevant detail you can share, the more context the AI has when interpreting measurements and comparing tuning options. You don't need to know everything to get started. The assistant can help identify useful missing information or plan a measurement session.

## Supported DSP files

Helix and Audiotec Fischer `.afpx` files are supported. The format has been verified on a Helix P SIX DSP MK2. Check compatibility with your model before relying on a written tune.

DSP PC-Tool 6 `.pct6` files without passwords and Alpine `.jssh` presets have beta support. For other DSPs, the assistant can analyse REW measurements and suggest settings for manual entry. See the [format references](helix-rew-tuner/references/) for details.

The skill creates a separate output file and asks for confirmation of individual edits. It can move the corner frequency of an existing Helix `.afpx` crossover when you confirm that edit, but never its type or slope. Keep your original tune and remeasure after applying changes.

[How it works](docs/how-it-works.md) · [Changelog](CHANGELOG.md) · [Developer documentation](docs/development.md)

The boost check adapts a method from [autosound-tuning-skill](https://github.com/ayukhno/autosound-tuning-skill). Some imaging and alignment techniques were informed by [Resonalyze](https://github.com/DIMOSUS/Resonalyze). The [research notes](docs/research/2026-10-01-imaging-and-resonalyze.md) describe those contributions.

[MIT License](LICENSE)
