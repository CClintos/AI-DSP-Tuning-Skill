# AI DSP Tuning Skill

A car audio tuning skill for Claude, ChatGPT and other AI assistants that can run code and access your files. It uses Room EQ Wizard measurements to help tune an existing system, diagnose problems and check whether changes worked.

Current version (currently `1.44.0`).

## Get started

Give your AI assistant this link and ask it to install the skill:

```text
Install and use the car audio DSP tuning skill from https://github.com/CClintos/AI-DSP-Tuning-Skill
```

Alternatively, download [helix-rew-tuner.skill](helix-rew-tuner.skill) for Claude. For Claude Code, the [skill folder](helix-rew-tuner/) can also be installed in your skills directory. Codex can use the repository's `AGENTS.md` when working in the checkout.

For full analysis and tune-file output, use an assistant with access to your files and a Python environment. It needs Python 3.10 or later, NumPy and SciPy. Your assistant can check the setup and install the requirements.

## What to provide

- Your current DSP tune file and DSP model, if available.
- Your REW `.mdat` session or text exports. Moving microphone measurements (MMM/RTA) are welcome.
- Your target curve, if you have one. A default is included.
- What you hear and what you want to improve.

You can start with measurements alone. The assistant can also help plan captures if you have not measured the system yet.

## What it can help with

- Find and prioritise tonal problems, bass integration, left/right balance and imaging issues.
- Optimise EQ using MMM measurements, including repeat checks and shared-system EQ.
- Compare left, right and combined measurements to investigate midbass summation and dips.
- Use suitable timed sweeps to investigate delay, polarity and phase alignment.
- Compare proposed changes with the existing tune and check new measurements after a change.
- Use listening notes alongside the measurements to guide the final adjustments.

MMM captures show the averaged frequency response. They do not provide the phase or timing information needed to determine a delay correction. Predictions are a starting point for listening and remeasurement.

## Supported files

Helix and Audiotec Fischer `.afpx` tune files are supported. The format has been verified on a Helix P SIX DSP MK2. Check compatibility with your model before relying on a written tune.

DSP PC-Tool 6 `.pct6` files without passwords and Alpine `.jssh` presets have beta support. Other DSPs can use the REW analysis and enter recommendations manually. See the [format references](helix-rew-tuner/references/) for details and limitations.

The skill creates a separate output file, asks for confirmation of individual edits and does not write crossover changes. Keep your original tune and remeasure after applying changes.

## More information

[How it works](docs/how-it-works.md) · [Changelog](CHANGELOG.md) · [Developer documentation](docs/development.md)

The skill includes work derived from [ayukhno/autosound-tuning-skill](https://github.com/ayukhno/autosound-tuning-skill) and methods from [DIMOSUS/Resonalyze](https://github.com/DIMOSUS/Resonalyze). See [research notes](docs/research/2026-10-01-imaging-and-resonalyze.md) for details.

[MIT License](LICENSE)
