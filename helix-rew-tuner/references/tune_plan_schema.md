# Tune plan schema version 1

The tune-plan path is the deterministic write boundary for Helix `.afpx` files.
It never modifies the source or overwrites an existing output. `pipeline.py
apply` validates the complete plan and source hash before creating a temporary
file, decodes and verifies that file, and only then exclusively creates the
requested new output path.

## Required top-level fields

Version 1 is a JSON object with exactly these fields:

| Field | Type | Meaning |
|---|---|---|
| `version` | integer | Must be `1`. |
| `source_path` | string | Source `.afpx`; relative paths in a saved plan are resolved from the plan file's directory. |
| `source_sha256` | string | Lower- or upper-case 64-digit SHA-256 of the source bytes. Apply refuses a stale hash. |
| `format` | string | Must be `"afpx"`. `.pct6` and Alpine writes are not enabled by this schema. |
| `output_path` | string | A different, not-yet-existing `.afpx` path. |
| `edits` | array | One or more edit objects described below. |
| `confirmations` | object | Edit ID to JSON boolean. Every actual edit requires its own value to be exactly `true`, including ordinary PEQ. |

Unknown fields, edit kinds, duplicate edit IDs, duplicate targets, empty edit
lists, nonexistent slots/channels, and unsupported filter types are refused.
Every edit must change its in-memory input; no-op filter-slot, delay, and output
trim requests are refused during validation before a file is staged. Delay
equality is numeric (`"00"` and `0` are the same sample count), and a relative
`0.0` dB trim is always a no-op regardless of how the stored linear level is
spelled in XML.
Crossover slope/type/bypass edits and polarity edits are not part of version 1 and are always refused. Corner-frequency updates on already-engaged Helix `.afpx` crossovers use the dedicated `crossover_freq` edit kind below.

### Crossover corner frequency

```json
{
  "id": "xover-tweeter-l-2200",
  "kind": "crossover_freq",
  "channel": 0,
  "slot": 31,
  "F": 2200.0,
  "driver_fs_hz": 1200.0
}
```

Targets an **already-engaged, non-bypassed** crossover slot (`T` in `9`, `15`, `16`; `G != 0`; `FilBy != "1"`) and updates **only** `F`. Slope (`G`), type (`T`), `Q`, `FilBy`, and `<OC>` header attributes (`HPi`/`LPi`/`hpBy`/`lpBy`) stay byte-identical. High-pass corners enforce driver protection: with `driver_fs_hz`, `F >= 1.1 * Fs` for slopes `-24 dB/oct` or steeper (else `F >= Fs`); without `driver_fs_hz`, lowering by more than one octave or lowering a tweeter HPF (`>= 1500 Hz`) below `1200 Hz` is refused. Requires `confirmations[edit.id] = true`. Treated as EQ-domain (may share a plan with `filter_slot` PEQ edits, never with `delay_samples` or `phase_rotation`).

## Edit objects

Every edit has a unique non-empty string `id`, a `kind`, and a zero-based
integer `channel`.

### Filter slot

```json
{
  "id": "peq-front-left-1",
  "kind": "filter_slot",
  "channel": 0,
  "slot": 7,
  "type_code": "17",
  "F": 315.0,
  "Q": 1.2,
  "G": -2.5
}
```

At least one of `type_code`, `F`, `Q`, or `G` is required. Omitted attributes
remain unchanged. Supported type codes are free/off (`1`), PEQ (`17`), low and
high shelf (`3`, `4`), and first- and second-order all-pass (`19`, `20`).
Crossovers (`9`, `15`, `16`) cannot be targeted or created. PEQ values must be
within 20-20000 Hz, Q 0.5-15, and gain -15 to +6 dB. Low/high shelves are
limited to the existing `dF=25`/`dF=20000` end slots, Q 0.1-2, gain -15 to +6
dB, and 0.25 dB gain steps. A first-order all-pass (`19`) accepts no Q edit; its
stored Q is non-functional and gain must be 0 dB. A second-order all-pass (`20`)
requires positive Q (there is deliberately no invented upper cap) and 0 dB
gain. All writable active filters require a 20-20000 Hz frequency. Editing or
creating any filter, including ordinary PEQ, requires
`confirmations[edit.id] = true`.

### Delay in samples

```json
{
  "id": "delay-front-left",
  "kind": "delay_samples",
  "channel": 0,
  "samples": 96
}
```

`samples` is an exact non-negative integer. The value must already have been
derived at the DSP's confirmed sample rate and shown to the user. Every delay
edit requires its own `true` confirmation. Version 1 treats delays and T=19/20
all-pass filters as phase-domain and treats T=17 PEQ and T=3/4 shelves as
EQ-domain. It refuses any plan containing both domains, even across different
channels: apply the phase edit, remeasure, then create a fresh EQ plan.

### Channel Phase control

```json
{
  "id": "phase-tweeter-left",
  "kind": "phase_rotation",
  "channel": 0,
  "degrees": 84.375
}
```

`degrees` is the PC-Tool Phase setting: a multiple of 5.625 from 0 to 354.375
(off-grid values are refused, not rounded), on a channel whose IO-menu type
offers the fine Phase control (`PM="4"`: subwoofer, or mid/high in a fully
active system — "low" and "fullrange" channels are polarity-only and refused).
It is written to `P` on the
channel's delay tag and nothing else; the processor turns it into one Q=1
all-pass whose lag at the channel's crossover equals the angle
(`tunelib.helix_phase_rotation`). It is phase-domain: it needs its own `true`
confirmation and cannot share a plan with T=17 PEQ or T=3/4 shelves. Apply runs
`afpx.verify_phase_write` and `roundtrip_lint(allow_phase=True)`, which excuses
`P` and nothing else.

### Relative output trim

```json
{
  "id": "trim-front-left",
  "kind": "output_trim",
  "channel": 0,
  "trim_db": -1.5
}
```

`trim_db` is relative to the current channel output level and must be between
-6 and 0 dB. It can only attenuate. The channel must already contain a `<Vol>`
tag. Every trim edit requires its own `true` confirmation.

## Example plan and commands

Create an empty, source-hashed draft:

```powershell
python helix-rew-tuner/scripts/pipeline.py plan `
  --source .\baseline.afpx `
  --output .\baseline-planned.afpx `
  --out .\tune-plan.json
```

After adding reviewed edits and per-change confirmations, apply it:

```powershell
python helix-rew-tuner/scripts/pipeline.py apply --plan .\tune-plan.json
```

Apply reads one immutable source-byte snapshot. The plan hash is checked against
that snapshot, and both validation and application decode those exact bytes.
Immediately before exclusive output creation, apply also re-hashes the current
source path and refuses if it changed during validation/application; this final
check is a mutation guard and never becomes the apply input. Exclusive creation
also refuses an output path that appears after validation instead of replacing it.
Apply prints a JSON manifest with source/output hashes, normalized edits, each
matching writer verification, `roundtrip_lint`, and
`"predicted_not_measured": true`. Loading the output into the DSP and
re-measuring remains the proof of the acoustic result.
