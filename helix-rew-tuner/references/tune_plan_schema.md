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
Crossover slope/type/bypass edits and polarity edits are not part of version 1 and are always refused. Corner-frequency updates on already-engaged Helix `.afpx` crossovers use the dedicated `crossover_freq` edit kind below. A corner move also turns the phase at that junction, and the predicted sum is magnitude-only: treat it as a phase change, put it in its own file and re-measure the junction.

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

Targets an **already-engaged, non-bypassed** crossover slot (`T` in `9`, `15`, `16`; `G != 0`; `FilBy != "1"`) and updates **only** `F`. Slope (`G`), type (`T`), `Q`, `FilBy`, and `<OC>` header attributes (`HPi`/`LPi`/`hpBy`/`lpBy`) stay byte-identical. `hpBy`/`lpBy` on the `<OC>` header must not be `"1"`. High-pass corners enforce driver protection. With `driver_fs_hz`, lowering a corner needs `F >= 1.1 * Fs`. A tweeter needs `1.5 * Fs` at -18 dB/oct and `2 * Fs` at -12 dB/oct, and lowering one at -6 dB/oct is refused with or without `driver_fs_hz`. When raising a corner, the floor is `1.1 * Fs` at -24 dB/oct or steeper and `Fs` for shallower slopes. Without `driver_fs_hz`, lowering by more than one octave is refused, and so is taking a tweeter high-pass below 1200 Hz, even in small steps. A plan is also refused if the low-pass ends up less than half an octave above the high-pass, or a subwoofer low-pass is raised above 200 Hz. Requires `confirmations[edit.id] = true`. The manifest's `warnings` give the estimated phase turn.

- **Ask for the driver's data-sheet Fs before lowering any high-pass**, and pass it as `driver_fs_hz`. Without it, apply warns that driver protection is not confirmed, even when it accepts the plan. The floors above are hard limits, not targets. `umik-audit` calls a tweeter high-pass safe from `1.8 * Fs` up: treat anything lower as a low-volume trial (apply warns there too), and check the slope first (`hp_slope_db_oct` in `afpx.py channels <tune> --json`).
- Move the matching corner of the neighbour driver in the same plan when the crossover itself is moving. Apply refuses a corner edit beside a `delay_samples` or `phase_rotation` edit. It accepts PEQ beside one, but do not mix them: crossover alone, re-measure, then EQ.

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
Copy each `plan_edits` entry unchanged, including `expect` (the slot's T, F, Q
and G when the edit was worked out). For an edit built by hand, add `expect`
from `afpx.py inspect`. If apply says the slot now holds something else, run the
proposal again on the current file. Do not delete `expect` to get past it.

A `filter_slot` edit is refused when the channel's EQ is bypassed (`EqBy="1"`),
or when the slot holds a filter type the tool does not know, because that may be
a crossover: change it in PC-Tool.
A T=1 slot with gain is a graphic-EQ band, not a free slot: overwriting or
clearing it needs `type_code` and `"replace_graphic_band": true`. A PEQ in a
free slot needs `type_code` `"17"`.

Apply refuses EQ plus output level raised above +6 dBFS, a boost that breaks the
recorded guards, and a delay over 2880 samples. It also refuses boosts that add
up to more than +6 dB well below the channel's high-pass, and warns above +3 dB
there, because they work against the driver's protection. Read every entry in the
manifest's `warnings` to the user before they load the file. The common ones:

- **A channel peaks above 0 dBFS.** Trim that channel, or check the input level
  leaves room for it. `review.peaks` gives `net_peak_dbfs` for each edited
  channel. It leaves out input level and routing, so a low figure does not prove
  that nothing clips.
- **Stored graphic-EQ bands.** `net_peak_with_graphic_eq_dbfs` is the peak if
  they also play. The file cannot show whether they do: check the channel's EQ
  page in PC-Tool.
- **Sub outputs that were the same are now different.** Twin subs need the same
  change on both, unless you mean to treat them differently.
- **An active filter was replaced** by a PEQ, shelf or all-pass, or a delay is
  long. Check it was meant.

`review.guards: none recorded for this tune file` means the guards were not
checked. They are stored beside one tune file, for example
`car.afpx.tuner_session.json`. After each apply, and after renaming or
copying a tune, save them again for the new file: `pipeline.py session save --tune <new file> --answers <the same answers>`.

Apply prints a JSON manifest with source/output hashes, normalized edits, each
matching writer verification, `roundtrip_lint`, and
`"predicted_not_measured": true`. Loading the output into the DSP and
re-measuring remains the proof of the acoustic result.
