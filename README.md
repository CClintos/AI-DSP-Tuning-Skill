# AI DSP Tuning Skill

Turn your REW measurements into a more informed car audio tune. Give the skill to an AI assistant, tell it what you hear and what you want to improve, and it can work through the measurements with you.

[Download the skill](helix-rew-tuner.skill) (currently `1.45.0`).

## How it helps

Your car, speakers, listening position and musical preferences all affect the result. The skill gives a capable AI assistant a tuning workflow and tools to examine that context alongside your measurements.

It can help you improve the overall balance, investigate bass that sounds weak or uneven, check the left and right sides, and work towards a more centred soundstage. It can also examine an existing tune, suggest practical changes and compare fresh measurements after you try them.

## Why use this instead of auto EQ alone?

Many automatic EQ tools focus on bringing a measured curve closer to a target. That can be useful, but a better-looking graph alone doesn't guarantee better sound.

Auto EQ can be a useful starting point. This skill goes further by combining measurement analysis and DSP calculations with the reasoning of the AI model you choose. The assistant can consider your car, equipment, speaker locations, current tune, listening notes and goals together. It can explain what it recommends, compare options, and ask for another measurement when the evidence is unclear.

For example, a dip in the bass might be improved with EQ, or it might be caused by speakers cancelling each other. The skill can compare left, right and combined measurements to help investigate before suggesting a boost. It also checks nearby frequencies, so improving one area doesn't unnecessarily worsen another.

The assistant can work with a set of measurements to build a fuller picture of the system. It can compare individual speakers with the combined response, look at left and right separately, and check repeated measurements or different listening positions. That can help identify problems that appear consistently, find where speakers may be interacting, and spot changes that only help in one position. The conclusions depend on which measurements are available and how consistently they were taken.

A capable frontier model can use your context to adapt the workflow and explain its decisions in conversation. Results depend on the model, the information you provide and the measurements available. A good score or graph cannot guarantee better sound. Listen and remeasure after changes.

## Moving microphone measurements

If you tune with the moving mic method (MMM), you can use your REW RTA measurements to analyse and optimise EQ. Repeated captures help the skill find changes that hold up across measurements. Left, right and combined captures can help it investigate midbass summation.

MMM shows the averaged frequency response. Timed sweeps are still needed for phase and delay analysis.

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

For MMM, mention which files are left, right and both playing, whether they are separate repeat passes, and whether the tune or measurement settings changed between them. The assistant can then judge which captures can be compared.

The more relevant detail you can share, the more context the AI has when interpreting measurements and comparing tuning options. You don't need to know everything to get started. The assistant can help identify useful missing information or plan a measurement session.

## Supported DSP files

Helix and Audiotec Fischer `.afpx` files are supported. The format has been verified on a Helix P SIX DSP MK2. Check compatibility with your model before relying on a written tune.

DSP PC-Tool 6 `.pct6` files without passwords and Alpine `.jssh` presets have beta support. For other DSPs, the assistant can analyse REW measurements and suggest settings for manual entry. See the [format references](helix-rew-tuner/references/) for details.

The skill creates a separate output file, asks for confirmation of individual edits and does not write crossover changes. Keep your original tune and remeasure after applying changes.

[How it works](docs/how-it-works.md) · [Changelog](CHANGELOG.md) · [Developer documentation](docs/development.md)

The boost check adapts a method from [autosound-tuning-skill](https://github.com/ayukhno/autosound-tuning-skill). Some imaging and alignment techniques were informed by [Resonalyze](https://github.com/DIMOSUS/Resonalyze). The [research notes](docs/research/2026-10-01-imaging-and-resonalyze.md) describe those contributions.

[MIT License](LICENSE)
