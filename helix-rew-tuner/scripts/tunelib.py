# tunelib.py -- verified DSP + acoustic-analysis core for the Helix/REW auto-tuner skill.
# Pure functions (no file paths, no hardware I/O). Run `python scripts/tunelib.py`
# to execute the full synthetic self-test suite (should print ALL TESTS PASSED).
# Encodings verified on a Helix P SIX DSP MK2; other Helix models: round-trip-verify first.
# Holds the joint PEQ optimizer, the minimum-phase classifier and the audibility
# score (merged here 2026-07-02 from the earlier _tunefit.py / _devcalc.py helpers).
#
# WHY THIS EXISTS (the gap vs TuneEQ / REW's own EQ window):
#  - TuneEQ and REW fit bands GREEDILY, one at a time, to raw magnitude error.
#    Greedy = each band ignores how its skirts change the next band's problem.
#    fit_peq() fits all bands JOINTLY (scipy least_squares over the full cascade).
#  - Neither weights the error by audibility. audibility_score() ERB-smooths the
#    residual and weights by where the ear is sensitive, so the optimizer spends
#    its band budget where it is HEARD, not where the plot looks worst.
#  - Neither checks EQ-ability physics. REW's own doctrine (minimumphase.html):
#    "Anywhere the excess group delay plot is flat is a minimum phase region"
#    -> correctable. Sharp dips with wild excess-GD swings are non-minimum-phase
#    -> EQ cannot fix them. excess_gd_mask() computes that classifier from a
#    single-position export WITH PHASE (REW text export, 3 columns).

import numpy as np

FS = 96000.0                     # Helix internal rate (verified, P SIX MK2 manual)
LOGSTEP = 2 ** (1 / 96.0)        # REW 96 PPO

# --------------------------------------------------------------------------
# biquad + cascade (same RBJ math _devcalc.py uses, vector over freq axis)
def peaking_db(freqs, f0, Q, gain_db, fs=FS):
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / fs
    al = np.sin(w0) / (2 * Q)
    b0, b1, b2 = 1 + al * A, -2 * np.cos(w0), 1 - al * A
    a0, a1, a2 = 1 + al / A, -2 * np.cos(w0), 1 - al / A
    w = 2 * np.pi * freqs / fs
    z1, z2 = np.exp(-1j * w), np.exp(-2j * w)
    H = (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)
    return 20 * np.log10(np.abs(H))

def cascade_db(freqs, bands, fs=FS):
    out = np.zeros_like(freqs, dtype=float)
    for F, Q, G in bands:
        out += peaking_db(freqs, F, Q, G, fs=fs)
    return out

# --------------------------------------------------------------------------
# 1) MINIMUM-PHASE EXTRACTION + EXCESS GROUP DELAY  (REW doctrine, computable)
def minphase_from_mag(freqs, mag_db, n_fft=2 ** 16, fs=48000.0):
    """Min-phase (radians, on `freqs`) implied by a magnitude curve.
    Real-cepstrum method: resample |H| to a linear grid, fold the cepstrum,
    read back the phase. Standard DSP; assumes the magnitude IS the whole story
    (that's the definition of minimum phase).

    `fs` here is the MEASUREMENT sample rate, NOT the DSP's internal rate
    (module-level FS = 96 kHz). These are genuinely different quantities and
    the difference is deliberate: the analysis grid only has to span the
    measured axis, and a standard REW export tops out at 24 kHz = Nyquist for
    48 kHz. Do NOT "fix" this to FS -- that would extrapolate magnitude across
    24-48 kHz where no measurement exists.

    Raises if the axis extends past fs/2. Without that check the trailing
    np.interp silently CLAMPS above Nyquist and returns flat phase there,
    which excess_gd_mask would then read as a perfectly minimum-phase (i.e.
    "safe to EQ") region built on data that doesn't exist -- a silently wrong
    answer rather than a loud failure."""
    f_max = float(np.max(freqs))
    if f_max > fs / 2.0:
        raise ValueError(
            'measurement axis reaches %.0f Hz but fs=%.0f gives Nyquist %.0f Hz -- '
            'pass the MEASUREMENT sample rate explicitly (fs=2*f_max or higher). '
            'Note fs here is the measurement rate, not the DSP internal rate.'
            % (f_max, fs, fs / 2.0))
    lin_f = np.linspace(0, fs / 2, n_fft // 2 + 1)
    lo, hi = freqs.min(), freqs.max()
    lin_db = np.interp(np.clip(lin_f, lo, hi), freqs, mag_db)  # clamp ends flat
    log_mag = lin_db / 8.685889638             # dB -> ln|H|
    full = np.concatenate([log_mag, log_mag[-2:0:-1]])          # even spectrum
    cep = np.fft.ifft(full).real
    n = len(full)
    fold = np.zeros(n)
    fold[0] = cep[0]
    fold[1:n // 2] = 2 * cep[1:n // 2]
    fold[n // 2] = cep[n // 2]
    mp_full = np.fft.fft(fold)
    mp_phase_lin = np.imag(mp_full[:n_fft // 2 + 1])            # radians (min phase)
    return np.interp(freqs, lin_f, mp_phase_lin)

def excess_gd_mask(freqs, spl_db, phase_deg, flat_ms=1.0, smooth_oct=1 / 6.0,
                   measurement_fs=None):
    """The EQ-ability classifier. Inputs: single-position REW text export WITH
    phase (freq, SPL, phase columns). Returns (excess_gd_ms, eqable_mask).
    REW doctrine: flat excess GD = minimum phase = EQ WORKS THERE; wild excess-GD
    swings (usually at sharp dips) = non-minimum-phase = EQ CANNOT FIX. `flat_ms`
    = how far excess GD may deviate from its local median and still count flat.
    Note: an overall time-of-flight offset only adds a CONSTANT GD slope, which the
    local-median comparison ignores by construction.

    `measurement_fs` is the MEASUREMENT sample rate (not the DSP's FS). Left
    None it defaults to whatever comfortably spans the supplied axis, so an
    export reaching past 24 kHz no longer silently produces flat (fake
    minimum-phase) values above Nyquist -- see minphase_from_mag."""
    if measurement_fs is None:
        measurement_fs = max(48000.0, 2.2 * float(np.max(freqs)))
    ph = np.unwrap(np.deg2rad(phase_deg))
    mp = minphase_from_mag(freqs, spl_db, fs=measurement_fs)
    ex = ph - mp
    w = 2 * np.pi * freqs
    gd = -np.gradient(ex, w) * 1000.0            # excess group delay, ms
    # local median baseline (removes constant offset + slow trend)
    nb = max(3, int(round((1.0 / np.log10(LOGSTEP)) * np.log10(2 ** smooth_oct))))
    if nb % 2 == 0: nb += 1
    half = nb // 2
    base = np.array([np.median(gd[max(0, i - half):min(len(gd), i + half + 1)])
                     for i in range(len(gd))])
    wob = np.abs(gd - base)
    # wobble itself smoothed a touch so single-bin spikes don't flip the mask
    wob = np.convolve(wob, np.ones(5) / 5, mode='same')
    return gd, (wob <= flat_ms)

# --------------------------------------------------------------------------
# 1b) EXCESS-PHASE BOOST GATE -- the same doctrine as excess_gd_mask, but
# scored rather than thresholded, and asked only of BOOSTS.
#
# Ported (method + calibration constants) from the MIT-licensed `eq_gate.py`
# in github.com/ayukhno/autosound-tuning-skill (c) 2026 ayukhno. Adapted to
# this module's cepstral excess-phase path and ms conventions; the divergences
# are noted in excess_phase_fields' docstring.
#
# WHY THIS EXISTS ALONGSIDE excess_gd_mask(), which already answers "is this
# region minimum-phase":
#   1. excess_gd_mask thresholds |gd - local median| against an ABSOLUTE
#      flat_ms. That threshold means different things on a clean sweep and a
#      noisy in-cabin one. Here the deviation is normalized by the
#      measurement's OWN robust spread (MAD over the trust band), so the
#      operating point travels between measurements.
#   2. excess_gd_mask smooths |wobble| with a 5-bin boxcar -- at 96 PPO that
#      is ~1/19 octave. A non-minimum-phase notch produces a BIPOLAR excess-GD
#      swing whose lobes straddle the notch and whose zero-crossing sits at the
#      notch CENTRE, which is exactly where a fitter wants to put the filter.
#      A window that narrow can sit in the zero-crossing and read the middle of
#      a cancellation notch as flat (i.e. EQ-able). S below integrates z^2 over
#      1/6 octave, so both lobes count and the centre no longer reads clean.
#   3. A mask is binary and applies to cuts as well as boosts. Cutting into a
#      null is merely pointless; BOOSTING into one wastes headroom and cannot
#      work. This gate is boost-only and graded (ALLOW/WARN/BLOCK), so a
#      candidate can be routed to a cross-check instead of silently dropped.
#
# The rule: a boost is dangerous only where ALL THREE hold at once --
#   dip(f) >= dip_db  : a deep LOCAL magnitude dip (vs a +/-2/3-oct median);
#   S(f)   >= z_warn  : phase-anomalous (sliding RMS of the excess-phase
#                       z-score, normalized in CYCLES -- see the docstring on
#                       why seconds tilts the score ~80x across the axis);
#   w(f)   >= 0.5     : the filter actually delivers gain there (skirts free).
# Cabin midrange is phase-rough nearly everywhere, so phase alone over-blocks;
# depth alone cannot tell a cancellation from a fillable shape deficit.
#
# !! DO NOT add a depth-only guard that abstains on deep dips regardless of S.
# A minimum-phase system has ~zero excess phase at ANY depth, so a deep
# minimum-phase notch is genuinely fillable and its S correctly sits at the
# noise floor. Upstream measured a depth-only guard demoting a 90/90
# ground-truth score to 54/90 by overriding correct confident ALLOWs. If a
# guard is ever wanted, condition it on S as well, never on depth alone. The
# self-test at the bottom of this file locks that case in.

def _gauss_smooth(y, sigma_pts):
    """Gaussian smoothing over an array index axis (edge-padded, length-preserving)."""
    n = int(max(3, round(sigma_pts * 8)) | 1)          # odd, >= 3
    k = np.exp(-0.5 * ((np.arange(n) - n // 2) / sigma_pts) ** 2)
    k /= k.sum()
    return np.convolve(np.pad(y, n // 2, mode='edge'), k, mode='valid')


def _rolling_median(y, half):
    return np.array([np.median(y[max(0, i - half):i + half + 1])
                     for i in range(len(y))])


def excess_phase_fields(freqs, spl_db, phase_deg, trust_band, ppo=96,
                        smooth_frac=6.0, base_half_oct=1.0, dip_half_oct=2 / 3.0,
                        measurement_fs=None, n_fft=2 ** 18,
                        mad_floor_cycles=1e-4):
    """Precompute the excess-phase anomaly fields a boost gate scores against.

    Run once per measurement, then call boost_gate_verdict() per candidate band.

    Inputs are the same single-position REW text export WITH phase that
    excess_gd_mask() takes. `trust_band` is (lo, hi) -- the band this driver
    actually produces output in. It sets where the robust spread (MAD) is
    measured, so a stopband full of noise cannot inflate the normalization and
    flatten every z-score toward zero.

    Returns a dict of arrays on an internal log grid `g`:
      g       -- the analysis grid (Hz), `ppo` points/octave
      gd_ms   -- excess group delay (ms)
      dev_ms  -- gd_ms minus its +/-base_half_oct rolling median
      z       -- dev_ms / MAD(dev_ms over trust_band): a robust anomaly score
      s       -- sqrt of the 1/smooth_frac-octave sliding mean of z^2. THE
                 statistic. Integrates both lobes of a bipolar swing, so the
                 notch centre (where z zero-crosses) still scores hot
      dip_db  -- local dip depth vs a +/-dip_half_oct rolling median
      mag_db  -- magnitude resampled onto g
      trust_mask -- g within trust_band
      dev_cycles -- dev_ms expressed as cycles of excess phase (dev * 1e-3 * f)
      mad_cycles -- the robust spread, in cycles, that z is normalized by
      mad_floored -- True if that spread fell under `mad_floor_cycles`

    THE SCORE IS NORMALIZED IN CYCLES, NOT SECONDS. This is a departure from
    upstream, which takes the MAD of the group-delay deviation directly, and
    the reason is structural rather than incidental. Group delay is a
    derivative of phase with respect to frequency, and on a log-spaced axis the
    bin spacing itself scales with f (~0.14 Hz at 20 Hz, ~72 Hz at 10 kHz), so
    differentiated measurement noise scales as 1/f. Measured here on a fixture
    that is minimum-phase EVERYWHERE -- true excess phase zero, so every score
    should read the same -- normalizing seconds gave median S ~21 at 20-40 Hz
    against ~0.26 at 1-6 kHz: an ~80x tilt with no acoustic content in it at
    all. At z_warn=4.5 that means near-automatic objections in the bass and
    near-automatic clearance in the treble, close to the opposite of where
    cabin cancellation actually lives.

    Multiplying the deviation by f converts it to CYCLES of excess phase, whose
    noise floor is frequency-independent by construction (GD noise ~ sigma_phi
    / delta_omega, and delta_omega ~ omega, so the product is flat). That is a
    change of UNITS, so unlike a rolling-window normalizer it keeps the global
    MAD -- which matters, because a rolling window is self-masking on exactly
    the structure this gate exists to catch. Measured, on the 216-comb suite
    below: a rolling +/-1-octave spread cut correct blocks from 72 to 36,
    because a comb repeats every ~333 Hz and therefore FILLS the window it is
    being normalized against. Cycles keep both properties at once.

    THE OTHER FAILURE MODE TO WATCH is the scale of that spread. z divides by
    it, which has two consequences worth stating plainly:
      - A NOISIER measurement gets a LARGER MAD, hence smaller z, hence a MORE
        PERMISSIVE gate. That is backwards from a safety standpoint, and it is
        why WARN routes to a cross-check rather than to a decision.
      - An ALMOST-NOISELESS trace (a heavily smoothed export -- 1/3-octave
        smoothing applied in REW before exporting is the usual culprit -- or
        synthetic data) collapses the MAD toward zero and makes EVERYTHING
        score hot: a perfectly noiseless minimum-phase fixture reached S=8776
        before this was floored. `mad_floor_cycles` (1e-4 cycles = 0.036
        degrees of excess phase, far under anything a real in-cabin sweep
        resolves) stops that from producing confident nonsense, and
        `mad_floored` reports when it bound so the caller can say plainly that
        the data is too smooth to support a phase verdict. Feed this
        UNSMOOTHED exports.

    TWO DELIBERATE DIVERGENCES from the upstream implementation, both because
    this module derives excess phase cepstrally rather than reading REW's
    native "excess phase version":
      - Upstream interpolates excess phase as a unit PHASOR, smooths real and
        imaginary parts, then re-unwraps. That is the right move for a possibly
        wrapped input. Here `ex` is unwrapped by construction (an unwrapped
        measured phase minus a continuous cepstral minimum phase) and CARRIES
        THE BULK TIME-OF-FLIGHT RAMP, which spans many turns. Round-tripping
        that through a phasor would attenuate the ramp toward zero during
        smoothing. Smoothing the unwrapped radians directly has no wrap to
        worry about, and the ramp survives as a CONSTANT group-delay offset
        that the rolling-median baseline removes by construction anyway.
      - The grid is clamped to the measured axis rather than a fixed 20 kHz
        ceiling, so this never reads extrapolated data (same discipline as
        minphase_from_mag's Nyquist check).
    """
    freqs = np.asarray(freqs, dtype=float)
    lo_t, hi_t = float(trust_band[0]), float(trust_band[1])
    if hi_t <= lo_t:
        raise ValueError('trust_band must be (lo, hi) with hi > lo, got %r' % (trust_band,))
    f_lo, f_hi = float(np.min(freqs)), float(np.max(freqs))
    lo = max(f_lo, lo_t * 0.5)
    hi = min(f_hi, hi_t * 2.0)
    if hi <= lo:
        raise ValueError(
            'trust_band %r does not overlap the measured axis %.1f-%.1f Hz'
            % (trust_band, f_lo, f_hi))
    n = max(16, int(round(np.log2(hi / lo) * ppo)))
    g = np.geomspace(lo, hi, n)

    if measurement_fs is None:
        measurement_fs = max(48000.0, 2.2 * f_hi)
    ex = (np.unwrap(np.deg2rad(np.asarray(phase_deg, dtype=float)))
          - minphase_from_mag(freqs, np.asarray(spl_db, dtype=float),
                              n_fft=n_fft, fs=measurement_fs))
    sigma = ppo / smooth_frac / 2.355                  # FWHM 1/smooth_frac oct
    phi = _gauss_smooth(np.interp(g, freqs, ex), sigma)
    gd_ms = -np.gradient(phi, g) / (2 * np.pi) * 1000.0

    half = int(base_half_oct * ppo)
    dev = gd_ms - _rolling_median(gd_ms, half)
    m = (g >= lo_t) & (g <= hi_t)
    if not np.any(m):
        m = np.ones_like(g, dtype=bool)
    # Normalize in CYCLES of excess phase, not seconds of excess group delay.
    # This is the fix for the 1/f noise tilt described above, and it is a
    # change of UNITS rather than of window, so it keeps the global MAD (and
    # with it, immunity to the self-masking a rolling window suffers on comb
    # structure -- see the docstring).
    dev_cyc = dev * 1e-3 * g
    mad_raw = float(np.median(np.abs(dev_cyc[m] - np.median(dev_cyc[m]))))
    mad = max(mad_raw, float(mad_floor_cycles))
    z = dev_cyc / mad
    s = np.sqrt(_gauss_smooth(z ** 2, sigma))

    mag = np.interp(g, freqs, np.asarray(spl_db, dtype=float))
    dip = _rolling_median(mag, int(dip_half_oct * ppo)) - mag
    return {'g': g, 'gd_ms': gd_ms, 'dev_ms': dev, 'dev_cycles': dev_cyc,
            'z': z, 's': s, 'dip_db': dip, 'mag_db': mag, 'trust_mask': m,
            'mad_cycles': mad_raw,
            'mad_floored': bool(mad_raw < mad_floor_cycles)}


def s_at(fields, f0):
    """The phase-anomaly statistic S at one frequency -- the ALWAYS-comparable
    value. Use this, never boost_gate_verdict()'s `metric`, whenever you
    compare or aggregate across candidates: `metric` is an S-family value on
    every branch today, but it means "max S where the gate is hot" on
    WARN/BLOCK and "max S*w anywhere" on ALLOW. Mixing those in one average is
    how upstream manufactured a false 'the criterion inverts on deep dips'
    result."""
    i = int(np.argmin(np.abs(fields['g'] - float(f0))))
    return float(fields['s'][i])


def boost_gate_verdict(fields, f0, Q, z_warn=7.0, z_block=11.0, dip_db=4.0, fs=FS):
    """Should this PEQ BOOST at (f0, Q) be allowed on phase grounds?

    Returns dict:
      verdict  -- 'ALLOW' | 'WARN' | 'BLOCK'
      metric   -- the S value behind the verdict (see s_at for the comparability trap)
      at_hz    -- where the objection peaks (None on ALLOW)
      dip_db   -- local dip depth there (None on ALLOW)
      low_confidence -- True when the fields' MAD hit its floor (over-smoothed
                  data); the verdict is then not trustworthy in either direction
      note     -- one line fit for a proposal table

    MEASURED OPERATING CHARACTERISTICS. The thresholds are NOT upstream's --
    changing the normalizer's units moved the statistic, so they were
    re-derived here on 216 synthetic reflection combs (tau 0.8/1.5/2.5 ms,
    notches 3/5/7, three realistic measurement-noise levels, minimum-phase
    |r|<1 vs non-minimum-phase |r|>1 at MATCHED magnitude -- ground truth on
    which any depth-only rule is at chance). At the shipped z_warn=7/z_block=11:

      trust band          false BLOCK   BLOCK caught   WARN-or-worse caught
      per-driver 200-6k       1.4 %         15 %              34 %
      full-range (inset)      4.2 %         50 %              50 %

    Read that honestly: this is a SPECIFIC detector, not a sensitive one. It
    misses most cancellations. What it buys is that when it does object, the
    objection is usually real -- which is the only property that justifies
    putting a verdict in front of the user at all. WARN sits low and BLOCK
    high on purpose: a WARN costs a mic-shift cross-check, a BLOCK obstructs a
    correction that may be legitimate.

    ALLOW IS NOT A CERTIFICATE -- it is the majority verdict on real
    cancellations too. It means only "no phase objection found". The other
    restraint rules (interference_audit, reaches_target_after_boost,
    inert_band_check, the headroom budget) still all have to pass, and they
    are what actually carry the decision.

    CALIBRATION IS PROVISIONAL. The numbers above are from synthetic combs on
    this extraction path; a real cabin is not a two-path reflection. Treat WARN
    and BLOCK as advice to the user and to the per-edit confirmation step, not
    as a silent veto -- this skill confirms every edit individually anyway, so
    the verdict belongs in the proposal table where the user can see it and
    overrule it.

    WARN routes to a cross-check rather than a decision: shift the mic ~10 cm
    and re-measure. A real cancellation notch moves or fills; a driver/cabin
    shape deficit stays put.
    """
    g, s, dip = fields['g'], fields['s'], fields['dip_db']
    weak = bool(fields.get('mad_floored', False))
    smooth_note = (' -- NOTE: the trace is too smooth for this test (MAD hit '
                   'its floor); re-export without smoothing' if weak else '')
    w = np.abs(peaking_db(g, float(f0), float(Q), 3.0, fs=fs))
    w = w / max(float(w.max()), 1e-12)
    hot = (s >= z_warn) & (dip >= dip_db) & (w >= 0.5)
    if not np.any(hot):
        return {'verdict': 'ALLOW', 'metric': round(float(np.max(s * w)), 2),
                'at_hz': None, 'dip_db': None, 'low_confidence': weak,
                'note': 'no phase objection (not a certificate -- other checks '
                        'still apply)' + smooth_note}
    i = int(np.argmax(np.where(hot, s, -np.inf)))
    metric = float(s[i])
    verdict = 'BLOCK' if metric >= z_block else 'WARN'
    return {'verdict': verdict, 'metric': round(metric, 2),
            'at_hz': round(float(g[i]), 1), 'dip_db': round(float(dip[i]), 2),
            'low_confidence': weak,
            'note': ('%.1f dB dip at %.0f Hz is phase-anomalous (S=%.1f) -- '
                     'boosting it wastes headroom; %s'
                     % (dip[i], g[i], metric,
                        'do not boost' if verdict == 'BLOCK'
                        else 'cross-check with a ~10 cm mic shift before boosting')
                     + smooth_note)}


def gate_boost_bands(fields, bands, z_warn=7.0, z_block=11.0, dip_db=4.0,
                     min_boost_db=0.25, fs=FS):
    """Run boost_gate_verdict over a proposed [(F, Q, G), ...] cascade.

    Cuts (and negligible gains) are passed through untouched with verdict
    'N/A' -- this gate is about boosts only. Returns (rows, summary) where
    summary counts each verdict, so a caller can decide whether the plan needs
    a re-measure before it goes anywhere near pipeline.py plan."""
    rows, counts = [], {'ALLOW': 0, 'WARN': 0, 'BLOCK': 0, 'N/A': 0}
    for F, Q, G in bands:
        if float(G) <= min_boost_db:
            row = {'f_hz': float(F), 'q': float(Q), 'gain_db': float(G),
                   'verdict': 'N/A', 'metric': None, 'at_hz': None,
                   'dip_db': None, 'low_confidence': False,
                   'note': 'cut -- boost gate does not apply'}
        else:
            row = dict(boost_gate_verdict(fields, F, Q, z_warn, z_block, dip_db, fs=fs))
            row.update({'f_hz': float(F), 'q': float(Q), 'gain_db': float(G)})
        counts[row['verdict']] += 1
        rows.append(row)
    return rows, {'counts': counts,
                  'worst': ('BLOCK' if counts['BLOCK'] else
                            'WARN' if counts['WARN'] else
                            'ALLOW' if counts['ALLOW'] else 'N/A'),
                  'low_confidence': bool(fields.get('mad_floored', False))}

# --------------------------------------------------------------------------
# 2) AUDIBILITY-WEIGHTED SCORE (ERB smoothing + sensitivity weighting)
def erb_hz(fc):
    return 24.7 * (4.37 * fc / 1000.0 + 1.0)

def _uniform_log_step(freqs):
    """Natural-log step of a uniformly log-spaced axis, else None. Smoothing
    windows are counted in bins, so they must use the axis's real spacing:
    assuming 96 PPO on a 48 PPO axis silently doubles every window."""
    f = np.asarray(freqs, dtype=float)
    if f.ndim != 1 or len(f) < 3 or not np.all(f > 0):
        return None
    d = np.diff(np.log(f))
    if d.min() <= 0 or d.max() - d.min() > 0.01 * d.mean():
        return None
    return float(d.mean())


def erb_smooth(freqs, y, domain='db'):
    """Average a log ratio in dB. For SPL use power_smooth_db or domain='power'."""
    f = np.asarray(freqs, dtype=float)
    return _box_smooth(f, y, 1 + 0.5 * erb_hz(f) / f, domain)


# The finest structure a decision is judged at. ERB is the right width for broadband
# timbre, but it is ~0.75 octave wide at 50 Hz and ~1/3 octave at 300 Hz, while
# music below ~3 kHz is mostly tonal notes whose level is set bin by bin. A real
# car carried a 4 dB 56/71 Hz peak-dip pair, the same in four sittings and in
# noise-free sweeps, that ERB smoothing reported as flat (0.6 dB rms over
# 25-300 Hz; 1.0 dB at 1/6 octave), so no fix could ever score.
RESOLUTION_OCT = 1.0 / 6.0


def resolution_smooth(freqs, y, domain='db'):
    """Average over the FINER of one ERB and RESOLUTION_OCT (1/6 octave): 1/6
    octave below ~3 kHz, where ERB is coarser, and ERB above, where it is finer."""
    f = np.asarray(freqs, dtype=float)
    ratio = np.minimum(1 + 0.5 * erb_hz(f) / f, 2.0 ** (RESOLUTION_OCT / 2.0))
    return _box_smooth(f, y, ratio, domain)


def power_smooth_db(freqs, spl, lens='erb', mask=None):
    """Average energy per bin on the common grid. Smooth SPL and target separately."""
    if lens not in LENSES:
        raise ValueError('unsupported smoothing lens')
    smooth = erb_smooth if lens == 'erb' else resolution_smooth
    return _masked_smooth(freqs, spl, mask, lambda f, y: smooth(f, y, domain='power'))


def masked_resolution_smooth(freqs, y, mask=None):
    """resolution_smooth that ignores mask=False bins (see masked_erb_smooth)."""
    return _masked_smooth(freqs, y, mask, resolution_smooth)


LENSES = ('erb', 'resolution')


def lens_smooth(freqs, y, lens='erb', mask=None):
    """Smooth with the named lens: 'erb' (perceptual timbre) or 'resolution'."""
    if lens == 'erb':
        return erb_smooth(freqs, y) if mask is None else masked_erb_smooth(freqs, y, mask)
    if lens == 'resolution':
        return masked_resolution_smooth(freqs, y, mask)
    raise ValueError('lens must be one of %s' % (LENSES,))


def _box_smooth(f, y, ratio, domain='db'):
    """Box average over [f/ratio, f*ratio] around each bin (ratio per bin)."""
    y = np.asarray(y, dtype=float)
    if domain == 'power':
        if not np.isfinite(y).all():
            raise ValueError('mask unsupported SPL bins before power smoothing')
        p = 10.0 ** (y / 10.)
        # Deep stopbands following loud bins can disappear in a cumulative sum.
        # Recompute those windows locally below.
        y = p
    elif domain != 'db':
        raise ValueError('expected db or power')
    dlog = _uniform_log_step(f)
    if dlog is not None:
        half = np.maximum(1, np.round(np.log(ratio) / dlog).astype(int))
        idx = np.arange(len(y))
        lo = np.maximum(0, idx - half)
        hi = np.minimum(len(y), idx + half + 1)
    else:
        # Any other increasing axis (e.g. REW's linear FFT spacing): window by Hz.
        lo = np.searchsorted(f, f / ratio, side='left')
        hi = np.searchsorted(f, f * ratio, side='right')
    csum = np.concatenate([[0.0], np.cumsum(y)])
    sums = csum[hi] - csum[lo]
    if domain == 'power':
        for i in np.flatnonzero(sums < 1e-8 * csum[hi]):
            sums[i] = y[lo[i]:hi[i]].sum()
        return 10 * np.log10(sums / (hi - lo))
    return sums / np.maximum(hi - lo, 1)

def _runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [slice(i, j) for i, j in edges.reshape(-1, 2)]


def _masked_smooth(freqs, y, mask, smooth):
    """Truncate and renormalize windows at each support boundary. Never bridge a gap."""
    if mask is None or np.all(mask):
        return smooth(freqs, y)
    out = np.array(y, dtype=float, copy=True)
    for run in _runs(np.asarray(mask, bool)):
        out[run] = smooth(np.asarray(freqs)[run], out[run])
    return out


def masked_erb_smooth(freqs, y, mask=None):
    return _masked_smooth(freqs, y, mask, erb_smooth)


def cut_ceiling_db(freqs):
    """Deepest NET cut a channel's PEQ bank may be taken to by a new move:
    -15 dB below 300 Hz, -12 dB 300-1000 Hz, -10 dB above (deep narrow cuts up
    top are almost always reflection combs that move). Depth a tune already has
    is tolerated; a move may not deepen past the ceiling. On a real car a greedy
    search stacked cuts on one 615 Hz peak to -18 dB, each step 'validated'."""
    f = np.asarray(freqs, dtype=float)
    return np.where(f < 300.0, -15.0, np.where(f < 1000.0, -12.0, -10.0))


def deepens_past_ceiling(freqs, old_net_db, new_net_db, tol_db=0.05):
    """True when new_net_db goes below cut_ceiling_db anywhere it is also
    deeper than old_net_db (by more than tol_db)."""
    new = np.asarray(new_net_db, dtype=float)
    return bool(np.any((new < cut_ceiling_db(freqs))
                       & (new < np.asarray(old_net_db, dtype=float) - tol_db)))


def audibility_weight(freqs):
    """Simple sensitivity weighting, PROVISIONAL (Toole/Olive tables still not
    primary-sourced): full weight 200 Hz-6 kHz (vocals/timbre/imaging band the
    ear is fussiest about + competition midrange), tapering to 0.5 by 40 Hz and
    0.4 by 16 kHz. Shapes priority only - it does not silence anything."""
    w = np.ones_like(freqs)
    lo = freqs < 200
    w[lo] = 0.5 + 0.5 * (np.log2(freqs[lo] / 40.0) / np.log2(200.0 / 40.0))
    hi = freqs > 6000
    w[hi] = 1.0 - 0.6 * (np.log2(freqs[hi] / 6000.0) / np.log2(16000.0 / 6000.0))
    return np.clip(w, 0.3, 1.0)

def audibility_score(freqs, dev_db, band=(60.0, 16000.0), mask=None, conf=None,
                     dip_weight=1.0, lens='erb'):
    """One number for 'how audibly wrong is this curve' (lower = better).
    ERB-smooth first (what the ear integrates), weight by sensitivity, RMS.
    `conf` is an optional 0..1 per-bin confidence array. Use it for spatial
    consistency / phase-validity weighting so uncertain bins cannot dominate
    the score or the parsimony gate. lens='resolution' judges at the finer of
    ERB and 1/6 octave (see resolution_smooth)."""
    sel = (freqs >= band[0]) & (freqs <= band[1])
    if mask is not None:
        sel &= mask
    if not np.any(sel):
        return float('inf')
    sm = lens_smooth(freqs, dev_db, lens, sel)
    w = audibility_weight(freqs)[sel]
    if conf is not None:
        w = w * np.clip(conf[sel], 0.0, 1.0)
    den = np.sum(w ** 2)
    if den <= 1e-12:
        return float('inf')
    err = sm[sel]
    if dip_weight != 1.0:
        err = np.where(err < 0.0, dip_weight * err, err)
    return float(np.sqrt(np.sum((err * w) ** 2) / den))


def asymmetric_eq_residual(dev_before, eq_db, fill_allowed=None, above_weight=4.0,
                           over_cut_free_db=1.0, over_cut_weight=5.0, dug_falloff_db=3.0):
    """Per-point residual of Resonalyze's EQ objective (docs/tech/eq-auto-tuner.md
    §The objective, tuned there on 144 car fits), as a vector whose squares sum
    to the loss:
      * above target: sqrt(above_weight) x the excess (peaks cost 4x);
      * below target: ONLY the depth the bank's own cut dug -- never the
        depth the point already had -- scaled down 1/(1+(D/3 dB)^2) where it
        was already D dB under, plus sqrt(over_cut_weight) x digging past
        `over_cut_free_db`;
      * where `fill_allowed` (a deficit a boost may fill): the plain error.
    Charging pre-existing depth is what makes a fitter over-cut or shred a
    smooth lobe into narrow slivers; this never does."""
    d0 = np.asarray(dev_before, dtype=float)
    r = d0 + np.asarray(eq_db, dtype=float)
    above = np.sqrt(above_weight) * np.maximum(r, 0.0)
    depth_before = np.maximum(-d0, 0.0)
    dug = np.maximum(np.maximum(-r, 0.0) - depth_before, 0.0)
    dug_cost = dug / np.sqrt(1.0 + (depth_before / dug_falloff_db) ** 2)
    over = np.sqrt(over_cut_weight) * np.maximum(dug - over_cut_free_db, 0.0)
    if fill_allowed is not None:
        fill = np.asarray(fill_allowed, dtype=bool) & (d0 < 0.0)
        above = np.where(fill, r, above)
        dug_cost = np.where(fill, 0.0, dug_cost)
        over = np.where(fill, 0.0, over)
    return np.concatenate([above, dug_cost, over])


def _peq_filter_penalties(bands, boost_penalty, hf_q_penalty,
                          hf_q_knee, transition_hz):
    """Shared boost/high-Q taxes for the single- and multi-position fitters."""
    penalties = []
    for F, Q, G in bands:
        penalties.append(boost_penalty * max(0.0, G))
        hf = 1.0 / (1.0 + np.exp(-(np.log2(F / transition_hz)) * 6.0))
        penalties.append(hf_q_penalty * hf * max(0.0, Q - hf_q_knee))
    return np.asarray(penalties, dtype=float)


def _quantize_peq_bands(bands, min_gain):
    """Snap a candidate to the same steps returned by ``fit_peq``."""
    quantized = []
    for F, Q, G in bands:
        band = (round(float(F), 1), round(float(Q), 2),
                round(float(G) * 4.0) / 4.0)
        if abs(band[2]) >= min_gain:
            quantized.append(band)
    return quantized

# --------------------------------------------------------------------------
# 3) JOINT PEQ FIT (the TuneEQ-beater)
def validate_boost_ceiling(freqs, ceiling):
    """Maximum ADDITIONAL gain relative to the measured preset, by frequency."""
    if ceiling is None:
        return None
    ceiling = np.asarray(ceiling, float)
    if ceiling.shape != np.asarray(freqs).shape or not np.isfinite(ceiling).all() or np.any(ceiling < 0):
        raise ValueError('boost_ceiling_db must be a finite nonnegative frequency array')
    return ceiling


def _validate_peq_rate(freqs, fs):
    """Refuse an invalid DSP rate, or a response grid at or above its Nyquist limit."""
    if not np.isfinite(fs) or fs <= 0:
        raise ValueError('DSP sample rate must be finite and positive')
    if np.any(np.asarray(freqs, dtype=float) >= fs / 2.0):
        raise ValueError('DSP sample rate must exceed twice the highest modelled frequency')


# Below this a CUT is judged by the 1/6-octave lens alone. A bass note is one
# partial, so its level is set bin by bin; the ERB band here is 0.45 octave or
# wider and averages a peak with the dip beside it, which reads "flat" and then
# vetoes the cut that evens the notes out. Boosts keep the full two-lens rule.
ERB_VETO_MIN_HZ = 200.0


def local_cut_gain(freqs, before_db, after_db, new_band, sel, lens='erb', mask=None,
                   half_width_oct=0.5):
    """dB by which a new CUT lowers what sits ABOVE target around its centre.

    RMS of the positive part of the lens-smoothed deviation within
    +/- half_width_oct of the cut, before minus after. Returns 0.0 when the
    band is not a cut, too few bins are in reach, or the full local RMS gets
    worse (the cut dug a hole beside the peak).

    Why it exists: the parsimony gate asks each band for a percentage of the
    WHOLE-band score. On a response that is far from target everywhere, a
    clear +5..7 dB peak is a small percentage and was rejected -- and a
    rejected cut ended the fit. With local_cut_gate_db set, fit_peq and
    fit_peq_robust also accept a cut that clears this many dB locally, and a
    rejected cut blocks its region instead of ending the search."""
    F, _Q, G = new_band
    if G >= 0.0:
        return 0.0
    loc = np.asarray(sel, dtype=bool) & (np.abs(np.log2(freqs / F)) <= half_width_oct)
    m1 = mask if (mask is not None and np.ndim(mask) == 1) else None
    if m1 is not None:
        loc = loc & np.asarray(m1, dtype=bool)
    if np.count_nonzero(loc) < 5:
        return 0.0
    b = lens_smooth(freqs, before_db, lens, m1)[loc]
    a = lens_smooth(freqs, after_db, lens, m1)[loc]
    if float(np.sqrt(np.mean(a ** 2))) > float(np.sqrt(np.mean(b ** 2))):
        return 0.0
    return (float(np.sqrt(np.mean(np.maximum(b, 0.0) ** 2)))
            - float(np.sqrt(np.mean(np.maximum(a, 0.0) ** 2))))


BOOST_LOOKS = 3        # dips tried when refused boosts are looked at again after the cuts


def fit_peq(freqs, dev_db, fit_band, n_bands_max=5, mask=None, conf=None,
            g_lim=(-15.0, 3.0), q_lim=(0.5, 8.0), min_gain=1.0,
            improve_pct=6.0, boost_penalty=0.5, hf_q_penalty=0.4,
            hf_q_knee=4.0, transition_hz=1000.0, selection_tax_weight=0.25,
            null_boost_penalty=0.8, partner_target_db=None, partner_weight=0.0,
            partner_band=(700.0, 5000.0), partner_conf=None, dip_weight=1.0,
            fit_smoothed=False, seed_retries=0, objective='symmetric',
            boost_mode='allowed', cut_seed_retry=False, verbose=False, boost_ceiling_db=None, fs=FS,
            lens='erb', local_cut_gate_db=None, boost_q_max=None, boost_retry=False):
    """Jointly fit up to n_bands_max peaking bands so that dev+EQ -> 0 over
    fit_band, minimizing the ERB/audibility-weighted residual.

    Discipline built in (this is where it beats a raw curve-fitter):
      - mask=False bins are EXCLUDED from the error (nulls / non-min-phase /
        volatile comb regions never attract a filter);
      - conf (optional 0..1 per-freq confidence, e.g. from spatial_consistency)
        CONTINUOUSLY down-weights uncertain bins instead of a hard mask edge --
        the solver still "sees" them a little, but won't spend a band on a
        low-confidence wiggle;
      - "FILTER TAX" (beats TuneEQ's fill-every-hole habit): each proposed band
        pays a penalty for being a BOOST (boost_penalty x G) and for being a
        NARROW filter above the transition (hf_q_penalty x (Q-knee) when
        F>transition_hz) -- so the optimizer only boosts / goes high-Q-up-high
        when the audible payoff clearly outweighs the tax;
      - boosts capped at g_lim[1] (+3 default), cuts at -15 (hardware);
      - Q capped at 8 (craft ceiling), 0.5 floor (hardware);
      - PARSIMONY: bands are added one at a time and each must improve the
        weighted score by >= improve_pct %, else it is discarded and fitting
        stops -- no chasing sub-dB residuals with extra bands (TuneEQ trap);
      - selection_tax_weight adds a smaller version of the filter tax to the
        parsimony gate. The full tax still shapes fitting, but the gate should
        not reject a clearly useful cut just because it has moderate Q;
      - NULL-BOOST GUARD: mask=False bins are excluded from the fit error, but
        that alone is passive -- a band aimed at a nearby legitimate feature
        can still spill real gain into a masked null as a side effect, and
        the fitter would never notice. The selection gate now actively
        penalizes any positive (boost) contribution the candidate cascade
        makes inside masked-out bins (null_boost_penalty x mean boost there),
        closing that loophole instead of just declining to reward it;
      - bands with fitted |G| < min_gain dB are dropped at the end.
      - PARTNER MATCH (image stability, Smaart discipline: interchannel
        mismatch is more audible than absolute-curve error): pass
        partner_target_db = the OTHER channel's already-fitted post-EQ curve
        (dev_db + cascade_db(freqs, other_bands)) and partner_weight > 0 to
        additionally pull THIS channel's corrected curve toward matching it
        within partner_band (default 700 Hz-5 kHz, the image-critical range
        lr_match_report also uses). This can justify a band purely to close
        an L/R gap even when it barely moves this channel's own distance to
        target -- both the fit and the parsimony gate are partner-aware so
        such a band isn't rejected as "no improvement." See lr_match_report
        for the read-only diagnostic that tells you whether this is needed.

        IMPORTANT ASYMMETRY: closing a gap by matching the WORSE side means
        pulling the better-matching channel away from target on purpose --
        trading absolute tonal accuracy for image stability. That's often
        the right trade (imaging is more audible than a small absolute
        error), but it's a real trade, not a free win, so it isn't free in
        the math either: partner_weight competes against the existing boost
        tax (boost_penalty/selection_tax_weight), which correctly resists a
        boost that helps nothing but matching. A weight around 1.0 may not
        be enough to win that fight if the needed move is a boost -- raise
        it (2-4+) once you've decided the image-stability payoff is worth
        it; don't just crank it by default. Prefer improving the worse
        channel directly when that's possible instead of degrading the
        better one to match it.

      - fit_smoothed=True fits the masked ERB-smoothed deviation (what the
        ear integrates) instead of raw bins. Held-out synthetic-car test:
        better or equal on every car; pipeline.py propose uses it.
        lens='resolution' smooths at the finer of ERB and 1/6 octave instead.
      - dip_weight < 1 discounts below-target error. TESTED AND REJECTED as
        a default: the fitter over-cuts peaks because landing below target
        becomes cheap, and real-fault error got worse. "Peaks cost more than
        dips" is already expressed by the boost tax; leave this at 1.0.
      - objective='asymmetric' uses Resonalyze's loss (asymmetric_eq_residual:
        peaks 4x, charge only the depth our own cuts dig); boost_mode
        'refill' keeps the bank's net response <= 0 dB, 'off' cuts only.
        Held-out synthetic-car test (2026-10-01): asymmetric fixed 13-25 %
        more of the REAL shared fault, removed more peak energy at unseen
        seats and spent 60-80 % less boost -- but left more dips unfilled,
        so the symmetric unseen-seat score fell 5-12 % and slightly more
        unseen seats got worse. 'refill' harmed too many seats. Neither is
        an outright win, so both are opt-in: reach for 'asymmetric' when
        headroom or peak control is the priority, and say why.
      - seed_retries > 0 tries the next-largest residual after a rejected
        candidate instead of stopping. Corrects more on average but mostly
        via boosts, reduces real-fault correction, and harms more unseen
        seats from a single position -- opt-in only, never a default.
      - cut_seed_retry=True: a rejected BOOST seed blocks its region and the
        search continues with CUT seeds only (a rejected cut still ends the
        fit); fit_peq_robust does this by default. Without it the first seed
        decides everything: on a moving-mic capture a 0.2 dB anchor change
        turned the first seed from a 104 Hz peak into an 840 Hz dip, whose
        boost failed the gate and ended the fit with no band at all. Unlike
        seed_retries it never retries a boost. pipeline.py propose enables it
        for MMM captures, which are spatial averages; a single fixed sweep
        keeps the stricter default because its peaks may belong to the mic spot.

    ``boost_q_max`` caps the Q of any boost, before the gates score it.

    ``boost_retry`` looks at the largest remaining dips once more after new
    cuts have been accepted (BOOST_LOOKS of them, through the same gates): a
    broad dip can fail them only because the peaks around it are still there.
    For callers that can check a boost for cancellation; without that check most
    of these dips are nulls. Pass True, or a mask that is False where the captures
    show a cancellation: a look spent on a null is one the real dip does not get.

    ``fs`` is the confirmed DSP processing rate, not the measurement rate.
    The default is the P SIX MK2's 96 kHz; another model's rate must be passed.

    Returns (bands, report) - bands as [(F, Q, G), ...] rounded to hardware
    steps (0.25 dB gain), report dict with before/after scores (plus
    partner_mismatch_before/after when partner matching is active).
    """
    _validate_peq_rate(freqs, fs)
    from scipy.optimize import least_squares
    boost_ceiling_db = validate_boost_ceiling(freqs, boost_ceiling_db)

    sel = (freqs >= fit_band[0]) & (freqs <= fit_band[1])
    if mask is not None:
        sel &= mask
    fsel = freqs[sel]
    if objective not in ('symmetric', 'asymmetric'):
        raise ValueError("objective must be 'symmetric' or 'asymmetric'")
    if boost_mode not in ('allowed', 'refill', 'off'):
        raise ValueError("boost_mode must be 'allowed', 'refill' or 'off'")
    if boost_mode == 'off':
        g_lim = (g_lim[0], 0.0)
    fit_dev = (lens_smooth(freqs, dev_db, lens, mask) if fit_smoothed
               else np.asarray(dev_db, dtype=float))
    # A deficit a boost may FILL: boosts allowed, and the bin is trusted.
    fill_sel = None
    if objective == 'asymmetric' and boost_mode == 'allowed':
        fill_sel = np.ones(int(np.count_nonzero(sel)), dtype=bool)
        if conf is not None:
            fill_sel &= np.asarray(conf, dtype=float)[sel] >= 0.5
    w = audibility_weight(fsel)
    if conf is not None:
        w = w * np.clip(conf[sel], 0.0, 1.0)     # continuous confidence down-weight

    psel = pw = ptarget = None
    if partner_target_db is not None and partner_weight > 0:
        psel = ((freqs >= max(fit_band[0], partner_band[0])) &
                (freqs <= min(fit_band[1], partner_band[1])))
        if mask is not None:
            psel = psel & mask
        if np.any(psel):
            pw = audibility_weight(freqs[psel])
            if conf is not None:
                pw = pw * np.clip(conf[psel], 0.0, 1.0)
            if partner_conf is not None:
                pw = pw * np.clip(partner_conf[psel], 0.0, 1.0)
            ptarget = np.asarray(partner_target_db, dtype=float)[psel]
        else:
            psel = None

    def partner_mismatch(bands):
        if psel is None:
            return 0.0
        own = dev_db[psel] + cascade_db(freqs[psel], bands, fs=fs)
        if np.sum(pw ** 2) <= 1e-12:
            return 0.0
        return float(wrms(np.abs(own - ptarget), pw))

    def penalties(bands):
        # CONSTANT length (2 terms/band) so least_squares' finite-diff Jacobian
        # never sees the vector change size when a band's F is perturbed.
        return _peq_filter_penalties(
            bands, boost_penalty, hf_q_penalty, hf_q_knee, transition_hz)

    def resid(params):
        bands = [(10 ** params[3 * i], params[3 * i + 1], params[3 * i + 2])
                 for i in range(len(params) // 3)]
        eq_sel = cascade_db(fsel, bands, fs=fs)
        if objective == 'asymmetric':
            res = asymmetric_eq_residual(fit_dev[sel], eq_sel, fill_allowed=fill_sel)
            parts = [res * np.tile(w, 3), penalties(bands)]
        else:
            r = fit_dev[sel] + eq_sel
            if dip_weight != 1.0:
                r = np.where(r < 0.0, dip_weight * r, r)
            parts = [r * w, penalties(bands)]
        if boost_ceiling_db is not None:
            parts.append(20.0 * np.maximum(eq_sel - np.asarray(boost_ceiling_db)[sel], 0.0))
        if boost_mode == 'refill':
            parts.append(20.0 * np.maximum(eq_sel, 0.0))
        if psel is not None:
            own_p = dev_db[psel] + cascade_db(freqs[psel], bands, fs=fs)
            parts.append(partner_weight * pw * (own_p - ptarget))
        return np.concatenate(parts)

    def score_of(params):
        bands = [(10 ** params[3 * i], params[3 * i + 1], params[3 * i + 2])
                 for i in range(len(params) // 3)]
        eq_full = cascade_db(freqs, bands, fs=fs)
        if objective == 'asymmetric':
            res = asymmetric_eq_residual(fit_dev[sel], eq_full[sel], fill_allowed=fill_sel)
            ww = np.tile(w, 3)
            cost = float(np.sqrt(np.sum((res * ww) ** 2) / max(np.sum(w ** 2), 1e-12)))
        else:
            cost = audibility_score(freqs, dev_db + eq_full, band=fit_band, mask=mask,
                                    conf=conf, dip_weight=dip_weight, lens=lens)
        if boost_mode == 'refill':
            cost += 20.0 * float(np.max(np.maximum(eq_full[sel], 0.0), initial=0.0))
        if boost_ceiling_db is not None:
            cost += 20.0 * float(np.max(np.maximum(eq_full - np.asarray(boost_ceiling_db), 0.0)))
        return cost

    def combined_score_of(params):
        """score_of plus the partner-match penalty, when active. This (not
        score_of) is what drives band-count decisions -- a band that only
        closes an L/R gap should count as progress even if it barely moves
        this channel's own distance to target. score_of/audibility_score
        stay pure for the reported 'score_after' (still means distance-to-
        target, not distance-to-partner)."""
        bands = [(10 ** params[3 * i], params[3 * i + 1], params[3 * i + 2])
                 for i in range(len(params) // 3)]
        return score_of(params) + partner_weight * partner_mismatch(bands)

    def selection_score_of(params):
        """Score used by the parsimony gate.
        Raw audibility score decides whether the curve improved; the tax decides
        whether a boost / narrow-HF filter earned the right to exist; the
        null-boost guard decides whether it's quietly spilling gain into a
        masked-out region (a null/non-min-phase/low-confidence bin) it was
        never supposed to touch."""
        bands = [(10 ** params[3 * i], params[3 * i + 1], params[3 * i + 2])
                 for i in range(len(params) // 3)]
        p = penalties(bands)
        tax = float(np.sqrt(np.mean(p ** 2))) if len(p) else 0.0
        null_cost = 0.0
        if mask is not None and null_boost_penalty > 0:
            excluded = ~mask
            if np.any(excluded):
                spill = cascade_db(freqs, bands, fs=fs)[excluded]
                null_cost = null_boost_penalty * float(np.mean(np.maximum(spill, 0.0)))
        return combined_score_of(params) + selection_tax_weight * tax + null_cost

    base_score = audibility_score(freqs, dev_db, band=fit_band, mask=mask, conf=conf, lens=lens)
    base_partner = partner_mismatch([])
    base_combined = score_of(np.array([])) + partner_weight * base_partner
    params = np.array([])
    lo_f, hi_f = np.log10(fit_band[0] * 1.02), np.log10(fit_band[1] * 0.98)
    cur_score = base_combined
    cur_select_score = base_combined

    # A rejected candidate normally ends the fit. seed_retries > 0 instead
    # blocks +/-1/3 octave around the failed seed and tries the next-largest
    # residual, so one unfixable feature (a comb dip at the mic) cannot stop
    # the fitter before it reaches a real, fixable one elsewhere.
    blocked = np.zeros(len(freqs), dtype=bool)
    failures = 0
    cuts_only = False
    refused_at = None           # bands accepted when a boost was last refused
    second_look = looked = False
    fillable = np.broadcast_to(np.asarray(boost_retry, dtype=bool), (len(freqs),))

    def look_again():
        nonlocal blocked, failures, cuts_only, refused_at, second_look, looked
        if (not np.any(fillable) or boost_mode != 'allowed' or second_look or refused_at is None
                or len(params) // 3 <= refused_at):
            return False
        blocked = np.zeros(len(freqs), dtype=bool)
        failures, cuts_only, refused_at, second_look, looked = 0, False, None, True, True
        return True

    while len(params) // 3 < n_bands_max:
        # seed the next band at the biggest remaining weighted, smoothed bump.
        # Blends in partner mismatch (when active) so a channel that's
        # already flat vs target but diverging from its partner still gets a
        # seed frequency, instead of the empty-residual break below firing
        # before partner matching ever gets a chance.
        bands_now = [(10 ** params[3 * i], params[3 * i + 1], params[3 * i + 2])
                     for i in range(len(params) // 3)]
        raw_now = dev_db + cascade_db(freqs, bands_now, fs=fs)
        seed_basis = raw_now.copy()
        if psel is not None:
            seed_basis[psel] = (raw_now[psel]
                                + partner_weight * np.clip(
                                    pw / audibility_weight(freqs[psel]), 0.0, 1.0)
                                * (raw_now[psel] - ptarget))
        res_now = lens_smooth(freqs, seed_basis, lens)
        res_w = np.where(sel, np.abs(res_now) * audibility_weight(freqs), 0)
        if dip_weight != 1.0:
            res_w = np.where(res_now < 0.0, dip_weight * res_w, res_w)
        if conf is not None:
            res_w *= np.clip(conf, 0.0, 1.0)
        res_w = np.where(blocked, 0.0, res_w)
        if cuts_only:
            res_w = np.where(res_now > 0.0, res_w, 0.0)
        elif second_look:
            res_w = np.where((res_now < 0.0) & fillable, res_w, 0.0)
        elif looked:                                 # nor does a later boost go back to a null
            res_w = np.where((res_now > 0.0) | fillable, res_w, 0.0)
        i0 = int(np.argmax(res_w))
        if res_w[i0] <= 0:
            if look_again():
                continue
            break
        seed_F, seed_G = freqs[i0], float(np.clip(-res_now[i0], g_lim[0], g_lim[1]))
        trial = np.concatenate([params, [np.log10(seed_F), 1.5, seed_G]])
        nb = len(trial) // 3
        lb = np.tile([lo_f, q_lim[0], g_lim[0]], nb)
        ub = np.tile([hi_f, q_lim[1], g_lim[1]], nb)
        if (cuts_only or second_look) and g_lim[0] < 0.0:
            ub[2::3][trial[2::3] <= 0.0] = 0.0       # no cut, new or old, may slide into a boost
        fit = least_squares(resid, np.clip(trial, lb, ub), bounds=(lb, ub),
                            method='trf', max_nfev=400)
        if boost_q_max is not None:
            wide = fit.x[2::3] > 0.0
            fit.x[1::3][wide] = np.minimum(fit.x[1::3][wide], boost_q_max)
        new_score = combined_score_of(fit.x)
        new_select_score = selection_score_of(fit.x)
        raw_gain_pct = 100.0 * (cur_score - new_score) / max(cur_score, 1e-9)
        select_gain_pct = 100.0 * (cur_select_score - new_select_score) / max(cur_select_score, 1e-9)
        if verbose:
            print('  band %d: score %.3f -> %.3f (%.1f%%) | selection %.3f -> %.3f (%.1f%%)' %
                  (nb, cur_score, new_score, raw_gain_pct, cur_select_score, new_select_score, select_gain_pct))
        passed = not (raw_gain_pct < improve_pct or select_gain_pct < improve_pct)
        if (not passed and local_cut_gate_db is not None and res_now[i0] > 0.0
                and raw_gain_pct > 0.0):
            # A clear peak must not be lost because the whole-band score is
            # dominated by errors elsewhere (see local_cut_gain).
            cand = [(10 ** fit.x[3 * k], fit.x[3 * k + 1], fit.x[3 * k + 2])
                    for k in range(len(fit.x) // 3)]
            passed = local_cut_gain(freqs, raw_now, dev_db + cascade_db(freqs, cand, fs=fs),
                                    cand[-1], sel, lens, mask) >= local_cut_gate_db
        if not passed:
            failures += 1                            # parsimony gate
            blocked |= np.abs(np.log2(freqs / seed_F)) <= 1.0 / 3.0
            if second_look:
                if failures < BOOST_LOOKS:
                    continue                         # not this dip: the next one may be the real one
                break
            if failures <= seed_retries:
                continue
            if cut_seed_retry and res_now[i0] < 0.0:
                cuts_only = True                     # a rejected dip seed never ends the fit
                refused_at = len(params) // 3
                continue
            if local_cut_gate_db is not None and failures <= n_bands_max + 3:
                cuts_only = True                     # nor does one rejected cut: try the next peak
                continue
            if look_again():
                continue
            break
        second_look = False
        params, cur_score, cur_select_score = fit.x, new_score, new_select_score

    bands = []
    for i in range(len(params) // 3):
        F = round(float(10 ** params[3 * i]), 1)
        Q = round(float(params[3 * i + 1]), 2)
        G = round(float(params[3 * i + 2]) * 4) / 4.0       # 0.25 dB steps
        if abs(G) >= min_gain:
            bands.append((F, Q, G))
    final = audibility_score(freqs, dev_db + cascade_db(freqs, bands, fs=fs),
                             band=fit_band, mask=mask, conf=conf, lens=lens)
    final_tax = selection_score_of(np.array(
        sum(([np.log10(F), Q, G] for F, Q, G in bands), []), dtype=float))
    report = {'score_before': round(base_score, 3),
              'score_after': round(final, 3),
              'selection_score_before': round(base_combined, 3),
              'selection_score_after': round(final_tax, 3),
              'bands_used': len(bands)}
    if psel is not None:
        report['partner_mismatch_before'] = round(base_partner, 3)
        report['partner_mismatch_after'] = round(partner_mismatch(bands), 3)
    return bands, report


def eq_dig_depth(freqs, dev_before, eq_db, band, falloff_db=3.0):
    """Deepest NEW hole an EQ digs below target at one position (dB).

    A band-wide RMS can read a trade -- a peak taken down here, a fresh hole
    dug there -- as neutral or even better, which is how a cut aimed between
    two positions' peaks could notch the position whose peak was elsewhere.
    This measures the hole directly, on ERB-smoothed curves: the depth below
    target after EQ minus the depth already there, discounted by
    1/sqrt(1 + (D / falloff_db)^2) where the point already sat D dB under
    (Resonalyze's rule: digging a point that was already deep changes little
    that anyone hears). Returns the worst value inside `band`."""
    f = np.asarray(freqs, dtype=float)
    d0 = erb_smooth(f, np.asarray(dev_before, dtype=float))
    d1 = erb_smooth(f, np.asarray(dev_before, dtype=float) + np.asarray(eq_db, dtype=float))
    depth0 = np.maximum(-d0, 0.0)
    dug = np.maximum(np.maximum(-d1, 0.0) - depth0, 0.0) / np.sqrt(1.0 + (depth0 / falloff_db) ** 2)
    sel = (f >= band[0]) & (f <= band[1])
    return float(np.max(dug[sel])) if np.any(sel) else 0.0


def fit_peq_robust(freqs, deviations_db, fit_band, n_bands_max=5,
                   mask=None, conf=None, g_lim=(-15.0, 3.0),
                   q_lim=(0.5, 8.0), min_gain=1.0, improve_pct=6.0,
                   boost_penalty=0.5, hf_q_penalty=0.4, hf_q_knee=4.0,
                   transition_hz=1000.0, selection_tax_weight=0.25,
                   null_boost_penalty=0.8, tail_weight=0.75,
                   max_worst_loss_db=0.25, fit_smoothed=False, dig_weight=1.0,
                   max_dig_db=6.0, cut_seed_retry=True, verbose=False, boost_ceiling_db=None,
                   partner_target_db=None, partner_weight=0.0, fs=FS, lens='erb', local_cut_gate_db=None,
                   boost_q_max=None, boost_retry=False):
    """Fit one quantized PEQ cascade across multiple measured positions.

    ``lens`` ('erb' or 'resolution') is the smoothing the fit, its seeds and
    its per-position scores use (see resolution_smooth).

    ``fs`` is the confirmed DSP processing rate (default: P SIX MK2, 96 kHz).

    ``deviations_db`` is shaped ``(positions, frequencies)``. ``mask`` and
    ``conf`` may be shared one-dimensional measurement-authority arrays or
    per-position arrays of the same shape. The joint residual contains every
    position, the signed positional median, and a differentiable upper-tail
    term so a majority of easy positions cannot hide one poor seat.

    Every candidate is snapped to the returned hardware steps before the
    parsimony and worst-position gates. A candidate is rejected when any
    position's audibility score is more than ``max_worst_loss_db`` worse than
    its no-EQ baseline, and -- because a band-wide score can hide a local
    hole -- when the MEDIAN position's new hole (eq_dig_depth) is deeper than
    ``max_dig_db``: a band that digs below target at most measured positions
    is aimed at something that moves between seats (a peak that wanders
    +/-1/4 octave drew a -12.5 dB Q8 notch before this check). The median,
    not the worst, because per-seat reflection combs are broad: a legitimate
    cut on a shared fault routinely digs at the one seat where a comb happened
    to cancel it, and the per-position score guard already protects the worst
    seat. A dig rejection blocks that seed's region (+/- 1/3 octave) and the
    search moves on, so one wandering feature cannot stop a real shared fault
    elsewhere from being fitted. max_dig_db=None disables the check.

    ``cut_seed_retry`` applies the same idea to a rejected BOOST. Seeds go to
    the largest weighted residual, and a dip that moves between seats often
    outranks a real shared peak there. With two positions (every fold of a
    three-position held-out check) there is no spatial mask to hide it, so
    its boost failed the worst-position or parsimony gate and ended the fit
    before the peak was tried: a +6 dB shared peak drew no band in two of
    three folds and was rejected as seat-specific. Now a rejected boost
    blocks its region (+/- 1/3 octave) and the search continues with CUT
    seeds only; a rejected cut still ends the fit. Boosts are not retried,
    which is why this differs from fit_peq's opt-in seed_retries, unless
    ``boost_retry`` asks for one more look after new cuts (see fit_peq).

    That check is the backstop; the main defence is ``dig_weight``: every
    position's NEW depth below target (as eq_dig_depth measures it, per bin)
    is charged inside the least-squares objective at EVERY in-band bin,
    masked ones included -- a masked bin means "don't chase this", not "free
    to dig here". The optimizer then shapes a band to take a peak down without
    gouging its neighbours (Resonalyze charges dug depth the same way).
    dig_weight=0 restores the old objective.
    """
    _validate_peq_rate(freqs, fs)
    from scipy.optimize import least_squares

    freqs = np.asarray(freqs, dtype=float)
    boost_ceiling_db = validate_boost_ceiling(freqs, boost_ceiling_db)
    deviations = np.asarray(deviations_db, dtype=float)
    if deviations.ndim != 2 or deviations.shape[1] != len(freqs):
        raise ValueError('deviations_db must have shape (positions, frequencies)')
    if deviations.shape[0] < 2:
        raise ValueError('fit_peq_robust requires at least two positions')

    shape = deviations.shape

    def authority_array(values, name, default, dtype):
        if values is None:
            return np.full(shape, default, dtype=dtype)
        values = np.asarray(values, dtype=dtype)
        if values.shape == (len(freqs),):
            return np.broadcast_to(values, shape).copy()
        if values.shape != shape:
            raise ValueError('%s must match frequencies or deviations_db' % name)
        return values.copy()

    masks = authority_array(mask, 'mask', True, bool)
    confidence = np.clip(authority_array(conf, 'conf', 1.0, float), 0.0, 1.0)
    finite = np.isfinite(deviations)
    masks &= finite
    # Keep non-finite bins out of every authority calculation, while giving
    # smoothing operations a finite local continuation instead of NaN/inf.
    # Interpolated values never receive weight because ``masks`` stays false.
    sanitized = deviations.copy()
    for position in range(shape[0]):
        valid = finite[position]
        if np.any(valid):
            sanitized[position, ~valid] = np.interp(
                freqs[~valid], freqs[valid], deviations[position, valid])
        else:
            sanitized[position] = 0.0
    deviations = sanitized
    fit_deviations = (np.vstack([lens_smooth(freqs, deviations[i], lens, masks[i])
                                 for i in range(shape[0])])
                      if fit_smoothed else deviations)
    inband = (freqs >= fit_band[0]) & (freqs <= fit_band[1])
    dig_w = (audibility_weight(freqs) * inband)[None, :]
    depth_before = np.maximum(-fit_deviations, 0.0)
    dig_scale = 1.0 / np.sqrt(1.0 + (depth_before / 3.0) ** 2)
    authority = masks & inband[None, :]
    weights = audibility_weight(freqs)[None, :] * confidence * authority
    if np.any(np.sum(weights ** 2, axis=1) <= 1e-12):
        raise ValueError('each position needs authoritative samples in fit_band')

    def authoritative_median(values):
        values = np.ma.array(values, mask=~(weights > 0.0))
        return np.asarray(np.ma.median(values, axis=0).filled(0.0), dtype=float)

    def raw_bands(params):
        return [(10 ** params[3 * i], params[3 * i + 1], params[3 * i + 2])
                for i in range(len(params) // 3)]

    def params_for(bands):
        return np.asarray(sum(([np.log10(F), Q, G] for F, Q, G in bands), []),
                          dtype=float)

    def smooth_upper_tail(values, beta=4.0):
        values = np.asarray(values, dtype=float)
        vmax = float(np.max(values))
        return vmax + float(np.log(np.mean(np.exp(beta * (values - vmax)))) / beta)

    def position_scores(bands):
        correction = cascade_db(freqs, bands, fs=fs)
        return np.asarray([
            audibility_score(freqs, deviations[i] + correction, band=fit_band,
                              mask=masks[i], conf=confidence[i], lens=lens)
            for i in range(shape[0])
        ])

    def evidence_cost(bands):
        eq = cascade_db(freqs, bands, fs=fs)
        cost = 0.0
        if boost_ceiling_db is not None:
            cost += 20.0 * float(np.max(np.maximum(eq - boost_ceiling_db, 0.0)))
        if partner_target_db is not None and partner_weight > 0:
            sel = inband & (freqs >= 700) & (freqs <= 5000) & np.any(authority, axis=0)
            if np.any(sel):
                cost += partner_weight * float(np.sqrt(np.mean((np.mean(deviations, axis=0)[sel] + eq[sel] - partner_target_db[sel]) ** 2)))
        return cost

    def robust_score(scores):
        median = float(np.median(scores))
        tail_excess = max(0.0, smooth_upper_tail(scores) - median)
        return median + tail_weight * tail_excess

    def penalties(bands):
        return _peq_filter_penalties(
            bands, boost_penalty, hf_q_penalty, hf_q_knee, transition_hz)

    def null_cost(bands):
        if mask is None or null_boost_penalty <= 0:
            return 0.0
        excluded = (~masks) & inband[None, :]
        excluded_freq = np.any(excluded, axis=0)
        if not np.any(excluded_freq):
            return 0.0
        spill = cascade_db(freqs, bands, fs=fs)[excluded_freq]
        return null_boost_penalty * float(np.mean(np.maximum(spill, 0.0)))

    def selection_score(bands):
        filt_penalties = penalties(bands)
        tax = (float(np.sqrt(np.mean(filt_penalties ** 2)))
               if len(filt_penalties) else 0.0)
        return (robust_score(position_scores(bands))
                + selection_tax_weight * tax + null_cost(bands) + evidence_cost(bands))

    def resid(params):
        bands = raw_bands(params)
        errors = fit_deviations + cascade_db(freqs, bands, fs=fs)[None, :]
        weighted = errors * weights
        median_error = authoritative_median(errors)
        median_weight = np.median(weights, axis=0)
        # sqrt(x**2 + eps) is a smooth absolute value. Log-mean-exp is a
        # smooth maximum, so this tail stays differentiable for least_squares.
        tail_authority = weights > 0.0
        smooth_abs = np.sqrt(weighted ** 2 + 1e-8) - 1e-4
        peak = np.max(np.where(tail_authority, smooth_abs, -np.inf), axis=0)
        tail_count = np.sum(tail_authority, axis=0)
        peak[tail_count == 0] = 0.0
        tail_sum = np.sum(np.where(
            tail_authority,
            np.exp(4.0 * (smooth_abs - peak[None, :])), 0.0), axis=0)
        safe_tail_mean = np.where(
            tail_count > 0, tail_sum / np.maximum(tail_count, 1), 1.0)
        tail = np.where(
            tail_count > 0,
            peak + np.log(safe_tail_mean) / 4.0,
            0.0)
        parts = [weighted.ravel() / np.sqrt(shape[0]),
                 median_error * median_weight,
                 tail_weight * tail,
                 penalties(bands)]
        if boost_ceiling_db is not None:
            parts.append(20.0 * np.maximum(cascade_db(freqs, bands, fs=fs) - boost_ceiling_db, 0.0))
        if partner_target_db is not None and partner_weight > 0:
            ps = inband & (freqs >= 700) & (freqs <= 5000) & np.any(authority, axis=0)
            parts.append(partner_weight * (np.mean(errors, axis=0)[ps] - partner_target_db[ps]))
        if dig_weight:
            dug = np.maximum(np.maximum(-errors, 0.0) - depth_before, 0.0) * dig_scale
            parts.append(dig_weight * (dug * dig_w).ravel() / np.sqrt(shape[0]))
        return np.concatenate(parts)

    before_scores = position_scores([])
    base_score = robust_score(before_scores)
    accepted = []
    current_score = base_score
    current_selection = selection_score([])
    rejected_worst = False
    rejected_candidate_loss = 0.0
    dig_rejections = []
    blocked = np.zeros(len(freqs), dtype=bool)
    lo_f = np.log10(fit_band[0] * 1.02)
    hi_f = np.log10(fit_band[1] * 0.98)

    attempts = 0
    cuts_only = False
    boost_rejections = []
    refused_at = None           # bands accepted when a boost was last refused
    second_look = looked = False
    looks = 0
    fillable = np.broadcast_to(np.asarray(boost_retry, dtype=bool), (len(freqs),))

    def look_again():
        nonlocal attempts, cuts_only, refused_at, second_look, looks, looked
        if (not np.any(fillable) or second_look or refused_at is None
                or len(accepted) <= refused_at):
            return False
        blocked[:] = False
        attempts, cuts_only, refused_at, second_look, looks, looked = 0, False, None, True, 0, True
        return True

    def next_dip(i0):
        # In the second look a refused dip is passed over: the next one may be the real one.
        nonlocal looks
        looks += 1
        blocked[np.abs(np.log2(freqs / freqs[i0])) <= 1.0 / 3.0] = True
        return second_look and looks < BOOST_LOOKS

    def retry_with_cuts(i0, seed_is_boost, reason):
        # A rejected boost seed must not end the fit (see docstring).
        nonlocal cuts_only, refused_at
        if second_look or not (cut_seed_retry and seed_is_boost):
            return False
        boost_rejections.append({'seed_hz': round(float(freqs[i0]), 1), 'reason': reason})
        blocked[np.abs(np.log2(freqs / freqs[i0])) <= 1.0 / 3.0] = True
        cuts_only, refused_at = True, len(accepted)
        return True

    while len(accepted) < n_bands_max:
        if attempts >= n_bands_max + 3 and not look_again():
            break
        attempts += 1
        current_error = deviations + cascade_db(freqs, accepted, fs=fs)[None, :]
        median_error = lens_smooth(freqs, authoritative_median(current_error), lens)
        seed_weight = np.median(weights, axis=0)
        seed_basis = np.where(blocked, 0.0, np.abs(median_error) * seed_weight)
        if cuts_only:
            seed_basis = np.where(median_error > 0.0, seed_basis, 0.0)
        elif second_look:
            seed_basis = np.where((median_error < 0.0) & fillable, seed_basis, 0.0)
        elif looked:                                 # nor does a later boost go back to a null
            seed_basis = np.where((median_error > 0.0) | fillable, seed_basis, 0.0)
        i0 = int(np.argmax(seed_basis))
        if seed_basis[i0] <= 0:
            if look_again():
                continue
            break
        seed = [np.log10(freqs[i0]), 1.5,
                float(np.clip(-median_error[i0], g_lim[0], g_lim[1]))]
        trial = np.concatenate([params_for(accepted), seed])
        count = len(trial) // 3
        lower = np.tile([lo_f, q_lim[0], g_lim[0]], count)
        upper = np.tile([hi_f, q_lim[1], g_lim[1]], count)
        if (cuts_only or second_look) and g_lim[0] < 0.0:
            upper[2::3][trial[2::3] <= 0.0] = 0.0    # no cut, new or old, may slide into a boost
        fit = least_squares(resid, np.clip(trial, lower, upper),
                            bounds=(lower, upper), method='trf', max_nfev=400)
        fitted = raw_bands(fit.x)
        if boost_q_max is not None:
            fitted = [(F, min(Q, boost_q_max) if G > 0 else Q, G) for F, Q, G in fitted]
        candidate = _quantize_peq_bands(fitted, min_gain)
        if candidate == accepted:
            if look_again() or next_dip(i0):
                continue
            break
        candidate_scores = position_scores(candidate)
        candidate_score = robust_score(candidate_scores)
        candidate_selection = selection_score(candidate)
        raw_gain_pct = 100.0 * (current_score - candidate_score) / max(current_score, 1e-9)
        select_gain_pct = (100.0 * (current_selection - candidate_selection)
                           / max(current_selection, 1e-9))
        worst_loss = float(np.max(candidate_scores - before_scores))
        if verbose:
            print('  robust band %d: score %.3f -> %.3f (%.1f%%) | worst loss %.3f dB'
                  % (len(candidate), current_score, candidate_score,
                     raw_gain_pct, worst_loss))
        if worst_loss > max_worst_loss_db + 1e-12:
            rejected_worst = True
            rejected_candidate_loss = worst_loss
            if retry_with_cuts(i0, median_error[i0] < 0.0, 'worst_position') or look_again() or next_dip(i0):
                continue
            break
        if max_dig_db is not None:
            eq_c = cascade_db(freqs, candidate, fs=fs)
            dig = float(np.median([eq_dig_depth(freqs, deviations[i], eq_c, fit_band)
                                   for i in range(shape[0])]))
            if dig > max_dig_db:
                dig_rejections.append({'seed_hz': round(float(freqs[i0]), 1),
                                       'dig_db': round(dig, 2)})
                blocked |= np.abs(np.log2(freqs / freqs[i0])) <= 1.0 / 3.0
                continue
        raw_required = 0.0 if partner_target_db is not None and partner_weight > 0 else improve_pct
        if raw_gain_pct < raw_required or select_gain_pct < improve_pct:
            local_ok = False
            cut_seed = bool(median_error[i0] > 0.0)
            if (local_cut_gate_db is not None and cut_seed and raw_gain_pct > 0.0
                    and len(candidate) == len(accepted) + 1):
                in_band = (freqs >= fit_band[0]) & (freqs <= fit_band[1])
                eq_a = cascade_db(freqs, accepted, fs=fs)
                eq_n = cascade_db(freqs, candidate, fs=fs)
                local_ok = float(np.mean([
                    local_cut_gain(freqs, deviations[k] + eq_a, deviations[k] + eq_n,
                                   candidate[-1], in_band, lens, mask)
                    for k in range(shape[0])])) >= local_cut_gate_db
            if not local_ok:
                if retry_with_cuts(i0, median_error[i0] < 0.0, 'parsimony'):
                    continue
                if local_cut_gate_db is not None and cut_seed:
                    blocked[np.abs(np.log2(freqs / freqs[i0])) <= 1.0 / 3.0] = True
                    cuts_only = True                 # one rejected cut does not end the fit
                    continue
                if look_again() or next_dip(i0):
                    continue
                break
        second_look = False
        accepted = candidate
        current_score = candidate_score
        current_selection = candidate_selection

    after_scores = position_scores(accepted)
    worst_position_loss = max(0.0, float(np.max(after_scores - before_scores)))
    report = {
        'score_before': round(base_score, 3),
        'score_after': round(robust_score(after_scores), 3),
        'median_score_before': round(float(np.median(before_scores)), 3),
        'median_score_after': round(float(np.median(after_scores)), 3),
        'worst_score_before': round(float(np.max(before_scores)), 3),
        'worst_score_after': round(float(np.max(after_scores)), 3),
        'position_scores_before': [round(float(v), 3) for v in before_scores],
        'position_scores_after': [round(float(v), 3) for v in after_scores],
        'worst_position_loss_db': round(worst_position_loss, 3),
        'rejected_worst_position': rejected_worst,
        'rejected_candidate_worst_loss_db': round(rejected_candidate_loss, 3),
        'dig_rejections': dig_rejections,
        'boost_rejections': boost_rejections,
        'selection_score_before': round(base_score, 3),
        'selection_score_after': round(selection_score(accepted), 3),
        'bands_used': len(accepted),
    }
    return accepted, report

# --------------------------------------------------------------------------
# 3c) INTERFERENCE / SUMMATION AUDIT — added 2026-07-03 (Fable pass).
# Detects L/R (or any driver-pair) destructive interference from THREE PLAIN
# MAGNITUDE captures at one fixed mic spot: solo_a, solo_b, and the pair
# playing together. NO acoustic timing reference / phase capture needed —
# this is the cheap alternative to a full phase-valid measurement for simply
# DETECTING a cancellation (though fine-tuning an APF's F/Q still benefits
# from live sweeping by ear/RTA, §3 "manual APF protocol").
# This is how the ~415 Hz mid-pair null was finally explained: each mid solo
# was healthy there, but the "MidBass Together" trace read ~3 dB BELOW even
# the incoherent sum -- proof the two sides are partially cancelling, not a
# modal/boundary null. That reclassified it from "leave forever" to
# "all-pass candidate."
def held_out_band_validation(freqs, deviations_db, fit_band, mask=None, conf=None,
                             match_oct=1.0 / 3.0, fitter_kwargs=None,
                             high_stability=0.8, medium_stability=0.5,
                             high_help_fraction=0.75, max_held_out_loss_db=0.25,
                             max_held_out_dig_db=3.0, groups=None, fs=FS):
    """Leave-one-position-out validation of a multi-position PEQ proposal.

    A correction has to help mic positions it was NOT fitted on -- the
    acceptance rule both audio-calibration-mcp (train + withheld traces) and
    autoeq's room-EQ quality gates (training + held-out seats) enforce.
    `deviations_db` is (positions, freqs), level-aligned, >= 3 positions.

    1. The proposal is fitted on every position (fit_peq_robust, as
       pipeline.py propose does).
    2. Each position is withheld in turn: the fit is repeated on the others
       (their own spatial mask/confidence recomputed when >= 3 remain, so the
       withheld position cannot leak in) and scored on the withheld one.
    3. Each proposed band is matched to the fold fits (same sign, centre
       within `match_oct`). `stability` = fraction of folds that found it
       again; `held_out_help` = fraction of those folds where removing it
       makes the WITHHELD position worse (i.e. it helped a position it never
       saw) without digging a new hole there deeper than
       `max_held_out_dig_db` (eq_dig_depth).

    Per band: confidence 'high' (stability >= 0.8 and help >= 0.75 and a
    positive median held-out gain) -> action APPLY; 'medium' (stability >=
    0.5 and help >= 0.5) -> REVIEW; otherwise 'low' -> DO NOT APPLY.
    Whole proposal: 'validated' when the median held-out gain is positive and
    no withheld position loses more than `max_held_out_loss_db`;
    'nothing_to_validate' when the fit proposes no band.

    `groups` (one label per position) withholds a whole SITTING at a time.
    Positions captured in one sitting share the seat, mic, cabin temperature
    and noise of that day, so leaving out one of them still leaves its
    siblings in the fit and the check flatters the proposal. On a real car,
    tones that held across mic spots in one sitting moved by up to 1 dB
    between sittings; a correction has to survive the sitting it never saw.
    Needs at least three distinct groups; each fold scores the mean over the
    withheld group's positions.
    """
    freqs = np.asarray(freqs, dtype=float)
    devs = np.asarray(deviations_db, dtype=float)
    if devs.ndim != 2 or devs.shape[0] < 3:
        raise ValueError('held-out validation needs at least three positions')
    kw = dict(fit_smoothed=True)
    kw.update(fitter_kwargs or {})
    _validate_peq_rate(freqs, fs)
    if 'fs' in kw and kw['fs'] != fs:
        raise ValueError('fitter_kwargs fs must match the held-out DSP sample rate')
    kw['fs'] = fs
    if groups is None:
        labels = list(range(devs.shape[0]))
    else:
        labels = list(groups)
        if len(labels) != devs.shape[0]:
            raise ValueError('groups needs one label per position (%d given for %d)'
                             % (len(labels), devs.shape[0]))
    order = list(dict.fromkeys(labels))
    if len(order) < 3:
        raise ValueError('held-out validation needs at least three sittings (groups)')
    held_sets = [[j for j, g in enumerate(labels) if g == grp] for grp in order]
    n = len(held_sets)

    def authority(rows):
        if rows.shape[0] >= 3:
            sc = spatial_consistency(freqs, list(rows), min_positions=3, align_levels=False)
            return sc['mask'], sc['conf']
        return None, None

    final, _report = fit_peq_robust(freqs, devs, fit_band, mask=mask, conf=conf, **kw)

    def score(d):
        return audibility_score(freqs, d, band=fit_band, lens=kw.get('lens', 'erb'))

    def group_score(rows, eq):
        return float(np.mean([score(devs[j] + eq) for j in rows]))

    folds = []
    for i, held in enumerate(held_sets):
        keep = [j for j in range(devs.shape[0]) if j not in held]
        f_mask, f_conf = authority(devs[keep])
        bands_i, _ = fit_peq_robust(freqs, devs[keep], fit_band, mask=f_mask, conf=f_conf, **kw)
        before = group_score(held, 0.0)
        after = group_score(held, cascade_db(freqs, bands_i, fs=fs))
        folds.append({'held_out_position': i if groups is None else held,
                      'held_out_group': order[i], 'held': held, 'bands': bands_i,
                      'held_out_gain_db': round(before - after, 3)})

    rows = []
    for F, Q, G in final:
        found, helped, gains, digs = 0, 0, [], []
        for fold in folds:
            match = [k for k, (f2, _q2, g2) in enumerate(fold['bands'])
                     if np.sign(g2) == np.sign(G) and abs(np.log2(f2 / F)) <= match_oct]
            if not match:
                continue
            found += 1
            k = min(match, key=lambda m: abs(np.log2(fold['bands'][m][0] / F)))
            without = cascade_db(freqs, [b for j, b in enumerate(fold['bands']) if j != k], fs=fs)
            gain = (group_score(fold['held'], without)
                    - group_score(fold['held'], cascade_db(freqs, fold['bands'], fs=fs)))
            band_k = cascade_db(freqs, [fold['bands'][k]], fs=fs)
            dig = max(eq_dig_depth(freqs, devs[j] + without, band_k, fit_band)
                      for j in fold['held'])
            gains.append(gain)
            digs.append(dig)
            helped += gain > 0 and dig <= max_held_out_dig_db
        stability = found / n
        help_fraction = helped / found if found else 0.0
        median_gain = float(np.median(gains)) if gains else 0.0
        if stability >= high_stability and help_fraction >= high_help_fraction and median_gain > 0:
            confidence, action = 'high', 'APPLY'
        elif stability >= medium_stability and help_fraction >= 0.5:
            confidence, action = 'medium', 'REVIEW'
        else:
            confidence, action = 'low', 'DO NOT APPLY'
        rows.append({'f_hz': F, 'q': Q, 'gain_db': G,
                     'stability': round(stability, 2),
                     'held_out_help': round(help_fraction, 2),
                     'median_held_out_gain_db': round(median_gain, 3),
                     'worst_held_out_dig_db': round(max(digs), 2) if digs else None,
                     'confidence': confidence, 'action': action})

    gains = [f['held_out_gain_db'] for f in folds]
    if not final:
        verdict = 'nothing_to_validate'
    elif float(np.median(gains)) > 0 and min(gains) >= -max_held_out_loss_db:
        verdict = 'validated'
    else:
        verdict = 'not_validated'
    return {'verdict': verdict, 'bands': rows,
            'folds': [{'held_out_position': f['held_out_position'],
                       'held_out_group': f['held_out_group'],
                       'held_out_gain_db': f['held_out_gain_db'],
                       'bands_found': len(f['bands'])} for f in folds],
            'median_held_out_gain_db': round(float(np.median(gains)), 3),
            'worst_held_out_gain_db': round(float(min(gains)), 3)}


def interference_audit(freqs, solo_a_db, solo_b_db, together_db, flag_db=2.0,
                       smooth_oct=1 / 12.0):
    """psum = incoherent (power) sum: the floor you'd get if A and B were
    totally uncorrelated. csum = fully coherent (voltage) sum: the ceiling if
    perfectly in phase. If `together` reads BELOW psum, the pair is destructively
    interfering at that frequency (a phase-relative problem, not a level or
    EQ-able magnitude problem). Returns (psum_db, csum_db, interference_db,
    flagged_mask). interference_db = together - psum; large negative = bad."""
    psum = 10 * np.log10(10 ** (solo_a_db / 10.0) + 10 ** (solo_b_db / 10.0))
    csum = 20 * np.log10(10 ** (solo_a_db / 20.0) + 10 ** (solo_b_db / 20.0))
    interference_db = together_db - psum
    flag_basis = octave_smooth_log(freqs, interference_db, smooth_oct) if smooth_oct else interference_db
    return psum, csum, interference_db, (flag_basis < -flag_db)

# --------------------------------------------------------------------------
# CROSSOVER-SPECIFIC CONFIDENCE -- bundles existing band-aware checks into one
# report for a SPECIFIC crossover region (e.g. sub/midbass 50-120Hz, mid/
# tweeter 1.8-4.5kHz) instead of inspecting a whole trace. No new math -- this
# composes prediction_confidence, interference_audit, and
# phase_linearity_residual, which were all already band-parameterized, so the
# same result was always obtainable by hand. This just makes it one call
# instead of three, so a crossover check is consistent every time it's run.
def crossover_confidence(freqs, solo_a, solo_b, together_db, band):
    """solo_a/solo_b: COMPLEX solo responses (magnitude+phase) for the two
    drivers either side of this crossover. together_db: measured together
    SPL. band: the crossover region only, e.g. (50.0, 120.0) -- do not pass
    the whole trace, that defeats the point."""
    pconf = prediction_confidence(freqs, solo_a, solo_b, together_db, band)
    sel = (freqs >= band[0]) & (freqs <= band[1])
    a_db = 20 * np.log10(np.abs(solo_a) + 1e-12)
    b_db = 20 * np.log10(np.abs(solo_b) + 1e-12)
    _, _, _, flagged = interference_audit(freqs, a_db, b_db, together_db)
    cancelling = bool(np.any(flagged[sel]))
    ph_a = phase_linearity_residual(freqs, np.rad2deg(np.angle(solo_a)), band)
    ph_b = phase_linearity_residual(freqs, np.rad2deg(np.angle(solo_b)), band)
    both_phase_ok = ph_a['trustworthy_for_timing'] and ph_b['trustworthy_for_timing']
    usable = pconf['usable_for_phase_decisions'] and both_phase_ok
    return {'band': band, 'prediction_confidence': pconf,
            'destructive_interference_in_band': cancelling,
            'phase_reliability_a': ph_a, 'phase_reliability_b': ph_b,
            'usable_for_crossover_decisions': usable}

# --------------------------------------------------------------------------
# L/R IMAGE-STABILITY REPORT -- Smaart practice: interchannel mismatch is more
# audible than absolute-curve error, because a center image (vocals, kick,
# anything panned center) is built from L and R summing coherently. Wherever
# the two sides diverge in level, the image pulls toward the louder side AT
# THAT FREQUENCY -- heard as smear/wander even when each channel individually
# looks close to target. perceptual_score()'s 'stereo' term already scores
# this as one scalar; this exposes WHERE and BY HOW MUCH so a fix can be
# targeted instead of guessed at. Read-only diagnostic -- see fit_peq's
# partner_target_db/partner_weight below for the matching bias itself.
def lr_match_report(freqs, left_db, right_db, band=(300.0, 6000.0), flag_db=1.5):
    """left_db/right_db: any two curves on the same freq grid (raw measured,
    or post-EQ-predicted dev+cascade) -- whichever comparison you want a
    verdict on. band: image-critical range to judge (vocals/timbre); default
    matches perceptual_score's stereo term. flag_db: per-ERB-band mismatch
    that counts as audible (~1.5 dB is a reasonable "you'd notice" floor).

    Returns per-region flags (extent, peak mismatch, louder side) plus an
    overall wrms mismatch score. Does not decide anything -- surfaces it."""
    freqs = np.asarray(freqs, dtype=float)
    diff = erb_smooth(freqs, np.asarray(left_db, dtype=float) - np.asarray(right_db, dtype=float))
    sel = (freqs >= band[0]) & (freqs <= band[1])
    flagged = sel & (np.abs(diff) >= flag_db)

    regions = []
    in_run = False
    start = 0
    for i in range(len(freqs)):
        if flagged[i] and not in_run:
            start, in_run = i, True
        if in_run and (not flagged[i] or i == len(freqs) - 1):
            end = i if flagged[i] else i - 1
            seg = slice(start, end + 1)
            j = start + int(np.argmax(np.abs(diff[seg])))
            regions.append({'f_lo': round(float(freqs[start]), 1),
                            'f_hi': round(float(freqs[end]), 1),
                            'peak_hz': round(float(freqs[j]), 1),
                            'peak_delta_db': round(float(diff[j]), 2),
                            'louder_side': 'left' if diff[j] > 0 else 'right'})
            in_run = False

    w = band_weight(freqs, band[0], band[1])
    overall_db = wrms(np.abs(diff)[sel], w[sel]) if np.any(sel) else 0.0
    return {'regions': regions, 'overall_mismatch_db': round(float(overall_db), 2),
            'stable': len(regions) == 0}

# --------------------------------------------------------------------------
# SPECIAL-FILTER XML WRITERS -- encodings VERIFIED by controlled export-diffs.
# COMPLETE T-code map (as of 2026-07-03 "Test .afpx" diff, which CORRECTED the
# earlier "T=20 = shelf" inference):
#   T=1  free slot          T=17 parametric EQ
#   T=15 LP xover           T=16 HP xover
#   T=3  LOW SHELF   (band 1 / dF=25 only;  G!=0 active)   [VERIFIED 2026-07-03]
#   T=4  HIGH SHELF  (band 30 / dF=20000 only; G!=0 active)[VERIFIED 2026-07-03]
#   T=19 1st-order ALL-PASS (G=0, Q written as 1 placeholder; MIDDLE slots OK)
#        [CONFIRMED 2026-07-03: PC-Tool screenshot, Band 20 middle slot,
#         "Q: N/A for 1st order", "1. Order" active]
#   T=20 2nd-order ALL-PASS (G=0, Q meaningful)              [VERIFIED 2026-07-02]
#        Q range CORRECTED 2026-07-11: earlier "0.5-2 hardware ceiling" claim was
#        WRONG -- PC-Tool screenshot shows Q=9 accepted and displayed (Band 14,
#        420 Hz, 2nd order). Not yet export-diff round-trip verified above Q=2,
#        but do NOT block or warn a user off high Q as "illegal" -- it isn't.
#        High Q is often the CORRECT choice for a narrow null: it confines the
#        phase rotation to the target frequency and avoids the collateral
#        cancellation a broad (low-Q) APF creates in neighbouring bands. The
#        real cost of high Q is GROUP DELAY / transient ringing, not legality --
#        see interaural_group_delay_ms() below and methodology.md's All-pass
#        cookbook.
# The I attribute (present on EVERY <Fil>) = the INVERT flag, 0/1 -- VERIFIED
# 2026-07-03 by export-diff: pressing 'invert' on the T=19 APF flipped exactly
# I="0" -> I="1" and nothing else in the whole file. (It was previously
# misread as an 'index'.) All writers take invert=True to set it.
# Notes: middle-slot APFs are real (T=19 seen at dF=2000) -> APFs do NOT compete
# with shelves for the end slots. Old tunes' parked T=20 bands were parked
# ALL-PASSES, not shelves (their odd Q>2 values = stale XML from prior PEQ use).
# Switching band 1/30 to a shelf CONSUMES whatever PEQ lived in that slot --
# relocate ("defrag") the squatter PEQ to a free middle slot FIRST.
def allpass_fil_str(F, Q, FN, dF='20000', invert=False):
    """2nd-order all-pass (T=20). G always "0" -- that's what makes it an APF.
    Middle slots allowed (verified via the T=19 sighting + AF docs), but default
    stays the end slot for consistency with the verified example.

    Q range: PC-Tool accepts at least up to 9 (screenshot-verified 2026-07-11,
    corrects the earlier wrong "0.5-2 hardware ceiling" claim). This writer
    does not cap Q -- only checks it's a sane positive number -- because a
    hard ceiling here would silently block a legitimate high-Q correction.
    The real tradeoff of high Q is group delay / ringing, which the CALLER
    should evaluate with group_delay_ms_from_H / interaural_group_delay_ms,
    not a magnitude/legality check on Q itself."""
    assert Q > 0.0, 'APF Q must be positive'
    return '<Fil G="0" FN="%s" F="%.2f" T="20" I="%s" dF="%s" Q="%s"/>' % (FN, F, '1' if invert else '0', dF, Q)

def allpass1_fil_str(F, FN, dF, invert=False):
    """1st-order all-pass (T=19, -90 deg at corner, no Q -- written as 1).
    CONFIRMED 1st-order (PC-Tool screenshot: Q shows "N/A for 1st order" with
    "1. Order" active on this exact band). Middle slots verified fine."""
    return '<Fil Q="1" G="0" F="%.2f" FN="%s" I="%s" T="19" dF="%s"/>' % (F, FN, '1' if invert else '0', dF)

def shelf_fil_str(kind, F, Q, G, FN, invert=False):
    """Low shelf (T=3, band 1/dF=25) or high shelf (T=4, band 30/dF=20000).
    VERIFIED encodings from the 2026-07-03 export: LS -2.25@4980.25 Q1 -> T=3;
    HS +0.25@5400 Q0.5 -> T=4. Q 0.1-2 IS the slope (no separate S param).
    G in 0.25 dB steps, within [-15,+6]."""
    assert kind in ('low', 'high')
    assert 0.1 <= Q <= 2.0, 'shelf Q must be 0.1-2 (AF spec)'
    assert -15.0 <= G <= 6.0, 'shelf gain out of Helix range'
    T, dF = ('3', '25') if kind == 'low' else ('4', '20000')
    return '<Fil Q="%s" G="%s" F="%.2f" FN="%s" I="%s" T="%s" dF="%s"/>' % (Q, G, F, FN, '1' if invert else '0', T, dF)

def fil_attrs(tag):
    import re as _re
    return dict(_re.findall(r'([A-Za-z]+)="([^"]*)"', tag))

def delays_semantically_equal(xml_a, xml_b):
    """PC-Tool round-trips REORDER attributes inside <T .../> tags (verified
    2026-07-03: PM= T= P= became T= P= PM=, same values). So for any file that
    passed through PC-Tool, compare delay tags as attr DICTS, not bytes. For
    our own Python writes the byte check is still fine (we never reorder)."""
    import re as _re
    ta = [fil_attrs(t) for t in _re.findall(r'<T [^>]*/>', xml_a)]
    tb = [fil_attrs(t) for t in _re.findall(r'<T [^>]*/>', xml_b)]
    return ta == tb

# --------------------------------------------------------------------------
# 4) HEADROOM REPORT (mandatory output on every tune — clipping guard)
def headroom_report(freqs, bands, xover_lo=None, xover_hi=None, fs=FS):
    """Given a channel's full PEQ set, report the worst-case positive gain the
    EQ cascade produces (that's what eats digital headroom / clips). Every tune
    must print this per channel. `xover_*` optionally bounds the summed-boost
    check to the driver's passband. Returns a dict.

    IMPORTANT -- `clip_risk` here sees ONLY the PEQ stage, so it is often a
    FALSE ALARM on a well-set-up tune. It does not know the channel's OUTPUT
    TRIM, which usually already offsets the boost. VERIFIED on a real file
    (2026-07-14): a mid channel flagged clip_risk=True for a +2.7 dB cascade
    peak while its output level sat at -2.75 dB, so net at the DAC was ~0 dB
    and nothing was actually clipping. **Before reporting a clip risk to the
    user, read the channel's actual output level (`afpx.read_output_levels`)
    and compare** -- report the NET figure, not the PEQ-only one. If a real
    net risk remains, `recommended_trim_db` is the number to apply, via
    `afpx.write_output_trim` (attenuation-only by construction) under the same
    confirm-then-verify rule as any other write."""
    g = cascade_db(freqs, bands, fs=fs)
    sel = np.ones_like(freqs, dtype=bool)
    if xover_lo is not None: sel &= freqs >= xover_lo
    if xover_hi is not None: sel &= freqs <= xover_hi
    peak_gain = float(np.max(g[sel])) if np.any(sel) else 0.0
    fpk = float(freqs[sel][np.argmax(g[sel])]) if np.any(sel) else 0.0
    largest_boost = max([G for _, _, G in bands], default=0.0)
    return {'peak_cascade_gain_db': round(peak_gain, 2),
            'peak_gain_freq': round(fpk, 0),
            'largest_single_boost_db': round(largest_boost, 2),
            'clip_risk': peak_gain > 0.0,
            'recommended_trim_db': round(-peak_gain, 2) if peak_gain > 0 else 0.0}

# ==========================================================================
# SELF-TESTS + REAL-DATA VALIDATION

def weighted_median(values, weights=None):
    values = np.asarray(values, dtype=float)
    if weights is None:
        return float(np.median(values))
    weights = np.asarray(weights, dtype=float)
    ok = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if not np.any(ok):
        return float(np.median(values[np.isfinite(values)]))
    values, weights = values[ok], weights[ok]
    order = np.argsort(values)
    values, weights = values[order], weights[order]
    cdf = np.cumsum(weights)
    return float(values[np.searchsorted(cdf, 0.5 * cdf[-1])])

def target_anchor_offset(freqs, measured_db, target_db, confidence=None,
                         anchor_bands=((300.0, 3000.0), (120.0, 1000.0), (1000.0, 6000.0)),
                         min_bins=12):
    """Wide, confidence-weighted median target anchor with fallbacks.

    Assumes SHAPE is level-independent -- anchor the overall level, then
    compare shape. That assumption breaks if the playback chain has a
    loudness-contour enhancement active (e.g. Windows "Loudness
    Equalization"): those reshape frequency response as a function of
    volume, so two captures at different levels aren't just level-shifted
    versions of each other anymore. Confirm no such enhancement is active
    before anchoring across measurements taken at different playback
    levels (see methodology.md's "Measurement method selection" section)."""
    freqs = np.asarray(freqs, dtype=float)
    dev = np.asarray(measured_db, dtype=float) - np.asarray(target_db, dtype=float)
    if confidence is None:
        confidence = np.ones_like(freqs)
    confidence = np.clip(np.asarray(confidence, dtype=float), 0.0, 1.0)
    for lo, hi in anchor_bands:
        sel = (freqs >= lo) & (freqs <= hi) & (confidence > 0.3) & np.isfinite(dev)
        if np.count_nonzero(sel) >= min_bins:
            return weighted_median(dev[sel], confidence[sel])
    sel = np.isfinite(dev)
    return weighted_median(dev[sel], confidence[sel])

# --------------------------------------------------------------------------
# ANCHOR SENSITIVITY -- target_anchor_offset picks ONE wide band and falls
# back if it's too sparse, but a single anchor choice can silently bake a
# wrong conclusion into a candidate: a real project misjudged a 100 Hz excess
# as +2.5 dB using a 300-1000 Hz anchor that itself contained a cancellation
# null and a second candidate excess -- seven more defensible anchors gave
# +1.3 to +1.6 dB, and the resulting filter recommendation changed (Q2/-2,
# which worsened whole-curve tracking, vs Q4/-1.5, which improved it). This
# runs several plausible anchor choices and reports the SPREAD, so that
# sensitivity to an arbitrary choice is visible before it drives a filter,
# instead of only ever seeing whichever one anchor happened to be used.
def validated_anchor_offset(freqs, measured_db, target_db, confidence=None):
    """Keep the mid-band reference unless independent LF/HF bands agree.

    A bounded correction fixes peak/over-cut contamination, without allowing
    shelves, missing passbands or an optimiser to freely move the reference.
    """
    f = np.asarray(freqs, float)
    dev = np.asarray(measured_db, float) - np.asarray(target_db, float)
    conf = np.ones_like(f) if confidence is None else np.asarray(confidence, float)
    anchor = target_anchor_offset(f, measured_db, target_db, confidence=conf)
    levels = []
    for lo, hi in ((100, 250), (4000, 10000)):
        sel = (conf > 0.3) & (f >= lo) & (f <= hi) & np.isfinite(dev)
        if np.count_nonzero(sel) < 24:
            return anchor
        values = dev[sel]
        if np.percentile(values, 90) - np.percentile(values, 10) > 1.5:
            return anchor
        levels.append(float(np.median(values)))
    reference = float(np.mean(levels))
    if abs(levels[0] - levels[1]) <= .75 and .5 < abs(anchor - reference) <= 3:
        return reference
    return anchor


def anchor_sensitivity_report(freqs, measured_db, target_db, candidate_band,
                              confidence=None, anchor_bands_list=None,
                              sensitive_range_db=1.0):
    """candidate_band: the region the resulting filter would target (e.g. the
    100 Hz feature) -- excluded from the default anchor choices so the
    candidate can't anchor against itself. Returns each anchor's resulting
    offset and candidate-band deviation, the range across all of them, and
    `anchor_sensitive` (True when that range exceeds `sensitive_range_db`,
    meaning the conclusion depends on which defensible anchor you picked --
    don't tune from a single-anchor number when this is True)."""
    freqs = np.asarray(freqs, dtype=float)
    measured_db = np.asarray(measured_db, dtype=float)
    target_db = np.asarray(target_db, dtype=float)
    if anchor_bands_list is None:
        candidates = [(300.0, 3000.0), (120.0, 1000.0), (1000.0, 6000.0),
                     (200.0, 4000.0), (400.0, 4000.0), (150.0, 2000.0)]
        anchor_bands_list = []
        for lo, hi in candidates:
            # skip/trim any default band that overlaps the candidate feature --
            # anchoring against the thing you're about to judge is circular
            if hi <= candidate_band[0] or lo >= candidate_band[1]:
                anchor_bands_list.append((lo, hi))
        if not anchor_bands_list:
            anchor_bands_list = candidates
    results = []
    for band in anchor_bands_list:
        offset = target_anchor_offset(freqs, measured_db, target_db,
                                      confidence=confidence, anchor_bands=(band,))
        dev = power_smooth_db(freqs, measured_db) - power_smooth_db(freqs, target_db) - offset
        sel = (freqs >= candidate_band[0]) & (freqs <= candidate_band[1])
        if not np.any(sel):
            continue
        w = audibility_weight(freqs[sel]) if confidence is None \
            else audibility_weight(freqs[sel]) * np.clip(confidence[sel], 0.0, 1.0)
        cand_dev = float(np.average(dev[sel], weights=w))
        results.append({'anchor_band': band, 'offset_db': round(offset, 2),
                        'candidate_dev_db': round(cand_dev, 2)})
    if not results:
        raise ValueError('no anchor band produced a result -- candidate_band or '
                         'anchor_bands_list leaves nothing usable')
    vals = [r['candidate_dev_db'] for r in results]
    lo_v, hi_v = min(vals), max(vals)
    return {'results': results, 'min_db': round(lo_v, 2), 'max_db': round(hi_v, 2),
            'range_db': round(hi_v - lo_v, 2),
            'sign_consistent': bool(all(v > 0 for v in vals) or all(v < 0 for v in vals)),
            'anchor_sensitive': bool((hi_v - lo_v) > sensitive_range_db)}

# --------------------------------------------------------------------------
# CAUSAL A/B DELTA -- the correct way to score "did this specific change do
# what I think", as opposed to "how close to target is this curve" (a
# different, unrelated question that target_anchor_offset answers). A causal
# A/B on the SAME physical/measurement chain doesn't need a target at all:
# mean(B) - mean(A) is the answer. The mistake this guards against is real:
# independently anchoring A and B to a target BEFORE differencing them can
# absorb part of a genuine common-mode change into each curve's own vertical
# offset and hide it -- see TEST for a worked case where a real -1.5 dB
# common-mode filter becomes invisible that way.
def causal_ab_delta(freqs, curve_a, curve_b, smooth=True):
    """curve_a/curve_b: the SAME measurement (System Sum, a solo, whatever) on
    the same grid, before and after one change. No target, no anchor -- use
    target_anchor_offset separately, on a DIFFERENT curve pair, for the
    unrelated question of tonal accuracy vs target."""
    d = np.asarray(curve_b, dtype=float) - np.asarray(curve_a, dtype=float)
    return erb_smooth(freqs, d) if smooth else d

# --------------------------------------------------------------------------
# MODEL-DISCRIMINATION GATE -- picking the mechanism/model with the lower
# residual is only meaningful if the two residuals differ by more than the
# measurement's own uncertainty. A real case (2026-08-10): "mids+subs"
# scored 0.46 dB rms and "mids-only" scored 0.30 dB against MMM solo data
# whose own low-frequency path variance was ~0.8-0.95 dB -- a gap far
# smaller than the noise floor of the data used to compute it. The lower
# number was reported as the answer ("mids-only fits better") and became the
# basis for a false implementation diagnosis. Both a fixed-mic re-test and a
# PC-Tool screenshot later showed the filter was on every intended path.
def models_discriminable(residual_a_db, residual_b_db, uncertainty_db,
                         margin=1.0):
    """Before preferring the model with the smaller residual, check the gap
    against the relevant measurement uncertainty for the SAME data used to
    compute both residuals (same band, same metric, same protocol -- see
    'Repeatability is not one number' in methodology.md). Returns
    'discriminable' only if |residual_a - residual_b| exceeds
    margin * uncertainty_db; otherwise 'not_discriminable', in which case
    neither model should be asserted over the other from this dataset."""
    gap = abs(float(residual_a_db) - float(residual_b_db))
    threshold = margin * float(uncertainty_db)
    discriminable = gap > threshold
    if discriminable:
        preferred = 'a' if residual_a_db < residual_b_db else 'b'
        verdict = 'discriminable'
        reason = ('gap %.2f dB exceeds %.2f x uncertainty (%.2f dB) -- model %s is '
                  'supported' % (gap, margin, uncertainty_db, preferred))
    else:
        preferred = None
        verdict = 'not_discriminable'
        reason = ('gap %.2f dB does not exceed %.2f x uncertainty (%.2f dB) -- these '
                  'models cannot be told apart from this dataset; do not assert either '
                  'one, and do not build further conclusions on the smaller residual'
                  % (gap, margin, uncertainty_db))
    return {'verdict': verdict, 'preferred_model': preferred, 'gap_db': round(gap, 3),
            'threshold_db': round(threshold, 3), 'reason': reason}

# --------------------------------------------------------------------------
# FORBIDDEN INFERENCE GUARD -- a fixed-position coherent-sum prediction must
# never override a Moving Mic Method (MMM) magnitude A/B result. MMM is the
# magnitude/tonal authority (see methodology.md's "Measurement method
# selection"); a fixed point is diagnostic-only for phase. The failure mode
# this exists for is specific and real: a delay/APF candidate whose predicted
# improvement sits close to a cycle-slip / period-ambiguity interval can look
# clearly beneficial at one coherent point and simply not survive spatial
# averaging.
def mmm_overrides_fixed_point(fixed_point_predicted_db, mmm_measured_db,
                              mmm_threshold_db=0.0):
    """If the fixed-point model predicts a magnitude GAIN but MMM does not
    confirm at least mmm_threshold_db of it, reject the tonal claim --
    regardless of how confident the fixed-point number looks. The phase-domain
    result (e.g. a delay finding) may still be valid for timing; only the
    TONAL claim is rejected here."""
    predicted_gain = fixed_point_predicted_db > 0
    mmm_confirms = mmm_measured_db > mmm_threshold_db
    if predicted_gain and not mmm_confirms:
        verdict, reason = 'reject_tonal_claim', (
            'fixed-point predicted %+.2f dB but MMM measured %+.2f dB -- MMM is the '
            'magnitude authority here; the phase-domain result may still be valid for '
            'timing, but do not claim a tonal benefit' % (fixed_point_predicted_db, mmm_measured_db))
    else:
        verdict, reason = 'accept_tonal_claim', 'MMM does not contradict the fixed-point prediction'
    return {'verdict': verdict, 'reason': reason,
            'fixed_point_predicted_db': round(float(fixed_point_predicted_db), 2),
            'mmm_measured_db': round(float(mmm_measured_db), 2)}

# --------------------------------------------------------------------------
# DUPLICATE TRACE DETECTION -- a re-exported or copy-pasted measurement file
# can end up counted as a second independent session, quietly inflating N and
# deflating the apparent spread of a "historical" feature. A real case: a
# final-state capture contained a trace byte-identical to one from an earlier
# A/B test.
def detect_duplicate_traces(traces, rtol=1e-9, atol=1e-6):
    """traces: {label: (freqs, values)}. Returns groups of labels whose
    (freqs, values) match within tolerance -- these are the SAME capture
    under different names/dates and must be counted once, not once per label,
    for any session-count/SD/repeatability calculation. Tight tolerance by
    design: this catches exact or floating-point-round-trip duplicates, not
    merely similar-looking measurements (two real, independent sessions of a
    stable feature are expected to differ by measurement noise)."""
    labels = list(traces.keys())
    used = set()
    groups = []
    for i, a in enumerate(labels):
        if a in used:
            continue
        fa, va = traces[a]
        fa, va = np.asarray(fa, dtype=float), np.asarray(va, dtype=float)
        grp = [a]
        for b in labels[i + 1:]:
            if b in used:
                continue
            fb, vb = traces[b]
            fb, vb = np.asarray(fb, dtype=float), np.asarray(vb, dtype=float)
            if (len(fa) == len(fb) and np.allclose(fa, fb, rtol=rtol, atol=atol)
                    and np.allclose(va, vb, rtol=rtol, atol=atol)):
                grp.append(b)
                used.add(b)
        if len(grp) > 1:
            groups.append(grp)
            used.add(a)
    return groups

# --------------------------------------------------------------------------
# STABLE-NEAR-ZERO vs UNRELIABLE -- |mean|/SD is a tempting trust gate and a
# real anti-pattern: a band with mean=+0.1 dB, SD=0.2 dB is VERY stable and
# nearly balanced (a strong, useful finding), but a |mean|/SD-style gate reads
# its small mean as low "signal" and can exclude it from scoring as
# "unreliable" -- exactly backwards. Repeatability (how much values scatter)
# and effect size (how far from zero the mean is) are different questions;
# answer them separately and never collapse them into one ratio.
def historical_repeatability(values, stable_sd_db=0.3, meaningful_db=0.5):
    """values: per-session measurements of the same quantity (e.g. R-L at one
    frequency across N independent sessions -- run detect_duplicate_traces
    first so a re-exported file isn't counted twice). Returns mean, SD (n-1),
    and one of three verdicts: 'stable_near_zero' (low SD, small mean -- a
    real, repeatable near-balance, not a weak result), 'stable_nonzero' (low
    SD, meaningful mean -- a real, repeatable effect), or 'unreliable' (high
    SD -- the actual reason to distrust a band; a small mean is never that
    reason on its own).

    The default stable_sd_db=0.3 is NOT a universal floor -- call this
    separately per metric/band/protocol and do not reuse one call's SD for a
    different quantity. A real case (2026-08-10): an SD of 0.17 dB from four
    cross-session System-Sum-vs-target captures was reused as the acceptance
    threshold for a same-sitting low-frequency absolute-level A/A repeat,
    which then measured 0.95 dB -- the two were different quantities (the
    historical run mixed level and shape variance; the same-sitting run
    isolated level alone). A small-N (here N=4) cross-session SD is a weak
    estimate of variance in general and should not be promoted to a
    same-sitting acceptance gate for a differently-scoped measurement without
    re-deriving it from same-session data first."""
    v = np.asarray(values, dtype=float)
    if len(v) < 2:
        raise ValueError('need >=2 independent sessions to assess repeatability')
    mean, sd = float(np.mean(v)), float(np.std(v, ddof=1))
    repeatable = sd <= stable_sd_db
    if repeatable and abs(mean) < meaningful_db:
        verdict = 'stable_near_zero'
    elif repeatable:
        verdict = 'stable_nonzero'
    else:
        verdict = 'unreliable'
    return {'mean_db': round(mean, 3), 'sd_db': round(sd, 3), 'n': len(v),
            'repeatable': bool(repeatable), 'verdict': verdict}

# --------------------------------------------------------------------------
# VOICING -- the single most audible tuning layer (overall tonal balance),
# expressed as the four knobs people actually voice by rather than as
# individual filters. voice_target() shapes the GOAL; the measurement-driven
# EQ engine (fit_peq) still does the correcting, so voicing composes cleanly
# with everything downstream -- you voice the target, then match to it.
# measure_tilt() is the diagnostic half: where the measured (or target) curve
# actually sits, in plain language, so you can decide which way to nudge.
def voice_target(freqs, base_target_db, tilt_db_per_oct=0.0,
                 bass_shelf_db=0.0, bass_shelf_hz=120.0,
                 presence_db=0.0, presence_hz=2200.0, presence_width_oct=0.8,
                 air_db=0.0, air_hz=6000.0, pivot_hz=1000.0, shelf_slope=1.4, fs=None):
    """Apply broad VOICING adjustments on top of a base target curve. Returns a
    new target array; feed it to fit_peq exactly like any other target. All
    knobs default to 0 (= base curve unchanged). This shapes the target only --
    it does NOT add filters directly; the EQ engine still corrects the
    measurement toward this voiced goal.

    Knobs (mapped to how listeners actually describe sound):
      tilt_db_per_oct : overall slope, pivoting at pivot_hz (~1 kHz, so the
                        midrange level is preserved). NEGATIVE = warmer (highs
                        quieter relative to mids). See measure_tilt for the
                        typical good-in-car range; a studio-flat (~0) target
                        tends to sound bright/thin in a cabin.
      bass_shelf_db   : low-shelf lift/cut below bass_shelf_hz. "More weight."
      presence_db     : gentle broad bell at presence_hz (~2.2 kHz), width in
                        octaves. "More forward" (+) / "more laid back" (-).
      air_db          : high-shelf above air_hz (~6 kHz). "More air" / tame top.
    """
    f = np.asarray(freqs, float)
    out = np.asarray(base_target_db, float).copy()
    out = out + tilt_db_per_oct * np.log2(f / pivot_hz)
    if fs is not None:
        if not np.isfinite(fs) or fs <= 2*np.max(f):
            raise ValueError('invalid voicing sample rate')
        return (out + low_shelf_db(f, bass_shelf_hz, .7, bass_shelf_db, fs)
                + peaking_db(f, presence_hz, .7, presence_db, fs)
                + high_shelf_db(f, air_hz, .7, air_db, fs))
    # No hardware rate supplied. Shape an abstract target only.
    if bass_shelf_db:
        out = out + bass_shelf_db * 0.5 * (1.0 - np.tanh(np.log2(f / bass_shelf_hz) * shelf_slope))
    if air_db:
        out = out + air_db * 0.5 * (1.0 + np.tanh(np.log2(f / air_hz) * shelf_slope))
    if presence_db:
        out = out + presence_db * np.exp(-0.5 * (np.log2(f / presence_hz) / presence_width_oct) ** 2)
    return out


def measure_tilt(freqs, spl_db, band=(120.0, 10000.0), good_lo=-1.0, good_hi=-0.8):
    """Fit the broadband tonal TILT (dB/octave) of a curve -- the macro voicing
    metric. Heavily smooths first (so resonances don't skew the slope), then
    does an audibility-weighted linear fit of level vs log2(freq) over `band`.

    Returns the slope plus a plain-language read against the typical good-in-car
    range. Rule-of-thumb consensus (NOT gospel -- bounds are tunable): a car
    wants roughly -0.8..-1.0 dB/oct of downward tilt, more than a studio,
    because near-field reflections and an off-axis seat otherwise leave it
    sounding bright and thin. Use this on the measured System Sum to see where
    you are, and on a candidate voiced target to see where you're aiming."""
    f = np.asarray(freqs, float)
    y = power_smooth_db(f, np.asarray(spl_db, float))
    sel = (f >= band[0]) & (f <= band[1])
    if np.count_nonzero(sel) < 4:
        raise ValueError('band does not overlap enough of the axis')
    x = np.log2(f[sel])
    w = audibility_weight(f[sel])
    W = np.sum(w)
    xm, ym = np.sum(w * x) / W, np.sum(w * y[sel]) / W
    var = np.sum(w * (x - xm) ** 2)
    slope = float(np.sum(w * (x - xm) * (y[sel] - ym)) / var) if var > 1e-12 else 0.0
    if slope > good_hi:
        read = 'brighter/thinner than typical in-car -- consider MORE downward tilt (more negative)'
    elif slope < good_lo:
        read = 'darker/duller than typical in-car -- consider LESS downward tilt'
    else:
        read = 'within the typical good in-car tilt range'
    return {'tilt_db_per_oct': round(slope, 2),
            'good_incar_range': (good_lo, good_hi), 'read': read}

def allpass_H(freqs, f0, Q=0.7, order=2, fs=FS):
    """Digital all-pass response used by Helix-style filters.
    order=2 is the verified AFPX-writeable APF. order=1 is kept for modelling
    and live experiments, but do not write it unless the target hardware export
    has been verified."""
    w0 = 2 * np.pi * f0 / fs
    w = 2 * np.pi * freqs / fs
    z1 = np.exp(-1j * w)
    if order == 1:
        t = np.tan(w0 / 2.0)
        a = (t - 1.0) / (t + 1.0)
        return (a + z1) / (1.0 + a * z1)
    if order != 2:
        raise ValueError('order must be 1 or 2')
    al = np.sin(w0) / (2.0 * Q)
    b0, b1, b2 = 1.0 - al, -2.0 * np.cos(w0), 1.0 + al
    a0, a1, a2 = 1.0 + al, -2.0 * np.cos(w0), 1.0 - al
    z2 = np.exp(-2j * w)
    return (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)

def allpass_H_inv(freqs, f0, Q=0.7, order=2, fs=FS):
    """PC-Tool's Allpass 'invert' button, simulated: multiplying an all-pass by
    -1 is still an all-pass (|H|=1) but with 180 deg added at ALL frequencies.
    Mathematically identical to (channel polarity flip) + (normal APF) -- just
    applied inside the EQ block, so the TA/polarity page stays untouched.
    USE WHEN: live-dialing an APF and the trough DEEPENS for every F/Q you try
    -- the rotation direction is wrong; invert flips the branch relationship.
    XML encoding VERIFIED 2026-07-03: the I attribute (I="1" = inverted) --
    the export-diff showed exactly I 0->1 and nothing else."""
    return -allpass_H(freqs, f0, Q, order, fs)

def group_delay_ms_from_H(freqs, H):
    ph = np.unwrap(np.angle(H))
    w = 2 * np.pi * freqs
    return -np.gradient(ph, w) * 1000.0

def interaural_group_delay_ms(freqs, H_left=None, H_right=None):
    """The imaging-risk metric for a proposed L/R APF pair -- added 2026-07-11
    after a real split-side candidate (APF on FL AND a different APF on FR)
    turned out to have a LARGER interaural group-delay spike (~17 ms) than a
    single APF on one side alone (~7 ms), despite each individual filter
    looking gentler in isolation. Per-filter group_delay_ms_from_H does not
    catch this -- it only sees one branch at a time. Pass None for a branch
    with no added filter (treated as flat/unity). Returns the L-R DIFFERENCE
    in group delay vs frequency (ms); its peak magnitude near the correction
    frequency/frequencies is what predicts image smearing risk -- compare
    candidates on THIS number, not on individual filter Q. A split-side
    (one APF per side) is not automatically gentler than stacking multiple
    APFs on one side -- check both shapes with this function before assuming."""
    HL = H_left if H_left is not None else np.ones_like(freqs, dtype=complex)
    HR = H_right if H_right is not None else np.ones_like(freqs, dtype=complex)
    ph_L = np.unwrap(np.angle(HL))
    ph_R = np.unwrap(np.angle(HR))
    w = 2 * np.pi * freqs
    gd_L = -np.gradient(ph_L, w) * 1000.0
    gd_R = -np.gradient(ph_R, w) * 1000.0
    return gd_L - gd_R

def optimize_allpass(freqs, driver_a, driver_b, search_band, apply_to='A',
                     order=2, f_steps=96, q_steps=24, q_lim=(0.5, 8.0),
                     damage_band=(60.0, 16000.0), damage_free_db=0.5,
                     damage_penalty=1.0, gd_penalty=0.0, max_gd_ms=2.0):
    """Grid-search a 2nd-order APF for a driver-pair sum.

    Inputs are complex solo-driver responses with shared time zero. The score is
    the weighted gap from the coherent-sum ceiling inside `search_band`, plus a
    penalty for making other audible regions worse than the no-APF sum.

    q_lim defaults to (0.5, 8.0) -- widened 2026-07-11, high Q is legal (see
    helix_hardware.md) and often the right answer for a narrow null.

    This searches ONE branch (mid<->tweeter or sub<->mid) in isolation. If you
    are choosing a filter for the LEFT side and a separate filter for the RIGHT
    side of the same crossover (a "split" configuration, different F/Q per
    side), running this twice independently does NOT tell you the imaging cost
    of the combined result -- the L-R difference is a property of the pair, not
    of either filter alone. After picking candidates for both sides, run
    `interaural_group_delay_ms(freqs, H_left, H_right)` on the actual combined
    pair before treating it as safe; a split configuration is not automatically
    gentler than concentrating correction on one side (see methodology.md).

    This is a candidate finder, not a blind finalizer: verify the chosen APF by
    re-measuring the acoustic sum after loading it.
    """
    sel = (freqs >= search_band[0]) & (freqs <= search_band[1])
    dmg_sel = (freqs >= damage_band[0]) & (freqs <= damage_band[1])
    if not np.any(sel):
        raise ValueError('search_band does not overlap the frequency axis')

    sum0 = 20 * np.log10(np.abs(driver_a + driver_b) + 1e-12)
    coherent = 20 * np.log10(np.abs(driver_a) + np.abs(driver_b) + 1e-12)

    def wrms(y, m):
        w = audibility_weight(freqs[m])
        den = np.sum(w ** 2)
        return float(np.sqrt(np.sum((y[m] * w) ** 2) / den)) if den > 1e-12 else float('inf')

    base_gap = np.maximum(coherent - sum0, 0.0)
    base_score = wrms(base_gap, sel)
    f_grid = np.geomspace(search_band[0], search_band[1], f_steps)
    q_grid = np.linspace(q_lim[0], q_lim[1], q_steps)

    best = None
    for F in f_grid:
        for Q in q_grid:
            H = allpass_H(freqs, F, Q, order=order)
            if apply_to.upper() == 'A':
                sdb = 20 * np.log10(np.abs(driver_a * H + driver_b) + 1e-12)
            elif apply_to.upper() == 'B':
                sdb = 20 * np.log10(np.abs(driver_a + driver_b * H) + 1e-12)
            else:
                raise ValueError("apply_to must be 'A' or 'B'")
            gap = np.maximum(coherent - sdb, 0.0)
            damage = np.maximum(sum0 - sdb - damage_free_db, 0.0)
            gd = group_delay_ms_from_H(freqs, H)
            gd_excess = max(0.0, float(np.max(gd[sel])) - max_gd_ms)
            score = wrms(gap, sel) + damage_penalty * wrms(damage, dmg_sel) + gd_penalty * gd_excess
            if best is None or score < best['selection_score_after']:
                iF = int(np.argmin(np.abs(freqs - F)))
                best = {'F': round(float(F), 1),
                        'Q': round(float(Q), 2),
                        'order': int(order),
                        'apply_to': apply_to.upper(),
                        'score_before': round(base_score, 3),
                        'selection_score_after': round(float(score), 3),
                        'gap_score_after': round(wrms(gap, sel), 3),
                        'lift_at_F_db': round(float(sdb[iF] - sum0[iF]), 2),
                        'worst_damage_db': round(float(np.max(np.maximum(sum0[dmg_sel] - sdb[dmg_sel], 0.0))), 2),
                        'max_apf_gd_ms_in_band': round(float(np.max(gd[sel])), 3)}

    best['improvement_pct'] = round(100.0 * (base_score - best['gap_score_after']) / max(base_score, 1e-9), 1)
    return best

def loudness_weight(freqs):
    """Car-tuning priority weight.

    Keeps the old broad sensitivity idea but adds explicit upper-mid risk:
    presence errors around 2-5 kHz are costly, LF broad errors still matter,
    and the top octave gets less authority because off-axis/seat variance is
    usually high in cars.
    """
    freqs = np.asarray(freqs, dtype=float)
    w = audibility_weight(freqs)
    presence = np.exp(-0.5 * (np.log2(freqs / 3200.0) / 0.65) ** 2)
    midbass = 0.25 * np.exp(-0.5 * (np.log2(freqs / 120.0) / 0.9) ** 2)
    w = w * (1.0 + 0.45 * presence + midbass)
    w[freqs > 12000.0] *= 0.75
    return np.clip(w, 0.25, 1.8)

def band_weight(freqs, lo, hi, floor=0.0, edge_oct=0.5):
    """Soft rectangular band weight with octave-tapered edges."""
    freqs = np.asarray(freqs, dtype=float)
    w = np.ones_like(freqs)
    below = freqs < lo
    above = freqs > hi
    w[below] = np.clip(1.0 - np.log2(lo / freqs[below]) / edge_oct, floor, 1.0)
    w[above] = np.clip(1.0 - np.log2(freqs[above] / hi) / edge_oct, floor, 1.0)
    return np.clip(w, floor, 1.0)

def wrms(values, weights=None):
    values = np.asarray(values, dtype=float)
    if weights is None:
        weights = np.ones_like(values)
    weights = np.asarray(weights, dtype=float)
    ok = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if not np.any(ok):
        return float('inf')
    den = np.sum(weights[ok] ** 2)
    return float(np.sqrt(np.sum((values[ok] * weights[ok]) ** 2) / den))

def local_peak_q_proxy(freqs, local_db, min_prom_db=0.5):
    """Approximate how narrow/prominent positive local excess is.

    Estimate Q from half-prominence width for weighting, without treating
    single-point combs as high-priority driver resonances.
    """
    freqs = np.asarray(freqs, dtype=float)
    local_db = np.asarray(local_db, dtype=float)
    q = np.ones_like(local_db)
    pos = np.maximum(local_db, 0.0)
    n = len(freqs)
    peaks = np.flatnonzero((pos[1:-1] >= min_prom_db) &
                           (pos[1:-1] > pos[:-2]) & (pos[1:-1] >= pos[2:])) + 1
    x = np.log2(freqs)
    for i in peaks:
        half = pos[i] * .5
        l = r = i
        while l > 0 and pos[l] > half:
            l -= 1
        while r < n-1 and pos[r] > half:
            r += 1
        if pos[l] > half or pos[r] > half:
            continue  # truncated, no reliable width
        left = np.interp(half, pos[l:l+2], x[l:l+2])
        right = np.interp(half, pos[r-1:r+1][::-1], x[r-1:r+1][::-1])
        # Weight a physical width, never just the highest sample.
        width = max(right-left, 1/24)
        # Q = centre / bandwidth, with fractional edge coverage.
        j = np.arange(l, r+1)
        lo = (x[j]+x[np.maximum(j-1, 0)])/2
        hi = (x[j]+x[np.minimum(j+1, n-1)])/2
        overlap = np.maximum(0., np.minimum(hi, right)-np.maximum(lo, left))
        factor = 1 / (2**(width/2) - 2**(-width/2))
        q[j] = np.maximum(q[j], 1 + (factor-1)*overlap/(hi-lo))
    return q


def perceptual_score(freqs, dev_db, left_db=None, right_db=None, band=(60.0, 16000.0),
                     mask=None, conf=None):
    """Composite score for car-audio tuning decisions.

    It keeps broad tonal error, but separately scores upper-mid and treble peaks
    and L/R mismatch in the image-critical band. Dips cost less than peaks so
    the app remains biased against filling nulls.
    """
    freqs = np.asarray(freqs, dtype=float)
    dev_db = np.asarray(dev_db, dtype=float)
    sel = (freqs >= band[0]) & (freqs <= band[1])
    if mask is not None:
        sel &= np.asarray(mask, dtype=bool)
    if not np.any(sel):
        return {'total': float('inf'), 'tonal': float('inf'),
                'resonance': float('inf'), 'stereo': 0.0}
    c = np.ones_like(freqs, dtype=float) if conf is None else np.clip(np.asarray(conf, dtype=float), 0.0, 1.0)
    sm = masked_erb_smooth(freqs, dev_db, sel)
    W = loudness_weight(freqs) * c
    peak_term = np.maximum(sm, 0.0)
    dip_term = 0.6 * np.maximum(-sm, 0.0)
    # A target residual contains no information about programme masking.
    tonal = wrms((peak_term + dip_term)[sel], W[sel])

    local = np.zeros_like(dev_db)
    q_proxy = np.ones_like(local)
    for run in _runs(sel):
        x, y = freqs[run], dev_db[run]
        # Compare the resolved response to a two-octave background.
        # Limit the positive term to real excess so a hole cannot create peaks.
        fine = _box_smooth(x, y, 2**(1/12))
        # Require both flanks. A single deep trough next to a flat
        # shoulder must not turn that shoulder into a resonance.
        lo = np.searchsorted(x, x/2)
        hi = np.searchsorted(x, x*2, side='right')
        i = np.arange(len(x))
        sums = np.r_[0., np.cumsum(fine)]
        left = (sums[i+1]-sums[lo])/(i+1-lo)
        right = (sums[hi]-sums[i])/(hi-i)
        local[run] = np.minimum(fine, fine - np.maximum(left, right))
        q_proxy[run] = local_peak_q_proxy(freqs[run], local[run])
    resonance_weight = band_weight(freqs, 1500.0, 9500.0, floor=0.05) * c
    # Heuristic attenuation of ~3 dB per doubling above Q4.
    resonance_term = np.maximum(local, 0.0) * np.sqrt(np.minimum(1., 4./q_proxy))
    resonance = wrms(resonance_term[sel], resonance_weight[sel])

    stereo = 0.0
    if left_db is not None and right_db is not None:
        lr = masked_erb_smooth(freqs, np.asarray(left_db, dtype=float) - np.asarray(right_db, dtype=float), sel)
        stereo_weight = band_weight(freqs, 700.0, 5000.0, floor=0.0) * c
        stereo = wrms(np.abs(lr[sel]), stereo_weight[sel])

    total = tonal + 1.2 * resonance + 0.8 * stereo
    return {'total': round(float(total), 4),
            'tonal': round(float(tonal), 4),
            'resonance': round(float(resonance), 4),
            'stereo': round(float(stereo), 4)}

def octave_smooth_log(freqs, y, oct_frac):
    """Fractional-octave boxcar smoothing on a log-spaced axis.

    EDGE-EXTENDED, not zero-padded. `np.convolve(..., 'same')` treats everything
    outside the array as zero, which is harmless on a zero-mean curve (a
    deviation) and destructive on an absolute one: a flat 80 dB trace came back
    reading 40 dB at its first bin, purely from averaging in samples that do not
    exist. That silently understated the ends of any absolute magnitude curve
    passed through here -- the trust-band derivation and the bandwidth check
    both do exactly that. Repeating the end value instead is the standard
    treatment and is correct in both cases."""
    y = np.asarray(y, dtype=float)
    dlog = _uniform_log_step(freqs) or np.log(LOGSTEP)
    w = max(1, int(round(np.log(2 ** oct_frac) / dlog)))
    if w <= 1:
        return y.copy()
    pad = w // 2
    return np.convolve(np.pad(y, pad, mode='edge'),
                       np.ones(w) / w, mode='same')[pad:pad + len(y)]


# --------------------------------------------------------------------------
# ROBUST DELAY ESTIMATE (generalized cross-correlation) -- added to make TA
# usable even when per-frequency phase confidence is shaky (the exact failure
# mode a USB-mic timing-chirp capture can produce: clock drift corrupts phase
# unevenly across frequency). A coherent-sum grid search is sensitive to
# whichever bins happen to be weighted heavily; cross-correlation instead asks
# "where does the BULK of the two spectra's energy line up in time" -- a
# single global operation less swayed by a few bad bins. It does NOT fix
# already-corrupted phase data (garbage in, garbage out, same as any method
# using the same input) -- what it buys is a SECOND, differently-computed
# estimate to cross-check the grid search against; large disagreement between
# the two is itself a useful "don't trust this" signal, in the same spirit as
# the coherence-gating discussed in methodology.md.
def estimate_delay_xcorr(freqs, driver_a, driver_b, band, max_delay_ms=5.0, n_uniform=8192):
    """Sign convention MATCHES polarity_delay_search's delay_ms_B (verified by
    round-trip test): the returned delay is the correction to apply to
    driver_b (via B*exp(-1j*2*pi*f*d_ms/1000)) to align it with driver_a.

    Method: resample the complex spectra onto a UNIFORM linear frequency grid
    (freqs is normally log-spaced -- IFFT needs linear spacing or the lag axis
    is meaningless), interpolating real/imaginary parts separately (not
    magnitude/phase, which risks unwrap artifacts at interpolation
    boundaries), then IFFT the windowed cross-spectrum to get correlation vs.
    lag and take the peak within +/-max_delay_ms.

    Returns delay_ms and a confidence ratio (peak height / median sidelobe
    height -- large means a sharp, trustworthy peak; near 1 means no real
    peak, don't trust this estimate)."""
    lo, hi = band
    if not (freqs[0] <= lo and hi <= freqs[-1]):
        raise ValueError('band must be within the measured frequency range')
    f_lin = np.linspace(lo, hi, n_uniform)
    Ar = np.interp(f_lin, freqs, driver_a.real); Ai = np.interp(f_lin, freqs, driver_a.imag)
    Br = np.interp(f_lin, freqs, driver_b.real); Bi = np.interp(f_lin, freqs, driver_b.imag)
    Au, Bu = Ar + 1j * Ai, Br + 1j * Bi
    win = np.hanning(n_uniform)
    cross = (Au * np.conj(Bu)) * win
    n_fft = 4 * n_uniform
    corr = np.fft.fftshift(np.fft.ifft(cross, n=n_fft))
    df = f_lin[1] - f_lin[0]
    fs_equiv = df * n_fft
    lags_ms = (np.arange(n_fft) - n_fft // 2) / fs_equiv * 1000.0
    sel = np.abs(lags_ms) <= max_delay_ms
    if not np.any(sel):
        raise ValueError('max_delay_ms is smaller than the lag-axis resolution -- increase n_uniform')
    mag = np.abs(corr)
    i0 = int(np.argmax(mag[sel]))
    peak_lag = float(lags_ms[sel][i0])
    peak_val = float(mag[sel][i0])
    sidelobe = float(np.median(mag[sel]))
    confidence = peak_val / (sidelobe + 1e-12)
    return {'delay_ms': round(peak_lag, 3), 'confidence_ratio': round(confidence, 1),
            'reliable': bool(confidence > 10.0)}


# --------------------------------------------------------------------------
# 3d) POLARITY/DELAY SEARCH -- added 2026-07-03. Completes the doctrine ladder in
# code: polarity -> delay come BEFORE any APF (we had optimize_allpass but not
# the cheaper rungs below it, which was inconsistent). Same inputs (complex solo
# captures w/ shared time-zero) and the same gap-to-coherent-ceiling score as
# optimize_allpass, so results are directly comparable. Run THIS first; only if
# `residual_needs_apf` is True has an APF earned consideration.
def polarity_delay_search(freqs, driver_a, driver_b, band, max_delay_ms=1.5,
                          steps=121, damage_band=(60.0, 16000.0), damage_free_db=0.5,
                          cross_check=True):
    """Search polarity (binary, on B) x local delay (on B, +ve = B later) for the
    best summed response in `band`. Candidate finder, not a finalizer: apply the
    winning polarity/delay via PC-Tool or afpx.write_delay_samples (verified,
    user-confirmed writes only -- see helix_hardware.md), then re-measure the
    together trace to confirm.
    SIGN NOTE: delay_ms_B < 0 means B must arrive EARLIER, which hardware can't
    do -- apply +|delay| to the OTHER branch instead (keep its pair's internal
    offsets intact), exactly like the doc's negative-delay TA rule.

    ⚠️ NARROW `damage_band` WHEN driver_a/driver_b ISN'T FULL-RANGE ON BOTH SIDES
    (a sub vs. a mid/full-range channel, in particular) -- the default
    (60, 16000) Hz assumes both inputs plausibly have real signal across most
    of that span. A driver low-passed well below the top of that range (a
    sub) is measurement noise, not signal, for most of it -- and CONFIRMED
    on two independent real sessions (2026-08-08), that noise floor can sit
    within a few dB of the *other* driver's own level at those frequencies
    (e.g. a directly-measured sub read +4 to +10 dB "louder" than the mids at
    6-12 kHz -- pure noise floor, the sub has no real output there). The
    `damage` term scores ANY change to driver_b against the ORIGINAL sum
    across the whole damage_band, so shifting delay rotates that noise's
    phase arbitrarily and reads as broadband "damage" dozens of dB in excess
    of any real in-band gain -- which silently locks `delay_ms_B` at 0.000 /
    `improvement_pct` at 0.0%, even when a real, small, correctly-signed gain
    exists in `band`. Confirmed on real data: default `damage_band` reported
    "nothing to gain" on a sub/mid pair (score_after == score_before exactly)
    on BOTH a directly-measured sub and an independently-recovered one (see
    the N=L+R/V=L-R decomposition note below); narrowing `damage_band` to the
    sub's real electrical passband (20-200 Hz here) on the SAME two datasets
    converged on delay_ms_B = +0.6 ms and +0.438 ms respectively (28% and 28%
    improvement) -- close agreement, and the number that actually held up
    under a real A/B measurement afterward. **Match `damage_band` to the
    frequency span where BOTH inputs genuinely have signal, not the default,
    whenever either one is a low-passed or otherwise band-limited driver** --
    otherwise a real small win can read as "already optimal."

    cross_check=True (default) also runs estimate_delay_xcorr as an
    independent second opinion and reports agreement -- large disagreement
    between the grid search and the cross-correlation estimate means the
    phase data likely isn't trustworthy enough to act on, even if the grid
    search itself looks confident."""
    sel = (freqs >= band[0]) & (freqs <= band[1])
    dmg = (freqs >= damage_band[0]) & (freqs <= damage_band[1])
    if not np.any(sel):
        raise ValueError('band does not overlap the frequency axis')
    coh = 20 * np.log10(np.abs(driver_a) + np.abs(driver_b) + 1e-12)
    sum0 = 20 * np.log10(np.abs(driver_a + driver_b) + 1e-12)

    def wr(y, m):
        w = audibility_weight(freqs[m])
        den = np.sum(w ** 2)
        return float(np.sqrt(np.sum((y[m] * w) ** 2) / den)) if den > 1e-12 else float('inf')

    # NOTE (2026-07-03): the R&D brief proposed a gain-trim rung below polarity.
    # REJECTED after a failing self-test proved it ill-posed here: this score is
    # gap-to-coherent-ceiling with the ceiling fixed from the INPUT solos, so a
    # level change on B can push the sum past the ceiling and game the metric.
    # Level mismatch is diagnosed by tune_scorecard's balance metrics instead.
    base = wr(np.maximum(coh - sum0, 0.0), sel)
    best = None
    for pol in (False, True):
        s = -1.0 if pol else 1.0
        for d_ms in np.linspace(-max_delay_ms, max_delay_ms, steps):
            B2 = s * driver_b * np.exp(-1j * 2 * np.pi * freqs * d_ms / 1000.0)
            sdb = 20 * np.log10(np.abs(driver_a + B2) + 1e-12)
            gap = np.maximum(coh - sdb, 0.0)
            damage = np.maximum(sum0 - sdb - damage_free_db, 0.0)
            score = wr(gap, sel) + wr(damage, dmg)
            if best is None or score < best['score_after']:
                best = {'polarity_flip_B': pol, 'delay_ms_B': round(float(d_ms), 3),
                        'score_before': round(base, 3), 'score_after': round(score, 3)}
    best['improvement_pct'] = round(100.0 * (base - best['score_after']) / max(base, 1e-9), 1)
    # if polarity+delay left >25% of the original gap, an APF search is justified next
    best['residual_needs_apf'] = bool(best['score_after'] > 0.25 * base)
    if cross_check:
        try:
            xc = estimate_delay_xcorr(freqs, driver_a, driver_b, band, max_delay_ms=max_delay_ms)
            best['xcorr_delay_ms'] = xc['delay_ms']
            best['xcorr_confidence_ratio'] = xc['confidence_ratio']
            agree_ms = abs(best['delay_ms_B'] - xc['delay_ms'])
            best['xcorr_agreement_ms'] = round(agree_ms, 3)
            best['xcorr_agrees'] = bool(xc['reliable'] and agree_ms <= 0.15)
        except ValueError:
            best['xcorr_delay_ms'] = None
            best['xcorr_agrees'] = None
    return best


def overlap_weighted_delay_gain(freqs, driver_a, driver_b, band, delay_ms):
    """Coherent-summation gain (dB) of delaying driver_b by delay_ms, relative
    to no delay, averaged over `band` and weighted by min(|a|,|b|)**2 at each
    frequency -- i.e. weighted toward frequencies where BOTH drivers actually
    contribute, not frequencies where one of them dominates and the other is
    negligible (which dilutes a real gain toward zero if averaged unweighted).
    Positive = the delayed sum is closer to the incoherent power-sum ceiling
    than the undelayed sum; this is the metric, not `polarity_delay_search`'s
    gap-to-ceiling-plus-damage-band score -- see `delay_sweep` below for why
    that distinction found a real gain the other one missed."""
    m = (np.asarray(freqs) >= band[0]) & (np.asarray(freqs) <= band[1])
    b_delayed = driver_b * np.exp(-1j * 2 * np.pi * freqs * delay_ms / 1000.0)
    a, b = driver_a[m], b_delayed[m]
    tot = 20 * np.log10(np.abs(a + b) + 1e-30)
    pw = 10 * np.log10(np.abs(a) ** 2 + np.abs(b) ** 2 + 1e-30)
    w = np.minimum(np.abs(driver_a[m]), np.abs(b_delayed[m])) ** 2
    w = w / (w.sum() + 1e-30)
    return float(np.sum((tot - pw) * w))


def delay_sweep(freqs, driver_a, driver_b, band, max_delay_ms=1.5, steps=241,
                datasets=None, ambiguity_gain_frac=0.7):
    """Find the delay on driver_b that maximizes `overlap_weighted_delay_gain`
    over `band`. Complements (does NOT replace) `polarity_delay_search`: that
    function's `damage_band` safety net is essential for a genuine full-range
    comparison (mid vs. tweeter) but can silently hide a real gain when one
    driver is band-limited (a sub) -- its "safety" region includes frequencies
    where the band-limited driver is pure measurement noise, and any delay
    change scrambles that noise's phase, reading as broadband "damage" that
    swamps a real small in-band gain. This function has no cross-band term at
    all; it only ever scores inside `band`, so it can't be fooled that way.

    HOW THIS WAS ACTUALLY FOUND (2026-08-08, credit where due): on a real
    project, `polarity_delay_search` reported "0.000 ms, 0.0% improvement" on
    a sub/mids pair and that was taken at face value -- "already optimal."
    An independent second opinion (a different AI, working from the same
    measurement data but computing its own direct delay sweep with exactly
    this overlap-weighting, checked for a maximin-robust optimum across TWO
    separately-captured sessions) proposed a specific non-zero delay instead,
    with the reasoning explicitly laid out. Reproducing that computation
    confirmed a real, small (0.1-0.7 dB depending on band), reproducible gain
    that the default tool's scoring had missed -- and it went on to be
    confirmed by an actual A/B measurement in the car. This function exists
    so that computation is a one-line call next time, not something that
    needs a second opinion to surface: **when `polarity_delay_search` reports
    a suspiciously flat 0.0% on a driver pair where one side is band-limited,
    run this too before concluding there's nothing there.**

    `datasets`: optional list of extra (freqs, driver_a, driver_b) tuples from
    OTHER independent sessions/captures of the same driver pair. If given, the
    returned `best_delay_ms` is chosen by MAXIMIN across this dataset plus all
    of them (the delay whose WORST-case gain across every dataset is highest)
    -- a delay that only helps one session isn't a real finding. This is the
    "conservative maximin value" reasoning from the real case above, made
    explicit and reusable.

    `ambiguity_gain_frac`: a delay sweep on a narrow-band driver can have
    multiple near-equal local maxima spaced ~1/(band centre frequency) apart
    -- the same cycle-ambiguity signature documented for REW's IR-delay
    estimator (see methodology.md). If another local maximum within
    `ambiguity_gain_frac` of the best gain sits more than half a cycle away
    from it, `ambiguous=True` is returned: trust that SOME improvement exists,
    but do not trust the specific sign/magnitude of `best_delay_ms` without a
    real A/B measurement to disambiguate.

    Returns: {'best_delay_ms', 'best_gain_db', 'ambiguous', 'maximin_gain_db',
    'gain_at_zero_db', 'local_maxima': [(delay_ms, gain_db), ...] sorted best
    first}."""
    grid = np.linspace(-max_delay_ms, max_delay_ms, steps)
    all_sets = [(freqs, driver_a, driver_b)] + list(datasets or [])

    def curve(f, a, b):
        return np.array([overlap_weighted_delay_gain(f, a, b, band, d) for d in grid])

    curves = [curve(f, a, b) for f, a, b in all_sets]
    primary = curves[0]

    loc = [(grid[i], primary[i]) for i in range(1, len(grid) - 1)
           if primary[i] > primary[i - 1] and primary[i] > primary[i + 1]]
    loc.sort(key=lambda t: -t[1])
    if not loc:
        loc = [(float(grid[int(np.argmax(primary))]), float(primary.max()))]

    best_delay, best_gain = loc[0]
    band_centre = (band[0] * band[1]) ** 0.5
    half_cycle_ms = 0.5 / band_centre * 1000.0
    ambiguous = any(
        abs(d - best_delay) > half_cycle_ms and g >= ambiguity_gain_frac * best_gain
        for d, g in loc[1:]
    )

    if len(all_sets) > 1:
        stacked = np.vstack(curves)
        worst_case = stacked.min(axis=0)
        j = int(np.argmax(worst_case))
        maximin_delay = float(grid[j])
        maximin_gain = float(worst_case[j])
    else:
        maximin_delay, maximin_gain = best_delay, best_gain

    gain_at_zero = float(primary[int(np.argmin(np.abs(grid)))])
    maximin_at_zero = float(np.vstack(curves).min(axis=0)[int(np.argmin(np.abs(grid)))]) if len(all_sets) > 1 else gain_at_zero
    return {
        # 'best_*' fields are ABSOLUTE overlap-weighted score, not a gain --
        # compare against 'gain_at_zero_db' yourself, or just use the
        # '*_over_zero_db' fields, which are what you almost always want:
        # how much better than doing nothing is this delay.
        'best_delay_ms': round(float(best_delay), 3),
        'best_gain_db': round(float(best_gain), 3),
        'best_gain_over_zero_db': round(float(best_gain) - gain_at_zero, 3),
        'ambiguous': bool(ambiguous),
        'maximin_delay_ms': round(maximin_delay, 3),
        'maximin_gain_db': round(maximin_gain, 3),
        'maximin_gain_over_zero_db': round(maximin_gain - maximin_at_zero, 3),
        'gain_at_zero_db': round(gain_at_zero, 3),
        'local_maxima': [(round(float(d), 3), round(float(g), 3)) for d, g in loc[:6]],
    }


# --------------------------------------------------------------------------
# 3e) TWO-LEVEL COMPRESSION GATE -- added 2026-07-03. Makes the "high-SPL
# linearity check" numeric. Sweep the same thing twice, `level_delta_db` apart
# electrically; where the measured rise falls short, the driver/region is
# compressing (thermal/excursion/resonance). NEVER boost a compressing region --
# re-crossover or reduce its workload instead. NOTE: per REW's docs, log-sweep
# distortion data is noise-floor-limited at HF (stepped-sine is the trustworthy
# method) -- treat sweep-derived HF distortion/compression evidence as lower
# confidence.
def compression_check(low_db, high_db, level_delta_db, warn_db=0.75):
    """Returns (compression_db_per_bin, flagged_mask). compression = expected
    rise minus measured rise; > warn_db (default 0.75) = compressing, veto boosts."""
    comp = level_delta_db - (np.asarray(high_db, float) - np.asarray(low_db, float))
    return comp, comp > warn_db



# --------------------------------------------------------------------------
# 3f) SHELF SIMULATION -- RBJ low/high shelf (Q form), matching the Helix shelf
# parameterization (Q 0.1-2 IS the slope control; hinge freq in 1 Hz steps;
# band 1 = low-shelf-capable, band 30 = high-shelf-capable). The active-shelf
# XML encoding is T=3 (low) / T=4 (high) with G!=0 -- export-diff-VERIFIED (see
# shelf_fil_str below and afpx_format.md). T=20 is the 2nd-order ALL-PASS, not
# a shelf -- an earlier, now-corrected note here said otherwise; don't trust
# any surviving reference to "T=20 shelf" elsewhere as anything but stale.
def low_shelf_db(freqs, f0, Q, gain_db, fs=FS):
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / fs
    cw, al = np.cos(w0), np.sin(w0) / (2 * Q)
    sA = 2 * np.sqrt(A) * al
    b0 = A * ((A + 1) - (A - 1) * cw + sA)
    b1 = 2 * A * ((A - 1) - (A + 1) * cw)
    b2 = A * ((A + 1) - (A - 1) * cw - sA)
    a0 = (A + 1) + (A - 1) * cw + sA
    a1 = -2 * ((A - 1) + (A + 1) * cw)
    a2 = (A + 1) + (A - 1) * cw - sA
    w = 2 * np.pi * freqs / fs
    z1, z2 = np.exp(-1j * w), np.exp(-2j * w)
    H = (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)
    return 20 * np.log10(np.abs(H))

def high_shelf_db(freqs, f0, Q, gain_db, fs=FS):
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / fs
    cw, al = np.cos(w0), np.sin(w0) / (2 * Q)
    sA = 2 * np.sqrt(A) * al
    b0 = A * ((A + 1) + (A - 1) * cw + sA)
    b1 = -2 * A * ((A - 1) + (A + 1) * cw)
    b2 = A * ((A + 1) + (A - 1) * cw - sA)
    a0 = (A + 1) - (A - 1) * cw + sA
    a1 = 2 * ((A - 1) - (A + 1) * cw)
    a2 = (A + 1) - (A - 1) * cw - sA
    w = 2 * np.pi * freqs / fs
    z1, z2 = np.exp(-1j * w), np.exp(-2j * w)
    H = (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)
    return 20 * np.log10(np.abs(H))

def fit_shelf_to_curve(freqs, target_curve_db, kind, band, q_lim=(0.1, 2.0)):
    """Grid-fit one shelf to replicate `target_curve_db` (e.g. a stack of broad
    PEQs being considered for consolidation) over `band`. Returns (F, Q, G,
    max_abs_err_in_band). Use to decide IF a shelf faithfully replaces the
    stack -- if max_err > ~0.75 dB where it matters, keep the PEQs."""
    fn = low_shelf_db if kind == 'low' else high_shelf_db
    sel = (freqs >= band[0]) & (freqs <= band[1])
    gains = np.arange(-6.0, 6.01, 0.25)
    best = None
    for F in np.geomspace(band[0], band[1], 40):
        for Q in np.linspace(q_lim[0], q_lim[1], 20):
            for G in gains:
                if abs(G) < 0.5: continue
                err = float(np.max(np.abs(fn(freqs, F, Q, G)[sel] - target_curve_db[sel])))
                if best is None or err < best[3]:
                    best = (round(float(F), 1), round(float(Q), 2), float(G), round(err, 2))
    return best

# --------------------------------------------------------------------------
# PEAKING-ONLY APPROXIMATION OF A SHELF -- the mirror of fit_shelf_to_curve.
# Not a Helix need (Helix's PEQ has real shelf filters, T=3/T=4) -- this is
# for the OTHER direction: a target DSP whose parametric EQ offers only
# peaking (bell) bands, no shelf type at all. Inspired by reviewing a sibling
# tool built for a specific Alpine head unit that solved exactly this problem
# for its own PEQ -- generalized here to any target DSP's real Q/gain limits
# via q_lim/gain_limit rather than assuming one unit's numbers. This produces
# ONLY F/Q/G numbers; it does not read, write, or assume anything about a
# target DSP's file format or software -- how those numbers get into the
# unit (manual entry, a vendor app, etc.) is entirely up to the caller.
def fit_peaking_to_shelf(shelves, n_bands, fit_band, q_lim=(0.5, 15.0),
                         gain_limit=None, fs=FS, grid=300, drop_below_db=0.05,
                         seed=0):
    """Fit `n_bands` peaking filters to approximate one or more shelves, for
    a DSP whose PEQ has no shelf filter type.

    shelves: list of (kind, F, Q, G) with kind in {'low','high'} -- same
    convention as low_shelf_db/high_shelf_db/fit_shelf_to_curve.
    fit_band: (lo_hz, hi_hz) -- the CHANNEL's actual passband (e.g. a
    tweeter's crossover range), not the whole audio band. A fit generated
    for one channel's passband is not valid for a different channel --
    regenerate per channel from that channel's own crossover points.
    q_lim: the TARGET DSP's real peaking-Q range -- pass the actual unit's
    hardware limits, not Helix's; e.g. (0.404, 6.0) is a deliberately
    conservative ceiling used for one real unit's gentle-shelf case in the
    sibling tool this was generalized from, not a universal default.
    gain_limit: |gain| cap per peaking band. None (default) picks
    max(4.0, 1.4 * the largest shelf gain) so the optimizer can't hide error
    behind a big near-cancelling pair; pass the DSP's real ceiling explicitly
    if you have it.
    drop_below_db: filters that fit at or below this |gain| are dropped
    after fitting (a peaking filter at ~0 dB does nothing but occupies a
    band) -- the returned rms/max_err_db are recomputed on the survivors so
    the reported match quality stays honest.

    Returns (bands, report). bands = [(F, Q, G), ...] sorted by frequency,
    F/Q/G plain floats -- NOT rounded to any specific DSP's entry precision
    and NOT hardware-validated (that varies by unit; call the target DSP's
    own limits check, e.g. validate_peq_band for Helix, before writing or
    entering these). report = {'rms_db', 'max_err_db', 'dropped'} describing
    fit quality; anything under a few tenths of a dB is inaudible."""
    from scipy.optimize import differential_evolution

    lo_hz, hi_hz = fit_band
    f = np.geomspace(lo_hz, hi_hz, grid)
    target = np.zeros_like(f)
    max_shelf = 0.0
    for kind, F, Q, G in shelves:
        if kind not in ('low', 'high'):
            raise ValueError("shelf kind must be 'low' or 'high', got %r" % (kind,))
        max_shelf = max(max_shelf, abs(G))
        fn = low_shelf_db if kind == 'low' else high_shelf_db
        target += fn(f, F, Q, G, fs=fs)

    gb = gain_limit if gain_limit is not None else max(4.0, 1.4 * max_shelf)
    q_min, q_max = q_lim
    bounds = [(np.log10(lo_hz), np.log10(hi_hz)), (-gb, gb), (q_min, q_max)] * n_bands
    reg = 1.5e-3   # ridge on peaking gains: among equally-good fits, prefer the
                   # smaller-gain (well-conditioned) one over a fragile large
                   # near-cancelling pair that happens to score the same RMS

    def model_of(p):
        m = np.zeros_like(f)
        for i in range(n_bands):
            m += peaking_db(f, 10 ** p[3 * i], p[3 * i + 2], p[3 * i + 1], fs=fs)
        return m

    def obj(p):
        rms = float(np.sqrt(np.mean((model_of(p) - target) ** 2)))
        gains = p[1::3]
        return rms + reg * float(np.mean(gains ** 2))

    res = differential_evolution(obj, bounds, seed=seed, tol=1e-10,
                                 maxiter=300, popsize=20, polish=True)

    filters = sorted(
        [(round(float(10 ** res.x[3 * i]), 1), round(float(res.x[3 * i + 2]), 3),
          round(float(res.x[3 * i + 1]), 2)) for i in range(n_bands)],
        key=lambda b: b[0])
    filters = [(F, Q, G) for F, Q, G in filters if abs(G) > drop_below_db]
    dropped = n_bands - len(filters)

    model = np.zeros_like(f)
    for F, Q, G in filters:
        model += peaking_db(f, F, Q, G, fs=fs)
    err = model - target
    report = {'rms_db': round(float(np.sqrt(np.mean(err ** 2))), 3),
             'max_err_db': round(float(np.max(np.abs(err))), 3),
             'dropped': dropped}
    return filters, report



# --------------------------------------------------------------------------
# 3g) PREDICTION-CONFIDENCE GATE -- adopted 2026-07-03 from the R&D brief (its
# best idea). Before trusting any phase-sensitive search (polarity_delay_search,
# optimize_allpass), prove the model can predict the CURRENT measured together
# trace from the solo captures. If it can't, the complex data is misaligned
# (clock drift, moved mic, wrong time-zero) and phase decisions are blocked.
def prediction_confidence(freqs, driver_a, driver_b, measured_together_db, band):
    """Complex solos A,B (shared time-zero) + the measured pair-together SPL.
    Returns dict with rms error (after removing a level bias) and a gate:
    usable_for_phase_decisions True only if the solo model reproduces the
    measured sum within ~2.5 dB rms in-band."""
    sel = (freqs >= band[0]) & (freqs <= band[1])
    if not np.any(sel):
        raise ValueError('band does not overlap axis')
    pred = 20 * np.log10(np.abs(driver_a + driver_b) + 1e-12)
    err = pred[sel] - np.asarray(measured_together_db, float)[sel]
    bias = float(np.median(err))
    resid = err - bias
    rms = float(np.sqrt(np.mean(resid ** 2)))
    return {'rms_err_db': round(rms, 2), 'level_bias_db': round(bias, 2),
            'usable_for_phase_decisions': bool(rms <= 2.5),
            'grade': 'high' if rms <= 2.0 else ('medium' if rms <= 4.0 else 'low')}

# --------------------------------------------------------------------------
# 3h) TUNE SCORECARD -- one canonical scoring function so every tune comparison
# uses identical math (yesterday's v5/v6/v7/aggressive benchmark was hand-rolled
# three times; this ends that). Named components, not one opaque number.
#
# The *_balance_db fields below are a SIGNED MEDIAN -- a deliberate choice for
# "which side is broadly louder," but it has a real blind spot: an L/R
# difference that OSCILLATES sign across the band (comb-filtering, a driver
# that's ahead in one sub-band and behind in another) can median out near
# zero while the actual mismatch is large everywhere, just not consistently
# in one direction. The matching *_balance_abs_rms_db field doesn't have that
# blind spot -- it's the RMS of the same signed-difference curve, so opposite-
# sign errors add instead of cancelling. Read both: signed median tells you
# the DIRECTION (if any) worth a broad gain nudge, abs-RMS tells you the true
# MAGNITUDE of the mismatch regardless of direction. (lr_match_report goes
# further still -- per-frequency regions instead of one number for the whole
# band -- use it when you need to know WHERE, not just how much.)
def tune_scorecard(freqs, traces, target_db,
                   img_band=(200.0, 6000.0), mid_bal_band=(200.0, 2000.0),
                   tw_bal_band=(2800.0, 16000.0), inband=(60.0, 16000.0),
                   mask=None, conf=None):
    """traces: dict with 'System Sum' and optionally 'FL Low','FR Low',
    'FL High','FR High' (predicted or measured SPL on `freqs`). Returns the
    named metrics used for every tune-vs-tune decision. ``mask`` excludes
    non-authoritative bins and ``conf`` continuously weights the remaining
    bins, matching the authority controls used by the PEQ fitters."""
    freqs = np.asarray(freqs, dtype=float)
    authority_mask = (np.ones_like(freqs, dtype=bool) if mask is None
                      else np.asarray(mask, dtype=bool))
    authority_conf = (np.ones_like(freqs, dtype=float) if conf is None
                      else np.clip(np.asarray(conf, dtype=float), 0.0, 1.0))
    if authority_mask.shape != freqs.shape or authority_conf.shape != freqs.shape:
        raise ValueError('mask and conf must match frequencies')

    def metric_selection(band):
        return (authority_mask & (authority_conf > 0.0)
                & (freqs >= band[0]) & (freqs <= band[1]))

    def authority_median(values, selection):
        weights = authority_conf[selection]
        if np.allclose(weights, weights[0]):
            return float(np.median(values[selection]))
        return weighted_median(values[selection], weights)

    valid = authority_mask & (authority_conf > 0)
    dev = (power_smooth_db(freqs, traces['System Sum'], mask=valid)
           - power_smooth_db(freqs, target_db, mask=valid))
    inb = metric_selection(inband)
    w = np.ones_like(freqs); w[(freqs >= img_band[0]) & (freqs <= img_band[1])] = 1.8
    out = {'sum_rms_db': round(wrms(dev[inb], authority_conf[inb]), 2),
           'sum_wrms_img_db': round(wrms(dev[inb], w[inb] * authority_conf[inb]), 2)}
    worst_sel = metric_selection((100.0, 8000.0))
    out['worst_dev_db'] = round(float(np.max(
        np.abs(dev[worst_sel]) * authority_conf[worst_sel])), 1)
    if 'FL Low' in traces and 'FR Low' in traces:
        b = masked_erb_smooth(freqs, traces['FL Low'] - traces['FR Low'], valid)
        s = metric_selection(mid_bal_band)
        out['mid_balance_db'] = round(authority_median(b, s), 2)
        out['mid_balance_abs_rms_db'] = round(wrms(b[s], authority_conf[s]), 2)
    if 'FL High' in traces and 'FR High' in traces:
        b = masked_erb_smooth(freqs, traces['FL High'] - traces['FR High'], valid)
        s = metric_selection(tw_bal_band)
        out['tweeter_balance_db'] = round(authority_median(b, s), 2)
        out['tweeter_balance_abs_rms_db'] = round(wrms(b[s], authority_conf[s]), 2)
    return out



def validate_peq_band(F, Q, G):
    """Enforce Helix hardware limits before writing a PEQ. Raises ValueError.
    P SIX DSP MK2: gain -15..+6 dB, Q 0.5..15, F within 20..20000 Hz."""
    F, Q, G = float(F), float(Q), float(G)
    if not (20.0 <= F <= 20000.0):
        raise ValueError('PEQ frequency out of range: %.2f Hz' % F)
    if not (0.5 <= Q <= 15.0):
        raise ValueError('PEQ Q out of range (0.5-15): %.3f' % Q)
    if not (-15.0 <= G <= 6.0):
        raise ValueError('PEQ gain out of Helix range (-15..+6): %.2f dB' % G)
    return True


def merge_near_duplicates(freqs, bands, fs=FS, max_oct=1.0 / 12.0, max_q_ratio=1.25, tol_db=0.25,
                          boost_cap_db=3.25):
    """Replace two same-sign bands that sit on top of each other with one.

    The sequential fitters cap each band (+3 dB boost) and then add a second
    band at the same place for the rest: two filters and two slots for one
    bump, and each half is judged as a smaller change than the pair makes. A
    pair within max_oct of each other, with Q within max_q_ratio, is replaced
    by one band (gains summed and rounded to 0.25 dB, centre weighted by gain,
    Q searched) when that band stays within tol_db of the pair's response
    everywhere, the cut is inside the hardware limit (-15 dB) and a boost is
    inside boost_cap_db -- what limit_stacked_boosts allows the cascade (+3 dB
    plus its 0.25 dB rounding slack). A pair of boosts that adds up to more is
    left for limit_stacked_boosts, which keeps one and parks the other; merged
    into one band it would be refused whole. Returns (bands, merges) in the
    input order."""
    f = np.asarray(freqs, dtype=float)
    bands = [(float(F), float(Q), float(G)) for F, Q, G in bands]
    merges = []
    i = 0
    while i < len(bands):
        merged_here = False
        for j in range(i + 1, len(bands)):
            (F1, Q1, G1), (F2, Q2, G2) = bands[i], bands[j]
            if (G1 * G2 <= 0.0 or abs(np.log2(F1 / F2)) > max_oct
                    or max(Q1, Q2) / min(Q1, Q2) > max_q_ratio):
                continue
            G = round((G1 + G2) * 4.0) / 4.0
            if not -15.0 <= G <= boost_cap_db:
                continue
            w1, w2 = abs(G1), abs(G2)
            F = float(2.0 ** ((w1 * np.log2(F1) + w2 * np.log2(F2)) / (w1 + w2)))
            pair = cascade_db(f, [bands[i], bands[j]], fs=fs)
            best = None
            for Q in np.linspace(0.6 * min(Q1, Q2), 1.6 * max(Q1, Q2), 41):
                Q = float(min(15.0, max(0.5, Q)))
                err = float(np.max(np.abs(pair - cascade_db(f, [(F, Q, G)], fs=fs))))
                if best is None or err < best[0]:
                    best = (err, Q)
            if best[0] > tol_db:
                continue
            new = (round(F, 1), round(best[1], 2), G)
            merges.append({'from': [bands[i], bands[j]], 'to': new,
                           'max_difference_db': round(best[0], 3)})
            bands[i] = new
            del bands[j]
            merged_here = True
            break
        if not merged_here:
            i += 1
    return bands, merges


def limit_stacked_boosts(freqs, bands, cap_db=3.0, band=(20.0, 20000.0), slack_db=0.25,
                         dev_db=None, fs=FS):
    """Split a proposal into the bands to keep and the boosts that stack.

    The fitters cap each band's boost (g_lim, +3 dB) but not the cascade, and
    will put two or three boosts on one dip: +7 dB into a narrow 8 dB notch
    from a single sweep, or three identical MMM trials. Cuts are always kept.
    Boosts are added one at a time while the whole cascade stays within
    cap_db (plus slack_db for 0.25 dB rounding): the one that most improves
    audibility_score(dev_db + EQ) when dev_db is given, else in fit order.
    Returns (kept, stacked), each in the input order."""
    freqs = np.asarray(freqs, dtype=float)
    f = freqs[(freqs >= band[0]) & (freqs <= band[1])]
    bands = [tuple(b) for b in bands]
    kept = [b for b in bands if b[2] <= 0]
    left = [b for b in bands if b[2] > 0]
    stacked = []
    while left:
        fits = [b for b in left if np.max(cascade_db(f, kept + [b], fs=fs)) <= cap_db + slack_db]
        stacked.extend(b for b in left if b not in fits)    # only grows from here
        if not fits:
            break
        if dev_db is None:
            pick = fits[0]
        else:
            pick = min(fits, key=lambda b: audibility_score(
                freqs, dev_db + cascade_db(freqs, kept + [b], fs=fs), band=band))
        kept.append(pick)
        left = [b for b in fits if b != pick]
    order = {b: i for i, b in enumerate(bands)}
    return (sorted(kept, key=order.__getitem__), sorted(stacked, key=order.__getitem__))



# --------------------------------------------------------------------------
# SAMPLE-RATE-AWARE DELAY CONVERSION -- added after reviewing a sibling project
# (ayukhno/autosound-tuning-skill) that flagged a real, easy-to-make mistake:
# a delay computed for one DSP's internal sample rate, entered into a DSP
# running at a DIFFERENT rate, silently doubles (or halves) the real physical
# delay. P SIX DSP MK2 runs at 96 kHz -- but this skill supports other Helix
# models too, and their internal rate is NOT guaranteed to match. ALWAYS confirm
# the actual sample rate (from PC-Tool's device info, not assumed) before
# converting. Physical milliseconds are the hardware-independent reference --
# keep proposals in ms first, convert last, and show both.
def ms_to_samples(delay_ms, sample_rate_hz):
    """Physical delay (ms) -> DSP delay register value (samples) at the DSP's
    ACTUAL internal rate. Never assume 96 kHz -- confirm the model's rate."""
    return delay_ms * sample_rate_hz / 1000.0

def samples_to_ms(samples, sample_rate_hz):
    """Inverse of ms_to_samples -- read a delay register back into physical ms
    (the number that stays meaningful across different DSP models)."""
    return samples * 1000.0 / sample_rate_hz

# --------------------------------------------------------------------------
# DRIVER EXCURSION SAFETY CHECK (optional -- needs the driver's Fs) -- added
# after reviewing a sibling project's presweep safety gate. Rule of thumb from
# car-audio driver-protection practice: a high-pass set too close to (or below)
# a driver's own resonant frequency, especially at a steep electrical slope,
# doesn't remove the mechanical excursion risk AT resonance -- the driver can
# still move further than intended right where it's least controlled. This is
# advisory only (no Xmax/power data needed) and should only fire if the user
# actually supplies Fs -- never invent a driver spec.
def hpf_excursion_risk(hpf_hz, slope_db_oct, driver_fs_hz, safe_ratio=1.1):
    """Returns dict: risk=True if hpf_hz sits at/below safe_ratio * driver_fs_hz
    at any slope. A gentler slope leaves MORE drive at resonance, not less, so
    a tweeter (Fs 400 Hz or higher) needs a higher corner with one: see
    afpx.hpf_floor_ratio. This is a heuristic advisory, not a hard limit."""
    import afpx
    ratio = hpf_hz / float(driver_fs_hz)
    floor = afpx.hpf_floor_ratio(slope_db_oct, tweeter=driver_fs_hz >= 400.0)
    risk = floor is None or ratio < max(safe_ratio, floor)
    # Fs-only data may raise a caution but can never clear a driver: real
    # excursion depends on Xmax, enclosure, drive voltage and listening level.
    return {'hpf_hz': hpf_hz, 'driver_fs_hz': driver_fs_hz, 'slope_db_oct': slope_db_oct,
            'ratio': round(ratio, 2), 'excursion_risk': True if risk else None,
            'cleared': False,
            'note': ('HPF is too close to Fs for this slope -- confirm the driver can '
                     'handle unrestrained excursion near resonance before using this crossover'
                     if risk else
                     'no Fs-based caution -- NOT a safety clearance; that needs Xmax, '
                     'enclosure, drive level and a check at listening volume')}



# --------------------------------------------------------------------------
# SOLO-LEVEL CALIBRATION -- added after a real-session finding: solos are often
# necessarily captured at different test levels (e.g. a sub measured much
# quieter than the mids under an aggressive bass shelf, to avoid clipping).
# Phase is level-independent, so this never hurts timing work (polarity_delay_
# search, optimize_allpass) -- but any MAGNITUDE-based joint check
# (interference_audit, prediction_confidence, tune_scorecard) needs the real
# relative level recovered first, or it will "detect" a fake cancellation/gap
# that's actually just a test-level mismatch.
def calibrate_solo_levels(freqs, solo_db, together_db, band):
    """Fit a scalar dB offset to solo_db so that its incoherent contribution best
    explains together_db over `band` (least-squares on a log scale). Returns the
    fitted offset (add to solo_db) and the residual rms (post-calibration --
    use THIS as the real confidence number, not the raw pre-fit deviation).

    Same level-independent-shape assumption as target_anchor_offset -- see
    that function's docstring for the loudness-contour caveat if solo and
    together were captured at meaningfully different playback levels."""
    sel = (freqs >= band[0]) & (freqs <= band[1])
    if not np.any(sel):
        raise ValueError('band does not overlap axis')
    diff = together_db[sel] - solo_db[sel]
    offset = float(np.median(diff))
    resid = together_db[sel] - (solo_db[sel] + offset)
    return {'level_offset_db': round(offset, 2),
            'residual_rms_db': round(float(np.sqrt(np.mean(resid ** 2))), 2)}

# --------------------------------------------------------------------------
# PHASE RELIABILITY SCORE -- a single fixed-position sweep can have excellent
# magnitude data but garbage phase above a few hundred Hz, because reflections
# dominate the fine structure while the ear (and REW's own averaging) still
# reports something. Quantify it instead of guessing: real driver phase is
# close to a straight line vs frequency over its own passband (it's dominated
# by acoustic path delay); reflections add high-frequency wiggle on top.
def gating_frequency_limit(gate_ms):
    """Minimum trustworthy frequency for a time-gated (windowed) measurement of
    the given gate length -- adopted from HolmImpulse's quasi-anechoic gating
    practice, verified against its own documented example (a 1 m reflection
    path difference -> ~2.91 ms gate -> "cannot trust below ~344 Hz"; this
    formula predicts 343 Hz, matching within normal speed-of-sound rounding).
    You need at least one full wavelength of a frequency to fit inside the
    reflection-free window before that frequency's response is meaningful --
    below this limit, the window cut off the waveform before a cycle
    completed, and the reported magnitude/phase there is not real data.
    Relevant to REW's own "IR windows" gating feature (or HolmImpulse), NOT to
    a REW text export that's already been captured -- this is a measurement-
    setup-time check (choose your window length knowing its low-frequency
    cost), complementary to phase_linearity_residual (a post-hoc diagnostic on
    data you already have)."""
    return 1000.0 / gate_ms


def min_gate_for_frequency(freq_hz):
    """Inverse of gating_frequency_limit: the minimum gate length (ms) needed
    to trust a measurement down to freq_hz."""
    return 1000.0 / freq_hz


def gating_warning(gate_ms):
    """A ready-to-say sentence for a gated measurement's low-frequency limit --
    pair with the actual remedy (spatially-averaged / ungated capture via
    complex_vector_average), not just the caveat."""
    f_min = gating_frequency_limit(gate_ms)
    return ('Do not trust this gated response below ~%.0f Hz (gate length %.1f ms). '
            'Low-frequency work should use an ungated or spatially-averaged '
            'measurement instead.' % (f_min, gate_ms))


def phase_linearity_residual(freqs, phase_deg, band):
    """RMS residual (degrees) of unwrapped phase vs frequency after removing the
    best-fit straight line (i.e. removing pure delay) over `band`. Rule of thumb
    from real sessions: <=~100 deg = trustworthy for timing decisions; >~300-450
    deg = reflection-dominated, do not use for polarity/delay/APF work."""
    sel = (freqs >= band[0]) & (freqs <= band[1])
    if np.sum(sel) < 3:
        raise ValueError('band does not overlap enough of the axis')
    ph = np.unwrap(np.deg2rad(phase_deg[sel]))
    ph = np.rad2deg(ph)
    f = freqs[sel]
    slope, intercept = np.polyfit(f, ph, 1)
    resid = ph - (slope * f + intercept)
    rms = float(np.sqrt(np.mean(resid ** 2)))
    return {'rms_residual_deg': round(rms, 1),
            'trustworthy_for_timing': bool(rms <= 100.0),
            'grade': ('trustworthy' if rms <= 100.0 else
                     'marginal' if rms <= 300.0 else 'reflection-dominated (do not use)')}

# --------------------------------------------------------------------------
# COMPLEX (VECTOR) AVERAGING ACROSS MIC POSITIONS -- a sweep only takes a few
# seconds, so don't move the mic mid-sweep. Instead take several (3-7) discrete
# sweeps at slightly different fixed positions spanning head-width, then vector-
# average the COMPLEX spectra (not magnitude-only). This cancels position-
# specific comb-filtering (which differs per position) while preserving the
# real driver phase (which is common to all of them) -- a magnitude-only
# average would keep the comb-filtering artifacts baked into the average level.
def complex_vector_average(complex_traces, freqs=None, delays_s=None, register_band=None,
                           allow_unregistered=False, return_details=False):
    """Vector-average complex responses taken at several mic positions.

    Moving the mic changes the arrival time, so the positions' phases do NOT
    line up on their own: three captures of one flat driver 5 cm apart
    (0.15 ms of path each) average to -9.5 dB at 1.67 kHz and -17 dB at
    2.5 kHz -- notches the averaging itself invents, right where tweeter
    timing decisions are made. Each trace is therefore REGISTERED to the first
    trace's arrival before averaging:
      * delays_s: each trace's arrival relative to the first (seconds), when
        known (e.g. REW's IR start times on one timing reference); or
      * freqs: estimate each lag against the first trace (estimate_delay_xcorr
        over `register_band`, default 200 Hz-8 kHz within the axis, then a
        weighted phase-slope refinement).
    The result carries the FIRST trace's arrival, so it stays on that
    position's time base. What survives is what the positions share once
    their flight times are removed; position-specific comb filtering still
    averages down. return_details adds the per-trace delays and a per-bin
    `coherence` (|mean| / mean|.|, 1 = the positions agree in phase).

    allow_unregistered=True restores the raw mean, for traces that genuinely
    share one arrival (same mic, repeated captures). For TONAL decisions,
    average magnitudes (spatial_consistency, MMM) -- not this."""
    if len(complex_traces) < 2:
        raise ValueError('need >=2 position traces to average')
    stack = np.stack([np.asarray(t, dtype=complex) for t in complex_traces], axis=0)
    if delays_s is None and freqs is None:
        if not allow_unregistered:
            raise ValueError('register the positions first: pass freqs (to estimate each '
                             'arrival) or delays_s -- an unregistered mean invents notches '
                             '(allow_unregistered=True only for repeated same-position captures)')
        delays = np.zeros(len(stack))
    elif delays_s is not None:
        delays = np.asarray(delays_s, dtype=float)
        if delays.shape != (len(stack),):
            raise ValueError('delays_s needs one value per trace')
        delays = delays - delays[0]
    else:
        f = np.asarray(freqs, dtype=float)
        lo, hi = register_band or (max(200.0, f[0]), min(8000.0, f[-1]))
        sel = (f >= lo) & (f <= hi)
        delays = np.zeros(len(stack))
        for k in range(1, len(stack)):
            xc = estimate_delay_xcorr(f, stack[0], stack[k], (lo, hi))
            d = -xc['delay_ms'] / 1000.0     # how much later trace k arrives
            for _ in range(2):               # refine on the residual phase slope
                cross = stack[0][sel] * np.conj(stack[k][sel] * np.exp(2j * np.pi * f[sel] * d))
                w = np.abs(cross)
                ph = np.unwrap(np.angle(cross))
                A = np.vstack([2 * np.pi * f[sel], np.ones(np.count_nonzero(sel))]).T
                sw = np.sqrt(w / max(np.max(w), 1e-30))
                slope = np.linalg.lstsq(A * sw[:, None], ph * sw, rcond=None)[0][0]
                d += slope
            delays[k] = d
    f_axis = None if freqs is None else np.asarray(freqs, dtype=float)
    if np.any(delays):
        if f_axis is None:
            raise ValueError('delays_s needs freqs to apply them')
        stack = stack * np.exp(2j * np.pi * f_axis[None, :] * delays[:, None])
    avg = np.mean(stack, axis=0)
    if not return_details:
        return avg
    coherence = np.abs(avg) / np.maximum(np.mean(np.abs(stack), axis=0), 1e-30)
    return avg, {'delays_ms': [round(float(d * 1000.0), 4) for d in delays],
                 'coherence': coherence}

# --------------------------------------------------------------------------
# SPATIAL CONSISTENCY MASK -- the core Smaart discipline this skill was
# missing: measure several (3-7) mic positions spanning the listening area,
# then only correct what's COMMON across them. A dip that's at the mic spot
# but gone (or moved) a few inches away is position-specific interference
# (comb-filtering between direct sound and a nearby reflection, e.g. dash/
# door/opposite-side arrival) -- EQing it makes that one spot better and
# everywhere else worse. A dip that holds at every position is a real
# driver/room feature and is safe to correct. This is the honest,
# measurement-driven answer to "is this dip safe to boost" that a single-
# position phase/min-phase check can't fully give (see fit_peq's docstring
# and methodology.md -- excess_gd_mask can call a comb-filter null locally
# minimum-phase-ish from one position and still be wrong about whether it's
# interference, because it never sees a second position to compare against).
# fit_peq's mask/conf parameters were built for exactly this kind of input --
# this is what finally sources them from real spatial data instead of a
# single-position guess.
def spatial_consistency(freqs, position_traces, consistent_db=1.5,
                        min_positions=3, smooth_oct=1.0 / 12.0,
                        align_levels=True, alignment_band=(100.0, 10000.0)):
    """position_traces: list of >=min_positions arrays on the SAME freq grid,
    one per mic position -- either complex (magnitude+phase, reduced to
    magnitude here) or plain SPL in dB (fine, and usually all that's
    practical to capture per position -- phase-valid capture at multiple
    positions is a much bigger ask than just moving the mic). Judges
    MAGNITUDE consistency only; phase at an arbitrary position isn't a
    meaningful thing to average the way "is this dip here or not" is.

    consistent_db: how much across-position spread still counts as "the same
    feature" (~1.5 dB is a reasonable floor -- normal measurement/positioning
    noise is smaller than that; a real interference null is usually much
    larger, often 6+ dB at one spot and near-zero a few inches away).

    align_levels: remove each trace's robust, weighted-median broadband offset
    within alignment_band before comparing shapes. Set False when absolute SPL
    differences are the signal of interest.

    Returns mean_db (level-aligned across-position average when align_levels
    is True), spread_db (per-frequency across-position std, lightly octave-
    smoothed so single-bin position-grid jitter doesn't flip the mask), mask
    (bool, True = consistent enough to trust a correction there), conf
    (continuous 0..1, 1 at spread=0 tapering to 0 by 2x consistent_db -- feed
    directly into fit_peq's conf=), and level_offsets_db (the measured level
    offsets removed from each trace).

    Use: sc = spatial_consistency(freqs, [pos1, pos2, pos3])
         fit_peq(freqs, dev_db, band, mask=sc['mask'], conf=sc['conf'])"""
    if len(position_traces) < min_positions:
        raise ValueError('need >= %d position traces (got %d) -- a single '
                         'position cannot tell a real dip from a position-'
                         'specific null' % (min_positions, len(position_traces)))
    freqs = np.asarray(freqs, dtype=float)
    db_traces = []
    for t in position_traces:
        t = np.asarray(t)
        db_traces.append(20 * np.log10(np.abs(t)) if np.iscomplexobj(t) else t.astype(float))
    stack = np.stack(db_traces, axis=0)
    level_offsets_db = np.zeros(len(stack), dtype=float)
    if align_levels:
        reference = np.median(stack, axis=0)
        align_sel = ((freqs >= alignment_band[0]) & (freqs <= alignment_band[1])
                     & np.all(np.isfinite(stack), axis=0))
        if not np.any(align_sel):
            raise ValueError('alignment_band has no finite samples on the frequency grid')
        weights = audibility_weight(freqs[align_sel])
        for i, trace in enumerate(stack):
            delta = trace - reference
            level_offsets_db[i] = weighted_median(delta[align_sel], weights)
        stack = stack - level_offsets_db[:, np.newaxis]
    mean_db = np.mean(stack, axis=0)
    spread_raw = np.std(stack, axis=0, ddof=0)
    spread_db = octave_smooth_log(freqs, spread_raw, smooth_oct)
    mask = spread_db <= consistent_db
    conf = np.clip(1.0 - spread_db / (2.0 * consistent_db), 0.0, 1.0)
    return {'mean_db': mean_db, 'spread_db': spread_db,
            'mask': mask, 'conf': conf, 'level_offsets_db': level_offsets_db}

# --------------------------------------------------------------------------
# PREDICTED vs MEASURED -- closes the predict -> re-measure loop. Everything
# above this point in the file only ever runs FORWARD (measure -> propose ->
# write -> "now go re-measure"); nothing consumed that re-measure. This does,
# but deliberately NOT as a raw curve subtraction -- a bare before/after diff
# gets swamped by exactly the confounds a real re-measure carries (different
# playback level, mic position drift, a noisier capture that day). Three
# guards, each reusing a discipline already built for the same underlying
# problem elsewhere in this file, rather than inventing a fourth:
#   1. LEVEL ALIGNMENT: a pure volume-knob difference between runs is a
#      broadband, frequency-flat offset, not signal -- estimated ONLY where
#      the PREDICTED transfer function is ~0 dB (so it can't absorb the very
#      change under test, including a broad filter's skirts) via the same
#      wide-anchor weighted-median trick target_anchor_offset uses.
#   2. SMOOTHING: compares octave-smoothed regional averages, not raw bins --
#      mic position drift shows up as narrow comb ripple, the same kind of
#      noise spatial_consistency already treats as not-signal.
#   3. CONFIDENCE GATING: low conf (e.g. from spatial_consistency or
#      prediction_confidence on the NEW measurement) in a band's region
#      reads as 'inconclusive', not a false confirm or false revert.
#   4. TWO HYPOTHESES: 'confirmed' needs the re-measure to sit closer to the
#      predicted change than to NO change, and the change must be larger than
#      the measurement can resolve. A fixed tolerance alone confirmed an
#      untouched re-measure of any cut smaller than that tolerance.
VERIFY_VERDICTS = ('confirmed', 'diverged', 'reverted_recommended', 'inconclusive')


def _playback_shift(freqs, before_db, after_db, transfer_db, live, anchor_max_db, conf=None):
    """(dB the whole trace moved, or None when that cannot be told; the bins that count).

    A driver's solo outside its own range is cabin noise, which does not follow an
    output trim or the volume knob, so only bins within 20 dB of the strongest count.
    There are two stories, the change landed or the old tune is still playing. When one
    fits well and clearly better, its level over the whole range is used. Otherwise the
    level is read where the change leaves the trace alone."""
    level = masked_erb_smooth(freqs, before_db, live)
    plays = live & (level >= (np.max(level[live]) if np.any(live) else 0.0) - 20.0)
    fits = []
    if np.count_nonzero(plays) >= 12:
        for expected in (before_db + transfer_db, before_db):
            shift = float(np.median((after_db - expected)[plays]))
            miss = masked_erb_smooth(freqs, after_db - expected - shift, plays)[plays]
            fits.append((float(np.sqrt(np.mean(miss ** 2))), shift))
        fits.sort()
        if fits[0][0] <= 0.75 and fits[0][0] <= 0.67 * fits[1][0]:
            return fits[0][1], plays
    untouched = (np.abs(transfer_db) <= anchor_max_db) & plays
    if np.count_nonzero(untouched) >= 12:
        return target_anchor_offset(freqs[untouched], after_db[untouched], (before_db + transfer_db)[untouched],
                                    confidence=(conf[untouched] if conf is not None else None)), plays
    return None, plays


def predicted_vs_measured(freqs, before_db, remeasured_after_db, bands,
                          conf=None, region_oct=0.3, consistent_db=2.0,
                          min_predicted_db=0.5, old_bands=None, noise_db=0.3,
                          anchor_max_db=0.1, fs=FS, repeatability=None, support=None,
                          shelves=None, old_shelves=None):
    """freqs, before_db: the ORIGINAL pre-write measurement (what the
    correction was actually proposed against). remeasured_after_db: the new
    measurement taken after loading the write. bands: the (F, Q, G) list
    that was ACTUALLY written -- not a separately-tracked prediction, so this
    can't drift out of sync with what's really in the file.

    old_bands: the (F, Q, G) list that was ALREADY in the tune when
    before_db was measured. Its effect is already inside that measurement,
    so the prediction is before_db + cascade(bands) - cascade(old_bands):
    an edited filter predicts the difference, a removed one predicts its
    inverse, an unchanged bank predicts nothing. Omitted, every band in
    `bands` is treated as newly added (the original additive case). Only
    filters that changed are reported.

    conf: optional 0..1 per-freq confidence on the NEW measurement
    (spatial_consistency's 'conf' if you have multi-position re-measures,
    prediction_confidence otherwise).

    region_oct: +/- octaves around each changed filter's F judged as "this
    band's region". consistent_db: largest predicted-vs-actual error still
    called a match -- widen it if your re-measure discipline is looser.
    noise_db: how far two captures of an UNCHANGED system differ in a
    smoothed region (repeatability.py measures it; 0.3 dB suits a fixed mic
    on a stand). A change smaller than max(min_predicted_db, 2 * noise_db)
    cannot be told apart from no change and grades 'inconclusive' -- never
    'confirmed'. anchor_max_db: |predicted change| below which a frequency
    counts as untouched for level alignment. repeatability: optionally pass
    capture_repeatability's whole report; each filter then uses uncertainty
    in its own region. Unmeasured regions are inconclusive.

    Returns {'level_offset_db', 'level_anchored', 'trace_changed',
    'resolution_db', 'bands': [...], 'notes'}. level_offset_db is the
    broadband correction applied before comparing (playback volume, or an
    output trim written with the bands). Each band entry carries
    change ('added' or 'removed'), predicted_change_db, actual_change_db,
    error_db, error_if_unchanged_db, confidence, and verdict in
    VERIFY_VERDICTS. 'reverted_recommended' is the actionable one -- actual
    moved the wrong way or barely moved at all despite a real predicted
    change, the same signature reaches_target_after_boost already treats as
    "phase is eating this, not an EQ problem" -- reconsider or remove that
    band. If trace_changed is False no change clears the available resolution:
    check the write was actually loaded before blaming the filters.

    shelves / old_shelves: (F, Q, G) high shelves written and replaced (the
    end slot), handled like the bells: their transfer joins the prediction,
    and each changed shelf is judged where it acts -- every frequency it moves
    by at least half its gain, from just below the corner to the top of the
    capture -- instead of +/- region_oct around F. Its row has 'filter':
    'high_shelf'; a bell's has 'filter': 'peq'."""
    freqs = np.asarray(freqs, dtype=float)
    before_db = np.asarray(before_db, dtype=float)
    remeasured_after_db = np.asarray(remeasured_after_db, dtype=float)
    new_set = [tuple(float(x) for x in b) for b in bands]
    old_set = [tuple(float(x) for x in b) for b in (old_bands or [])]
    new_sh = [tuple(float(x) for x in b) for b in (shelves or [])]
    old_sh = [tuple(float(x) for x in b) for b in (old_shelves or [])]

    def shelf_db(rows):
        out = np.zeros(len(freqs))
        for F, Q, G in rows:
            out += high_shelf_db(freqs, F, Q, G, fs=fs)
        return out
    transfer_db = (cascade_db(freqs, new_set, fs=fs) - cascade_db(freqs, old_set, fs=fs)
                   + shelf_db(new_sh) - shelf_db(old_sh))
    predicted_after_db = before_db + transfer_db
    notes = []

    live = np.ones(len(freqs), bool) if support is None else np.asarray(support, bool)
    shift, plays = _playback_shift(freqs, before_db, remeasured_after_db, transfer_db, live, anchor_max_db, conf)
    level_anchored, level_offset_db = shift is not None, shift or 0.0
    if not level_anchored:
        notes.append('the change touches nearly the whole spectrum, so no region is '
                     'untouched to align playback level on -- level NOT aligned; '
                     'compare at a carefully matched playback level')
    elif abs(level_offset_db) >= 1.0:
        notes.append('the whole trace moved by %+.1f dB, taken out before judging the bands. That is the volume '
                     'knob, the mic, or an output trim in the same file: this check cannot tell which. '
                     'umik-audit --retune-from checks a trim' % level_offset_db)
    aligned_after_db = remeasured_after_db - level_offset_db

    pred_delta = masked_erb_smooth(freqs, transfer_db, live)
    act_delta = masked_erb_smooth(freqs, aligned_after_db - before_db, live)
    resolution = max(float(min_predicted_db), 2.0 * float(
        repeatability['noise_db'] if repeatability is not None else noise_db))
    # one bin always strays past the resolution on two captures of one tune: judge the whole trace
    trace_changed = bool(np.any(plays) and np.sqrt(np.mean(act_delta[plays] ** 2)) > resolution)

    changed = ([('peq', b, b in new_set) for b in new_set if b not in old_set] +
               [('peq', b, False) for b in old_set if b not in new_set] +
               [('high_shelf', b, True) for b in new_sh if b not in old_sh] +
               [('high_shelf', b, False) for b in old_sh if b not in new_sh])
    reports = []
    for kind, (F, Q, G), added in changed:
        if kind == 'peq':
            region = (freqs >= F / 2 ** region_oct) & (freqs <= F * 2 ** region_oct)
        else:
            region = np.abs(high_shelf_db(freqs, F, Q, G, fs=fs)) >= 0.5 * abs(G)
            if np.any(region & live):
                region &= live            # a shelf runs to the top: judge it where the capture is
        if not np.any(region):
            continue
        span = ((F / 2 ** region_oct, F * 2 ** region_oct) if kind == 'peq'
                else (float(freqs[region][0]), float(freqs[region][-1])))
        w = audibility_weight(freqs[region])
        predicted_change = float(np.average(pred_delta[region], weights=w))
        actual_change = float(np.average(act_delta[region], weights=w))
        error = actual_change - predicted_change
        region_conf = (float(np.mean(conf[region])) if conf is not None else 1.0) if np.all(live[region]) else 0.0
        local_noise = (repeatability_noise(repeatability, span)
                       if repeatability is not None else float(noise_db))
        local_resolution = (max(float(min_predicted_db), 2.0 * local_noise)
                            if local_noise is not None else None)
        if (region_conf < 0.3 or local_resolution is None
                or abs(predicted_change) < local_resolution):
            verdict = 'inconclusive'
        elif abs(error) <= consistent_db and abs(error) < abs(actual_change):
            verdict = 'confirmed'
        elif (np.sign(actual_change) != np.sign(predicted_change)
              or abs(actual_change) < 0.3 * abs(predicted_change)):
            verdict = 'reverted_recommended'
        else:
            verdict = 'diverged'
        # several regions are read, so one strays now and then: a band that did not land has to move well clear
        clear = 2.0 if verdict == 'reverted_recommended' else 1.0
        if region_conf >= .3 and local_resolution is not None and abs(actual_change) > clear * local_resolution:
            trace_changed = True

        reports.append({'F': F, 'Q': Q, 'G': G, 'filter': kind,
                        'change': 'added' if added else 'removed',
                        'predicted_change_db': round(predicted_change, 2),
                        'actual_change_db': round(actual_change, 2),
                        'error_db': round(error, 2),
                        'error_if_unchanged_db': round(abs(actual_change), 2),
                        'resolution_db': local_resolution,
                        'confidence': round(region_conf, 2),
                        'verdict': verdict})

    if not trace_changed and any(r['resolution_db'] is not None and
                                abs(r['predicted_change_db']) > r['resolution_db']
                                for r in reports):
        notes.append('no resolved change in the re-measure -- confirm the new tune '
                     'was loaded and the right preset selected before judging filters')
    return {'level_offset_db': round(float(level_offset_db), 2),
            'level_anchored': level_anchored, 'trace_changed': trace_changed,
            'resolution_db': round(resolution, 2), 'bands': reports, 'notes': notes}

# --------------------------------------------------------------------------
# "INERT BAND" CHECK -- before trusting a proposed (or externally-supplied) EQ
# band, confirm the target driver actually has enough LEVEL at that frequency
# to matter in the sum. A cut/boost on a driver that's already >~6 dB below
# whichever driver dominates the summed response at that frequency is
# essentially cosmetic -- it changes that driver's own curve but barely moves
# the audible result, because the dominant driver's contribution swamps it.
def inert_band_check(target_driver_db, dominant_db, threshold_db=6.0):
    """Returns dict: inert=True if target_driver_db sits threshold_db or more
    below dominant_db at the frequency in question -- the band is cosmetic,
    not corrective, and shouldn't be trusted as a real fix for that frequency."""
    gap = dominant_db - target_driver_db
    return {'gap_db': round(float(gap), 2), 'inert': bool(gap >= threshold_db),
            'note': ('target driver is buried -- this band barely affects the sum'
                     if gap >= threshold_db else 'target driver has enough level to matter here')}

# --------------------------------------------------------------------------
# "DOES IT ACTUALLY REACH TARGET" CHECK -- pair with interference_audit. If a
# large proposed boost STILL leaves the trace far short of the deficit at that
# frequency, the boost isn't the fix -- the problem is phase/destructive
# interference eating the signal, and no amount of gain on one driver alone
# recovers it (a coherent partner is still cancelling it). Confirms wasted
# headroom vs a real correctable magnitude shortfall.
def reaches_target_after_boost(current_db, target_db, proposed_boost_db, max_boost_db=6.0):
    """Simulates applying proposed_boost_db (capped at hardware max_boost_db) and
    checks whether the result actually reaches target_db. still_short_db > 0
    with a boost already at/near the hardware ceiling is the signature of a
    phase problem masquerading as a magnitude one -- don't keep boosting."""
    applied = min(float(proposed_boost_db), float(max_boost_db))
    after = current_db + applied
    short = target_db - after
    return {'boost_applied_db': round(applied, 2), 'result_db': round(after, 2),
            'still_short_db': round(float(short), 2),
            'likely_phase_problem': bool(short > 1.5 and applied >= max_boost_db - 0.25)}


# --------------------------------------------------------------------------
# SOURCE / OEM AUDIT -- is the signal ENTERING the DSP already being processed?
#
# Every other function in this module assumes the input is a clean, level-
# independent copy of the recording. If the head unit applies a loudness
# contour, dynamic bass, or compression, that assumption is false and every
# correction downstream is right at exactly ONE volume and wrong at every
# other. Nothing else in this skill can see that, because everything else
# measures at a single level.
#
# The method is deliberately simple: capture the same sweep at several source
# volumes, align each to its own broadband level, and look at whether the
# SHAPE moved. Level-independent processing produces identical shapes.
#
# THE CONFOUND, STATED UP FRONT: an acoustic capture cannot by itself tell
# source processing from driver compression. A loudness contour ADDS bass at
# low volume; a midbass running out of excursion REMOVES bass at high volume.
# Relative to each other those are the same measurement. The discriminator is
# WHERE you capture, not what you compute -- take the sweep electrically at
# the DSP input (line-out to interface, or a loopback) and the drivers are no
# longer in the path. `electrical=True` records that you did, and only then
# will this report name the source as the cause.

def source_level_audit(freqs, traces_db, commanded_db=None, anchor_band=(300.0, 3000.0),
                       shape_flag_db=1.0, tracking_flag_db=0.75, smooth_oct=1 / 3.0,
                       electrical=False):
    """Compare one sweep captured at several SOURCE volume settings.

    freqs        -- shared frequency axis.
    traces_db    -- list of magnitude arrays, one per volume setting.
    commanded_db -- what each setting SHOULD have delivered, relative in dB
                    (e.g. [0, -6, -12, -18]). Optional: without it the level
                    tracking test is skipped and only the shape test runs,
                    which is still the more diagnostic half.
    electrical   -- True if these were captured at the DSP input rather than
                    acoustically. Only then can a finding be attributed to the
                    source; see the module note above on the confound.

    The loudest trace is the reference. Each other trace is aligned to it by
    its own median level in `anchor_band` -- so a pure volume change cancels
    exactly, and whatever remains is a change of SHAPE.

    Returns dict:
      reference_index  -- which trace everything is compared against
      steps            -- per trace: measured_db (level relative to reference),
                          tracking_error_db (measured minus commanded; negative
                          means the system delivered less than asked -- the
                          signature of compression or limiting), max_shape_db,
                          shape_delta_db (the full smoothed curve, for region
                          finding by the caller), and a per-step verdict
      verdict          -- 'clean' | 'level_dependent_shape' | 'compression' |
                          'both' | 'insufficient_traces'
      attribution      -- 'source' when electrical, else
                          'source_or_driver_compression'
      notes            -- plain-language findings, safe to show the user
    """
    traces = [np.asarray(t, dtype=float) for t in traces_db]
    if len(traces) < 2:
        return {'reference_index': 0, 'steps': [], 'verdict': 'insufficient_traces',
                'attribution': None,
                'notes': ['need at least two volume settings to audit the source']}
    sel = (freqs >= anchor_band[0]) & (freqs <= anchor_band[1])
    if not np.any(sel):
        raise ValueError('anchor_band %r does not overlap the measured axis' % (anchor_band,))

    levels = np.array([float(np.median(t[sel])) for t in traces])
    ref = int(np.argmax(levels))
    shape_ref = octave_smooth_log(freqs, traces[ref] - levels[ref], smooth_oct)

    cmd = None
    if commanded_db is not None:
        cmd = np.asarray(commanded_db, dtype=float)
        if len(cmd) != len(traces):
            raise ValueError('commanded_db has %d entries for %d traces'
                             % (len(cmd), len(traces)))

    steps, notes = [], []
    worst_shape, worst_track = 0.0, 0.0
    for i, t in enumerate(traces):
        delta = octave_smooth_log(freqs, t - levels[i], smooth_oct) - shape_ref
        max_shape = float(np.max(np.abs(delta)))
        step = {'index': i,
                'measured_db': round(float(levels[i] - levels[ref]), 2),
                'max_shape_db': round(max_shape, 2),
                'shape_delta_db': delta,
                'tracking_error_db': None}
        if cmd is not None:
            err = float((levels[i] - levels[ref]) - (cmd[i] - cmd[ref]))
            step['tracking_error_db'] = round(err, 2)
            if i != ref and abs(err) >= tracking_flag_db:
                worst_track = max(worst_track, abs(err))
        if i != ref:
            worst_shape = max(worst_shape, max_shape)
        flags = []
        if max_shape >= shape_flag_db:
            flags.append('shape')
        if step['tracking_error_db'] is not None and abs(step['tracking_error_db']) >= tracking_flag_db:
            flags.append('level')
        step['verdict'] = 'clean' if not flags else '+'.join(flags) + '_changed'
        steps.append(step)

    shape_bad = worst_shape >= shape_flag_db
    track_bad = worst_track >= tracking_flag_db
    verdict = ('both' if shape_bad and track_bad else
               'level_dependent_shape' if shape_bad else
               'compression' if track_bad else 'clean')

    if verdict == 'clean':
        notes.append('response shape and level both track the volume control '
                     '-- no evidence of level-dependent processing')
    if shape_bad:
        notes.append('response SHAPE changes by up to %.1f dB across the volume '
                     'range -- a tune corrected at one volume will not be correct '
                     'at the others' % worst_shape)
    if track_bad:
        notes.append('measured level departs from the commanded level by up to '
                     '%.1f dB -- the signature of compression or limiting '
                     'somewhere in the chain' % worst_track)
    if verdict != 'clean' and not electrical:
        notes.append('CANNOT ATTRIBUTE from an acoustic capture: source processing '
                     'and driver compression produce the same relative signature. '
                     'Re-capture at the DSP input (electrical) to separate them.')
    return {'reference_index': ref, 'steps': steps, 'verdict': verdict,
            'attribution': ('source' if electrical else 'source_or_driver_compression'),
            'notes': notes}


# --------------------------------------------------------------------------
# FREQUENCY-DEPENDENT IMAGE POSITION (duplex theory, applied to a car)
#
# Standard car practice sets one delay per side from path length and calls
# imaging done. That is a single number for a mechanism that is not single:
#
#   * BELOW ~1.5 kHz the ear localizes by INTERAURAL TIME DIFFERENCE. Half a
#     wavelength still spans the head, so the phase/arrival difference is
#     unambiguous and dominant.
#   * ABOVE ~1.5 kHz the wavelength is shorter than the head, time cues
#     become ambiguous, and the head's own shadowing makes LEVEL DIFFERENCE
#     the dominant cue.
#
# One delay value cannot serve both regimes, so an image can sit centred at
# 2 kHz and pull left at 250 Hz -- a real, audible, extremely common fault
# that no conventional car measurement reports, because magnitude-vs-target
# and L/R level matching are both blind to it.
#
# WHAT THIS IS NOT: a calibrated localization model. Real localization
# involves the listener's own head, pinnae and head movement, none of which a
# microphone at the seat has. Read the output as "which way, how much, in
# which band" -- an ordering, not degrees of arc.

def band_itd_ild(freqs, left_db, right_db, left_phase_deg=None, right_phase_deg=None,
                 bands=((80, 160), (160, 315), (315, 630), (630, 1250),
                        (1250, 2500), (2500, 5000), (5000, 10000)),
                 min_bins=8):
    """Per-band interaural time and level difference between two solo captures.

    Inputs are solo-left and solo-right measured AT THE SAME seat position
    (the pair the workflow already asks for at intake). Phase is optional --
    without it, ITD is unavailable and only the level cue is reported.

    ITD is fitted, not differentiated: inside each band, the unwrapped phase
    difference is regressed against angular frequency and the slope taken as
    the effective arrival-time difference. A slope fit over a band is far more
    robust than a pointwise group delay, which amplifies measurement noise
    exactly where the phase is least trustworthy.

    Sign convention throughout: POSITIVE means the LEFT side leads (arrives
    earlier) or is louder -- i.e. positive pulls the image left. Phase is
    REW's: a delay of tau seconds is phase -360*f*tau degrees, the same
    exp(-j*w*tau) every other timing path in this file uses.

    Returns a list of per-band dicts: f_lo, f_hi, ild_db, itd_us (None without
    phase), and itd_fit_quality (0..1 -- a low value means the phase
    difference is not behaving like a delay in that band, so the ITD number
    should not be trusted). Quality is the better of the regression R^2 and a
    residual score (1 at a perfect fit, 0.5 at ~17 degrees RMS residual):
    R^2 alone reads EQUAL arrival as unusable, because a flat phase
    difference has no variance for a slope to explain."""
    freqs = np.asarray(freqs, dtype=float)
    ldb = np.asarray(left_db, dtype=float)
    rdb = np.asarray(right_db, dtype=float)
    # NaN marks bins with no usable data (outside the measured range, or
    # phase past its unwrap limit); they are skipped, never read.
    live = np.isfinite(ldb) & np.isfinite(rdb)
    dphi = None
    phase_live = np.zeros_like(live)
    if left_phase_deg is not None and right_phase_deg is not None:
        lph = np.asarray(left_phase_deg, dtype=float)
        rph = np.asarray(right_phase_deg, dtype=float)
        phase_live = live & np.isfinite(lph) & np.isfinite(rph)
        dphi = np.full_like(freqs, np.nan)
        dphi[phase_live] = (np.unwrap(np.deg2rad(lph[phase_live])) -
                            np.unwrap(np.deg2rad(rph[phase_live])))

    out = []
    for lo, hi in bands:
        in_band = (freqs >= lo) & (freqs <= hi)
        sel = in_band & live
        n = int(np.count_nonzero(sel))
        row = {'f_lo': float(lo), 'f_hi': float(hi), 'bins': n,
               'ild_db': None, 'itd_us': None, 'itd_fit_quality': None}
        if n < min_bins:
            out.append(row)
            continue
        row['ild_db'] = round(float(np.median(ldb[sel]) - np.median(rdb[sel])), 2)
        psel = in_band & phase_live
        if dphi is not None and np.count_nonzero(psel) >= min_bins:
            w = 2 * np.pi * freqs[psel]
            y = dphi[psel]
            # phi_L - phi_R = -w*(tau_L - tau_R), so the slope IS tau_R - tau_L:
            # positive when the right side arrives later, i.e. the left leads.
            A = np.vstack([w, np.ones_like(w)]).T
            slope, intercept = np.linalg.lstsq(A, y, rcond=None)[0]
            resid = y - (slope * w + intercept)
            ss_tot = float(np.sum((y - np.mean(y)) ** 2))
            r2 = 1.0 - float(np.sum(resid ** 2)) / ss_tot if ss_tot > 1e-12 else 0.0
            rms = float(np.sqrt(np.mean(resid ** 2)))
            resid_score = float(np.exp(-np.log(2.0) * (rms / np.deg2rad(17.0)) ** 2))
            row['itd_us'] = round(float(slope) * 1e6, 1)
            row['itd_fit_quality'] = round(max(0.0, min(1.0, max(r2, resid_score))), 2)
            # What a delay does NOT explain: the regression intercept (the
            # phase difference at 0 Hz), wrapped. 0 for a pure delay, 180 for
            # a polarity flip, about 90 for an all-pass or crossover asymmetry
            # between the sides. Its standard error assumes bins correlated
            # over ~1/12 octave, so a narrow band honestly reports "cannot tell".
            sw = float(np.sum((w - np.mean(w)) ** 2))
            n_eff = max(3.0, 12.0 * float(np.log2(hi / lo)))
            se_b = (rms * float(np.sqrt(np.mean(w ** 2) * len(w) / (sw * n_eff)))
                    if sw > 0.0 else float('inf'))
            off = float(np.degrees((intercept + np.pi) % (2 * np.pi) - np.pi))
            row['phase_offset_deg'] = round(off, 1)
            row['phase_offset_se_deg'] = (round(float(np.degrees(se_b)), 1)
                                          if np.isfinite(se_b) else None)
        out.append(row)
    return out


def image_pull(band_rows, ictd_full_scale_ms=1.0, icld_full_scale_db=16.0,
               min_fit_quality=0.5, flag_pull=0.15, phase_flag_deg=60.0, phase_max_hz=1000.0):
    """Predicted phantom-image position per band from INTER-CHANNEL cues.

    band_itd_ild measures the left and right LOUDSPEAKERS at one seat, so its
    numbers are inter-channel time and level differences (ICTD/ICLD), not
    interaural ones. Two loudspeakers form a phantom image by summing
    localization, which follows different numbers than a single source at
    the ears: about 1 ms of ICTD or about 15-17 dB of ICLD moves the image
    fully to one speaker (Lee & Rumsey 2013, "Level and time panning of
    phantom images for musical sources", JAES 61(12); De Sena et al. 2020,
    IEEE/ACM TASLP 28, arXiv:1907.11425), and the two cues trade -- a time
    lead can be offset by a level cut. There is no duplex crossover here: at
    low frequency an inter-channel LEVEL difference is exactly what creates a
    time difference at the ears (Blumlein), so level is fully effective in
    the bass, not a high-frequency-only cue.

    pull = ICLD / icld_full_scale_db + ICTD / ictd_full_scale_ms, clipped to
    [-1, 1]. An ICTD whose regression quality is below `min_fit_quality` is
    discarded rather than blended -- a phase difference that isn't behaving
    like a delay is not an arrival-time cue.

    Limits worth stating in any report: time panning is weak for continuous
    tones with a high fundamental (level panning is robust for all content),
    and inter-channel TIME changes with head position far faster than LEVEL
    does (about 0.29 ms per 10 cm sideways in a +/-30 deg layout), so a
    time-made centre is narrower in space than a level-made one.

    Returns dict:
      bands   -- per band: pull (-1 full right .. +1 full left), which cue
                 contributes more there, and the inputs it came from
      spread  -- max pull minus min pull across bands. THE headline number:
                 a stable image has a small spread regardless of where it
                 sits, while a large spread means the image is smeared across
                 frequency and no single delay or trim will fix it
      verdict -- 'stable' | 'pulled' (consistently off-centre, a delay/level
                 job -- see centre_steering) | 'smeared' (band-to-band
                 disagreement) | 'insufficient_data'
    """
    rows, pulls = [], []
    for r in band_rows:
        if r.get('ild_db') is None:
            continue
        p_lvl = float(r['ild_db']) / icld_full_scale_db
        p_time, usable = 0.0, False
        if r.get('itd_us') is not None and (r.get('itd_fit_quality') or 0.0) >= min_fit_quality:
            p_time = float(r['itd_us']) / 1000.0 / ictd_full_scale_ms
            usable = True
        pull = float(np.clip(p_lvl + p_time, -1.0, 1.0))
        if usable:
            cue = 'time' if abs(p_time) > abs(p_lvl) else 'level'
        else:
            cue = 'level (time cue unusable)' if r.get('itd_us') is not None else 'level only'
        conflict = abs(p_lvl-p_time) if usable else None
        split_cues = bool(usable and p_lvl*p_time < 0 and conflict > .25)
        rows.append({'f_lo': r['f_lo'], 'f_hi': r['f_hi'],
                     'pull': round(pull, 3), 'dominant_cue': cue,
                     'ild_db': r['ild_db'], 'itd_us': r.get('itd_us'),
                     'itd_fit_quality': r.get('itd_fit_quality'),
                     'cue_conflict': round(conflict,3) if usable else None,
                     'cue_split': split_cues,
                     'pull_level': round(p_lvl,3),
                     'pull_time': round(p_time,3) if usable else None,
                     'time_cue_used': usable,
                     'phase_offset_deg': r.get('phase_offset_deg'),
                     'side': 'left' if pull > 0.02 else 'right' if pull < -0.02 else 'centre'})
        pulls.append(pull)

    if not pulls:
        return {'bands': rows, 'spread': None, 'mean_pull': None,
                'verdict': 'insufficient_data', 'phase_split': [], 'cue_split': []}
    spread = float(max(pulls) - min(pulls))
    mean_pull = float(np.mean(pulls))
    verdict = ('smeared' if spread >= 2 * flag_pull else
               'pulled' if abs(mean_pull) >= flag_pull else 'stable')
    # Level and arrival time can both read "centred" while the two sides are
    # out of phase with each other (one side inverted, a one-sided all-pass,
    # mismatched crossovers): there is then no solid phantom centre at all.
    # Flag a band only when the offset clears the threshold by two standard
    # errors, and only up to ~1 kHz where inter-channel phase is the cue.
    split = []
    for r in band_rows:
        off, se = r.get('phase_offset_deg'), r.get('phase_offset_se_deg')
        if off is None or se is None:
            continue
        if (float(np.sqrt(r['f_lo'] * r['f_hi'])) <= phase_max_hz
                and abs(off) - 2.0 * se >= phase_flag_deg):
            split.append({'f_lo': r['f_lo'], 'f_hi': r['f_hi'], 'phase_offset_deg': off})
    if split and verdict != 'smeared':
        verdict = 'phase_split'
    return {'bands': rows, 'spread': round(spread, 3),
            'mean_pull': round(mean_pull, 3), 'verdict': verdict, 'phase_split': split,
            'cue_split': [row for row in rows if row['cue_split']]}


def centre_steering(band_rows, near_side, far_leads_ms=(0.0, 0.1, 0.2, 0.3, 0.4),
                    target_pull=0.0, ictd_full_scale_ms=1.0, icld_full_scale_db=16.0,
                    min_fit_quality=0.5, max_trim_db=8.0, fragile_ms=0.3):
    """Options for placing the phantom centre at an off-centre seat.

    Two established mechanisms, which trade against each other:
      * level only (ICLD) -- attenuate the near side until the image centres.
        Keeps L/R timing as aligned; costs near-side headroom and can tilt that
        side's tonal balance. Typically 5-8 dB in a car.
      * time + level (ICTD) -- also let the FAR side arrive slightly early
        (delay the near side a little more than equal-arrival). Part of the
        steering then comes from time, so the near side needs roughly half the
        cut for the same image (Resonalyze's manual: 0.2-0.3 ms buys 2-4 dB
        instead of 5-8 dB).
    Both act on the inter-channel model of `image_pull`, so the arithmetic is
    linear: a far lead of t ms adds t to every band's ICTD toward the far
    side; a near-side trim of g dB adds g to every band's ICLD the same way.

    near_side: 'right' for a right-hand-drive driver's seat, 'left' for LHD.
    Only bands with a usable time cue (fit quality >= min_fit_quality) can be
    steered by time; with none, only the level-only option is returned.

    Returns options (one per far lead, with the near-side trim that brings the
    mean pull to `target_pull`, the predicted per-band pulls and spread),
    `recommended` (the largest lead not past `fragile_ms` whose trim fits
    `max_trim_db`, else the smallest trim), and a robustness note. These are
    starting points for listening, never a write: inter-channel time changes
    about 0.29 ms per 10 cm of head movement while level barely moves, so a
    time-heavy centre is narrower in space."""
    if near_side not in ('left', 'right'):
        raise ValueError("near_side must be 'left' or 'right'")
    toward_far = 1.0 if near_side == 'right' else -1.0     # +pull = left
    usable = [r for r in band_rows if r.get('ild_db') is not None]
    if not usable:
        raise ValueError('no band carries a level difference to steer')
    timed = [r for r in usable if r.get('itd_us') is not None
             and (r.get('itd_fit_quality') or 0.0) >= min_fit_quality]
    leads = sorted(set(float(t) for t in far_leads_ms)) if timed else [0.0]

    def pulls_after(lead_ms, trim_db):
        out = []
        for r in usable:
            ild = float(r['ild_db']) + toward_far * trim_db
            p = ild / icld_full_scale_db
            if r in timed:
                p += (float(r['itd_us']) / 1000.0 + toward_far * lead_ms) / ictd_full_scale_ms
            out.append(float(np.clip(p, -1.0, 1.0)))
        return out

    options = []
    for lead in leads:
        # Linear model: solve the trim for the target mean, ignoring the clip,
        # then report what the clipped model predicts.
        base = []
        for r in usable:
            p = float(r['ild_db']) / icld_full_scale_db
            if r in timed:
                p += (float(r['itd_us']) / 1000.0 + toward_far * lead) / ictd_full_scale_ms
            base.append(p)
        trim = (target_pull - float(np.mean(base))) * icld_full_scale_db * toward_far
        after = pulls_after(lead, trim)
        options.append({
            'far_lead_ms': round(lead, 3),
            'near_side_trim_db': round(float(trim), 2),
            'mean_pull_after': round(float(np.mean(after)), 3),
            'spread_after': round(float(max(after) - min(after)), 3),
            'bands_after': [{'f_lo': r['f_lo'], 'f_hi': r['f_hi'], 'pull': round(p, 3)}
                            for r, p in zip(usable, after)],
            'within_trim_limit': bool(0.0 <= trim <= max_trim_db),
        })

    fitting = [o for o in options if o['within_trim_limit'] and o['far_lead_ms'] <= fragile_ms]
    if fitting:
        recommended = max(fitting, key=lambda o: o['far_lead_ms'])
    else:
        recommended = min(options, key=lambda o: abs(o['near_side_trim_db']))
    note = ('inter-channel time changes about 0.29 ms per 10 cm of head movement '
            'while level barely moves, so a centre made with more time is '
            'narrower in space; past ~%.1f ms the image becomes less certain. '
            'Treat these as starting points and confirm by ear with a mono vocal.'
            % fragile_ms)
    if any(o['spread_after'] >= 0.3 for o in options):
        note += (' The predicted spread stays large: the image is smeared across '
                 'frequency, which no single lead or trim fixes.')
    return {'near_side': near_side, 'options': options, 'recommended': recommended,
            'time_cue_bands': len(timed), 'robustness_note': note}


# --------------------------------------------------------------------------
# HELIX / AUDIOTEC-FISCHER CHANNEL PHASE CONTROL -- modelled from Resonalyze
# (github.com/DIMOSUS/Resonalyze, MIT, docs/tech/dsp-helix-phase-control.md),
# whose author measured it on a DSP ULTRA S over ~60 electrical sweeps: the
# PC-Tool "Phase" setting is ONE RBJ second-order all-pass with Q = 1 whose
# phase lag at the channel's CONFIGURED crossover (high-pass corner; the
# low-pass on a subwoofer channel) equals the dialled angle. 64 steps of
# 5.625 deg (grid measured on a sub channel, assumed elsewhere); the corner is
# capped at 3/16 of the processing rate (18 kHz at 96 kHz), so small angles on
# a high crossover deliver more than asked. STORAGE verified 2026-10-01 on a
# P SIX DSP MK2 (PC-Tool 4.80b): `P` on the delay tag, in degrees -- written
# only via a confirmed `phase_rotation` plan edit. That the P SIX builds the
# same filter is still to be confirmed with phase_control_check.
HELIX_PHASE_STEP_DEG = 360.0 / 64.0
HELIX_PHASE_MAX_DEG = 360.0 - HELIX_PHASE_STEP_DEG
HELIX_PHASE_MAX_CORNER_FRACTION = 3.0 / 16.0


def _ap2_lag_deg(corner_hz, reference_hz, sample_rate_hz):
    H = allpass_H(np.array([float(reference_hz)]), float(corner_hz), Q=1.0,
                  order=2, fs=float(sample_rate_hz))[0]
    lag = -np.degrees(np.angle(H))
    return lag + 360.0 if lag < 0 else lag


def helix_phase_rotation(angle_deg, reference_hz, sample_rate_hz, snap=True):
    """The all-pass the channel Phase control builds for `angle_deg`.

    reference_hz is the channel's configured crossover corner (as set, even
    if that filter is bypassed or its slope is OFF). Returns angle_deg (snapped
    to the 5.625 deg grid when `snap`), corner_hz (None when transparent),
    q (1.0), capped, and delivered_deg (the lag actually produced at the
    reference -- more than asked when the corner hit its ceiling)."""
    angle = float(angle_deg)
    if snap:
        angle = float(np.clip(round(angle / HELIX_PHASE_STEP_DEG) * HELIX_PHASE_STEP_DEG,
                              0.0, HELIX_PHASE_MAX_DEG))
    if angle <= 0 or reference_hz <= 0:
        return {'angle_deg': 0.0, 'corner_hz': None, 'q': 1.0, 'capped': False,
                'delivered_deg': 0.0}
    target = min(angle, HELIX_PHASE_MAX_DEG)
    high = sample_rate_hz * HELIX_PHASE_MAX_CORNER_FRACTION
    if _ap2_lag_deg(high, reference_hz, sample_rate_hz) >= target:
        corner, capped = high, True
    else:
        low = reference_hz / 64.0
        for _ in range(8):
            if _ap2_lag_deg(low, reference_hz, sample_rate_hz) >= target:
                break
            low /= 8.0
        for _ in range(100):
            mid = np.sqrt(low * high)
            if _ap2_lag_deg(mid, reference_hz, sample_rate_hz) >= target:
                low = mid
            else:
                high = mid
        corner, capped = float(np.sqrt(low * high)), False
    return {'angle_deg': round(angle, 3), 'corner_hz': round(float(corner), 1),
            'q': 1.0, 'capped': capped,
            'delivered_deg': round(float(_ap2_lag_deg(corner, reference_hz, sample_rate_hz)), 2)}


def helix_phase_rotation_H(freqs, angle_deg, reference_hz, sample_rate_hz, snap=True):
    """Complex response of the Phase control setting (unity where transparent)."""
    spec = helix_phase_rotation(angle_deg, reference_hz, sample_rate_hz, snap=snap)
    if spec['corner_hz'] is None:
        return np.ones(len(freqs), dtype=complex)
    return allpass_H(np.asarray(freqs, dtype=float), spec['corner_hz'], Q=1.0,
                     order=2, fs=float(sample_rate_hz))


def phase_control_check(freqs, before, after, angle_deg, reference_hz, sample_rate_hz,
                        band=None, tol_deg=3.0):
    """Does THIS unit build the all-pass helix_phase_rotation predicts?

    before/after: complex solo responses of ONE driver, same mic, same timing
    reference, Phase control at 0 and at `angle_deg`. Their ratio isolates the
    control's own phase. A pure delay between the two captures (timing-
    reference jitter) is fitted and removed and reported, then the residual
    against the model is the verdict: rms under `tol_deg` across the band
    (default reference/4 .. 4x reference, below 18 kHz) and the measured lag at
    the reference within tol_deg of the dialled angle -> 'consistent'."""
    f = np.asarray(freqs, dtype=float)
    lo, hi = band if band else (reference_hz / 4.0, min(reference_hz * 4.0, 18000.0))
    sel = (f >= lo) & (f <= hi) & (np.abs(before) > 0) & (np.abs(after) > 0)
    if np.count_nonzero(sel) < 8:
        raise ValueError('band holds too few usable bins')
    model = helix_phase_rotation_H(f, angle_deg, reference_hz, sample_rate_hz)
    measured = np.unwrap(np.angle(after[sel] / before[sel]))
    expected = np.unwrap(np.angle(model[sel]))
    resid = measured - expected
    resid -= 2 * np.pi * np.round(np.median(resid) / (2 * np.pi))
    w = np.abs(before[sel])
    A = np.vstack([2 * np.pi * f[sel], np.ones(np.count_nonzero(sel))]).T * w[:, None]
    (slope, offset), *_ = np.linalg.lstsq(A, resid * w, rcond=None)
    delay_ms = float(-slope * 1000.0)
    left = resid - (slope * 2 * np.pi * f[sel])
    left -= 2 * np.pi * np.round(np.average(left, weights=w) / (2 * np.pi))
    rms = float(np.degrees(np.sqrt(np.average(left ** 2, weights=w))))
    i = int(np.argmin(np.abs(f[sel] - reference_hz)))
    lag_ref = float((-np.degrees(measured[i] + slope * 2 * np.pi * f[sel][i])) % 360.0)
    spec = helix_phase_rotation(angle_deg, reference_hz, sample_rate_hz)
    consistent = rms <= tol_deg and abs((lag_ref - spec['delivered_deg'] + 180) % 360 - 180) <= tol_deg
    return {'rms_error_deg': round(rms, 2), 'removed_delay_ms': round(delay_ms, 4),
            'measured_at_reference_deg': round(lag_ref, 2),
            'model_at_reference_deg': spec['delivered_deg'],
            'model_corner_hz': spec['corner_hz'], 'consistent': bool(consistent),
            'band_hz': [round(lo, 1), round(hi, 1)]}


# --------------------------------------------------------------------------
# JUNCTION READ-OUTS -- the phase-alignment score and sum loss Resonalyze
# reports per crossover (docs/tech/junction-phase-and-group-placement.md),
# field-validated there on 20 junctions in 8 cars. Inputs are complex solo
# responses on a shared time base, ideally through a direct-sound window
# (decay.fdw_response): above ~1 kHz the full-window phase is decorrelated by
# the cabin (a correctly tuned tweeter junction tops out near 0.69 through the
# full window vs 0.93 through an 8-cycle window, in that archive).
def junction_phase_score(freqs, lower, upper, crossover_hz, band_oct=1.0,
                         weight_gate_db=30.0, sweep_periods=1.25, steps_per_period=128,
                         flip_advantage=0.05, rival_separation_periods=0.4,
                         min_alignable=0.5, min_consistency=0.5, phase_window_oct=1.0 / 6.0):
    """How in phase two adjacent drivers are across their handover.

    score(dt) = sum(w cos(dphi - 2 pi f dt)) / sum(w), w = |lower||upper|,
    over +/- band_oct around the crossover, bins more than weight_gate_db
    under the band's strongest excluded. 1 = in phase, -1 = inverted. One
    sweep of an extra delay dt on the LOWER channel gives both polarities
    (inverting negates every cross-phase). A flip is recommended only when it
    beats the kept polarity by `flip_advantage`; `lobe_margin` is how far the
    best same-polarity rival lobe (>= 0.4 period away) trails the winner --
    near 0 means a whole-period hop cannot be ruled out. `phase_at_fc_deg` is
    the local weighted circular mean (lower minus upper) over +/-1/12 oct,
    with `consistency` 0..1; below 0.5 a notch sits at the handover and that
    angle means nothing. Below `min_alignable` best score the band is too
    incoherent for any delay to be trusted (recommendation withheld)."""
    f = np.asarray(freqs, dtype=float)
    lo_f, hi_f = crossover_hz / 2 ** band_oct, crossover_hz * 2 ** band_oct
    sel = (f >= lo_f) & (f <= hi_f)
    w = np.abs(lower) * np.abs(upper)
    if np.any(sel):
        wmax = float(np.max(w[sel]))
        sel &= w >= wmax * 10 ** (-weight_gate_db / 20.0)
    if np.count_nonzero(sel) < 8:
        return None
    fs_, ws = f[sel], w[sel]
    dphi = np.angle(lower[sel] * np.conj(upper[sel]))

    def score(dt):
        return float(np.sum(ws * np.cos(dphi - 2 * np.pi * fs_ * dt)) / np.sum(ws))

    period = 1.0 / crossover_hz
    n = int(round(2 * sweep_periods * steps_per_period))
    grid = np.linspace(-sweep_periods * period, sweep_periods * period, n + 1)
    vals = np.array([score(t) for t in grid])

    def refine(i, sign):
        if 0 < i < len(grid) - 1:
            y0, y1, y2 = sign * vals[i - 1], sign * vals[i], sign * vals[i + 1]
            den = y0 - 2 * y1 + y2
            off = 0.5 * (y0 - y2) / den if abs(den) > 1e-15 else 0.0
            t = grid[i] + float(np.clip(off, -1, 1)) * (grid[1] - grid[0])
        else:
            t = grid[i]
        return t, sign * score(t)

    t_keep, s_keep = refine(int(np.argmax(vals)), 1.0)
    t_flip, s_flip = refine(int(np.argmin(vals)), -1.0)
    invert = s_flip > s_keep + flip_advantage
    best_t, best_s = (t_flip, s_flip) if invert else (t_keep, s_keep)
    sign = -1.0 if invert else 1.0
    far = np.abs(grid - best_t) >= rival_separation_periods * period
    interior = np.r_[False, (sign * vals[1:-1] >= sign * vals[:-2]) &
                     (sign * vals[1:-1] >= sign * vals[2:]), False]
    rivals = sign * vals[far & interior]
    lobe_margin = float(best_s - np.max(rivals)) if rivals.size else float('nan')

    win = (fs_ >= crossover_hz / 2 ** (phase_window_oct / 2)) &           (fs_ <= crossover_hz * 2 ** (phase_window_oct / 2))
    if np.any(win):
        vec = np.sum(ws[win] * np.exp(1j * dphi[win])) / np.sum(ws[win])
        consistency = float(np.abs(vec))
        phase_fc = float(np.degrees(np.angle(vec)))
    else:
        consistency, phase_fc = 0.0, None
    alignable = best_s >= min_alignable
    return {
        'crossover_hz': float(crossover_hz),
        'current_score': round(score(0.0), 3),
        'best_score': round(best_s, 3),
        'opposite_polarity_score': round(s_keep if invert else s_flip, 3),
        'best_extra_delay_ms': round(best_t * 1000.0, 4) if alignable else None,
        'recommend_invert': bool(invert and alignable),
        'polarity_ambiguous': bool(abs(s_flip - s_keep) <= flip_advantage),
        'lobe_margin': round(lobe_margin, 3),
        'phase_at_fc_deg': None if (phase_fc is None or consistency < min_consistency)
                           else round(phase_fc, 1),
        'consistency': round(consistency, 3),
        'alignable': bool(alignable),
        'bins': int(np.count_nonzero(sel)),
        'note': ('extra delay applies to the LOWER channel relative to its current '
                 'setting (negative = advance it, i.e. delay the upper one instead)'),
    }


def delay_consensus(freqs, lower, upper, crossover_hz, band_oct=1.0, min_tolerance_ms=0.02,
                    tolerance_periods=1.0 / 16.0):
    """One delay recommendation from four independent estimators, with the
    agreement between them made explicit.

    All four answer "how much extra delay should the LOWER channel get?"
    (negative = delay the UPPER channel by that much instead), over +/-band_oct
    around the crossover:
      * junction_phase_score  -- the weighted phase-alignment optimum
      * polarity_delay_search -- the summed-magnitude optimum (its B-side
                                 correction, sign-converted)
      * estimate_delay_xcorr  -- GCC cross-correlation peak (only if reliable)
      * phase_slope_fit       -- straight-line fit of the cross-phase; blind to
                                 whole-period hops, so it checks the lobe the
                                 others picked
    The consensus is the median of the estimates; one `agrees` when it sits
    within the tolerance (max(min_tolerance_ms, period/16) -- a sub junction
    tolerates a millisecond, a tweeter junction hundredths). Confidence: 'high'
    when >= 3 agree, the junction is alignable and its lobe margin >= 0.05;
    'medium' when >= 2 agree; otherwise 'low', and no number is recommended.
    Polarity: invert only when the junction score and the magnitude search
    both choose it.

    Gross-offset guard: the phase estimators only search about one period
    each way, so a timing-reference error of several periods (a lost acoustic
    reference, REW locking onto the wrong cycle) would alias onto a lobe and
    look confident. A wide envelope cross-correlation (+/- max(20 ms, 3
    periods)) times where the energy really arrives; if that is more than
    1.25 periods away, `timing_suspect` is set, confidence is 'low' and no
    number is recommended -- check the timing reference first."""
    f = np.asarray(freqs, dtype=float)
    lo_f, hi_f = crossover_hz / 2 ** band_oct, crossover_hz * 2 ** band_oct
    band = (max(lo_f, f[0]), min(hi_f, f[-1]))
    period_ms = 1000.0 / crossover_hz
    tol = max(min_tolerance_ms, tolerance_periods * period_ms)
    estimates = []

    js = junction_phase_score(f, lower, upper, crossover_hz, band_oct=band_oct)
    if js and js['best_extra_delay_ms'] is not None:
        estimates.append({'method': 'junction_phase_score',
                          'extra_delay_lower_ms': float(js['best_extra_delay_ms'])})
    pds = polarity_delay_search(f, lower, upper, band, max_delay_ms=max(1.5, 1.25 * period_ms),
                                damage_band=band, cross_check=False)
    estimates.append({'method': 'polarity_delay_search',
                      'extra_delay_lower_ms': -float(pds['delay_ms_B'])})
    try:
        xc = estimate_delay_xcorr(f, lower, upper, band, max_delay_ms=max(5.0, 2 * period_ms))
        if xc['reliable']:
            estimates.append({'method': 'estimate_delay_xcorr',
                              'extra_delay_lower_ms': -float(xc['delay_ms'])})
    except ValueError:
        xc = None
    sel = (f >= band[0]) & (f <= band[1])
    w = np.abs(lower[sel]) * np.abs(upper[sel])
    if np.count_nonzero(sel) >= 8 and np.sum(w) > 0:
        dphi = np.unwrap(np.angle(lower[sel] * np.conj(upper[sel])))
        if js and js['recommend_invert']:
            dphi = np.unwrap(np.angle(-lower[sel] * np.conj(upper[sel])))
        A = np.vstack([2 * np.pi * f[sel], np.ones(np.count_nonzero(sel))]).T
        sw = np.sqrt(w / np.max(w))
        slope = np.linalg.lstsq(A * sw[:, None], dphi * sw, rcond=None)[0][0]
        estimates.append({'method': 'phase_slope_fit',
                          'extra_delay_lower_ms': float(slope * 1000.0)})

    gross = None
    try:
        wide = estimate_delay_xcorr(f, lower, upper, band,
                                    max_delay_ms=max(20.0, 3.0 * period_ms), n_uniform=16384)
        if wide['reliable']:
            gross = -float(wide['delay_ms'])
    except ValueError:
        pass
    timing_suspect = bool(gross is not None and abs(gross) > 1.25 * period_ms + tol)

    values = np.array([e['extra_delay_lower_ms'] for e in estimates])
    consensus = float(np.median(values)) if values.size else None
    for e in estimates:
        e['extra_delay_lower_ms'] = round(e['extra_delay_lower_ms'], 4)
        e['agrees'] = bool(consensus is not None and abs(e['extra_delay_lower_ms'] - consensus) <= tol)
    agreeing = sum(e['agrees'] for e in estimates)
    alignable = bool(js and js['alignable'])
    margin = js['lobe_margin'] if js else float('nan')
    if timing_suspect:
        confidence = 'low'
    elif agreeing >= 3 and alignable and margin == margin and margin >= 0.05:
        confidence = 'high'
    elif agreeing >= 2 and alignable:
        confidence = 'medium'
    else:
        confidence = 'low'
    invert = bool(js and js['recommend_invert'] and pds['polarity_flip_B'])
    spread = float(values.max() - values.min()) if values.size else None
    return {'crossover_hz': float(crossover_hz),
            'extra_delay_lower_ms': None if consensus is None else round(consensus, 4),
            'recommended_extra_delay_lower_ms': (None if confidence == 'low' or consensus is None
                                                 else round(consensus, 4)),
            'invert': invert,
            'polarity_agreement': bool(js and js['recommend_invert'] == bool(pds['polarity_flip_B'])),
            'confidence': confidence, 'agreeing_estimators': agreeing,
            'spread_ms': None if spread is None else round(spread, 4),
            'agreement_tolerance_ms': round(tol, 4), 'estimates': estimates,
            'lobe_margin': margin, 'alignable': alignable,
            'timing_suspect': timing_suspect,
            # same convention as extra_delay_lower_ms (+ = the upper arrives late)
            'gross_offset_ms': None if gross is None else round(gross, 3),
            'note': ('extra delay for the LOWER channel relative to its current setting; '
                     'a negative value means delay the UPPER channel by that amount instead')}


def peaking_H(freqs, f0, Q, gain_db, fs=FS):
    """Complex RBJ peaking response (peaking_db is its magnitude). A bell near
    a crossover moves that driver's phase too, which the junction sees."""
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / fs
    al = np.sin(w0) / (2 * Q)
    b0, b1, b2 = 1 + al * A, -2 * np.cos(w0), 1 - al * A
    a0, a1, a2 = 1 + al / A, -2 * np.cos(w0), 1 - al / A
    w = 2 * np.pi * np.asarray(freqs, dtype=float) / fs
    z1, z2 = np.exp(-1j * w), np.exp(-2j * w)
    return (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)


def shelf_H(freqs, kind, f0, Q, gain_db, fs=FS):
    """Complex RBJ shelf response ('low' or 'high'); magnitude matches
    low_shelf_db / high_shelf_db."""
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / fs
    cw, al = np.cos(w0), np.sin(w0) / (2 * Q)
    sA = 2 * np.sqrt(A) * al
    if kind == 'low':
        b0 = A * ((A + 1) - (A - 1) * cw + sA)
        b1 = 2 * A * ((A - 1) - (A + 1) * cw)
        b2 = A * ((A + 1) - (A - 1) * cw - sA)
        a0 = (A + 1) + (A - 1) * cw + sA
        a1 = -2 * ((A - 1) + (A + 1) * cw)
        a2 = (A + 1) + (A - 1) * cw - sA
    elif kind == 'high':
        b0 = A * ((A + 1) + (A - 1) * cw + sA)
        b1 = -2 * A * ((A - 1) + (A + 1) * cw)
        b2 = A * ((A + 1) + (A - 1) * cw - sA)
        a0 = (A + 1) - (A - 1) * cw + sA
        a1 = 2 * ((A - 1) - (A + 1) * cw)
        a2 = (A + 1) - (A - 1) * cw - sA
    else:
        raise ValueError("shelf kind must be 'low' or 'high'")
    w = 2 * np.pi * np.asarray(freqs, dtype=float) / fs
    z1, z2 = np.exp(-1j * w), np.exp(-2j * w)
    return (b0 + b1 * z1 + b2 * z2) / (a0 + a1 * z1 + a2 * z2)


CHAIN_CHANGE_KEYS = ('delay_ms', 'invert', 'gain_db', 'phase_deg', 'phase_reference_hz',
                     'allpass', 'peq', 'shelves', 'crossover')


def chain_response(freqs, fs=FS, delay_ms=0.0, invert=False, gain_db=0.0,
                   phase_deg=None, phase_reference_hz=None, allpass=(), peq=(), shelves=(),
                   crossover=()):
    """Complex response of the CHANGES a candidate makes to one channel.

    Measurements already include the tune that was loaded; this is what a
    candidate adds on top: delay (ms, positive = later), polarity, gain, the
    channel Phase control (angle + that channel's crossover reference),
    all-passes [(F, Q, order)], PEQ bells [(F, Q, G)], shelves
    [(kind, F, Q, G)] and ADVISORY crossover changes [{'kind', 'from', 'to'}]
    (crossover_change_H -- modelled, never written), realized at the DSP's
    rate `fs`."""
    f = np.asarray(freqs, dtype=float)
    H = np.ones(len(f), dtype=complex)
    if gain_db:
        H *= 10 ** (float(gain_db) / 20.0)
    if delay_ms:
        H *= np.exp(-2j * np.pi * f * float(delay_ms) / 1000.0)
    if invert:
        H *= -1.0
    if phase_deg:
        if not phase_reference_hz:
            raise ValueError('phase_deg needs phase_reference_hz (the channel crossover '
                             'the Phase control is stated at)')
        H *= helix_phase_rotation_H(f, phase_deg, phase_reference_hz, fs)
    for F, Q, order in allpass:
        H *= allpass_H(f, float(F), float(Q), order=int(order), fs=fs)
    for F, Q, G in peq:
        H *= peaking_H(f, float(F), float(Q), float(G), fs)
    for kind, F, Q, G in shelves:
        H *= shelf_H(f, kind, float(F), float(Q), float(G), fs)
    for change in crossover:
        H *= crossover_change_H(f, change, fs=fs)[0]
    return H


def probe_variants(freqs, drivers, junctions, variants, fs=FS,
                   sum_bands=((40, 160), (160, 630), (630, 2500), (2500, 10000), (10000, 16000)),
                   better_score=0.01, worse_score=-0.01, worse_loss_db=-0.25,
                   pairs=(), lr_band=(300.0, 5000.0), lr_worse_db=0.5):
    """Evaluate candidate changes deterministically, before anything is written.

    drivers: {name: complex response} measured on ONE time base (one side's
    drivers plus any shared sub). junctions: [(lower, upper, crossover_hz)].
    variants: [{'name', 'changes': {driver: {chain_response kwargs}}}]. A
    'baseline' (no change) is always evaluated first.

    For every variant and EVERY junction -- a channel hands over twice -- it
    reports the phase-alignment score and sum loss and their change against
    the baseline, which junctions the variant touches, how the summed
    response moves per band (ERB-smoothed, dB vs baseline), the largest boost
    its chains add, and a plain verdict. Prediction, not measurement: the
    winner still goes through a plan and a re-measure. (Resonalyze's "probe"
    idea: the agent asks, deterministic code answers.)

    pairs: [(left_driver, right_driver)] whose L/R balance must not get
    worse: the RMS of their ERB-smoothed level difference over lr_band is
    reported, and a rise of more than lr_worse_db marks the variant worse
    even when every junction improved -- a better handover that moves the
    vocal image is not a better tune. Each variant also gets a
    recommendation: 'candidate' (better somewhere touched, worse nowhere),
    'tradeoff' (better and worse), 'reject' (only worse), or 'no gain'.
    Crossover changes in a variant are ADVISORY: crossover_lift_db reports
    how far a change lifts output below the measured corner, where the
    export holds little but stopband."""
    f = np.asarray(freqs, dtype=float)
    names = set(drivers)
    for lo, up, _fc in junctions:
        if lo not in names or up not in names:
            raise ValueError('junction %s-%s names an unknown driver' % (lo, up))
    pairs = [tuple(p) for p in pairs]
    for left, right in pairs:
        if left not in names or right not in names:
            raise ValueError('pair %s/%s names an unknown driver' % (left, right))
    lr_sel = (f >= lr_band[0]) & (f <= lr_band[1])
    for v in variants:
        for drv, change in v.get('changes', {}).items():
            if drv not in names:
                raise ValueError('variant %r changes unknown driver %r' % (v.get('name'), drv))
            unknown = set(change) - set(CHAIN_CHANGE_KEYS)
            if unknown:
                raise ValueError('variant %r: unknown change(s) %s (allowed: %s)'
                                 % (v.get('name'), sorted(unknown), ', '.join(CHAIN_CHANGE_KEYS)))

    def evaluate(changes):
        chains = {n: chain_response(f, fs, **changes.get(n, {})) for n in drivers}
        proc = {n: drivers[n] * chains[n] for n in drivers}
        rows = []
        for lo, up, fc in junctions:
            ps = junction_phase_score(f, proc[lo], proc[up], fc)
            sl = junction_sum_loss(f, proc[lo], proc[up], (fc / 2.0, fc * 2.0))
            rows.append({'id': '%s-%s' % (lo, up), 'crossover_hz': float(fc),
                         'phase_score': ps['current_score'] if ps else None,
                         'best_extra_delay_ms': ps['best_extra_delay_ms'] if ps else None,
                         'recommend_invert': ps['recommend_invert'] if ps else None,
                         'sum_loss_db': sl['average_db'], 'sum_dip_db': sl['dip_db']})
        total = sum(proc.values())
        boost = max((float(np.max(20 * np.log10(np.abs(chains[n]) + 1e-12)))
                     for n in changes), default=0.0)
        lr = []
        for left, right in pairs:
            d = erb_smooth(f, 20 * np.log10(np.abs(proc[left]) + 1e-12)
                           - 20 * np.log10(np.abs(proc[right]) + 1e-12))
            lr.append(float(np.sqrt(np.mean(d[lr_sel] ** 2))) if np.any(lr_sel) else None)
        return rows, 20 * np.log10(np.abs(total) + 1e-12), boost, lr

    base_rows, base_sum, _, base_lr = evaluate({})
    out = []
    for v in [{'name': 'baseline', 'changes': {}}] + list(variants):
        changes = v.get('changes', {})
        rows, sum_db, boost, lr = evaluate(changes)
        touched = set(changes)
        better, worse = [], []
        for row, base in zip(rows, base_rows):
            lo, up = row['id'].split('-', 1)
            row['touched'] = lo in touched or up in touched
            d_score = (None if row['phase_score'] is None or base['phase_score'] is None
                       else round(row['phase_score'] - base['phase_score'], 3))
            d_loss = round(row['sum_loss_db'] - base['sum_loss_db'], 3)
            row['delta_phase_score'] = d_score
            row['delta_sum_loss_db'] = d_loss
            if row['touched']:
                if (d_score is not None and d_score < worse_score) or d_loss < worse_loss_db:
                    worse.append(row['id'])
                elif d_score is not None and d_score > better_score and d_loss >= -0.1:
                    better.append(row['id'])
        delta = erb_smooth(f, sum_db - base_sum)
        bands = []
        for lo_hz, hi_hz in sum_bands:
            sel = (f >= lo_hz) & (f <= hi_hz)
            if np.any(sel):
                bands.append({'band_hz': [lo_hz, hi_hz],
                              'mean_change_db': round(float(np.mean(delta[sel])), 2),
                              'max_abs_change_db': round(float(np.max(np.abs(delta[sel]))), 2)})
        touched_ids = [r['id'] for r in rows if r['touched']]
        lr_rows, lr_worse = [], []
        for (left, right), now, base in zip(pairs, lr, base_lr):
            delta_lr = None if now is None or base is None else round(now - base, 2)
            lr_rows.append({'pair': '%s/%s' % (left, right),
                            'rms_difference_db': None if now is None else round(now, 2),
                            'delta_db': delta_lr})
            if delta_lr is not None and delta_lr > lr_worse_db:
                lr_worse.append('%s/%s' % (left, right))
        xo_lift = None
        for change in changes.values():
            for xo in change.get('crossover', ()):
                lift = crossover_change_H(f, xo, fs=fs)[1]
                xo_lift = lift if xo_lift is None else max(xo_lift, lift)
        if not changes:
            verdict = 'reference'
        elif not touched_ids:
            verdict = 'touches no junction'
        elif worse and not better:
            verdict = ('worse at ALL %d touched junctions' % len(touched_ids)
                       if len(worse) == len(touched_ids) else 'worse at %s' % ', '.join(worse))
        elif better and not worse:
            verdict = ('better at ALL %d touched junctions' % len(touched_ids)
                       if len(better) == len(touched_ids) else 'better at %s' % ', '.join(better))
        elif better and worse:
            verdict = 'mixed: better at %s, worse at %s' % (', '.join(better), ', '.join(worse))
        else:
            verdict = 'no material change at the touched junctions'
        if lr_worse:
            verdict += '; L/R balance worse at %s' % ', '.join(lr_worse)
        if not changes:
            recommendation = 'reference'
        elif better and not (worse or lr_worse):
            recommendation = 'candidate'
        elif better:
            recommendation = 'tradeoff'
        elif worse or lr_worse:
            recommendation = 'reject'
        else:
            recommendation = 'no gain'
        row = {'name': v.get('name', 'variant'), 'changes': changes,
               'touched_junctions': touched_ids, 'junctions': rows,
               'sum_change_by_band': bands, 'lr_balance': lr_rows,
               'max_chain_boost_db': round(boost, 2), 'verdict': verdict,
               'recommendation': recommendation}
        if xo_lift is not None:
            row['crossover_advisory'] = True
            row['crossover_lift_db'] = round(xo_lift, 1)
        out.append(row)
    return out


def junction_sum_loss(freqs, a, b, band, weighted=True):
    """dB the phase-aware sum falls short of perfect coherent addition.

    loss(f) = 20log10|a+b| - 20log10(|a|+|b|): 0 dB is ideal addition at this
    position, negative is cancellation. Unlike interference_audit (measured
    together vs power sum) it needs only the two complex solos. It moves with
    the two drivers' LEVEL ratio as much as with their phase, so it never
    settles a phase question alone -- read it beside junction_phase_score.
    Returns average_db (weighted by |a||b| when `weighted`) and dip_db (worst)."""
    f = np.asarray(freqs, dtype=float)
    sel = (f >= band[0]) & (f <= band[1])
    if not np.any(sel):
        raise ValueError('band does not overlap the frequency axis')
    num = np.abs(a[sel] + b[sel])
    den = np.abs(a[sel]) + np.abs(b[sel])
    loss = 20 * np.log10(np.maximum(num, 1e-12) / np.maximum(den, 1e-12))
    w = (np.abs(a[sel]) * np.abs(b[sel])) if weighted else np.ones_like(loss)
    avg = float(np.sum(w * loss) / np.sum(w)) if np.sum(w) > 0 else float(np.mean(loss))
    i = int(np.argmin(loss))
    return {'average_db': round(avg, 3), 'dip_db': round(float(loss[i]), 2),
            'dip_hz': round(float(f[sel][i]), 1)}


# --------------------------------------------------------------------------
# CROSSOVER WHAT-IF (advisory only). Crossovers are never written by this
# skill, but where the acoustic handover could be improved by a different
# corner or slope, the user deserves to hear that -- with a prediction. The
# exports were measured THROUGH the current crossover, so a candidate is
# modelled exactly like any other change: multiply by H_new / H_old.
# Below the old corner the measurement is mostly stopband and noise; lifting
# it by more than a few dB invents data, so the ratio is capped and the
# uncapped lift is reported.
CROSSOVER_FAMILIES = ('LR', 'BW')


def crossover_H(freqs, kind, family, slope_db_oct, hz, fs=FS):
    """Complex response of one Helix-style crossover section, realized at fs.

    kind 'hp' | 'lp'; family 'LR' (Linkwitz-Riley: a squared Butterworth, 12,
    24, 36 or 48 dB/oct) or 'BW' (Butterworth, any multiple of 6 dB/oct).
    Bessel and Self-define are refused: how the Helix normalizes them is not
    verified, and a guessed corner would mislead exactly where it matters."""
    from scipy import signal
    if kind not in ('hp', 'lp'):
        raise ValueError("crossover kind must be 'hp' or 'lp'")
    family = str(family).upper()
    slope = int(round(float(slope_db_oct)))
    if slope <= 0 or slope % 6:
        raise ValueError('slope_db_oct must be a positive multiple of 6, got %r' % slope_db_oct)
    hz = float(hz)
    if not 0.0 < hz < fs / 2.0:
        raise ValueError('crossover frequency %g Hz outside 0..fs/2' % hz)
    order = slope // 6
    btype = 'highpass' if kind == 'hp' else 'lowpass'
    f = np.asarray(freqs, dtype=float)
    if family == 'BW':
        sos = signal.butter(order, hz, btype=btype, fs=fs, output='sos')
        _w, H = signal.sosfreqz(sos, worN=f, fs=fs)
    elif family == 'LR':
        if order % 2:
            raise ValueError('Linkwitz-Riley slopes are 12, 24, 36 or 48 dB/oct')
        sos = signal.butter(order // 2, hz, btype=btype, fs=fs, output='sos')
        _w, h = signal.sosfreqz(sos, worN=f, fs=fs)
        H = h * h
    else:
        raise ValueError('crossover family %r is not modelled (choose from %s; Bessel and '
                         'Self-define are unverified on the Helix)'
                         % (family, ', '.join(CROSSOVER_FAMILIES)))
    return np.asarray(H, dtype=complex)


def crossover_change_H(freqs, change, fs=FS, max_lift_db=12.0):
    """H_new / H_old for one crossover change, with the lift capped.

    change: {'kind': 'hp'|'lp', 'from': {'family', 'slope_db_oct', 'hz'},
    'to': {...}}. Returns (H, uncapped_max_lift_db)."""
    for key in ('kind', 'from', 'to'):
        if key not in change:
            raise ValueError('crossover change needs %r' % key)
    old = crossover_H(freqs, change['kind'], fs=fs, **_xo_args(change['from']))
    new = crossover_H(freqs, change['kind'], fs=fs, **_xo_args(change['to']))
    ratio = new / np.where(np.abs(old) < 1e-12, 1e-12, old)
    lift = 20 * np.log10(np.abs(ratio) + 1e-300)
    cap = 10 ** (max_lift_db / 20.0)
    mag = np.abs(ratio)
    ratio = np.where(mag > cap, ratio / np.maximum(mag, 1e-300) * cap, ratio)
    return ratio, float(np.max(lift))


def _xo_args(spec):
    unknown = set(spec) - {'family', 'slope_db_oct', 'hz'}
    if unknown or not {'family', 'slope_db_oct', 'hz'} <= set(spec):
        raise ValueError("a crossover section is {'family', 'slope_db_oct', 'hz'}, got %r" % spec)
    return {'family': spec['family'], 'slope_db_oct': spec['slope_db_oct'], 'hz': spec['hz']}


# --------------------------------------------------------------------------
# LEVEL-MATCHED COMPARISON. A louder version of the same tune is reliably
# preferred in a quick A/B, so an EQ change that is mostly cuts tends to lose
# a listening test it should win. Before two versions are compared by ear,
# their broadband loudness at the seat must be matched.
def loudness_change_db(freqs, before_db, after_db, band=(40.0, 16000.0)):
    """Broadband loudness of after relative to before, in dB (positive =
    after is louder), at the measured seat.

    Power average over `band` with the audibility weighting, on a log grid
    (equal weight per octave, i.e. pink-noise programme). A comparison
    matching estimate -- confirm by ear at the user's normal volume, never a
    loudness model to report as a measurement."""
    f = np.asarray(freqs, dtype=float)
    sel = (f >= band[0]) & (f <= band[1])
    b = np.asarray(before_db, dtype=float)[sel]
    a = np.asarray(after_db, dtype=float)[sel]
    ok = np.isfinite(a) & np.isfinite(b)
    if not np.any(ok):
        raise ValueError('no finite data in the loudness band')
    w = audibility_weight(f[sel][ok])
    ref = np.max(b[ok])
    p0 = np.sum(w * 10 ** ((b[ok] - ref) / 10.0))
    p1 = np.sum(w * 10 ** ((a[ok] - ref) / 10.0))
    return float(10 * np.log10(p1 / p0))


# --------------------------------------------------------------------------
# BASS BALANCE. The sub-to-front level is one of the most audible decisions
# in a car and it is a LEVEL decision, not an EQ one: correcting a whole
# region's offset with bells wastes filters and phase. Report it per band
# against the anchored target so the level question is asked explicitly.
BASS_BANDS = ((25.0, 50.0), (50.0, 80.0), (80.0, 160.0), (160.0, 300.0))


def bass_balance(freqs, dev_db, support=None, bands=BASS_BANDS, level_flag_db=2.0):
    """Median anchored deviation per bass band, and whether the low end as a
    whole sits off target (a sub/midbass LEVEL question).

    Returns {'bands': [{'band_hz', 'deviation_db' or None}], 'sub_region_db'
    (25-80 Hz), 'midbass_region_db' (80-300 Hz), 'verdict'}. verdict is
    'balanced', 'bass_heavy', 'bass_light' or 'unmeasured'."""
    f = np.asarray(freqs, dtype=float)
    sm = erb_smooth(f, np.asarray(dev_db, dtype=float))
    live = np.ones_like(f, dtype=bool) if support is None else np.asarray(support, dtype=bool)

    def region(lo, hi):
        sel = (f >= lo) & (f <= hi) & live
        return round(float(np.median(sm[sel])), 2) if np.count_nonzero(sel) >= 4 else None

    rows = [{'band_hz': [lo, hi], 'deviation_db': region(lo, hi)} for lo, hi in bands]
    sub, mid = region(25.0, 80.0), region(80.0, 300.0)
    if sub is None:
        verdict = 'unmeasured'
    elif sub >= level_flag_db:
        verdict = 'bass_heavy'
    elif sub <= -level_flag_db:
        verdict = 'bass_light'
    else:
        verdict = 'balanced'
    return {'bands': rows, 'sub_region_db': sub, 'midbass_region_db': mid,
            'verdict': verdict}


# --------------------------------------------------------------------------
# REFINE AN EXISTING BANK. propose fits NEW bands to whatever the measured
# system does -- which already includes every filter in the tune. Run on an
# already-tuned car it can only stack more filters on top. This starts from
# the bank the measurement was taken through and asks, per filter: keep it,
# relax it, re-fit it in place, remove it -- or add one where something real
# is left. Every prediction is dev + cascade(new bank) - cascade(old bank):
# the measured filters are never applied a second time.
def tilt_vs_target(freqs, measured_db, target_db, band=(120.0, 10000.0), split_hz=1000.0,
                   flag=0.3):
    """Measured minus target tilt (dB/oct) over the usual band and over its
    top part alone. One slope across 120 Hz-10 kHz is steered by a bass or
    low-mid excess: a response that is bright above 1 kHz but heavy below 300 Hz
    reads "darker than the target". `conflict` is True when the two readings
    disagree in sign by more than `flag` -- then the full-band reading must not
    be used to choose a target tilt."""
    def rel(b):
        return (measure_tilt(freqs, measured_db, band=b)['tilt_db_per_oct']
                - measure_tilt(freqs, target_db, band=b)['tilt_db_per_oct'])
    full, top = float(rel(band)), float(rel((split_hz, band[1])))
    return {'full_band_db_per_oct': round(full, 2), 'top_db_per_oct': round(top, 2),
            'top_from_hz': float(split_hz),
            'conflict': bool((full <= -flag and top >= flag) or (full >= flag and top <= -flag))}


TREBLE_BANDS = ((3000.0, 6000.0), (6000.0, 10000.0), (10000.0, 16000.0))


def treble_balance(freqs, dev_db, support=None, bands=TREBLE_BANDS, level_flag_db=2.0):
    """Median anchored deviation per treble band, and whether the top end as a
    whole sits off target -- a tweeter LEVEL question before an EQ one, the
    mirror of bass_balance. 'treble_heavy' / 'treble_light' need the whole
    3-16 kHz median past level_flag_db with at least two of the three bands
    on that side by 1 dB and none on the other side by 1 dB (so one peak or
    one dip does not read as a level error)."""
    f = np.asarray(freqs, dtype=float)
    d = np.asarray(dev_db, dtype=float)
    live = np.isfinite(d) if support is None else (np.asarray(support, dtype=bool) & np.isfinite(d))
    rows, meds = [], []
    for lo, hi in bands:
        sel = live & (f >= lo) & (f <= hi)
        med = float(np.median(d[sel])) if np.count_nonzero(sel) >= 8 else None
        rows.append({'band_hz': [lo, hi], 'median_db': None if med is None else round(med, 2)})
        if med is not None:
            meds.append(med)
    region = live & (f >= bands[0][0]) & (f <= bands[-1][1])
    if len(meds) < len(bands):
        return {'bands': rows, 'treble_region_db': None, 'verdict': 'unknown'}
    region_db = float(np.median(d[region]))
    if region_db >= level_flag_db and sum(m >= 1.0 for m in meds) >= 2 and min(meds) > -1.0:
        verdict = 'treble_heavy'
    elif region_db <= -level_flag_db and sum(m <= -1.0 for m in meds) >= 2 and max(meds) < 1.0:
        verdict = 'treble_light'
    else:
        verdict = 'balanced'
    return {'bands': rows, 'treble_region_db': round(region_db, 2), 'verdict': verdict}


def refine_bank(freqs, deviations, old_bank, band, mask=None, conf=None, fs=FS,
                max_edits=4, free_slots=0, g_lim=(-15.0, 3.0), q_lim=(0.5, 8.0),
                f_move_oct=1.0 / 3.0, min_gain_db=0.03, min_gain_pct=2.0,
                remove_tolerance_db=0.02, worst_tolerance_db=0.05, min_add_gain=1.0,
                removal_credit_db=0.05, local_check=None,
                boost_check=None, fixed_anchor=False, boost_ceiling_db=None,
                partner_target_db=None, partner_weight=0.0, lens='erb',
                erb_tolerance_db=0.01, cut_ceiling=True, add_cut_retry=False, add_local_cut_gate_db=None,
                finalist_score=None):
    """Greedy, deterministic refinement of an existing PEQ bank.

    deviations: list of per-position deviation-from-target arrays measured
    THROUGH old_bank (one entry for a single position). old_bank: [(F, Q, G)]
    of the filters currently active on the channel(s). band: the range the
    bank may be judged over (inside the driver's passband). free_slots: how
    many new filters the channel(s) can take.

    Each round evaluates, for every not-yet-edited filter whose F lies in
    band, removing it, halving its gain, and re-fitting it in place (F within
    +/- f_move_oct, Q in q_lim, G in g_lim), plus adding one band where free
    slots allow. The best move is accepted when it lowers the mean
    audibility score by at least max(min_gain_db, min_gain_pct %) without
    the worst position getting more than worst_tolerance_db worse -- except a
    removal, which only has to cost no more than remove_tolerance_db: fewer
    filters is a better tune when they are not earning their place.
    local_check(action, old, new) -> None | reason vets every move before it
    can be chosen (MMM: the change must exceed the repeatability where it
    acts); a vetoed move is skipped and counted in 'vetoed'.
    boost_check(F, Q, G) -> 'ALLOW' | 'WARN' | 'BLOCK' vets any move that
    adds or raises a boost (pass None when phase is unavailable; boosts are
    then reported as unchecked).

    By default candidates are re-anchored in level before scoring (overall level is
    a separate decision from the shape the bank corrects), and the anchor is
    taken over `band` itself. A single driver's solo is mostly stopband: the
    session's 300-3000 Hz anchor lies wholly outside a tweeter or a sub, so
    anchoring there reads the whole passband as one big level error
    (measured on a real car: a tweeter baseline of 14.7 dB and a sub of 35.8
    dB, "fixed" by -15 dB Q0.5 cuts).

    fixed_anchor=True preserves the supplied baseline deviations through every
    candidate; the pipeline uses this so its fitter and judge share one reference.

    lens='resolution' scores (and fits adds) at the finer of ERB and 1/6 octave,
    so bass and low-mid structure narrower than an ERB is visible. Two lenses
    must then agree: a move must also not raise the mean ERB score by more than
    erb_tolerance_db, so timbre is never bought with resolution. cut_ceiling
    vetoes any move that takes the bank's net cut past cut_ceiling_db where it
    is deepening it (depth the tune already has is tolerated).
    boost_ceiling_db constrains additional transfer, including removed cuts.

    Returns {'baseline': {...}, 'final': {...}, 'edits': [...], 'bank': [...],
    'unchanged': bool}. Edit rows: action ('remove', 'relax', 'refit', 'add'),
    index (into old_bank, None for add), old, new, score_change_db, and
    boost_gate. An empty edit list is a valid, often correct, result."""
    from scipy.optimize import minimize

    f = np.asarray(freqs, dtype=float)
    boost_ceiling_db = validate_boost_ceiling(f, boost_ceiling_db)
    old = [tuple(float(x) for x in b) for b in old_bank]
    old_db = cascade_db(f, old, fs=fs)

    anchor_conf = conf if conf is not None else (
        None if mask is None else np.asarray(mask, dtype=float))
    anchor_bands = (tuple(band),)

    def level(d):
        return target_anchor_offset(f, d, np.zeros_like(f), confidence=anchor_conf,
                                    anchor_bands=anchor_bands)

    # The add path fits the mean deviation directly, so the inputs are put on
    # the same in-band anchor the scores use.
    devs = [np.asarray(d, dtype=float) for d in deviations]
    if not fixed_anchor:
        devs = [d - level(d) for d in devs]

    def scores(bank, which=None):
        which = lens if which is None else which
        # Overall level is not the bank's job: each candidate is re-anchored
        # the way the session anchors the measurement, so removing a cut that
        # sat in the anchor band is not mistaken for a broadband error that
        # some other filter should now chase.
        T = cascade_db(f, [b for b in bank if b is not None], fs=fs) - old_db
        out = []
        for d in devs:
            dd = d + T
            if not fixed_anchor:
                dd = dd - level(dd)
            cost = audibility_score(f, dd, band=band, mask=mask, conf=conf, lens=which)
            if boost_ceiling_db is not None:
                cost += 20.0 * float(np.max(np.maximum(T - boost_ceiling_db, 0.0)))
            if partner_target_db is not None and partner_weight > 0:
                ps = (f >= max(700, band[0])) & (f <= min(5000, band[1]))
                if mask is not None:
                    ps &= np.asarray(mask, bool)
                if np.any(ps):
                    cost += partner_weight * float(np.sqrt(np.mean((dd[ps] - partner_target_db[ps]) ** 2)))
            out.append(cost)
        return out

    two_lens = lens != 'erb'

    def summary(s, se=None):
        out = {'mean_score_db': round(float(np.mean(s)), 3),
               'worst_score_db': round(float(np.max(s)), 3),
               'position_scores_db': [round(float(v), 3) for v in s], 'lens': lens}
        if se is not None:
            out['erb_mean_score_db'] = round(float(np.mean(se)), 3)
        return out

    def snap(F, Q, G):
        return (round(float(F), 1), round(float(np.clip(Q, *q_lim)), 2),
                round(float(np.clip(G, *g_lim)) * 4.0) / 4.0)

    bank = list(old)               # None marks a removed filter
    vetoed = []
    current = scores(bank)
    current_erb = scores(bank, 'erb') if two_lens else None
    baseline = summary(current, current_erb)
    edits, edited = [], set()
    in_band = [i for i, (F, _Q, _G) in enumerate(old) if band[0] <= F <= band[1]]
    adds_left = int(free_slots)

    def refit(i):
        F0, Q0, G0 = bank[i]

        def obj(x):
            trial = list(bank)
            trial[i] = (float(np.exp(x[0])), float(x[1]), float(x[2]))
            return float(np.mean(scores(trial)))

        lo_f, hi_f = F0 / 2 ** f_move_oct, F0 * 2 ** f_move_oct
        res = minimize(obj, x0=[np.log(F0), float(np.clip(Q0, *q_lim)), float(np.clip(G0, *g_lim))],
                       method='Powell',
                       bounds=[(np.log(max(lo_f, band[0])), np.log(min(hi_f, band[1]))),
                               q_lim, g_lim],
                       options={'xtol': 1e-3, 'ftol': 1e-4, 'maxiter': 4000})
        return snap(np.exp(res.x[0]), res.x[1], res.x[2])

    for _round in range(int(max_edits)):
        mean_now, worst_now = float(np.mean(current)), float(np.max(current))
        need = max(min_gain_db, mean_now * min_gain_pct / 100.0)
        moves = []
        for i in in_band:
            if i in edited or bank[i] is None:
                continue
            F, Q, G = bank[i]
            candidates = [('remove', None), ('relax', snap(F, Q, G / 2.0))]
            candidates.append(('refit', refit(i)))
            for action, new in candidates:
                if action != 'remove' and (new == bank[i] or abs(new[2]) < 0.25):
                    continue
                trial = list(bank)
                trial[i] = new
                moves.append((action, i, new, trial))
        if adds_left > 0:
            T = cascade_db(f, [b for b in bank if b is not None], fs=fs) - old_db
            mean_dev = np.mean(devs, axis=0) + T
            added, _rep = fit_peq(f, mean_dev, band, n_bands_max=1, mask=mask, conf=conf,
                                  g_lim=g_lim, q_lim=q_lim, min_gain=min_add_gain,
                                  fit_smoothed=True, fs=fs, lens=lens,
                                  cut_seed_retry=add_cut_retry,
                                  local_cut_gate_db=add_local_cut_gate_db)
            for F, Q, G in added:
                new = snap(F, Q, G)
                moves.append(('add', None, new, list(bank) + [new]))

        best = None
        shortlist = []
        net_now = cascade_db(f, [b for b in bank if b is not None], fs=fs)
        relative = getattr(finalist_score, 'relative_to_original', False)
        incumbent = finalist_score(net_now-old_db) if relative else None
        for action, i, new, trial in moves:
            net = cascade_db(f, [b for b in trial if b is not None], fs=fs)
            transfer = net - old_db
            if boost_ceiling_db is not None and np.any(transfer > boost_ceiling_db + 0.1):
                continue
            s = scores(trial)
            d_mean = float(np.mean(s)) - mean_now
            d_worst = float(np.max(s)) - worst_now
            if action == 'remove':
                ok = d_mean <= remove_tolerance_db and d_worst <= remove_tolerance_db
            else:
                ok = d_mean <= -need and d_worst <= worst_tolerance_db
            if not ok:
                continue
            se = None
            erb_cost = None
            if two_lens:
                se = scores(trial, 'erb')
                d_erb = float(np.mean(se)) - float(np.mean(current_erb))
                over = d_erb > (remove_tolerance_db if action == 'remove' else erb_tolerance_db)
                bass_cut = (action in ('add', 'refit') and new is not None
                            and new[2] < 0.0 and new[0] < ERB_VETO_MIN_HZ)
                if over and bass_cut:
                    erb_cost = round(d_erb, 3)       # kept: see ERB_VETO_MIN_HZ
                elif over:
                    vetoed.append({'action': action, 'old': None if i is None else list(bank[i]),
                                   'new': None if new is None else list(new),
                                   'reason': 'lenses disagree: ERB score %+.3f dB' % d_erb})
                    continue
            if cut_ceiling and deepens_past_ceiling(f, net_now, net):
                vetoed.append({'action': action, 'old': None if i is None else list(bank[i]),
                               'new': None if new is None else list(new),
                               'reason': 'cut-depth ceiling: the bank would be cut past %s'
                                         % '-15/-12/-10 dB (<300 / 300-1k / >1k Hz)'})
                continue
            if local_check is not None:
                why = local_check(action, None if i is None else bank[i], new)
                if why:
                    vetoed.append({'action': action, 'old': None if i is None else list(bank[i]),
                                   'new': None if new is None else list(new), 'reason': why})
                    continue
            raises_boost = new is not None and new[2] > 0 and (
                i is None or new[2] > max(0.0, bank[i][2]))
            gate = None
            if raises_boost:
                gate = boost_check(*new) if boost_check else 'UNCHECKED'
                if gate == 'BLOCK':
                    continue
            # Largest improvement wins; a removal gets a small simplicity
            # credit so it wins near-ties, never over a clearly better edit
            # (removing an over-cut and adding it back elsewhere is churn).
            key = d_mean - (removal_credit_db if action == 'remove' else 0.0)
            shortlist.append((key, action, i, new, trial, s, d_mean, gate, se, erb_cost))
        if shortlist:
            shortlist.sort(key=lambda row: row[0])
            best = shortlist[0]
            if finalist_score is not None:
                # Keep the fitter's feasibility and repeat guards. Judge the
                # shortlist using the caller's exact final reference and mask.
                viable = []
                for row in shortlist[:8]:
                    delta = cascade_db(f, [b for b in row[4] if b is not None], fs=fs)-old_db
                    cost = finalist_score(delta)
                    if cost is None:
                        continue
                    if row[1]=='remove':
                        cost -= removal_credit_db
                    if incumbent is not None and cost >= incumbent-1e-6:
                        continue
                    viable.append((cost, row))
                best = min(viable, key=lambda item: item[0])[1] if viable else None
        if best is None:
            break
        _key, action, i, new, trial, s, d_mean, gate, se, erb_cost = best
        edits.append({'action': action, 'index': i,
                      'old': None if i is None else list(bank[i]),
                      'new': None if new is None else list(new),
                      'score_change_db': round(d_mean, 3), 'boost_gate': gate})
        if erb_cost is not None:
            edits[-1]['erb_cost_db'] = erb_cost
        bank, current = trial, s
        if two_lens:
            current_erb = se
        if i is None:
            adds_left -= 1
            edited.add(len(bank) - 1)
        else:
            edited.add(i)

    final_bank = [b for b in bank if b is not None]
    return {'baseline': baseline, 'final': summary(current, current_erb), 'edits': edits,
            'bank': [list(b) for b in final_bank], 'old_bank': [list(b) for b in old],
            'unchanged': not edits, 'vetoed': vetoed}


# --------------------------------------------------------------------------
# PROBE ACROSS POSITIONS. A handover change that helps at one mic spot and
# hurts a few centimetres away is not an improvement anyone hears. Run
# probe_variants once per position and only call a variant a candidate when
# no position rejects it.
def aggregate_probe_positions(per_position):
    """per_position: list (one per mic position) of probe_variants outputs
    for the SAME variants. Returns one row per variant with each position's
    recommendation and a robust_recommendation: 'candidate' only when no
    position says 'reject' or 'tradeoff' and at least half say
    'candidate'."""
    names = [v['name'] for v in per_position[0]]
    out = []
    for k, name in enumerate(names):
        recs = [pos[k]['recommendation'] for pos in per_position]
        if name == 'baseline':
            robust = 'reference'
        elif any(r == 'reject' for r in recs):
            robust = 'reject'
        elif any(r == 'tradeoff' for r in recs):
            robust = 'tradeoff'
        elif sum(r == 'candidate' for r in recs) * 2 >= len(recs):
            robust = 'candidate'
        else:
            robust = 'no gain'
        out.append({'name': name, 'position_recommendations': recs,
                    'robust_recommendation': robust})
    return out


# --------------------------------------------------------------------------
# MMM / RTA CAPTURES. A moving-mic RTA average is already a spatial average,
# magnitude only, with no noise rejection. Its risks are not the fixed-mic
# ones: a wrong RTA mode tilts the whole reading, background noise fills real
# dips, and with no phase a cancellation looks like any other dip. These
# checks answer those questions from magnitude data alone.
RTA_TILT_BOUNDS = (-2.5, 1.5)


def rta_tilt_check(tilt_db_per_oct, bounds=RTA_TILT_BOUNDS):
    """None, or why a FULL-SYSTEM RTA reading's broadband tilt cannot be real.

    REW's RTA in Spectrum (FFT) mode shows pink noise falling ~3 dB/oct, and
    white noise in a 1/N-octave mode rises ~3 dB/oct. Either moves a car
    that really sits near -0.9 dB/oct outside anything a real system does,
    and voicing toward the target would then tilt the tune the opposite way
    by the same amount. Meaningless on a solo driver capture."""
    lo, hi = bounds
    t = float(tilt_db_per_oct)
    if t < lo:
        return ('measured tilt %.2f dB/oct is steeper than any real full-system car response '
                '-- REW\'s RTA in Spectrum (FFT) mode shows pink noise falling ~3 dB/oct. '
                'Set the RTA to a 1/N-octave mode (e.g. 1/48 octave) with PINK periodic noise '
                'and re-capture' % t)
    if t > hi:
        return ('measured tilt %+.2f dB/oct rises more than any real full-system car response '
                '-- white noise in an octave-mode RTA rises ~3 dB/oct. Use PINK periodic '
                'noise and re-capture' % t)
    return None


def _mmm_inputs(freqs, traces, band, support=None):
    """Validate magnitude arrays and retain only shared, finite support."""
    f = np.asarray(freqs, dtype=float)
    if (f.ndim != 1 or len(f) < 8 or not np.isfinite(f).all()
            or np.any(f <= 0) or np.any(np.diff(f) <= 0)):
        raise ValueError('MMM frequency axis must be finite, positive and increasing')
    if len(band) != 2 or not 0 < band[0] < band[1] or not np.isfinite(band).all():
        raise ValueError('MMM band must have finite positive increasing limits')
    rows = [np.asarray(r, dtype=float) for r in traces]
    if not rows or any(r.shape != f.shape for r in rows):
        raise ValueError('MMM traces must match the frequency axis')
    live = np.ones_like(f, dtype=bool) if support is None else np.asarray(support, dtype=bool).copy()
    if live.shape != f.shape:
        raise ValueError('MMM support must match the frequency axis')
    live &= np.all(np.isfinite(rows), axis=0)
    sel = live & (f >= band[0]) & (f <= band[1])
    if np.count_nonzero(sel) < 8:
        raise ValueError('the band holds too few measured bins to compare')
    return f, rows, live, sel


def _mmm_rms(freqs, values, sel):
    w = audibility_weight(freqs[sel])
    return float(np.sqrt(np.average(np.asarray(values)[sel] ** 2, weights=w ** 2)))


def mmm_power_pool(runs_db):
    """Equal completed-pass power mean; inputs share calibration and source level.

    A pass is already a power average across its own FFT blocks. This combines
    independent passes, without re-anchoring or hiding a real level change.
    """
    runs = np.asarray(runs_db, dtype=float)
    if runs.ndim != 2 or runs.shape[0] < 2 or not np.isfinite(runs).all():
        raise ValueError('MMM pooling needs two or more finite runs on one axis')
    peak = np.max(runs, axis=0)
    return peak + 10.0 * np.log10(np.mean(10.0 ** ((runs - peak) / 10.0), axis=0))


def capture_repeatability(freqs, runs_db, band=(20.0, 16000.0), support=None, level_band=None):
    """Same-tune uncertainty after one broadband level alignment per run.

    Keep the frequency profile and bass/mid/treble summaries: a quiet
    midrange cannot certify noisy bass. noise_db is a conservative scalar
    fallback (maximum supported regional RMS SD); use repeatability_noise
    for a particular filter. Missing bins are JSON null, never extrapolated.
    These small-sample estimates are not statistical confidence intervals.
    ``level_band`` limits the level alignment to a solo's own passband: the
    noise outside it does not follow the volume knob.
    """
    f, runs, live, sel = _mmm_inputs(freqs, runs_db, band, support)
    if len(runs) < 2:
        raise ValueError('repeatability needs at least two captures of the same tune')
    lev = sel
    if level_band is not None:
        inside = sel & (f >= level_band[0]) & (f <= level_band[1])
        lev = inside if np.count_nonzero(inside) >= 8 else sel
    offsets = [weighted_median((r - runs[0])[lev]) for r in runs]
    aligned = np.vstack([masked_erb_smooth(f, r - o, sel) for r, o in zip(runs, offsets)])
    sd = np.std(aligned, axis=0, ddof=1)
    med = float(np.median(sd[sel]))
    regions = []
    for name, lo, hi in (('bass', 20, 250), ('midrange', 250, 4000), ('treble', 4000, 16000)):
        region = sel & (f >= lo) & (f <= hi)
        regions.append({'name': name, 'band_hz': [lo, hi],
                        'noise_db': (max(0.1, _mmm_rms(f, sd, region))
                                     if np.count_nonzero(region) >= 8 else None)})
    fallback = max([0.1] + [r['noise_db'] for r in regions if r['noise_db'] is not None])
    return {'runs': len(runs),
            'level_spread_db': round(float(max(offsets) - min(offsets)), 2),
            'level_offsets_db': [round(float(o), 3) for o in offsets],
            'median_db': round(med, 2), 'p90_db': round(float(np.percentile(sd[sel], 90)), 2),
            'noise_db': max(fallback, _mmm_rms(f, sd, sel)), 'bands': regions,
            'frequency_hz': f.tolist(),
            'noise_by_frequency_db': [max(0.1, float(s)) if ok else None for s, ok in zip(sd, sel)]}


def repeatability_noise(profile, band):
    """RMS SD in a requested band, or None when its measured coverage is incomplete."""
    f = np.asarray(profile['frequency_hz'], dtype=float)
    noise = np.asarray(profile['noise_by_frequency_db'], dtype=float)
    sel = (f >= band[0]) & (f <= band[1])
    if (np.count_nonzero(sel) < 8 or band[0] < f[0] or band[1] > f[-1]
            or not np.isfinite(noise[sel]).all()):
        return None
    return max(0.1, _mmm_rms(f, noise, sel))


CAPTURE_PROFILE_KEYS = ('analyzer', 'noise', 'fft_length', 'sequence_length', 'sample_rate_hz',
                        'playback', 'test_file_sample_rate_hz', 'test_file_fft_length',
                        'window', 'averaging', 'rms_level_dbfs', 'mic_cal', 'mic_aim',
                        'seat', 'mic_path', 'engine', 'notes')


def check_capture_profile(profile):
    """Validate the REW setup an MMM capture was made with, from what the user
    RECORDED rather than what the curve looks like.

    profile: {'analyzer': 'rta 1/48' | 'spectrum', 'noise': 'pink periodic' |
    'pink random' | 'white periodic' ..., 'fft_length', 'sequence_length',
    'sample_rate_hz', 'playback': 'rew' (REW's generator, same device as the
    mic) | 'file' (a test track played by the car's source -- a separate
    clock), 'test_file_sample_rate_hz', 'test_file_fft_length', 'window',
    'averaging', 'rms_level_dbfs', 'mic_cal' ('0deg' | '90deg'), 'mic_aim',
    'seat', 'mic_path', 'engine' ('off')}.

    Rules from REW's signal-generator documentation: pink periodic noise with
    the RTA, white with the Spectrum analyser; the sequence length equal to
    the analyser FFT length; a test file made at the same sample rate and FFT
    length; separate playback and recording clocks need windowing and
    averaging; periodic pink clips at -6 dBFS RMS and random pink near
    -12 dBFS. Returns {'problems' (refuse), 'warnings', 'profile_id'}."""
    import hashlib
    import json as _json
    if not isinstance(profile, dict):
        raise ValueError('capture profile must be a JSON object')
    unknown = set(profile) - set(CAPTURE_PROFILE_KEYS)
    if unknown:
        raise ValueError('capture profile has unknown field(s): %s (allowed: %s)'
                         % (sorted(unknown), ', '.join(CAPTURE_PROFILE_KEYS)))
    low = {k: str(v).strip().lower() for k, v in profile.items()
           if isinstance(v, str)}
    problems, warnings = [], []
    analyzer, noise = low.get('analyzer', ''), low.get('noise', '')
    if not analyzer or not noise:
        problems.append('record "analyzer" (e.g. "rta 1/48") and "noise" (e.g. "pink periodic")')
    spectrum = 'spectrum' in analyzer or 'fft' in analyzer
    if spectrum and 'pink' in noise:
        problems.append('pink noise in the Spectrum analyser reads ~3 dB/oct falling: use the '
                        'RTA (1/N octave) with pink noise, or white noise with Spectrum')
    if not spectrum and analyzer and 'white' in noise:
        problems.append('white noise in the RTA (1/N octave) reads ~3 dB/oct rising: use pink')
    periodic = 'periodic' in noise or noise.endswith(' pn') or noise == 'pn'
    fft, seq = profile.get('fft_length'), profile.get('sequence_length')
    if periodic and fft is not None and seq is not None and int(seq) != int(fft):
        problems.append('periodic noise sequence length %s must equal the FFT length %s '
                        '(shorter notches the display, longer needs more averaging)' % (seq, fft))
    playback = low.get('playback', '')
    if not playback:
        warnings.append('record "playback": "rew" (REW generator, same device as the mic) or '
                        '"file" (test track from the car source)')
    if playback == 'file':
        tsr, tfft = profile.get('test_file_sample_rate_hz'), profile.get('test_file_fft_length')
        sr = profile.get('sample_rate_hz')
        if tsr is not None and sr is not None and int(tsr) != int(sr):
            problems.append('the test file was made at %s Hz but REW records at %s Hz: they must '
                            'match' % (tsr, sr))
        if periodic and tfft is not None and fft is not None and int(tfft) != int(fft):
            problems.append('the periodic test file was made for FFT %s but the RTA uses %s'
                            % (tfft, fft))
        if periodic:
            warnings.append('the car source and the mic interface run on separate clocks: REW '
                            'needs windowing and averaging/overlap set for that with periodic '
                            'noise -- check the RTA window and averaging are not the '
                            'same-device "no window" settings')
    window, averaging = low.get('window', ''), low.get('averaging', '')
    if not periodic and noise and ('rect' in window or not window):
        warnings.append('random noise needs a window (e.g. Hann) in the RTA, not rectangular')
    if not averaging:
        warnings.append('record "averaging" (e.g. "forever"): an MMM capture is an average '
                        'over the mic path')
    rms = profile.get('rms_level_dbfs')
    if rms is not None:
        limit = -6.0 if periodic else -12.0
        if float(rms) > limit:
            warnings.append('%s noise clips its peaks above about %.0f dBFS RMS (set %.1f)'
                            % ('periodic' if periodic else 'random', limit, float(rms)))
    if low.get('engine', 'off') not in ('off', 'engine off'):
        problems.append('capture with the engine off: an RTA adds engine and road noise in')
    for key, why in (('mic_cal', 'the calibration file (0deg / 90deg) moves the top octave by '
                                 'several dB'),
                     ('mic_aim', 'mic aim changes the top octave reading')):
        if key not in profile:
            warnings.append('record "%s": %s, so later sessions can match it' % (key, why))
    canon = {k: profile[k] for k in sorted(profile) if k != 'notes'}
    pid = hashlib.sha256(_json.dumps(canon, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return {'problems': problems, 'warnings': warnings, 'profile_id': pid}


def mmm_change_support(freqs, transfer_db, region, profile, factor=2.0, floor_db=0.5):
    """Can repeat MMM captures resolve this change? transfer_db: the predicted
    change (dB per bin); region (lo, hi): where it acts.

    Returns {'status': 'supported' | 'below_repeatability' | 'unverifiable',
    'local_change_db' (peak ERB-smoothed |change| in the region),
    'local_resolution_db'}. 'unverifiable' means no repeat runs cover the
    region: no measured repeatability currently covers the region. Fresh repeats
    or fixed-mic verification can establish the change later."""
    f = np.asarray(freqs, dtype=float)
    sel = (f >= region[0]) & (f <= region[1])
    change = float(np.max(np.abs(erb_smooth(f, np.asarray(transfer_db, dtype=float))[sel]))) \
        if np.any(sel) else 0.0
    noise = repeatability_noise(profile, region) if profile else None
    if noise is None:
        return {'status': 'unverifiable', 'local_change_db': round(change, 2),
                'local_resolution_db': None}
    res = max(float(floor_db), factor * noise)
    return {'status': 'supported' if change >= res else 'below_repeatability',
            'local_change_db': round(change, 2), 'local_resolution_db': round(res, 2)}


def peq_region(F, Q):
    """(lo, hi) Hz spanned by an RBJ peaking filter's bandwidth."""
    half = peq_bandwidth_oct(Q) / 2.0
    return (float(F) / 2 ** half, float(F) * 2 ** half)


def combine_repeatability(a, b):
    """The more uncertain of two repeatability profiles, bin by bin (before
    and after a write each have their own); None-safe."""
    if a is None or b is None:
        return a or b
    if a['frequency_hz'] != b['frequency_hz']:
        raise ValueError('repeatability profiles are on different grids')
    noise = [None if x is None or y is None else max(x, y)
             for x, y in zip(a['noise_by_frequency_db'], b['noise_by_frequency_db'])]
    out = dict(a)
    out['noise_by_frequency_db'] = noise
    out['noise_db'] = max(a['noise_db'], b['noise_db'])
    out['runs'] = a['runs'] + b['runs']
    return out


def public_repeatability(profile):
    """The repeatability report without its per-bin arrays (for JSON output)."""
    if profile is None:
        return None
    out = {k: v for k, v in profile.items()
           if k not in ('frequency_hz', 'noise_by_frequency_db')}
    out['noise_db'] = round(float(out['noise_db']), 2)
    out['bands'] = [dict(b, noise_db=None if b['noise_db'] is None else round(b['noise_db'], 2))
                    for b in out.get('bands', [])]
    return out


# --------------------------------------------------------------------------
# EMMA SOUND QUALITY. EMMA judges score tonal accuracy in four bands (sub-bass
# 10-60 Hz, mid-bass 60-200 Hz, midrange 200 Hz-3 kHz, high 3 kHz up, 30
# points each), then spectral balance -- how the four combine -- at the
# suggested volume and again ~6 dB louder (30 points each in the 2026
# matrix; failing to play 6 dB louder costs 12 points). Imaging positions are
# scored per instrument of the technical tracks, each in its own band. These
# helpers report the measurements in the judges' own terms. They describe a
# capture; they do not predict a score.
EMMA_BANDS = (('sub_bass', 20.0, 60.0), ('mid_bass', 60.0, 200.0),
              ('midrange', 200.0, 3000.0), ('high', 3000.0, 16000.0))
EMMA_IMAGING_BANDS = ((20.0, 500.0), (60.0, 1200.0), (160.0, 5500.0),
                      (200.0, 5000.0), (2000.0, 20000.0))
EMMA_IMAGING_INSTRUMENTS = ('electronic bass', 'electric guitar', 'banjo', 'vibraphone',
                            'triangle')


def emma_band_balance(freqs, dev_db, support=None, bands=EMMA_BANDS, uneven_db=2.0):
    """Anchored deviation from target in EMMA's four tonal bands.

    Per band: median_db (the band's level against the target -- what
    spectral balance hears), roughness_db (RMS of the band about its own
    median -- peaks and holes inside it, what tonal accuracy hears), and
    worst_db. spread_db is the largest difference between band levels; the
    judge book notes big differences between bands score lower in spectral
    balance than any band average would suggest. verdict 'balanced' or
    'uneven' (spread above uneven_db)."""
    f = np.asarray(freqs, dtype=float)
    live = np.ones_like(f, dtype=bool) if support is None else np.asarray(support, dtype=bool)
    sm = masked_erb_smooth(f, np.asarray(dev_db, dtype=float), live)
    rows = []
    for name, lo, hi in bands:
        sel = live & (f >= lo) & (f <= hi)
        if np.count_nonzero(sel) < 8:
            rows.append({'band': name, 'band_hz': [lo, hi], 'median_db': None,
                         'roughness_db': None, 'worst_db': None})
            continue
        med = float(np.median(sm[sel]))
        rows.append({'band': name, 'band_hz': [lo, hi], 'median_db': round(med, 2),
                     'roughness_db': round(_mmm_rms(f, sm - med, sel), 2),
                     'worst_db': round(float(sm[sel][np.argmax(np.abs(sm[sel] - med))]), 2)})
    levels = [r['median_db'] for r in rows if r['median_db'] is not None]
    spread = round(float(max(levels) - min(levels)), 2) if len(levels) >= 2 else None
    verdict = None
    if spread is not None:
        if spread > uneven_db:
            hi_band = max((r for r in rows if r['median_db'] is not None),
                          key=lambda r: r['median_db'])['band']
            lo_band = min((r for r in rows if r['median_db'] is not None),
                          key=lambda r: r['median_db'])['band']
            verdict = 'uneven: %s sits %.1f dB above %s' % (hi_band, spread, lo_band)
        else:
            verdict = 'balanced'
    return {'bands': rows, 'spread_db': spread, 'verdict': verdict}


def emma_volume_check(freqs, normal_db, loud_db, step_db=6.0, support=None,
                      bands=EMMA_BANDS, band_flag_db=1.0, reach_tolerance_db=0.75):
    """The 2026 'spectral balance at higher volume' check from two captures:
    the same signal and mic path at the volume you will suggest, and again
    about step_db louder.

    Each band's rise is compared with the overall rise. A difference is
    evidence of changed balance, not a diagnosis of compression or source
    processing. A capture below the requested step does not establish the
    system's maximum output. Engineering tolerances are not EMMA scores."""
    if not np.isfinite(step_db) or step_db <= 0:
        raise ValueError('step_db must be finite and positive')
    f, traces, live, _sel = _mmm_inputs(freqs, [normal_db, loud_db],
                                      (bands[0][1], bands[-1][2]), support)
    normal, loud = traces
    overall = loudness_change_db(f[live], normal[live], loud[live])
    rise = masked_erb_smooth(f, loud - normal, live)
    rows, notes = [], []
    incomplete = False
    changed = []
    for name, lo, hi in bands:
        sel = live & (f >= lo) & (f <= hi)
        requested = (f >= lo) & (f <= hi)
        complete = (f[0] <= lo and f[-1] >= hi and np.all(live[requested])
                    and np.count_nonzero(sel) >= 8)
        if not complete:
            incomplete = True
            rows.append({'band': name, 'band_hz': [lo, hi], 'rise_db': None,
                         'vs_overall_db': None, 'state': 'unmeasured'})
            continue
        r = float(np.median(rise[sel]))
        d = r - overall
        state = ('rising_less' if d < -band_flag_db else
                 'rising_faster' if d > band_flag_db else 'tracks')
        if state != 'tracks':
            changed.append((name, d, state))
        rows.append({'band': name, 'band_hz': [lo, hi], 'rise_db': round(r, 2),
                     'vs_overall_db': round(d, 2), 'state': state})
    if incomplete:
        verdict = 'incomplete_coverage'
        notes.append('not all analysis bands have complete shared measurement coverage; '
                     'the full-band volume check is inconclusive')
    elif abs(overall - step_db) > reach_tolerance_db:
        verdict = 'step_not_demonstrated'
        notes.append('this capture rose %.1f dB; the requested %.1f dB step was not demonstrated. '
                     'Check the actual volume increment and repeat at the intended level. '
                     'This pair cannot establish maximum output or a competition penalty.'
                     % (overall, step_db))
    elif changed:
        verdict = 'changes_balance'
    else:
        verdict = 'holds'
    for name, d, state in changed:
        if state == 'rising_less':
            notes.append('%s rises %.1f dB less than the rest: repeat with the same mic path. '
                         'Possible causes include compression, level-dependent processing or '
                         'capture variation; this acoustic pair cannot identify the cause'
                         % (name.replace('_', '-'), -d))
        else:
            notes.append('%s rises %.1f dB more than the rest: repeat with the same mic path. '
                         'Check processing and compression in other bands; this acoustic pair '
                         'cannot identify the cause'
                         % (name.replace('_', '-'), d))
    return {'step_db': step_db, 'overall_rise_db': round(overall, 2), 'bands': rows,
            'verdict': verdict, 'notes': notes}


NOISE_BANDS = (('hum', 40.0, 300.0), ('midrange', 300.0, 2000.0), ('hiss', 2000.0, 12000.0))


def system_noise_check(freqs, off_db, on_db, support=None, bands=NOISE_BANDS,
                       audible_db=3.0, barely_db=1.0):
    """What the audio system adds to a quiet cabin, from two RTA captures made
    the same way at the judging seat: system OFF, and system ON playing
    digital silence (EMMA's zero-bit track) at the suggested volume.

    Per band: excess_db (median) and peak_excess_db; state 'quiet' (< 1 dB),
    'barely' or 'audible' (> 3 dB above the cabin). EMMA deducts up to 6
    points for system noise (hum, hiss, pops). An RTA reads relative level,
    so this compares against the car's own background rather than an
    absolute threshold."""
    f = np.asarray(freqs, dtype=float)
    live = np.ones_like(f, dtype=bool) if support is None else np.asarray(support, dtype=bool)
    excess = masked_erb_smooth(f, np.asarray(on_db, dtype=float) - np.asarray(off_db, dtype=float),
                               live)
    rows, worst = [], 'quiet'
    rank = {'quiet': 0, 'barely': 1, 'audible': 2}
    for name, lo, hi in bands:
        sel = live & (f >= lo) & (f <= hi)
        if np.count_nonzero(sel) < 8:
            continue
        med, peak = float(np.median(excess[sel])), float(np.max(excess[sel]))
        state = 'audible' if peak > audible_db else 'barely' if peak > barely_db else 'quiet'
        if rank[state] > rank[worst]:
            worst = state
        row = {'band': name, 'band_hz': [lo, hi], 'excess_db': round(med, 2),
               'peak_excess_db': round(peak, 2), 'state': state}
        if state != 'quiet':
            row['peak_hz'] = round(float(f[sel][np.argmax(excess[sel])]), 1)
        rows.append(row)
    return {'bands': rows, 'verdict': worst}


def snr_support(signal_db, ambient_db, min_snr_db=10.0):
    """(ok_mask, snr_db): where the capture stands at least min_snr_db above
    an ambient capture taken the same way with the generator off. An RTA sums
    everything it hears, so below that a dip can be filled by noise."""
    snr = np.asarray(signal_db, dtype=float) - np.asarray(ambient_db, dtype=float)
    return snr >= float(min_snr_db), snr


def peq_bandwidth_oct(Q):
    """Bandwidth in octaves of an RBJ peaking filter of quality Q."""
    return 2.0 / np.log(2.0) * np.arcsinh(1.0 / (2.0 * float(Q)))


def cancellation_boost_verdict(freqs, flagged, F, Q, block_frac=0.3):
    """'ALLOW' | 'WARN' | 'BLOCK' for a boost at (F, Q) against an
    interference_audit flag mask: BLOCK when at least block_frac of the
    band's own bandwidth is cancellation, WARN when any of it is. A dip the
    two halves create TOGETHER (measured sum below their power sum) is
    destructive summation -- gain there is eaten, not heard."""
    f = np.asarray(freqs, dtype=float)
    half = peq_bandwidth_oct(Q) / 2.0
    region = (f >= F / 2 ** half) & (f <= F * 2 ** half)
    if not np.any(region):
        return 'ALLOW'
    frac = float(np.mean(np.asarray(flagged, dtype=bool)[region]))
    if frac >= block_frac:
        return 'BLOCK'
    return 'WARN' if frac > 0 else 'ALLOW'


COMPARE_FLOORS = {'level_db': 0.25, 'shape_error_db': 0.1}


def compare_captures(freqs, captures, target_db, band, baseline, repeat_db=None,
                     noise_db=None, objective='shape', support=None, floors=COMPARE_FLOORS,
                     reference_band=(300.0, 3000.0), max_new_deviation_db=0.5,
                     candidate_repeats=None):
    """Compare actual MMM trials; this does not infer phase from magnitude.

    shape ranks level-independent shape; level ranks output but vetoes worse
    shape, target balance or new holes/humps. balanced ranks target error
    relative to a measured, unchanged reference band outside the trial band,
    without losing significant output. level and balanced require that
    reference; shape can operate without it, with a stated claim limit.

    Repeat resolution comes from the RMS difference BETWEEN the curves,
    never the difference of their target-error scores. Two captures are an
    uncertainty estimate, not a significance test. candidate_repeats maps
    candidate labels to a second capture: both runs must beat both baseline
    runs with one fixed anchor, using the larger repeat disagreement.
    max_new_deviation_db is a configurable engineering tolerance, not an
    audibility threshold. All captures must share signal, level and mic path.
    """
    if objective not in ('shape', 'level', 'balanced'):
        raise ValueError("objective must be 'shape', 'level' or 'balanced'")
    if baseline not in captures:
        raise ValueError('baseline %r is not one of the captures' % baseline)
    candidate_repeats = candidate_repeats or {}
    if any(k == baseline or k not in captures for k in candidate_repeats):
        raise ValueError('candidate repeats must name non-baseline labels in captures')
    traces = list(captures.values()) + [target_db] + list(candidate_repeats.values())
    if repeat_db is not None:
        traces.append(repeat_db)
    f, _rows, live, sel = _mmm_inputs(freqs, traces, band, support)
    tgt = np.asarray(target_db, dtype=float)
    base = np.asarray(captures[baseline], dtype=float)
    if (len(reference_band) != 2 or not np.isfinite(reference_band).all()
            or not 0 < reference_band[0] < reference_band[1]):
        raise ValueError('reference band must have finite positive increasing limits')
    ref_requested = (f >= reference_band[0]) & (f <= reference_band[1])
    ref = live & ref_requested
    # A band partially overlapping the trial is not an independent reference.
    ref_ok = (reference_band[1] < band[0] or reference_band[0] > band[1])
    ref_ok = bool(ref_ok and np.count_nonzero(ref) >= 8
                  and f[0] <= reference_band[0] and f[-1] >= reference_band[1]
                  and np.all(live[ref_requested]))
    anchor = float(np.median((base - tgt)[ref])) if ref_ok else None

    def metrics(trace):
        trace = np.asarray(trace, dtype=float)
        dev = trace - tgt
        dev = dev - float(np.median(dev[sel]))
        sm = masked_erb_smooth(f, dev, live)
        anchored = masked_erb_smooth(f, trace - tgt - anchor, live) if ref_ok else sm
        return {'level_db': loudness_change_db(f[sel], base[sel], trace[sel],
                                               band=(f[sel][0], f[sel][-1])),
                'shape_error_db': _mmm_rms(f, sm, sel),
                'target_error_db': _mmm_rms(f, anchored, sel) if ref_ok else None,
                'worst_dip_db': float(np.min(anchored[sel])),
                'worst_peak_db': float(np.max(anchored[sel])),
                'reference_change_db': float(np.median((trace-base)[ref])) if ref_ok else None}

    rows = {label: metrics(trace) for label, trace in captures.items()}
    if repeat_db is not None:
        delta = masked_erb_smooth(f, np.asarray(repeat_db) - base, live)
        raw_noise = _mmm_rms(f, delta, sel)
        shape_noise = _mmm_rms(f, delta - np.median(delta[sel]), sel)
        res = {'level_db': max(floors['level_db'], 2 * raw_noise),
               'shape_error_db': max(floors['shape_error_db'], 2 * shape_noise),
               'target_error_db': max(floors['shape_error_db'], 2 * raw_noise)}
        reference_resolution = max(floors['level_db'], 2 * _mmm_rms(f, delta, ref)) if ref_ok else None
        source = 'measured (baseline repeated)'
    else:
        nd = 0.25 if noise_db is None else float(noise_db)
        if not np.isfinite(nd) or nd < 0:
            raise ValueError('noise_db must be finite and nonnegative')
        res = {'level_db': max(floors['level_db'], 2 * nd),
               'shape_error_db': max(floors['shape_error_db'], 2 * nd),
               'target_error_db': max(floors['shape_error_db'], 2 * nd)}
        reference_resolution = res['level_db'] if ref_ok else None
        source = 'assumed (%.2f dB) -- capture the baseline twice to measure it' % nd
    key = {'shape': 'shape_error_db', 'level': 'level_db', 'balanced': 'target_error_db'}[objective]
    sign = -1.0 if objective == 'level' else 1.0

    def guard_reasons(m, original, new_trace, old_trace, limits, ref_limit):
        reasons = []
        if objective != 'shape' and not ref_ok:
            reasons.append('no independent measured reference band for tonal balance')
        if ref_ok and abs(m['reference_change_db'] - original['reference_change_db']) > ref_limit:
            reasons.append('reference level changed; check playback gain or a wider tonal change')
        if m['shape_error_db'] > original['shape_error_db'] + limits['shape_error_db']:
            reasons.append('shape became worse')
        if ref_ok and m['target_error_db'] > original['target_error_db'] + limits['target_error_db']:
            reasons.append('balance relative to target became worse')
        # Check every bin; a pre-existing hole must not hide a newly dug hole.
        old_dev = old_trace - tgt - (anchor if ref_ok else np.median((old_trace-tgt)[sel]))
        new_dev = new_trace - tgt - (anchor if ref_ok else np.median((new_trace-tgt)[sel]))
        old_sm = masked_erb_smooth(f, old_dev, live)
        new_sm = masked_erb_smooth(f, new_dev, live)
        worsening = np.abs(new_sm) - np.abs(old_sm)
        tolerance = max(max_new_deviation_db, limits['target_error_db'] if ref_ok
                        else limits['shape_error_db'])
        if float(np.max(worsening[sel])) > tolerance:
            reasons.append('a local hole or hump became worse')
        if objective == 'balanced' and m['level_db'] - original['level_db'] < -limits['level_db']:
            reasons.append('handover output fell significantly; assess as a level/voicing change')
        return reasons

    out = []
    for label, m in rows.items():
        original = rows[baseline]
        gain = sign * (original[key] - m[key]) if m[key] is not None else 0.0
        reasons = []
        limits, ref_limit = dict(res), reference_resolution
        repeated = label in candidate_repeats
        if label != baseline:
            trial_runs = [np.asarray(captures[label], dtype=float)]
            base_runs = [base]
            if repeated:
                trial_runs.append(np.asarray(candidate_repeats[label], dtype=float))
                if np.array_equal(trial_runs[0][live], trial_runs[1][live]):
                    reasons.append('candidate repeat is identical; independent capture not established')
                delta = masked_erb_smooth(f, trial_runs[1] - trial_runs[0], live)
                raw_noise = 2 * _mmm_rms(f, delta, sel)
                shape_noise = 2 * _mmm_rms(f, delta - np.median(delta[sel]), sel)
                limits = {k: max(v, shape_noise if k == 'shape_error_db' else raw_noise)
                          for k, v in limits.items()}
                if ref_ok:
                    if _mmm_rms(f, delta, ref) > reference_resolution:
                        reasons.append('candidate repeat changes the reference; recapture at a stable level')
                if repeat_db is not None:
                    base_runs.append(np.asarray(repeat_db, dtype=float))
                    if np.array_equal(base_runs[0][live], base_runs[1][live]):
                        reasons.append('baseline repeat is identical; independent capture not established')
            gains = []
            for old_trace in base_runs:
                old_metrics = metrics(old_trace)
                for new_trace in trial_runs:
                    new_metrics = metrics(new_trace)
                    gains.append(sign * (old_metrics[key] - new_metrics[key])
                                 if new_metrics[key] is not None else 0.0)
                    reasons.extend(guard_reasons(new_metrics, old_metrics, new_trace,
                                                 old_trace, limits, ref_limit))
            gain = min(gains)
            reasons = list(dict.fromkeys(reasons))
        out.append({'label': label,
                    'level_db': round(m['level_db'], 2),
                    'shape_error_db': round(m['shape_error_db'], 3),
                    'worst_dip_db': round(m['worst_dip_db'], 2),
                    'worst_peak_db': round(m['worst_peak_db'], 2),
                    'target_error_db': round(m['target_error_db'], 3) if ref_ok else None,
                    'reference_change_db': m['reference_change_db'],
                    'improvement_vs_baseline': round(gain, 3),
                    'rejection_reasons': reasons,
                    'resolution': {k: round(v, 3) for k, v in limits.items()},
                    'candidate_repeated': repeated,
                    'repeat_supported': bool(repeated and repeat_db is not None
                                             and gain > limits[key] and not reasons),
                    'distinguishable': bool(label != baseline and gain > limits[key]),
                    'eligible': bool(label != baseline and gain > limits[key] and not reasons)})
    out.sort(key=lambda r: -r['improvement_vs_baseline'] if r['label'] != baseline else 0.0)
    winners = [r for r in out if r['eligible']]
    if winners:
        best = max(winners, key=lambda r: r['improvement_vs_baseline'])
        verdict = '%s is a provisional improvement over %s; repeat it before keeping it' % (best['label'], baseline)
        choice = best['label']
        if best['repeat_supported']:
            verdict = ('%s improves both baseline captures on both candidate runs; '
                       'confirm by matched-level listening (not statistical proof)' % choice)
    else:
        verdict = ('no setting is distinguishably better than %s -- keep it (a difference '
                   'smaller than repeatability or failing tonal guards is not a result)' % baseline)
        choice = baseline
    return {'objective': objective, 'band_hz': [float(band[0]), float(band[1])],
            'baseline': baseline, 'resolution': {k: round(v, 3) for k, v in res.items()},
            'resolution_source': source, 'captures': out, 'choice': choice,
            'reference_band_hz': list(reference_band) if ref_ok else None,
            'claim': 'tonal comparison only; no phase or image-position inference',
            'requires_confirmation_capture': bool(winners and not best['repeat_supported']),
            'verdict': verdict}


# --------------------------------------------------------------------------
# ONE HIGH SHELF BEFORE A LEVEL TRIM OR BELLS. When the top end sits above
# target the cheap answers are "lower the tweeters" or "cut the peaks". On a
# real car both were wrong: the excess was 6-12 kHz (+3..5 dB) while 2-3 kHz
# sat 2-4 dB LOW, so a tweeter trim made the target error worse (3.80 ->
# 4.06 dB) and one -6 dB shelf at 7 kHz made it better (3.55), after which the
# PEQ fit reached 1.00 dB instead of 1.39.
SHELF_CORNERS_HZ = (2500.0, 3000.0, 3500.0, 4000.0, 5000.0, 6000.0, 7000.0, 8000.0, 10000.0)
SHELF_TRIM_MAX_HZ = 3000.0     # a corner this low moves the whole tweeter range: a level trim


def high_shelf_check(freqs, dev_db, band=(60.0, 16000.0), mask=None, conf=None, fs=FS, q=0.7,
                     max_cut_db=-8.0, min_gain_db=0.15, min_gain_pct=4.0, simpler_db=0.05):
    """Would ONE high-shelf cut do more for the top end than a level trim?

    dev_db is the anchored deviation from target of a FULL-SYSTEM response.
    Every corner in SHELF_CORNERS_HZ is tried with cuts (never a boost) down
    to max_cut_db, or to 1 dB past the lower-quartile excess of the range
    the shelf lowers in full if that is less, and scored on the ERB view. A corner at or below
    SHELF_TRIM_MAX_HZ moves the whole tweeter range and stands in for a
    tweeter LEVEL trim -- an approximation: the real trim also depends on
    where the tweeters cross over. Verdicts: 'shelf_first' (a higher corner
    beats the best trim by simpler_db and clears the gain floor),
    'level_trim' (the trim does as well: the simpler tool wins) or
    'not_needed'. Nothing is written; a shelf goes on the channels that play
    above its corner, in their end shelf slot."""
    f = np.asarray(freqs, dtype=float)
    d = np.asarray(dev_db, dtype=float)
    base = audibility_score(f, d, band=band, mask=mask, conf=conf)
    live = np.isfinite(d) & (f <= band[1])
    broad = erb_smooth(f, np.where(np.isfinite(d), d, 0.0))
    if mask is not None and np.ndim(mask) == 1:
        live &= np.asarray(mask, dtype=bool)
    best = {}
    for f0 in SHELF_CORNERS_HZ:
        if not band[0] * 4.0 < f0 < min(band[1] / 1.5, fs / 2.0):
            continue
        # MOST of the range a shelf lowers by its full gain must itself sit above
        # target: the cut may not exceed that range's lower-quartile excess by
        # more than 1 dB. Without this, one narrow peak at 8 kHz drew a shelf.
        plateau = live & (f >= 1.4 * f0)
        if np.count_nonzero(plateau) < 8:
            continue
        excess = float(np.percentile(broad[plateau], 25))
        if excess < 0.5:
            continue
        deepest = max(max_cut_db, -(excess + 1.0))
        gains = np.arange(-1.0, deepest - 1e-9, -0.5)
        if len(gains) == 0:
            continue
        scored = [(audibility_score(f, d + high_shelf_db(f, f0, q, g, fs), band=band, mask=mask,
                                    conf=conf), float(g)) for g in gains]
        best[f0] = min(scored)
    out = {'verdict': 'not_needed', 'score_db': {'now': round(float(base), 3)}}
    if not best or not np.isfinite(base):
        return out
    trims = {k: v for k, v in best.items() if k <= SHELF_TRIM_MAX_HZ}
    shelves = {k: v for k, v in best.items() if k > SHELF_TRIM_MAX_HZ}
    floor = max(min_gain_db, base * min_gain_pct / 100.0)
    trim = min(trims.items(), key=lambda kv: kv[1][0]) if trims else None
    shelf = min(shelves.items(), key=lambda kv: kv[1][0]) if shelves else None
    if trim:
        helps = trim[1][0] < base
        out['level_trim'] = {'gain_db': trim[1][1] if helps else 0.0,
                             'modelled_as': 'a high shelf at %g Hz' % trim[0], 'helps': bool(helps)}
        out['score_db']['with_level_trim'] = round(float(min(trim[1][0], base)), 3)
        out['score_db']['level_trim_of_1db'] = round(float(audibility_score(
            f, d + high_shelf_db(f, trim[0], q, -1.0, fs), band=band, mask=mask, conf=conf)), 3)
    else:
        # only the very top is high: no corner that could stand in for a trim qualified
        out['level_trim'] = {'gain_db': 0.0, 'helps': False, 'qualifies': False,
                             'modelled_as': 'a high shelf at %g Hz' % SHELF_TRIM_MAX_HZ}
        out['score_db']['level_trim_of_1db'] = round(float(audibility_score(
            f, d + high_shelf_db(f, SHELF_TRIM_MAX_HZ, q, -1.0, fs), band=band, mask=mask, conf=conf)), 3)
    if shelf:
        out['high_shelf'] = {'f_hz': shelf[0], 'q': q, 'gain_db': shelf[1][1]}
        out['score_db']['with_shelf'] = round(float(shelf[1][0]), 3)
    trim_score = min(trim[1][0], base) if trim else base
    if shelf and base - shelf[1][0] >= floor and shelf[1][0] <= trim_score - simpler_db:
        out['verdict'] = 'shelf_first'
    elif trim and base - trim[1][0] >= floor:
        out['verdict'] = 'level_trim'
    return out


# --------------------------------------------------------------------------
# IMAGE MATCHING. lr_match_cuts cuts a side only where it is louder than the
# other AND above the anchored target. That anchor decides everything: on a
# real car the right midbass carried a +10 dB peak at 636 Hz, 4.4 dB louder
# than the left there, and its cut was refused. What smears an image is the
# left/right balance changing from band to band, and what a one-sided cut can
# safely remove is a peak that side has ON ITS OWN -- judged against that
# side's own trend, with no anchor at all.
IMAGE_TREND_OCT = 3.0          # a side's own trend: rolling median over this window
IMAGE_DEADBAND_DB = 0.5        # mismatch left alone (under the ~1 dB level JND)


def _supported_peaks(prom, mismatch, sel):
    """Each of a side's own peaks, scaled to what the left/right mismatch
    supports. Peak by peak (a run of positive prominence at least 1 dB tall):
    the depth allowed is the median mismatch over the peak's core (where it
    is above half its height), less IMAGE_DEADBAND_DB, and never more than
    the peak itself. The SHAPE stays the peak's own, so a cut is centred on
    the peak. Bin by bin, min(mismatch, prominence) put the cut where the
    mismatch was largest: on a real car 4% above the peak, where it spilled
    into the dip beside it."""
    out = np.zeros_like(prom)
    idx = np.flatnonzero((prom > 0.0) & sel)
    if len(idx) == 0:
        return out
    for run in np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1):
        top = float(np.max(prom[run]))
        if top < 1.0:
            continue
        core = run[prom[run] >= 0.5 * top]
        support = float(np.median(mismatch[core])) - IMAGE_DEADBAND_DB
        if support > 0.0:
            out[run] = prom[run] * min(1.0, support / top)
    return out


def own_prominence(freqs, db, trend_oct=IMAGE_TREND_OCT, band=None):
    """(fine, prominence): the curve at the resolution lens, and how far it
    stands above (+) or below (-) its own trend. The trend is a rolling
    MEDIAN over trend_oct: a median ignores a feature narrower than half the
    window (so three octaves sees a hump up to about 1.4 octaves wide as a
    hump, not as the trend) and equals the centre value on any monotonic
    slope, so a tilted response is not read as a peak. With `band`, windows
    stop at the band's edges: outside it a driver is rolling off, and that
    skirt must not pull the trend down under the passband."""
    f = np.asarray(freqs, dtype=float)
    fine = resolution_smooth(f, np.asarray(db, dtype=float))
    ratio = 2.0 ** (0.5 * trend_oct)
    lo = np.searchsorted(f, f / ratio, side='left')
    hi = np.searchsorted(f, f * ratio, side='right')
    if band is not None:
        a = int(np.searchsorted(f, band[0], side='left'))
        b = int(np.searchsorted(f, band[1], side='right'))
        inside = (np.arange(len(f)) >= a) & (np.arange(len(f)) < b)
        lo = np.where(inside, np.maximum(lo, a), lo)
        hi = np.where(inside, np.minimum(hi, b), hi)
    trend = np.array([np.median(fine[a:b]) for a, b in zip(lo, hi)])
    return fine, fine - trend


IMAGE_BROAD_Q = 4.0            # one capture per side cannot vouch for a narrower cut
IMAGE_CONFIRM_DB = 1.0         # a confirming capture must show the peak by this much


# Two cuts fitted side by side to one peak (narrow-Q bells under a flat-topped
# excess) cost two filter slots for one correction. Neighbours closer than this
# are offered to a single bell, which replaces them where it fits that side's
# excess within IMAGE_MERGE_TOL_DB (rms over the band) of the pair.
IMAGE_MERGE_OCT = 1.0 / 3.0
IMAGE_MERGE_TOL_DB = 0.1


def _merge_split_cuts(f, excess, found, band, sel, q_lim, max_cut_db, fs):
    """found with each mergeable neighbouring pair of cuts replaced by one bell."""
    cuts = sorted((b for b in found if b[2] < 0), key=lambda b: b[0])
    rest = [b for b in found if b[2] >= 0]

    def resid(bands):
        return float(np.sqrt(np.mean((excess + cascade_db(f, bands, fs=fs))[sel] ** 2)))
    merged = True
    while merged and len(cuts) > 1:
        merged = False
        for i in range(len(cuts) - 1):
            a, b = cuts[i], cuts[i + 1]
            if np.log2(b[0] / a[0]) > IMAGE_MERGE_OCT:
                continue
            single, _rep = fit_peq(f, -cascade_db(f, [a, b], fs=fs), band, n_bands_max=1,
                                   g_lim=(max_cut_db, 0.0), q_lim=q_lim, min_gain=0.5,
                                   boost_mode='off', lens='resolution', fs=fs)
            if len(single) != 1 or single[0][2] >= 0:
                continue
            others = cuts[:i] + cuts[i + 2:]
            if resid(others + list(single)) <= resid(cuts) + IMAGE_MERGE_TOL_DB:
                cuts = sorted(others + list(single), key=lambda x: x[0])
                merged = True
                break
    return cuts + rest


def lr_image_cuts(freqs, left_db, right_db, band=(300.0, 6000.0), flag_db=1.5, max_bands=4,
                  max_cut_db=-6.0, tone_cost_db=0.25, target_db=None, fs=FS, confirm_db=None):
    """One-sided cuts that even out the left/right balance from band to band.

    Cuts only, on the side that is louder around the cut, shaped like that side's own peak and as
    deep as the smaller of the peak and the mismatch across it (less
    IMAGE_DEADBAND_DB) -- so a side is never cut below its own trend, and
    never cut to copy the other side's dip (there the louder side has no
    peak of its own). Each cut must
    also: lower the weighted left/right mismatch; dig no more than 1 dB below
    that side's trend anywhere; and cost the SUM (power sum of the two sides)
    no more than tone_cost_db of smoothness. Filters stay broad (Q <= 4): one
    capture per side cannot show that a narrower feature is real. With
    confirm_db -- other captures of the same session in which that side
    plays, such as the pair together or the full system -- cuts up to Q 8
    are fitted, and one narrower than Q 4 is kept only where a confirming
    capture shows the same peak (IMAGE_CONFIRM_DB above its own trend).

    Left over mismatch is classed, never forced: 'quiet_side_dip' (a dip on
    the quieter side: look for a cancellation or reflection there),
    'loud_side_peak' (a peak remains: its cut was limited or refused),
    'made_by_cut' (one of these cuts bridges two louder regions and leaves the
    other side louder between them; that cut also carries a caution) or
    'broad_balance' (a broad level difference: aiming, placement or level).
    With target_db the sum's target error is reported, not gated. Predicted
    from magnitude only: re-capture both sides and listen to a mono vocal."""
    traces = [left_db, right_db] + ([target_db] if target_db is not None else [])
    f, rows, live, sel = _mmm_inputs(freqs, traces, band)
    if not np.all(live):
        raise ValueError('L/R matching needs finite measured curves on the supplied grid')
    L, R = rows[:2]
    confirm = [np.asarray(c, dtype=float) for c in (confirm_db or [])]
    if any(c.shape != f.shape or not np.all(np.isfinite(c[sel])) for c in confirm):
        raise ValueError('a confirming capture must cover the band on the same grid')
    confirm_prom = [own_prominence(f, c, band=band)[1] for c in confirm]
    q_lim = (0.5, 8.0 if confirm else IMAGE_BROAD_Q)
    d0 = resolution_smooth(f, L - R)[sel]
    offset = float(np.median(d0))
    for _ in range(4):
        near = np.abs(d0 - offset) < 1.0
        if np.count_nonzero(near) < 8:
            break
        offset = float(np.median(d0[near]))
    trim = None
    if abs(offset) >= 0.5:
        trim = {'side': 'left' if offset > 0 else 'right', 'trim_db': round(-abs(offset), 2)}
    current = {'left': L.copy(), 'right': R.copy()}
    if trim:
        current[trim['side']] += trim['trim_db']
    original = {side: curve.copy() for side, curve in current.items()}
    trend = {}
    for side in ('left', 'right'):
        fine, prom = own_prominence(f, original[side], band=band)
        trend[side] = fine - prom

    def diff(cur):
        return resolution_smooth(f, cur['left'] - cur['right'])

    def mismatch(cur):
        return _mmm_rms(f, diff(cur), sel)

    def total(cur):
        return 10.0 * np.log10(10.0 ** (cur['left'] / 10.0) + 10.0 ** (cur['right'] / 10.0))

    def roughness(cur):
        return float(np.sqrt(np.mean(own_prominence(f, total(cur), band=band)[1][sel] ** 2)))

    def prominence(cur, side):
        return resolution_smooth(f, cur[side]) - trend[side]

    def at(hz):
        return int(np.argmin(np.abs(f - hz)))
    before = lr_match_report(f, current['left'], current['right'], band=band, flag_db=flag_db)
    start = {'mismatch': mismatch(current), 'roughness': roughness(current),
             'spread': float(np.subtract(*np.percentile(diff(current)[sel], [90, 10])))}
    cuts, rejected = [], []
    for side, other in (('left', 'right'), ('right', 'left')):
        sign = 1.0 if side == 'left' else -1.0
        excess = _supported_peaks(prominence(current, side), sign * diff(current), sel)
        found, _rep = fit_peq(f, excess, band, n_bands_max=max_bands, g_lim=(max_cut_db, 0.0),
                              q_lim=q_lim, min_gain=1.0, boost_mode='off', cut_seed_retry=True,
                              lens='resolution', local_cut_gate_db=1.0, fs=fs)
        found = _merge_split_cuts(f, excess, found, band, sel, q_lim, max_cut_db, fs)
        for F, Q, G in found:
            if G >= 0:
                continue
            trial = dict(current)
            trial[side] = current[side] + cascade_db(f, [(F, Q, G)], fs=fs)
            m0, m1 = mismatch(current), mismatch(trial)
            r0, r1 = roughness(current), roughness(trial)
            dug = float(np.max((np.maximum(-prominence(trial, side), 0.0)
                                - np.maximum(-prominence(current, side), 0.0))[sel]))
            i = at(F)
            row = {'side': side, 'f_hz': F, 'q': Q, 'gain_db': G,
                   'side_peak_db': round(float(prominence(current, side)[i]), 1),
                   'mismatch_there_db': [round(float(sign * diff(current)[i]), 1),
                                         round(float(sign * diff(trial)[i]), 1)],
                   'image_wrms_db': [round(m0, 2), round(m1, 2)],
                   'sum_roughness_db': [round(r0, 2), round(r1, 2)]}
            why = None
            near = sel & (np.abs(np.log2(f / F)) <= 1.0 / 12.0)
            if Q > IMAGE_BROAD_Q:
                seen = max(float(np.max(c[near])) for c in confirm_prom)
                row['confirmed_peak_db'] = round(seen, 1)
            if Q > IMAGE_BROAD_Q and seen < IMAGE_CONFIRM_DB:
                why = ('narrower than Q %g and no confirming capture shows this peak (%.1f dB there)'
                       % (IMAGE_BROAD_Q, seen))
            elif m1 >= m0 - 0.02:
                why = 'does not improve the left/right match'
            elif dug > 1.0:
                why = "digs %.1f dB below that side's own trend" % dug
            elif r1 > r0 + tone_cost_db:
                why = ('costs the summed response %.2f dB of smoothness (limit %.2f): the other side '
                       'was filling this in' % (r1 - r0, tone_cost_db))
            if why:
                row['reason'] = why
                rejected.append(row)
            else:
                after = float(sign * diff(trial)[i])
                if float(sign * diff(current)[i]) < 1.0 and after <= -flag_db:
                    row['caution'] = ('the sides already matched at this frequency: this cut helps the '
                                      'regions either side of it and leaves the %s side %.1f dB louder '
                                      'here' % (other, -after))
                current[side] = trial[side]
                cuts.append(row)
    left_over = []
    for region in lr_match_report(f, current['left'], current['right'], band=band,
                                  flag_db=flag_db)['regions']:
        loud = region['louder_side']
        quiet = 'right' if loud == 'left' else 'left'
        i, delta = at(region['peak_hz']), abs(region['peak_delta_db'])
        p_loud = float(prominence(current, loud)[i])
        p_quiet = float(prominence(current, quiet)[i])
        made = [c for c in cuts if c.get('caution') and c['side'] == quiet
                and region['f_lo'] / 1.03 <= c['f_hz'] <= region['f_hi'] * 1.03]
        if made:
            cause = 'made_by_cut'
            advice = ('the %s cut at %.0f Hz made this: do not cut the %s side. Leave that cut out, or '
                      'run again with --confirm captures so two narrower cuts can replace it'
                      % (quiet, made[0]['f_hz'], loud))
        elif p_quiet <= -max(1.0, 0.5 * delta):
            cause = 'quiet_side_dip'
            advice = ('the %s side has a dip here (%.1f dB below its own trend): it is not cut onto the '
                      'good side -- look for a cancellation or reflection on the %s side'
                      % (quiet, -p_quiet, quiet))
        elif p_loud >= max(1.0, 0.5 * delta):
            cause = 'loud_side_peak'
            advice = ('the %s side still stands %.1f dB above its own trend: a cut here was limited or '
                      'refused (see cuts and rejected)' % (loud, p_loud))
        else:
            cause = 'broad_balance'
            advice = ('a broad level difference between the sides, not a peak or a dip: aiming, '
                      'placement or level -- judge with a mono vocal before any filter')
        left_over.append(dict(region, cause=cause, advice=advice))
    notes = ['image mode: cuts only, on the side that is louder around the cut, only where that side has '
             'a peak of its own',
             ('cuts narrower than Q %g were kept only where a confirming capture shows the same peak'
              % IMAGE_BROAD_Q) if confirm else
             ('filters are kept broad (Q <= %g): one capture per side cannot show a narrower feature is '
              'real. Pass the pair together or the full system as --confirm to allow narrower cuts where '
              'those captures show the same peak' % IMAGE_BROAD_Q),
             'tone is checked on the power sum of the two sides: below about 200 Hz the sides add '
             'partly in phase, so the sum figure there is approximate']
    out = {'mode': 'image', 'level_offset_db': round(offset, 2), 'trim': trim,
           'regions': before['regions'], 'cuts': cuts, 'rejected': rejected,
           'unresolved_regions': left_over,
           'image': {'wrms_before_db': round(start['mismatch'], 2),
                     'wrms_after_db': round(mismatch(current), 2),
                     'spread_p10_p90_before_db': round(start['spread'], 1),
                     'spread_p10_p90_after_db': round(float(np.subtract(
                         *np.percentile(diff(current)[sel], [90, 10]))), 1)},
           'sum_tone': {'roughness_before_db': round(start['roughness'], 2),
                        'roughness_after_db': round(roughness(current), 2)},
           'wrms_before_db': round(start['mismatch'], 2), 'wrms_after_db': round(mismatch(current), 2),
           'notes': notes}
    if target_db is not None:
        target = np.asarray(rows[2], dtype=float)

        def target_error(cur):
            dev = total(cur) - target
            return _mmm_rms(f, erb_smooth(f, dev - float(np.median(dev[sel]))), sel)
        out['sum_tone']['target_error_before_db'] = round(target_error(original), 2)
        out['sum_tone']['target_error_after_db'] = round(target_error(current), 2)
    return out


def lr_match_cuts(freqs, left_db, right_db, band=(300.0, 6000.0), flag_db=1.5,
                  max_bands=3, max_cut_db=-6.0, target_db=None, fs=FS):
    """Propose L/R cuts only where the louder side also exceeds the target.

    A common target anchor is fixed after the proposed attenuation trim.
    Every accepted cut must improve matching and that side's target error,
    without digging a new deficit (>0.5 dB engineering tolerance). Unresolved
    mismatch is reported for diagnosis, never copied onto the good side.
    Without a target this is a trim/mismatch diagnostic only. All predictions
    require repeat captures and a mono-vocal listening check.
    """
    traces = [left_db, right_db] + ([target_db] if target_db is not None else [])
    f, rows, live, sel = _mmm_inputs(freqs, traces, band)
    if not np.all(live):
        raise ValueError('L/R matching needs finite measured curves on the supplied grid')
    L, R = rows[:2]
    # The broadband offset is what most of the band agrees on, not a median
    # dragged by the very regions that differ: re-estimate on the bins that
    # sit within 1 dB of the current estimate.
    d = erb_smooth(f, L - R)[sel]
    offset = float(np.median(d))
    for _ in range(4):
        near = np.abs(d - offset) < 1.0
        if np.count_nonzero(near) < 8:
            break
        offset = float(np.median(d[near]))
    trim = None
    if abs(offset) >= 0.5:
        trim = {'side': 'left' if offset > 0 else 'right', 'trim_db': round(-abs(offset), 2)}
    current = {'left': L.copy(), 'right': R.copy()}
    if trim:
        current[trim['side']] += trim['trim_db']
    original = {side: curve.copy() for side, curve in current.items()}
    before = lr_match_report(f, current['left'], current['right'], band=band, flag_db=flag_db)
    cuts, rejected, notes = [], [], []
    def error(delta):
        return _mmm_rms(f, erb_smooth(f, delta), sel)
    anchor = None
    target_before = target_after = None
    if target_db is None:
        notes.append('target required before proposing tonal cuts; mismatch alone cannot identify the faulty side')
    else:
        target = np.asarray(target_db, dtype=float)
        anchor = float(np.median(((current['left'] + current['right']) / 2 - target)[sel]))
        target = target + anchor
        target_before = {side: error(curve-target) for side, curve in original.items()}
        for side, other in (('left', 'right'), ('right', 'left')):
            excess = np.minimum(np.maximum(current[side]-current[other], 0),
                                np.maximum(current[side]-target, 0))
            candidates, _rep = fit_peq(f, excess, band, n_bands_max=max_bands,
                                       g_lim=(max_cut_db, 0.0), min_gain=0.75, fit_smoothed=True, fs=fs)
            for F, Q, G in candidates:
                if G >= 0:
                    continue
                proposed = current[side] + cascade_db(f, [(F, Q, G)], fs=fs)
                old_deficit = np.maximum(-erb_smooth(f, original[side]-target), 0)
                new_deficit = np.maximum(-erb_smooth(f, proposed-target), 0)
                improves = (error(proposed-current[other]) < error(current[side]-current[other])
                            and error(proposed-target) < error(current[side]-target)
                            and np.max((new_deficit-old_deficit)[sel]) <= 0.5)
                row = {'side': side, 'f_hz': F, 'q': Q, 'gain_db': G}
                if improves:
                    current[side] = proposed
                    cuts.append(row)
                else:
                    row['reason'] = 'does not improve both tone and matching without a new deficit'
                    rejected.append(row)
        target_after = {side: error(curve-target) for side, curve in current.items()}
    unresolved = lr_match_report(f, current['left'], current['right'], band=band,
                                 flag_db=flag_db)['regions']
    if unresolved:
        notes.append('remaining mismatch needs diagnosis/listening; do not cut a target-correct side to copy a dip')
    return {'raw_wrms_before_db': round(error(L-R), 2),
            'trimmed_wrms_before_db': round(error(original['left']-original['right']), 2),
            'wrms_before_scope': 'legacy wrms_before_db is after the proposed trim; raw_wrms_before_db is measured',
            'level_offset_db': round(offset, 2), 'trim': trim,
            'regions': before['regions'], 'unresolved_regions': unresolved,
            'cuts': cuts, 'rejected': rejected, 'notes': notes,
            'target_anchor_db': anchor,
            'target_error_before_db': target_before, 'target_error_after_db': target_after,
            'wrms_before_db': round(error(original['left']-original['right']), 2),
            'wrms_after_db': round(error(current['left']-current['right']), 2)}


def source_bandwidth_limits(freqs, trace_db, ref_band=(300.0, 3000.0), drop_db=6.0):
    """Where a source trace is already rolled off, as (low_hz, high_hz).

    A head unit that high-passes at 80 Hz, or a stream that dies at 15 kHz, sets
    a ceiling on the whole system that no amount of output EQ can lift -- and
    boosting into it just burns headroom against a wall. Returns the outermost
    frequencies still within `drop_db` of the passband median, or None where the
    trace never falls that far (i.e. no limit is visible inside the measured
    axis)."""
    freqs = np.asarray(freqs, dtype=float)
    sel = (freqs >= ref_band[0]) & (freqs <= ref_band[1])
    if not np.any(sel):
        raise ValueError('ref_band %r does not overlap the measured axis' % (ref_band,))
    sm = octave_smooth_log(freqs, np.asarray(trace_db, dtype=float), 1 / 3.0)
    thresh = float(np.median(sm[sel])) - float(drop_db)
    inside = sm >= thresh
    lo_i = int(np.argmax(inside))
    hi_i = len(freqs) - 1 - int(np.argmax(inside[::-1]))
    return {'low_hz': (round(float(freqs[lo_i]), 1) if lo_i > 0 else None),
            'high_hz': (round(float(freqs[hi_i]), 1) if hi_i < len(freqs) - 1 else None),
            'threshold_db': round(thresh, 2)}


# --------------------------------------------------------------------------
# PSYCHOACOUSTIC HELPERS (v1.46.0)
def better_ear_boost_screen(freqs, position_traces, bands,
                            span_block_db=4.0, span_warn_db=3.0,
                            excess_threshold_db=1.5, min_freq_hz=250.0,
                            min_boost_db=0.25, smooth_oct=1.0 / 6.0,
                            align_levels=True, alignment_band=(100.0, 10000.0)):
    """Screen candidate boosts against ear-to-ear / multi-position comb divergence.

    Based on the better-ear effect (Brueggen; Toole & Olive; Shinn-Cunningham):
    when positions disagree sharply at a frequency (e.g. 5-6 dB across head
    width near 750 Hz), boosting the spatial-average dip drives the un-notched
    ear into a coloration peak while failing to fix the reflection null.
    Returns (rows, summary) mirroring gate_boost_bands."""
    if len(position_traces) < 2:
        raise ValueError('need >= 2 position traces (got %d)' % len(position_traces))
    freqs = np.asarray(freqs, dtype=float)
    db_traces = []
    for t in position_traces:
        arr = np.asarray(t)
        db = 20.0 * np.log10(np.maximum(np.abs(arr), 1e-30)) if np.iscomplexobj(arr) else arr.astype(float)
        db_traces.append(db)
    stack = np.stack(db_traces, axis=0)
    if align_levels:
        reference = np.median(stack, axis=0)
        align_sel = ((freqs >= alignment_band[0]) & (freqs <= alignment_band[1])
                     & np.all(np.isfinite(stack), axis=0))
        if not np.any(align_sel):
            raise ValueError('alignment_band has no finite samples on the frequency grid')
        weights = audibility_weight(freqs[align_sel])
        for i, trace in enumerate(stack):
            stack[i] = trace - weighted_median((trace - reference)[align_sel], weights)
    if smooth_oct and smooth_oct > 0:
        stack = np.stack([octave_smooth_log(freqs, tr, smooth_oct) for tr in stack], axis=0)
    mean_db = np.mean(stack, axis=0)
    min_db = np.min(stack, axis=0)
    max_db = np.max(stack, axis=0)
    span_db = max_db - min_db
    max_excess_db = max_db - mean_db

    rows, counts = [], {'ALLOW': 0, 'WARN': 0, 'BLOCK': 0, 'N/A': 0}
    for F, Q, G in bands:
        f_hz, q_val, g_db = float(F), float(Q), float(G)
        if g_db <= min_boost_db:
            row = {'f_hz': f_hz, 'q': q_val, 'gain_db': g_db, 'verdict': 'N/A',
                   'span_db': None, 'max_position_excess_db': None,
                   'post_boost_excess_db': None,
                   'note': 'cut -- better-ear comb screen does not apply'}
        elif f_hz < min_freq_hz:
            row = {'f_hz': f_hz, 'q': q_val, 'gain_db': g_db, 'verdict': 'N/A',
                   'span_db': None, 'max_position_excess_db': None,
                   'post_boost_excess_db': None,
                   'note': 'below ear-comb band -- check modal/sub coupling instead'}
        else:
            idx = int(np.argmin(np.abs(freqs - f_hz)))
            span = float(span_db[idx])
            max_exc = float(max_excess_db[idx])
            post = max_exc + g_db
            if span >= span_block_db and post >= excess_threshold_db:
                verdict = 'BLOCK'
                note = ('ear/position spread %.1f dB; boost pushes best ear to %+.1f dB '
                        'above mean -- leave unboosted or verify by ear' % (span, post))
            elif span >= span_warn_db or post >= excess_threshold_db:
                verdict = 'WARN'
                note = ('moderate spread %.1f dB / post-boost excess %+.1f dB -- '
                        'audition carefully before keeping' % (span, post))
            else:
                verdict = 'ALLOW'
                note = 'consistent across positions (spread %.1f dB)' % span
            row = {'f_hz': f_hz, 'q': q_val, 'gain_db': g_db, 'verdict': verdict,
                   'span_db': round(span, 2),
                   'max_position_excess_db': round(max_exc, 2),
                   'post_boost_excess_db': round(post, 2),
                   'note': note}
        counts[row['verdict']] += 1
        rows.append(row)
    worst = ('BLOCK' if counts['BLOCK'] else
             'WARN' if counts['WARN'] else
             'ALLOW' if counts['ALLOW'] else 'N/A')
    return rows, {'counts': counts, 'worst': worst}


def peq_approx_low_shelf(f_shelf, q_shelf, gain_db, band=(25.0, 400.0), fs=FS):
    """Approximate a low shelf with one Helix-legal broad PEQ (Q>=0.5, 0.25 dB step).

    Useful when Slot 0 (dF=25) is already occupied by a PEQ on one or more
    channels so a linked sub + midbass road-noise shelf can still share the
    exact same magnitude shape across all target channels."""
    f_shelf = float(f_shelf)
    q_shelf = float(q_shelf)
    gain_db = float(gain_db)
    lo, hi = float(band[0]), float(band[1])
    fs = float(fs)
    if (not np.isfinite([f_shelf, q_shelf, gain_db, lo, hi, fs]).all()
            or f_shelf <= 0 or q_shelf <= 0 or gain_db == 0.0
            or lo <= 0 or lo >= hi or fs <= 0):
        raise ValueError('invalid parameters for peq_approx_low_shelf')
    grid = np.geomspace(lo, hi, 240)
    target = low_shelf_db(grid, f_shelf, q_shelf, gain_db, fs=fs)
    f_lo = max(20.0, 0.25 * f_shelf)
    f_hi = min(160.0, 0.9 * f_shelf)
    if f_hi < f_lo:
        f_hi = f_lo
    f_cands = np.arange(f_lo, f_hi + 1e-9, 2.5)
    q_cands = np.arange(0.50, 1.00 + 1e-9, 0.05)
    g_step_base = round(gain_db * 4.0) / 4.0
    g_cands = [round(g_step_base + d, 2) for d in (-0.5, -0.25, 0.0, 0.25, 0.5)]
    g_cands = [g for g in g_cands if g != 0.0 and (g > 0) == (gain_db > 0)]
    if not g_cands:
        g_cands = [g_step_base if g_step_base != 0.0 else (0.25 if gain_db > 0 else -0.25)]
    best_rmse = float('inf')
    best = (float(f_cands[0]), float(q_cands[0]), float(g_cands[0]))
    for f0 in f_cands:
        for q0 in q_cands:
            for g0 in g_cands:
                curve = peaking_db(grid, float(f0), float(q0), float(g0), fs=fs)
                rmse = float(np.sqrt(np.mean((curve - target) ** 2)))
                if rmse < best_rmse:
                    best_rmse = rmse
                    best = (float(f0), float(q0), float(g0))
    return {'F': round(best[0], 2), 'Q': round(best[1], 2), 'G': round(best[2], 2),
            'rmse_db': round(best_rmse, 4),
            'target_shelf': {'F': f_shelf, 'Q': q_shelf, 'G': gain_db},
            'band_hz': [lo, hi]}


if __name__ == '__main__':
    import struct

    freqs = 24000.0 / (LOGSTEP ** (1231 - np.arange(1232)))

    # ---- TEST 1: excess-GD classifier on a synthetic known system ----------
    # Build: one minimum-phase peak (EQ-able) + one reflection notch
    # (delayed copy summed -> NON-minimum-phase around the notch).
    w = 2 * np.pi * freqs
    Hpk = 10 ** (peaking_db(freqs, 300.0, 2.0, +6.0) / 20.0) \
        * np.exp(1j * np.deg2rad(0))                        # magnitude only...
    # give the peak its true min phase:
    ph_pk = minphase_from_mag(freqs, peaking_db(freqs, 300.0, 2.0, +6.0))
    Hpk = 10 ** (peaking_db(freqs, 300.0, 2.0, +6.0) / 20.0) * np.exp(1j * ph_pk)
    # DSP subtlety the classifier must honor: a reflection WEAKER than the
    # direct (a<1) makes a comb that is still MINIMUM phase (zeros inside the
    # unit circle) -> technically EQ-able. Only a DOMINANT reflection (a>1)
    # flips the notch non-minimum-phase -> un-EQ-able. Test both.
    tau = 1.0 / (2 * 1200.0)                                # antiphase at 1.2 kHz
    H_weak = Hpk * (1.0 + 0.8 * np.exp(-1j * w * tau))      # min-phase comb
    H_dom  = Hpk * (0.8 + 1.0 * np.exp(-1j * w * tau))      # dominant reflection
    i_pk = int(np.argmin(np.abs(freqs - 300)))
    near = (freqs > 1200 / 2 ** (1 / 12.)) & (freqs < 1200 * 2 ** (1 / 12.))
    print('TEST1 excess-GD classifier:')
    for nm, H, expect_nt in [('weak refl (min-phase)', H_weak, True),
                             ('dominant refl (non-min-phase)', H_dom, False)]:
        spl = 20 * np.log10(np.abs(H))
        ph = np.rad2deg(np.angle(H))
        gd, mask = excess_gd_mask(freqs, spl, ph, flat_ms=0.15)
        nt_ok = bool(np.all(mask[near])) if expect_nt else bool(np.any(~mask[near]))
        print('  %-30s peak@300 eqable=%s (exp True) | notch@1.2k %s' %
              (nm, mask[i_pk], 'stays eqable (exp)' if expect_nt else
               ('flagged un-EQ-able (exp)' if nt_ok else 'NOT flagged (FAIL)')))
        assert mask[i_pk] and nt_ok, 'excess-GD classifier failed on ' + nm

    # ---- TEST 1b: excess-phase BOOST GATE ----------------------------------
    # Ground truth a depth-only rule cannot get right: two reflection combs
    # with near-identical MAGNITUDE, one minimum-phase (reflection weaker than
    # direct) and one not (reflection dominant). Built as impulse responses so
    # magnitude and phase are mutually consistent, the way a real export is --
    # pairing an analytic phase with a sampled magnitude manufactures an
    # excess-phase residual that is an artifact of the test, not of the method.
    print('TEST1b excess-phase boost gate:')
    _fs_ir, _tau = 48000.0, 1.5e-3
    _rng = np.random.default_rng(11)
    _notch = 1.0 / (2 * _tau)                      # 333.3 Hz; odd multiples null

    def _comb_fields(r, n=2 ** 16):
        ir = np.zeros(n)
        ir[0], ir[int(round(_tau * _fs_ir))] = 1.0, r
        lin_f = np.fft.rfftfreq(n, 1.0 / _fs_ir)
        H = np.fft.rfft(ir)
        spl = np.interp(freqs, lin_f, 20 * np.log10(np.abs(H) + 1e-12))
        ph = np.rad2deg(np.interp(freqs, lin_f, np.unwrap(np.angle(H))))
        # ORDINARY measurement noise. A noiseless trace is the degenerate case
        # here, not the easy one -- it collapses the MAD normalizer. See
        # excess_phase_fields' docstring.
        return excess_phase_fields(freqs, spl + _rng.normal(0, 0.05, len(freqs)),
                                   ph + _rng.normal(0, 0.2, len(freqs)),
                                   trust_band=(200, 6000))

    _f_min, _f_non = _comb_fields(0.95), _comb_fields(1.05)
    _v_min = boost_gate_verdict(_f_min, 5 * _notch, 5.0)
    _v_non = boost_gate_verdict(_f_non, 5 * _notch, 5.0)
    _v_between = boost_gate_verdict(_f_non, 6 * _notch, 8.0)
    print('  min-phase comb  r=0.95 @notch -> %-5s (S %.2f)'
          % (_v_min['verdict'], s_at(_f_min, 5 * _notch)))
    print('  dominant refl   r=1.05 @notch -> %-5s (S %.2f @ %s Hz)'
          % (_v_non['verdict'], s_at(_f_non, 5 * _notch), _v_non['at_hz']))
    print('  same trace, between notches   -> %-5s (S %.2f)'
          % (_v_between['verdict'], s_at(_f_non, 6 * _notch)))
    # The property under test is DISCRIMINATION at matched magnitude, not a
    # particular verdict: both combs have the same notch depth, so a depth-only
    # rule scores exactly chance here. At the shipped z_warn=7/z_block=11 a
    # single mid-band case lands on WARN rather than BLOCK -- the gate is
    # deliberately specific rather than sensitive (see boost_gate_verdict's
    # measured characteristics), so assert the objection, not its grade.
    assert _v_non['verdict'] in ('WARN', 'BLOCK'), \
        'non-minimum-phase notch drew no objection: %r' % (_v_non,)
    assert _v_min['verdict'] == 'ALLOW', \
        'minimum-phase comb (genuinely fillable) was gated: %r' % (_v_min,)
    assert s_at(_f_non, 5 * _notch) > 2 * s_at(_f_min, 5 * _notch), \
        'statistic does not separate the two at matched magnitude: non %.2f vs min %.2f' \
        % (s_at(_f_non, 5 * _notch), s_at(_f_min, 5 * _notch))
    assert _v_between['verdict'] == 'ALLOW', \
        'flat region between notches gated: %r' % (_v_between,)

    # DEPTH-GUARD REGRESSION LOCK. A DEEP but genuinely minimum-phase notch:
    # the magnitude carries a -12 dB dip and the phase IS that magnitude's
    # minimum phase, so the excess phase is ~zero by construction and S sits at
    # the floor. The conjunction must ALLOW it. Upstream measured a depth-based
    # abstention rule demoting a 90/90 ground-truth score to 54/90 by
    # overriding correct ALLOWs exactly here -- depth alone must never block.
    _deep_mag = peaking_db(freqs, 1500.0, 6.0, -12.0)
    _deep_f = excess_phase_fields(freqs, _deep_mag,
                                  np.rad2deg(minphase_from_mag(freqs, _deep_mag)),
                                  trust_band=(200, 6000))
    _i_deep = int(np.argmin(np.abs(_deep_f['g'] - 1500.0)))
    _v_deep = boost_gate_verdict(_deep_f, 1500.0, 6.0)
    print('  deep MIN-phase dip (%.1f dB, S %.2f) -> %s'
          % (_deep_f['dip_db'][_i_deep], s_at(_deep_f, 1500.0), _v_deep['verdict']))
    assert _deep_f['dip_db'][_i_deep] >= 4.0, \
        'deep-dip fixture is not actually deep (%.2f dB) -- test proves nothing' \
        % _deep_f['dip_db'][_i_deep]
    assert _v_deep['verdict'] == 'ALLOW', \
        'DEPTH-GUARD REGRESSION: a deep minimum-phase dip was gated (%r). ' \
        'Any new guard must be conditioned on S, never on depth alone.' % (_v_deep,)
    # ...and that fixture is noiseless, so it must also self-report as such
    assert _v_deep['low_confidence'] is True, \
        'noiseless fixture did not trip the MAD floor flag: %r' % (_v_deep,)

    # cuts bypass the gate; the summary reports the worst verdict present
    _rows, _summary = gate_boost_bands(
        _f_non, [(5 * _notch, 5.0, +3.0), (5 * _notch, 5.0, -3.0), (900.0, 1.0, +2.0)])
    assert _rows[0]['verdict'] in ('WARN', 'BLOCK'), _rows
    assert _rows[1]['verdict'] == 'N/A', 'a CUT must bypass the boost gate: %r' % _rows[1]
    assert _summary['worst'] == _rows[0]['verdict'] and _summary['counts']['N/A'] == 1, _summary
    print('  cascade gating: %s' % _summary['counts'])

    # ---- TEST 1c: SOURCE / OEM AUDIT ---------------------------------------
    # A clean source scales exactly; a loudness contour does not. Both are
    # built here at the SAME set of volumes so the only difference is shape.
    print('TEST1c source/OEM audit:')
    _cmd = [0.0, -6.0, -12.0, -18.0]
    _base = 80.0 + peaking_db(freqs, 900.0, 1.2, -3.0)
    _clean = [_base + c for c in _cmd]
    # loudness contour: progressively more bass+top as volume drops
    _contour = [_base + c + (abs(c) / 18.0) * (low_shelf_db(freqs, 120.0, 0.7, 6.0)
                                               + high_shelf_db(freqs, 8000.0, 0.7, 3.0))
                for c in _cmd]
    # compression: delivers less than commanded at the loud end
    _comp = [_base + c * 0.85 for c in _cmd]

    _a_clean = source_level_audit(freqs, _clean, _cmd)
    _a_cont = source_level_audit(freqs, _contour, _cmd)
    _a_comp = source_level_audit(freqs, _comp, _cmd)
    for _nm, _a in (('clean source', _a_clean), ('loudness contour', _a_cont),
                    ('compressing', _a_comp)):
        _ws = max(s['max_shape_db'] for s in _a['steps'])
        _wt = max(abs(s['tracking_error_db'] or 0.0) for s in _a['steps'])
        print('  %-17s -> %-22s max shape %.2f dB, max tracking %.2f dB'
              % (_nm, _a['verdict'], _ws, _wt))
    assert _a_clean['verdict'] == 'clean', _a_clean
    assert _a_cont['verdict'] == 'level_dependent_shape', _a_cont
    assert _a_comp['verdict'] == 'compression', _a_comp
    # the contour's shape change must be found in the bass, where it was put
    _worst = max(_a_cont['steps'], key=lambda s: s['max_shape_db'])
    _i_worst = int(np.argmax(np.abs(_worst['shape_delta_db'])))
    assert freqs[_i_worst] < 300.0, \
        'contour flagged at %.0f Hz, expected the bass shelf' % freqs[_i_worst]
    # an acoustic capture must refuse to name the source as the cause
    assert _a_cont['attribution'] == 'source_or_driver_compression'
    assert any('CANNOT ATTRIBUTE' in n for n in _a_cont['notes']), _a_cont['notes']
    assert source_level_audit(freqs, _contour, _cmd, electrical=True)['attribution'] == 'source'
    # bandwidth: a source high-passed at 80 Hz should be reported as such.
    # 2nd-order Butterworth high-pass magnitude; its -6 dB point sits at
    # ~0.76 x f0, so an 80 Hz corner should be reported around 61 Hz.
    _x = (freqs / 80.0) ** 2
    _hp_db = 20 * np.log10(_x / np.sqrt(1.0 + _x ** 2))
    _bw = source_bandwidth_limits(freqs, _base + _hp_db)
    print('  bandwidth limit  -> low %.0f Hz (built an 80 Hz 2nd-order high-pass)'
          % _bw['low_hz'])
    assert 45.0 < _bw['low_hz'] < 90.0, _bw

    # ---- TEST 1d: FREQUENCY-DEPENDENT IMAGE POSITION -----------------------
    # Ground truth a single delay value cannot represent: the left side leads
    # by 300 us (pulls LOW frequencies left) while the right side is 6 dB
    # louder up high (pulls HIGH frequencies right). Level matching alone sees
    # only the second; a delay check alone sees only the first.
    print('TEST1d frequency-dependent imaging:')
    _lead_s = 300e-6
    _l_db = 80.0 * np.ones_like(freqs)
    _r_db = 80.0 + high_shelf_db(freqs, 2000.0, 0.7, 6.0)
    _l_ph = np.zeros_like(freqs)
    _r_ph = -360.0 * freqs * _lead_s                      # right lags by 300 us
    _rows = band_itd_ild(freqs, _l_db, _r_db, _l_ph, _r_ph)
    _img = image_pull(_rows)
    for _b in _img['bands']:
        print('   %5.0f-%-5.0f Hz  pull %+0.2f (%s)  ITD %s us  ILD %+0.1f dB'
              % (_b['f_lo'], _b['f_hi'], _b['pull'], _b['side'],
                 _b['itd_us'], _b['ild_db']))
    _lo_b = [b for b in _img['bands'] if b['f_hi'] <= 400][0]
    _hi_b = [b for b in _img['bands'] if b['f_lo'] >= 5000][0]
    assert abs(_lo_b['itd_us'] - 300.0) < 25.0, \
        'ITD not recovered: %.1f us, built 300' % _lo_b['itd_us']
    # Inter-channel trading model: 0.3 ms left lead = +0.30 everywhere; the
    # right side's +6 dB above the shelf = -0.37, so the top nets slightly right.
    assert _lo_b['pull'] > 0.15, 'low band should pull LEFT (time lead only): %r' % _lo_b
    assert _hi_b['pull'] < -0.02, 'high band should net RIGHT (level beats lead): %r' % _hi_b
    assert _img['verdict'] == 'smeared', \
        'opposing cues across frequency is the definition of smeared: %r' % _img
    print('  spread %.2f, mean %+0.2f -> %s'
          % (_img['spread'], _img['mean_pull'], _img['verdict']))

    # a genuinely centred system must not be flagged
    _c = image_pull(band_itd_ild(freqs, _l_db, _l_db.copy(), _l_ph, _l_ph.copy()))
    assert _c['verdict'] == 'stable', _c
    # and a uniform whole-band offset is 'pulled' (one delay fixes it), not 'smeared'
    _p = image_pull(band_itd_ild(freqs, _l_db + 3.0, _l_db, _l_ph, _l_ph.copy()))
    assert _p['verdict'] == 'pulled', _p
    print('  centred -> %s | uniform 3 dB offset -> %s' % (_c['verdict'], _p['verdict']))

    # an unusable phase fit must be dropped, not blended into a confident number
    _rng_ph = np.random.default_rng(5).normal(0, 120.0, len(freqs))
    _noise_rows = band_itd_ild(freqs, _l_db, _l_db.copy(), _rng_ph, np.zeros_like(freqs))
    assert any(b['dominant_cue'].startswith('level (time cue unusable)')
               for b in image_pull(_noise_rows)['bands']), \
        'garbage phase should disqualify the time cue, not be averaged in'

    # ---- TEST 2: optimizer recovers a known correction ---------------------
    dev = peaking_db(freqs, 500.0, 2.0, 5.0) + peaking_db(freqs, 2000.0, 1.0, 4.0)
    bands, rep = fit_peq(freqs, dev, (100, 8000), n_bands_max=4)
    print('TEST2 optimizer on synthetic (+5@500 Q2, +4@2k Q1):')
    for b in bands: print('   fit: F=%-7.1f Q=%-5.2f G=%+.2f' % b)
    print('   score %.3f -> %.3f with %d bands' % (rep['score_before'], rep['score_after'], rep['bands_used']))
    assert rep['score_after'] < 0.35 * rep['score_before'] and rep['bands_used'] <= 3


    # ---- TEST 3: filter tax discourages boosts + narrow-HF filters ---------
    # A dip that COULD be filled with a boost: without tax the fit may boost;
    # with a strong tax it should prefer to leave it (fewer/no boost bands).
    devd = -peaking_db(freqs, 3000.0, 6.0, 5.0)     # a narrow -5 dip at 3 kHz (HF)
    b_notax, _ = fit_peq(freqs, devd, (300, 8000), n_bands_max=3,
                         boost_penalty=0.0, hf_q_penalty=0.0)
    b_tax, _ = fit_peq(freqs, devd, (300, 8000), n_bands_max=3,
                       boost_penalty=1.5, hf_q_penalty=1.5)
    boosts_notax = sum(1 for _, _, G in b_notax if G > 0)
    boosts_tax = sum(1 for _, _, G in b_tax if G > 0)
    print('\nTEST3 filter tax on a narrow +HF dip (fill temptation):')
    print('  no tax  -> %d band(s), boosts=%d: %s' % (len(b_notax), boosts_notax, b_notax))
    print('  w/ tax  -> %d band(s), boosts=%d: %s' % (len(b_tax), boosts_tax, b_tax))
    assert boosts_tax <= boosts_notax, 'filter tax did not reduce boosts'

    # ---- TEST 4: headroom report ------------------------------------------
    hr = headroom_report(freqs, [(120.0, 1.0, 4.0), (1000.0, 2.0, -3.0), (110.0, 1.5, 3.0)])
    print('\nTEST4 headroom report:', hr)
    assert hr['clip_risk'] and hr['recommended_trim_db'] < 0, 'headroom report wrong'

    # ---- TEST 5: interference audit (synthetic + real "Measurements.mdat") --
    tau = 1.0 / (2 * 415.0)                       # antiphase at 415 Hz
    w = 2 * np.pi * freqs
    A = np.ones_like(freqs, dtype=complex) * 10 ** (50 / 20.0)     # solo A, 50dB
    B = 10 ** (50 / 20.0) * np.exp(-1j * w * tau)                  # solo B, delayed
    together_complex = 20 * np.log10(np.abs(A + B))                # true coherent sum
    solo_a_db = 20 * np.log10(np.abs(A)); solo_b_db = 20 * np.log10(np.abs(B))
    psum, csum, interf, flag = interference_audit(freqs, solo_a_db, solo_b_db, together_complex)
    i415 = int(np.argmin(np.abs(freqs - 415)))
    i830 = int(np.argmin(np.abs(freqs - 830)))    # back in phase an octave up (2*tau cycle)
    print('\nTEST5 interference audit (synthetic antiphase @415Hz):')
    print('  @415Hz  psum=%.1f csum=%.1f together=%.1f interf=%+.1f flagged=%s (expect True)'
          % (psum[i415], csum[i415], together_complex[i415], interf[i415], flag[i415]))
    print('  @830Hz  interf=%+.1f flagged=%s' % (interf[i830], flag[i830]))
    assert flag[i415], 'interference audit missed a known cancellation'

    # ---- TEST 6: all-pass XML matches the VERIFIED real export exactly -----
    xml = allpass_fil_str(430.0, 0.7, FN='229')
    expect = '<Fil G="0" FN="229" F="430.00" T="20" I="0" dF="20000" Q="0.7"/>'
    print('\nTEST6 allpass_fil_str:', xml)
    assert xml == expect, 'allpass XML does not match the verified real export'


    # ---- TEST9: polarity/delay search (the rungs BELOW the APF) -------------
    w = 2 * np.pi * freqs
    A9 = np.ones_like(freqs, dtype=complex)
    B9 = -np.ones_like(freqs, dtype=complex)          # pure polarity inversion
    r1 = polarity_delay_search(freqs, A9, B9, (200, 2000))
    print()
    print('TEST9 polarity/delay search:')
    print('  inverted pair  -> flip=%s delay=%.2fms improve=%.0f%% needs_apf=%s'
          % (r1['polarity_flip_B'], r1['delay_ms_B'], r1['improvement_pct'], r1['residual_needs_apf']))
    assert r1['polarity_flip_B'] and abs(r1['delay_ms_B']) < 0.05 and not r1['residual_needs_apf']
    B9b = np.exp(-1j * w * 0.0004) * np.ones_like(freqs, dtype=complex)   # 0.4 ms late
    r2 = polarity_delay_search(freqs, A9, B9b, (500, 2000))
    print('  0.4ms-late B   -> flip=%s delay=%.2fms improve=%.0f%% needs_apf=%s'
          % (r2['polarity_flip_B'], r2['delay_ms_B'], r2['improvement_pct'], r2['residual_needs_apf']))
    # B was LATE, so the fix is NEGATIVE delay on B (advance). Hardware can't
    # advance: translate a negative delay_ms_B into "+delay on the OTHER branch"
    # (the doc's negative-delay rule).
    assert (not r2['polarity_flip_B']) and abs(r2['delay_ms_B'] + 0.4) < 0.05
    # frequency-LOCALIZED rotation (APF-shaped problem): polarity/delay cannot
    # fully fix it -> the search must hand off to the APF stage
    B9c = -(allpass_H(freqs, 415.0, 0.7) ** 2) * np.ones_like(freqs, dtype=complex)
    r3 = polarity_delay_search(freqs, A9, B9c, (250, 700))
    print('  local rotation -> improve=%.0f%% needs_apf=%s (expect True)'
          % (r3['improvement_pct'], r3['residual_needs_apf']))
    assert r3['residual_needs_apf'], 'should have handed off to APF search'

    # ---- TEST10: two-level compression gate ---------------------------------
    low10 = np.zeros_like(freqs)
    high10 = low10 + 10.0                              # perfectly linear +10 dB
    hot10 = (freqs > 2000) & (freqs < 4000)
    high10[hot10] -= 2.0                               # 2 dB compression in a band
    comp10, flag10 = compression_check(low10, high10, 10.0)
    print()
    print('TEST10 compression gate: flagged=%d bins, all inside 2-4k: %s'
          % (int(flag10.sum()), bool(np.all(flag10 == hot10))))
    assert np.all(flag10[hot10]) and not np.any(flag10[~hot10])


    # ---- TEST11: shelf shapes ------------------------------------------------
    ls = low_shelf_db(freqs, 200.0, 0.7, -6.0)
    hs = high_shelf_db(freqs, 5000.0, 0.7, -3.0)
    i20 = int(np.argmin(np.abs(freqs - 20))); i200 = int(np.argmin(np.abs(freqs - 200)))
    i20k = int(np.argmin(np.abs(freqs - 20000))); i5k = int(np.argmin(np.abs(freqs - 5000)))
    print()
    print('TEST11 shelves: LS(-6@200) 20Hz=%.1f 200Hz=%.1f 20kHz=%.1f | HS(-3@5k) 20Hz=%.1f 5kHz=%.1f 20kHz=%.1f'
          % (ls[i20], ls[i200], ls[i20k], hs[i20], hs[i5k], hs[i20k]))
    assert abs(ls[i20] + 6) < 0.3 and abs(ls[i200] + 3) < 0.5 and abs(ls[i20k]) < 0.3
    assert abs(hs[i20]) < 0.3 and abs(hs[i5k] + 1.5) < 0.5 and abs(hs[i20k] + 3) < 0.4

    # ---- TEST12: special-filter writers vs REAL export lines (semantic) -----
    real_ls = '<Fil Q="1" G="-2.25" F="4980.25" FN="0" I="0" T="3" dF="25"/>'
    real_hs = '<Fil Q="0.5" G="0.25" F="5400.00" FN="29" I="0" T="4" dF="20000"/>'
    real_a1 = '<Fil Q="1" G="0" F="2000.00" FN="19" I="0" T="19" dF="2000"/>'
    real_a1i = '<Fil Q="1" G="0" F="2000.00" FN="19" I="1" T="19" dF="2000"/>'
    mine_ls = shelf_fil_str('low', 4980.25, 1, -2.25, FN='0')
    mine_hs = shelf_fil_str('high', 5400.0, 0.5, 0.25, FN='29')
    mine_a1 = allpass1_fil_str(2000.0, FN='19', dF='2000')
    mine_a1i = allpass1_fil_str(2000.0, FN='19', dF='2000', invert=True)
    def _semeq(a, b):
        da, db = fil_attrs(a), fil_attrs(b)
        # numeric-normalize
        for d_ in (da, db):
            for k in ('F', 'Q', 'G'):
                d_[k] = float(d_[k])
        return da == db
    print()
    print('TEST12 special writers: LS match=%s HS match=%s APF1 match=%s'
          % (_semeq(mine_ls, real_ls), _semeq(mine_hs, real_hs), _semeq(mine_a1, real_a1)))
    assert _semeq(mine_ls, real_ls) and _semeq(mine_hs, real_hs) and _semeq(mine_a1, real_a1)
    assert _semeq(mine_a1i, real_a1i), 'inverted APF1 string mismatch vs real export'
    print('TEST12c invert flag: I="1" writer matches the real inverted export')
    # delay semantic comparison tolerates PC-Tool attr reordering
    xa = '<OC><T PM="4" T="223" P="0"/></OC>'
    xb = '<OC><T T="223" P="0" PM="4"/></OC>'
    xc = '<OC><T T="224" P="0" PM="4"/></OC>'
    assert delays_semantically_equal(xa, xb) and not delays_semantically_equal(xa, xc)
    print('TEST12b delay semantic-equality: reorder tolerated, value change caught')


    # ---- TEST13: APF invert = the opposite-direction tool -------------------
    # invert multiplies the APF by -1: same rotation, plus 180 deg EVERYWHERE.
    #  - healthy (in-phase) pair + normal 2nd-order APF at f0 -> NULL at f0
    #  - ANTIPHASE pair + normal APF at f0 -> FIXED at f0 (the 430 Hz use-case)
    #  - antiphase pair + INVERTED APF -> still null at f0 (wrong direction
    #    locally) but FIXED far from f0 (acts as a broadband polarity flip)
    # So: if live-dialing makes the target dip worse at every F/Q, hit invert --
    # the needed rotation is on the other side of the circle.
    A13 = np.ones_like(freqs, dtype=complex)
    i415 = int(np.argmin(np.abs(freqs - 415)))
    i5k  = int(np.argmin(np.abs(freqs - 5000)))
    def sdb13(x): return 20*np.log10(np.abs(x) + 1e-12)
    healthy = sdb13(A13 + A13)[i415]
    Hn, Hi = allpass_H(freqs,415,0.7), allpass_H_inv(freqs,415,0.7)
    n_on_healthy   = sdb13(A13*Hn + A13)[i415]
    n_on_antiphase = sdb13(A13*Hn - A13)[i415]
    i_on_anti_f0   = sdb13(A13*Hi - A13)[i415]
    i_on_anti_5k   = sdb13(A13*Hi - A13)[i5k]
    print()
    print('TEST13 APF invert: healthy=%.1f | norm-on-healthy@f0=%.1f (null) | '
          'norm-on-anti@f0=%.1f (fixed) | inv-on-anti@f0=%.1f (null) @5k=%.1f (fixed)'
          % (healthy, n_on_healthy, n_on_antiphase, i_on_anti_f0, i_on_anti_5k))
    assert n_on_healthy < healthy - 30
    assert abs(n_on_antiphase - healthy) < 0.1
    assert i_on_anti_f0 < healthy - 30
    assert abs(i_on_anti_5k - healthy) < 0.5
    assert np.allclose(np.abs(Hi), 1.0)


    tgt_like = 60.0 + 0.0 * freqs
    # ---- TEST14: prediction-confidence gate ----------------------------------
    A14 = np.ones_like(freqs, dtype=complex)
    B14 = np.exp(-1j * 2 * np.pi * freqs * 0.0002) * 0.8   # coherent pair, known sum
    true_together = 20 * np.log10(np.abs(A14 + B14)) + 3.0  # +3 dB level bias (mic cal)
    r14 = prediction_confidence(freqs, A14, B14, true_together, (200, 2000))
    # now corrupt the model: pretend B was captured with a wrong time-zero
    B14bad = B14 * np.exp(-1j * 2 * np.pi * freqs * 0.004)
    r14b = prediction_confidence(freqs, A14, B14bad, true_together, (200, 2000))
    print()
    print('TEST14 prediction gate: good rms=%.2f (%s, bias %+.1f) | corrupted rms=%.2f (%s)'
          % (r14['rms_err_db'], r14['grade'], r14['level_bias_db'], r14b['rms_err_db'], r14b['grade']))
    assert r14['usable_for_phase_decisions'] and abs(r14['level_bias_db'] + 3.0) < 0.2
    assert not r14b['usable_for_phase_decisions']

    # ---- TEST15: scorecard + gain rung ---------------------------------------
    tr15 = {'System Sum': tgt_like + 2.0 * np.sin(np.log(freqs)),
            'FL Low': tgt_like - 3.0, 'FR Low': tgt_like + 0.0,
            'FL High': tgt_like + 1.0, 'FR High': tgt_like - 1.0}
    sc = tune_scorecard(freqs, tr15, tgt_like)
    print('TEST15 scorecard:', sc)
    assert abs(sc['mid_balance_db'] + 3.0) < 0.1 and abs(sc['tweeter_balance_db'] - 2.0) < 0.1
    assert sc['sum_rms_db'] > 0
    # a constant offset: signed median and abs-RMS must agree (same magnitude)
    assert abs(sc['mid_balance_abs_rms_db'] - 3.0) < 0.1
    assert abs(sc['tweeter_balance_abs_rms_db'] - 2.0) < 0.1

    # signed-median blind spot: an L/R difference that ALTERNATES sign across
    # the band medians out near zero while still being a real, large mismatch
    # everywhere -- abs-RMS must catch what the median misses.
    osc15 = 4.0 * np.sign(np.sin(2 * np.pi * np.log2(freqs / 200.0) * 1.5))
    tr15b = {'System Sum': tgt_like, 'FL Low': tgt_like + osc15, 'FR Low': tgt_like}
    sc15b = tune_scorecard(freqs, tr15b, tgt_like)
    print('TEST15b oscillating L/R (median blind spot):', sc15b)
    assert abs(sc15b['mid_balance_db']) < 0.5, 'median should read near-zero here (the blind spot)'
    assert sc15b['mid_balance_abs_rms_db'] > 2.5, 'abs-RMS must reveal the real mismatch the median hid'


    # ---- TEST17: sample-rate-aware delay conversion --------------------------
    s96 = ms_to_samples(6.52, 96000.0)
    s48 = ms_to_samples(6.52, 48000.0)
    print()
    print('TEST17 delay conversion: 6.52ms @ 96kHz=%.0f samples | @48kHz=%.0f samples (must NOT match)'
          % (s96, s48))
    assert abs(s96 - 626) < 1 and abs(s48 - 313) < 1
    assert abs(samples_to_ms(s96, 96000.0) - 6.52) < 1e-6
    # the exact failure mode this guards against: entering a 96kHz sample count
    # into a 48kHz DSP without reconversion doubles the real physical delay
    wrong_ms = samples_to_ms(s96, 48000.0)
    assert abs(wrong_ms - 13.04) < 0.01, 'sanity check on the double-delay failure mode itself'

    # ---- TEST18: driver excursion safety check -------------------------------
    safe = hpf_excursion_risk(80.0, 24.0, driver_fs_hz=32.0)
    risky = hpf_excursion_risk(35.0, 24.0, driver_fs_hz=32.0)
    gentle_ok = hpf_excursion_risk(30.0, 12.0, driver_fs_hz=25.0)
    gentle_risky = hpf_excursion_risk(20.0, 12.0, driver_fs_hz=25.0)
    print('TEST18 excursion check: 80Hz/24dB on Fs=32Hz -> risk=%s | 35Hz/24dB on Fs=32Hz -> risk=%s'
          % (safe['excursion_risk'], risky['excursion_risk']))
    assert safe['excursion_risk'] is None and risky['excursion_risk']
    assert gentle_ok['excursion_risk'] is None and gentle_risky['excursion_risk']
    assert not safe['cleared']


    # ---- TEST19: solo-level calibration ---------------------------------------
    A19 = np.full_like(freqs, 70.0)              # solo captured 8dB quieter than
    together19 = np.full_like(freqs, 70.0) + 8.0  # its true contribution to "together"
    cal = calibrate_solo_levels(freqs, A19, together19, (200, 2000))
    print()
    print('TEST19 solo-level calibration: offset=%.1fdB (expect +8) residual=%.2f'
          % (cal['level_offset_db'], cal['residual_rms_db']))
    assert abs(cal['level_offset_db'] - 8.0) < 0.1 and cal['residual_rms_db'] < 0.1

    # ---- TEST20: phase reliability score ---------------------------------------
    f20 = freqs[(freqs >= 300) & (freqs <= 3000)]
    clean_phase = -0.02 * f20                                    # pure delay, dead straight
    noisy_phase = clean_phase + 200.0 * np.sin(f20 / 60.0)         # reflection wiggle
    ph_clean_full = np.interp(freqs, f20, clean_phase)
    ph_noisy_full = np.interp(freqs, f20, noisy_phase)
    r_clean = phase_linearity_residual(freqs, ph_clean_full, (300, 3000))
    r_noisy = phase_linearity_residual(freqs, ph_noisy_full, (300, 3000))
    print('TEST20 phase reliability: clean=%.1fdeg (%s) | noisy=%.1fdeg (%s)'
          % (r_clean['rms_residual_deg'], r_clean['grade'],
             r_noisy['rms_residual_deg'], r_noisy['grade']))
    assert r_clean['trustworthy_for_timing'] and not r_noisy['trustworthy_for_timing']

    # ---- TEST21: complex vector averaging --------------------------------------
    base = np.ones_like(freqs, dtype=complex)
    comb1 = base * (1 + 0.3 * np.exp(1j * freqs / 200.0))   # position-specific comb
    comb2 = base * (1 + 0.3 * np.exp(1j * (freqs / 200.0 + 2.1)))
    comb3 = base * (1 + 0.3 * np.exp(1j * (freqs / 200.0 + 4.2)))
    avg = complex_vector_average([comb1, comb2, comb3], allow_unregistered=True)
    print('TEST21 vector avg: mean |avg-base| = %.3f (expect << 0.3, combing cancels)'
          % np.mean(np.abs(avg - base)))
    assert np.mean(np.abs(avg - base)) < 0.15

    # ---- TEST22: inert band check ----------------------------------------------
    buried = inert_band_check(target_driver_db=60.0, dominant_db=75.0)
    audible = inert_band_check(target_driver_db=72.0, dominant_db=75.0)
    print('TEST22 inert band: buried(15dB down)=%s | audible(3dB down)=%s'
          % (buried['inert'], audible['inert']))
    assert buried['inert'] and not audible['inert']

    # ---- TEST23: reaches-target-after-boost ------------------------------------
    r_ok = reaches_target_after_boost(current_db=70.0, target_db=74.0, proposed_boost_db=4.0)
    r_phase = reaches_target_after_boost(current_db=60.0, target_db=74.0, proposed_boost_db=6.0)
    print('TEST23 reaches target: ok-case short=%.1f (flag=%s) | phase-case short=%.1f (flag=%s)'
          % (r_ok['still_short_db'], r_ok['likely_phase_problem'],
             r_phase['still_short_db'], r_phase['likely_phase_problem']))
    assert not r_ok['likely_phase_problem'] and r_phase['likely_phase_problem']


    # ---- TEST24: null-boost guard on fit_peq ------------------------------------
    A24 = -peaking_db(freqs, 500.0, 1.2, 6.0)        # dip wanting a broad correction
    mask24 = ~((freqs >= 600.0) & (freqs <= 900.0))   # adjacent masked null

    def null_spill(bands):
        casc = cascade_db(freqs, bands)
        region = (freqs >= 600.0) & (freqs <= 900.0)
        return float(np.max(casc[region])) if len(bands) else 0.0

    bands_off, _ = fit_peq(freqs, A24, (200, 2000), n_bands_max=3, mask=mask24,
                          null_boost_penalty=0.0)
    bands_on, _ = fit_peq(freqs, A24, (200, 2000), n_bands_max=3, mask=mask24,
                         null_boost_penalty=3.0)
    spill_off, spill_on = null_spill(bands_off), null_spill(bands_on)
    print()
    print('TEST24 null-boost guard: spill OFF=%.2fdB (%d bands) | spill ON=%.2fdB (%d bands)'
          % (spill_off, len(bands_off), spill_on, len(bands_on)))
    assert spill_off > 2.0, 'setup check: guard-off case should actually spill into the null'
    assert spill_on < spill_off, 'null-boost guard did not reduce spillover into the masked region'


    # ---- TEST25: gating-frequency-limit (HolmImpulse-verified formula) ---------
    # HolmImpulse's own documented example: a ~1m reflection path difference
    # (~2.91ms gate) gives "cannot trust below ~344 Hz". Verify our formula
    # against that real-world reference point, not just internal consistency.
    gate_ms25 = 1000.0 / 343.0   # the gate length implied by a 343 Hz limit
    f_min25 = gating_frequency_limit(gate_ms25)
    print()
    print('TEST25 gating limit: gate=%.2fms -> f_min=%.1fHz (HolmImpulse doc: ~344Hz for ~1m path)'
          % (gate_ms25, f_min25))
    assert abs(f_min25 - 343.0) < 0.5
    assert abs(min_gate_for_frequency(f_min25) - gate_ms25) < 1e-9, 'inverse function mismatch'
    # sanity: a shorter gate (closer reflection) raises the trustworthy floor
    assert gating_frequency_limit(1.0) > gating_frequency_limit(3.0)


    # ---- TEST26: crossover_confidence bundles the band-limited checks correctly
    A26 = np.ones_like(freqs, dtype=complex) * 10 ** (75 / 20)
    B26_healthy = np.exp(-1j * 2 * np.pi * freqs * 0.0003) * 10 ** (75 / 20)
    together_healthy = 20 * np.log10(np.abs(A26 + B26_healthy) + 1e-12)
    r_healthy = crossover_confidence(freqs, A26, B26_healthy, together_healthy, (50.0, 120.0))

    B26_bad = -A26   # antiphase everywhere -> real cancellation in-band
    together_bad = 20 * np.log10(np.abs(A26 + B26_bad) + 1e-12)
    r_bad = crossover_confidence(freqs, A26, B26_bad, together_bad, (50.0, 120.0))

    print()
    print('TEST26 crossover_confidence: healthy usable=%s cancelling=%s | bad usable=%s cancelling=%s'
          % (r_healthy['usable_for_crossover_decisions'], r_healthy['destructive_interference_in_band'],
             r_bad['usable_for_crossover_decisions'], r_bad['destructive_interference_in_band']))
    assert r_healthy['usable_for_crossover_decisions'] and not r_healthy['destructive_interference_in_band']
    assert r_bad['destructive_interference_in_band']

    # ---- TEST27: interaural_group_delay_ms -- split-side (one APF per side, at
    # DIFFERENT frequencies) must show a LARGER peak interaural GD than a single
    # APF on one side alone. This is the real-session finding that motivated the
    # function: don't assume "one APF per side" is automatically gentler on
    # imaging than stacking on one side, just because each filter looks modest.
    H_split_L = allpass_H(freqs, 173.4, 4.7)
    H_split_R = allpass_H(freqs, 402.8, 8.0)
    igd_split = interaural_group_delay_ms(freqs, H_split_L, H_split_R)

    H_single_L = allpass_H(freqs, 174.0, 2.0)
    igd_single = interaural_group_delay_ms(freqs, H_single_L, None)

    peak_split = float(np.max(np.abs(igd_split)))
    peak_single = float(np.max(np.abs(igd_single)))
    print('TEST27 interaural_group_delay_ms: split-side peak=%.1fms  single-side peak=%.1fms'
          % (peak_split, peak_single))
    assert peak_split > peak_single, 'split-side should show larger interaural GD in this scenario'
    # a branch with nothing added must contribute exactly zero group delay
    zero_gd = interaural_group_delay_ms(freqs, None, None)
    assert np.allclose(zero_gd, 0.0)


    # ---- TEST30: voicing layer (voice_target + measure_tilt) --------------------
    base27 = np.zeros_like(freqs)
    # tilt round-trips through measure_tilt, and midrange pivot is preserved
    voiced27 = voice_target(freqs, base27, tilt_db_per_oct=-0.9)
    mt27 = measure_tilt(freqs, voiced27)
    i1k = int(np.argmin(np.abs(freqs - 1000)))
    print()
    print('TEST30 voicing: applied -0.9 dB/oct -> measured %.2f | 1kHz pivot level %.3f'
          % (mt27['tilt_db_per_oct'], voiced27[i1k]))
    assert abs(mt27['tilt_db_per_oct'] - (-0.9)) < 0.1, 'tilt did not round-trip'
    assert abs(voiced27[i1k]) < 0.05, 'tilt pivot did not preserve midrange level'
    # a flat target correctly reads as too bright for a car (the feature's point)
    assert measure_tilt(freqs, base27)['tilt_db_per_oct'] > -0.8
    # bass shelf lifts LF, leaves the midrange alone
    bs27 = voice_target(freqs, base27, bass_shelf_db=3.0, bass_shelf_hz=100.0)
    i50 = int(np.argmin(np.abs(freqs - 50)))
    assert bs27[i50] > 2.0 and abs(bs27[i1k]) < 0.1, 'bass shelf shape wrong'
    # presence bell is local to its center
    pr27 = voice_target(freqs, base27, presence_db=2.0, presence_hz=3000.0)
    i3k = int(np.argmin(np.abs(freqs - 3000))); i300 = int(np.argmin(np.abs(freqs - 300)))
    assert abs(pr27[i3k] - 2.0) < 0.05 and abs(pr27[i300]) < 0.2, 'presence bell not local'


    # ---- TEST31: estimate_delay_xcorr recovers a known delay, matches search sign
    A28 = np.ones_like(freqs, dtype=complex) * 10 ** (75 / 20)
    B28 = np.exp(-1j * 2 * np.pi * freqs * 0.73 / 1000.0) * 10 ** (75 / 20)
    xc28 = estimate_delay_xcorr(freqs, A28, B28, (200.0, 8000.0), max_delay_ms=2.0)
    print()
    print('TEST31 xcorr: recovered=%.3fms (injected -0.73ms correction) conf=%.1f reliable=%s'
          % (xc28['delay_ms'], xc28['confidence_ratio'], xc28['reliable']))
    assert abs(xc28['delay_ms'] - (-0.73)) < 0.02, 'xcorr delay estimate off'
    assert xc28['reliable']
    # sign convention matches polarity_delay_search: applying xcorr's own delay_ms
    # via the SAME correction formula must land on the coherent ceiling
    B28_corrected = B28 * np.exp(-1j * 2 * np.pi * freqs * xc28['delay_ms'] / 1000.0)
    # sub-100us residual error (well under one 96kHz sample) shows as small ripple
    # right at the top of the band -- check a representative range at a tolerance
    # that reflects real-world usefulness, not idealized zero-error precision.
    check_band = (freqs >= 200) & (freqs <= 6000)
    corrected_db = 20 * np.log10(np.abs(A28 + B28_corrected)[check_band] + 1e-12)
    ceiling_db = 20 * np.log10(np.abs(A28)[check_band] + np.abs(B28)[check_band] + 1e-12)
    assert np.allclose(corrected_db, ceiling_db, atol=0.1), 'xcorr sign convention mismatch'

    # noisy/random phase (simulated bad capture) must read as unreliable, not confident-wrong
    rng28 = np.random.RandomState(0)
    B28_noisy = np.exp(1j * rng28.uniform(-np.pi, np.pi, len(freqs))) * 10 ** (75 / 20)
    xc28_noisy = estimate_delay_xcorr(freqs, A28, B28_noisy, (200.0, 8000.0), max_delay_ms=2.0)
    print('TEST28 xcorr on garbage phase: conf=%.1f reliable=%s (must be False)'
          % (xc28_noisy['confidence_ratio'], xc28_noisy['reliable']))
    assert not xc28_noisy['reliable']

    # ---- TEST32: polarity_delay_search's cross-check agrees on clean data ------
    r29 = polarity_delay_search(freqs, A28, B28, (200.0, 8000.0), max_delay_ms=2.0)
    print('TEST32 cross-check: grid=%.3fms xcorr=%.3fms agrees=%s'
          % (r29['delay_ms_B'], r29['xcorr_delay_ms'], r29['xcorr_agrees']))
    assert r29['xcorr_agrees']
    assert abs(r29['delay_ms_B'] - r29['xcorr_delay_ms']) < 0.05

    # ---- TEST33: lr_match_report flags a real L/R gap, clears on a match --------
    left33 = peaking_db(freqs, 1500.0, 2.0, 3.0)      # left channel +3dB bump @1.5k
    right33 = np.zeros_like(freqs)
    rep33 = lr_match_report(freqs, left33, right33, band=(300.0, 6000.0), flag_db=1.5)
    print('\nTEST33 lr_match_report (left +3dB@1.5k vs flat right):')
    print('  regions:', rep33['regions'], '| overall=%.2f dB | stable=%s' %
          (rep33['overall_mismatch_db'], rep33['stable']))
    assert not rep33['stable'] and len(rep33['regions']) >= 1
    r0 = rep33['regions'][0]
    assert abs(r0['peak_hz'] - 1500.0) < 1500.0 * 0.15
    assert r0['louder_side'] == 'left' and r0['peak_delta_db'] > 1.5

    rep33b = lr_match_report(freqs, left33, left33, band=(300.0, 6000.0), flag_db=1.5)
    assert rep33b['stable'] and rep33b['overall_mismatch_db'] < 0.05
    print('  identical L/R -> stable=%s overall=%.3f dB (exp ~0)' %
          (rep33b['stable'], rep33b['overall_mismatch_db']))

    # ---- TEST34: fit_peq partner matching -- closes an L/R gap that this
    # channel's own distance-to-target alone would never justify a band for ------
    partner34 = peaking_db(freqs, 1500.0, 2.0, 3.0)   # "left" ended up +3dB@1.5k
    dev_r34 = np.zeros_like(freqs)                     # "right" already matches target
    bands_off34, rep_off34 = fit_peq(freqs, dev_r34, (200.0, 6000.0), n_bands_max=3)
    print('\nTEST34 partner match: without partner_weight, right stays untouched:', bands_off34)
    assert len(bands_off34) == 0, 'right should not touch an already-flat curve on its own'

    # partner_weight=1.0 is deliberately NOT enough here -- the existing boost
    # tax (boost_penalty/selection_tax_weight) correctly resists a boost that
    # only helps partner-matching and does nothing for this channel's own
    # target accuracy. That resistance is a feature, not a bug: matching a
    # partner isn't free, and the caller must weight it high enough to say
    # "the image-stability payoff is worth it here."
    bands_on34, rep_on34 = fit_peq(freqs, dev_r34, (200.0, 6000.0), n_bands_max=3,
                                   partner_target_db=partner34, partner_weight=3.0,
                                   partner_band=(700.0, 5000.0))
    print('TEST34 partner match: with partner_weight=3, right gets:', bands_on34)
    print('  partner mismatch %.3f -> %.3f' %
          (rep_on34['partner_mismatch_before'], rep_on34['partner_mismatch_after']))
    assert len(bands_on34) >= 1, 'partner matching should justify a band here'
    assert rep_on34['partner_mismatch_after'] < 0.5 * rep_on34['partner_mismatch_before']

    right_corrected34 = dev_r34 + cascade_db(freqs, bands_on34)
    rep34_after = lr_match_report(freqs, partner34, right_corrected34, band=(300.0, 6000.0))
    print('  lr_match_report after partner match: stable=%s overall=%.2f dB' %
          (rep34_after['stable'], rep34_after['overall_mismatch_db']))
    assert rep34_after['overall_mismatch_db'] < 1.0, 'partner match should close most of the L/R gap'

    # ---- TEST35: spatial_consistency separates a real dip from a comb-filter
    # null that just happens to sit under the mic at one position ---------------
    real_dip35 = peaking_db(freqs, 300.0, 2.0, -6.0)      # holds at every position
    rng35 = np.random.RandomState(1)
    null_centers35 = [380.0, 415.0, 450.0, 415.0]         # wanders position to position
    positions35 = []
    for nc in null_centers35:
        noise = rng35.normal(0, 0.2, size=freqs.shape)
        positions35.append(real_dip35 + peaking_db(freqs, nc, 8.0, -8.0) + noise)
    sc35 = spatial_consistency(freqs, positions35, consistent_db=1.5, min_positions=3)
    i300_35 = int(np.argmin(np.abs(freqs - 300.0)))
    i415_35 = int(np.argmin(np.abs(freqs - 415.0)))
    print('\nTEST35 spatial_consistency: real dip@300Hz spread=%.2fdB mask=%s conf=%.2f | '
          'wandering null@415Hz spread=%.2fdB mask=%s conf=%.2f' %
          (sc35['spread_db'][i300_35], sc35['mask'][i300_35], sc35['conf'][i300_35],
           sc35['spread_db'][i415_35], sc35['mask'][i415_35], sc35['conf'][i415_35]))
    assert sc35['mask'][i300_35] and sc35['conf'][i300_35] > 0.7, \
        'real, position-invariant dip should stay trusted'
    assert not sc35['mask'][i415_35] and sc35['conf'][i415_35] < 0.5, \
        'position-varying null should be excluded/down-weighted'

    # too few positions must refuse outright rather than silently trust a
    # single-position measurement it cannot actually validate
    try:
        spatial_consistency(freqs, positions35[:2], min_positions=3)
        raise AssertionError('spatial_consistency accepted too few positions')
    except ValueError:
        pass
    print('  <3 positions correctly rejected')

    # ---- TEST36: predicted_vs_measured closes the predict -> re-measure loop,
    # correctly tolerating a broadband level offset (different playback volume)
    # rather than mistaking it for a tuning result -------------------------------
    rng36 = np.random.RandomState(3)

    # a real, fillable dip: corrected, re-measured 1.5dB quieter + small noise
    before36a = peaking_db(freqs, 300.0, 2.0, -6.0)
    band36a = [(300.0, 2.0, 6.0)]
    after36a = (before36a + cascade_db(freqs, band36a) - 1.5 +
               rng36.normal(0, 0.3, len(freqs)))

    # an interference null 'corrected' with a boost that never lands
    # acoustically (measured stays ~unchanged despite the predicted lift)
    before36b = peaking_db(freqs, 415.0, 6.0, -8.0)
    band36b = [(415.0, 6.0, 5.0)]
    after36b = before36b - 1.5 + rng36.normal(0, 0.3, len(freqs))

    r36a = predicted_vs_measured(freqs, before36a, after36a, band36a)
    r36b = predicted_vs_measured(freqs, before36b, after36b, band36b)
    print('\nTEST36 predicted_vs_measured:')
    print('  real dip, -1.5dB quieter re-measure:', r36a['level_offset_db'], r36a['bands'])
    print('  interference null, boost never lands:', r36b['level_offset_db'], r36b['bands'])
    assert abs(r36a['level_offset_db'] - (-1.5)) < 0.3, 'should recover the injected level offset'
    assert r36a['bands'][0]['verdict'] == 'confirmed', \
        'a real correction should be confirmed despite the level offset, not flagged'
    assert r36b['bands'][0]['verdict'] == 'reverted_recommended', \
        'a boost that never landed acoustically should be flagged for reconsideration'

    # low confidence in the region must override to inconclusive even when the
    # numbers alone would otherwise say "confirmed"
    conf36 = np.full_like(freqs, 0.05)
    r36c = predicted_vs_measured(freqs, before36a, after36a, band36a, conf=conf36)
    assert r36c['bands'][0]['verdict'] == 'inconclusive'
    print('  low-confidence region correctly overridden to inconclusive')

    # ---- TEST37: minphase Nyquist guard (silent-wrong-answer prevention) ----
    # Before 2026-07-31 an axis reaching past the assumed Nyquist was silently
    # CLAMPED to flat phase, which excess_gd_mask reads as "perfectly
    # minimum-phase" = safe to EQ, on data that doesn't exist. Fail loudly.
    f37 = np.geomspace(20.0, 40000.0, 800)
    mag37 = peaking_db(f37, 1000.0, 2.0, 6.0)
    try:
        minphase_from_mag(f37, mag37)          # default fs=48k -> Nyquist 24k
        raise AssertionError('minphase_from_mag must reject an axis above Nyquist')
    except ValueError as e:
        assert 'Nyquist' in str(e)
    mp37 = minphase_from_mag(f37, mag37, fs=2.2 * 40000.0)
    above37 = f37 > 24000.0
    assert not np.allclose(mp37[above37], 0.0), 'above-Nyquist phase must be real, not flat'
    gd37, mask37 = excess_gd_mask(f37, mag37, np.rad2deg(mp37))
    assert mask37.all(), 'a pure minimum-phase input must classify as fully EQ-able'
    print('\nTEST37 minphase Nyquist guard: rejects over-range axis, auto-rate '
          'handles 40 kHz export, min-phase input still classifies EQ-able')

    # ---- TEST38: fit_peaking_to_shelf recovers a known LS+HS pair -------------
    # Same reference case (values and tolerances) the sibling Alpine tool this
    # was generalized from used for its own headless self-check -- confirms
    # the ported math + scipy-DE optimizer reproduce that result.
    shelves38 = [('high', 10000.0, 0.71, 3.28), ('low', 8644.0, 0.71, -4.78)]
    bands38, rep38 = fit_peaking_to_shelf(
        shelves38, 4, (3000.0, 20000.0), q_lim=(0.404, 6.0), fs=96000.0, seed=3)
    print('\nTEST38 fit_peaking_to_shelf (HS 10000/0.71/+3.28 + LS 8644/0.71/-4.78, '
          '4 PK, 3k-20k, 96 kHz):')
    for F, Q, G in bands38:
        print('   PK  %6.0f Hz   %+.2f dB   Q %.3f' % (F, G, Q))
    print('   rms=%.3f dB  max=%.3f dB  dropped=%d' %
          (rep38['rms_db'], rep38['max_err_db'], rep38['dropped']))
    assert rep38['rms_db'] < 0.05, 'fit_peaking_to_shelf RMS too high'
    assert rep38['max_err_db'] < 0.20, 'fit_peaking_to_shelf max error too high'

    # ---- TEST39: delay_sweep recovers a known synthetic skew --------------
    # Added 2026-08-08 after a real session where polarity_delay_search's
    # damage_band swallowed a genuine small gain on a sub/mids pair -- see
    # that function's docstring and delay_sweep's own docstring for the full
    # story. This confirms the replacement tool actually works: exact
    # recovery of a known injected delay, correct maximin behavior across
    # two datasets with DIFFERENT individual optima, and correct ambiguity
    # detection on a band narrow enough to have real cycle-slip structure.
    f39 = np.linspace(100.0, 300.0, 600)
    mag39 = 1.0 + 0.3 * np.sin(2 * np.pi * (f39 - 100) / 400.0)
    a39 = mag39 * np.exp(1j * 0.01 * f39)
    skew39 = 0.4
    b39 = a39 * np.exp(-1j * 2 * np.pi * f39 * skew39 / 1000.0)
    r39 = delay_sweep(f39, a39, b39, (120, 280), max_delay_ms=1.0, steps=401)
    assert abs(r39['best_delay_ms'] - (-skew39)) < 0.01, \
        'delay_sweep must recover a known synthetic skew: got %r' % r39
    assert abs(r39['best_gain_db'] - 3.01) < 0.02, \
        'equal-magnitude in-phase alignment must hit the ~3.01 dB coherent ceiling'
    assert not r39['ambiguous'], 'a wide, single-lobe band must not flag ambiguous'
    print('\nTEST39a delay_sweep: recovers exact synthetic skew (%.3f ms), '
          'hits theoretical coherent ceiling, not ambiguous' % r39['best_delay_ms'])

    mag39b = 1.0 + 0.3 * np.cos(2 * np.pi * (f39 - 100) / 350.0)
    a39b = mag39b * np.exp(1j * 0.02 * f39)
    skew39b = -0.25
    b39b = a39b * np.exp(-1j * 2 * np.pi * f39 * skew39b / 1000.0)
    alone_a = delay_sweep(f39, a39, b39, (120, 280), max_delay_ms=1.0, steps=401)['best_delay_ms']
    alone_b = delay_sweep(f39, a39b, b39b, (120, 280), max_delay_ms=1.0, steps=401)['best_delay_ms']
    mm39 = delay_sweep(f39, a39, b39, (120, 280), max_delay_ms=1.0, steps=401,
                       datasets=[(f39, a39b, b39b)])
    lo39, hi39 = sorted([alone_a, alone_b])
    assert lo39 < mm39['maximin_delay_ms'] < hi39, \
        'maximin delay must sit strictly between the two datasets\' own individual optima, not equal either: %r' % mm39
    print('TEST39b delay_sweep maximin: dataset optima %.2f / %.2f ms -> maximin %.2f ms '
          '(between them, favoring neither)' % (alone_a, alone_b, mm39['maximin_delay_ms']))

    f39c = np.linspace(2000.0, 6000.0, 4000)
    a39c = np.ones_like(f39c, dtype=complex)
    skew39c = 0.45  # deliberately close to one cycle at ~2200 Hz
    b39c = a39c * np.exp(-1j * 2 * np.pi * f39c * skew39c / 1000.0)
    r39c_wide = delay_sweep(f39c, a39c, b39c, (2000, 4000), max_delay_ms=1.5, steps=301)
    r39c_narrow = delay_sweep(f39c, a39c, b39c, (2100, 2300), max_delay_ms=1.5, steps=301)
    assert not r39c_wide['ambiguous'], \
        'a band wide enough to resolve the true lobe from its neighbors must not flag ambiguous'
    assert r39c_narrow['ambiguous'], \
        'a band narrow enough to sit near a single cycle must flag the real cycle-ambiguity here'
    print('TEST39c delay_sweep ambiguity flag: wide band (2000-4000 Hz) correctly '
          'confident, narrow band near one cycle (2100-2300 Hz) correctly flagged ambiguous')

    # ---- TEST40: anchor sensitivity -- default wide bands agree, a bad narrow
    # anchor overlapping a null is flagged sensitive against clean ones --------
    tgt40 = np.zeros_like(freqs)
    meas40 = (peaking_db(freqs, 100.0, 3.0, 1.5)
             - peaking_db(freqs, 450.0, 4.0, 8.0)
             + peaking_db(freqs, 700.0, 3.0, 3.0))
    r40a = anchor_sensitivity_report(freqs, meas40, tgt40, candidate_band=(80.0, 130.0))
    print('\nTEST40a anchor sensitivity (default wide bands): range=%.2fdB sensitive=%s'
          % (r40a['range_db'], r40a['anchor_sensitive']))
    assert not r40a['anchor_sensitive'] and r40a['sign_consistent']
    r40b = anchor_sensitivity_report(freqs, meas40, tgt40, candidate_band=(80.0, 130.0),
                                     anchor_bands_list=[(400.0, 500.0), (1000.0, 3000.0), (150.0, 350.0)])
    print('TEST40b anchor sensitivity (one anchor dominated by a null): range=%.2fdB sensitive=%s'
          % (r40b['range_db'], r40b['anchor_sensitive']))
    assert r40b['anchor_sensitive'] and r40b['range_db'] > 3.0

    # ---- TEST41: causal A/B delta survives independent-re-anchor blindness -----
    tgt41 = -0.9 * np.log2(freqs / 1000.0)
    A41 = tgt41.copy()
    B41 = tgt41 - 1.5                                   # a real -1.5dB common-mode cut
    i1k = int(np.argmin(np.abs(freqs - 1000.0)))
    off_a = target_anchor_offset(freqs, A41, tgt41)
    off_b = target_anchor_offset(freqs, B41, tgt41)
    wrong_hidden = (B41 - (tgt41 + off_b)) - (A41 - (tgt41 + off_a))
    right_delta = causal_ab_delta(freqs, A41, B41)
    print('\nTEST41 causal A/B: independent-re-anchor hides it at %+.2fdB, '
          'causal_ab_delta finds %+.2fdB (real change -1.5dB)'
          % (wrong_hidden[i1k], right_delta[i1k]))
    assert abs(wrong_hidden[i1k]) < 0.05, 'the wrong pattern should hide the real change'
    assert abs(right_delta[i1k] - (-1.5)) < 0.1, 'causal_ab_delta must recover the real change'

    # ---- TEST42: MMM overrides a fixed-point tonal prediction -------------------
    rej = mmm_overrides_fixed_point(1.5, -0.3)
    acc = mmm_overrides_fixed_point(1.5, 1.2)
    acc2 = mmm_overrides_fixed_point(-2.0, -1.8)   # predicted a cut, not a gain -- not this guard's concern
    print('\nTEST42 MMM-overrides-fixed-point: reject=%s accept=%s accept(no-gain-claimed)=%s'
          % (rej['verdict'], acc['verdict'], acc2['verdict']))
    assert rej['verdict'] == 'reject_tonal_claim'
    assert acc['verdict'] == 'accept_tonal_claim'
    assert acc2['verdict'] == 'accept_tonal_claim'

    # ---- TEST43: duplicate trace detection --------------------------------------
    f43 = freqs
    trace_x = peaking_db(f43, 1000.0, 2.0, -3.0)
    traces43 = {
        'FinalState_FR': (f43, trace_x),
        'ABTest315_FR_B': (f43, trace_x.copy()),          # byte-identical re-export
        'RealSession2': (f43, trace_x + np.random.RandomState(1).normal(0, 0.15, len(f43))),
    }
    dupes = detect_duplicate_traces(traces43)
    print('\nTEST43 duplicate detection:', dupes)
    assert len(dupes) == 1 and set(dupes[0]) == {'FinalState_FR', 'ABTest315_FR_B'}
    assert not any('RealSession2' in g for g in dupes), 'a genuinely different session must not be flagged'

    # ---- TEST44: stable-near-zero must NOT read as unreliable -------------------
    near_zero = [0.05, 0.15, -0.05, 0.2, 0.1, -0.1]     # mean~0.1, SD~0.12
    rep44a = historical_repeatability(near_zero)
    print('\nTEST44a stable-near-zero: %r' % rep44a)
    assert rep44a['verdict'] == 'stable_near_zero', \
        'a low-SD near-zero band must read as a real finding, not unreliable'
    scattered = [1.5, -2.0, 0.5, -1.8, 2.2, -0.3]        # high SD regardless of mean
    rep44b = historical_repeatability(scattered)
    print('TEST44b genuinely scattered: %r' % rep44b)
    assert rep44b['verdict'] == 'unreliable'
    real_effect = [1.4, 1.6, 1.5, 1.55, 1.45]            # low SD, real nonzero mean
    rep44c = historical_repeatability(real_effect)
    print('TEST44c stable nonzero: %r' % rep44c)
    assert rep44c['verdict'] == 'stable_nonzero'

    # ---- TEST45: model-discrimination gate -- a lower residual is not a
    # finding unless it clears the data's own uncertainty (2026-08-10 case:
    # 0.46 vs 0.30 dB rms against ~0.8-0.95 dB LF path noise) -------------------
    r45a = models_discriminable(0.46, 0.30, uncertainty_db=0.85)
    print('\nTEST45a not discriminable (real project numbers): %r' % r45a)
    assert r45a['verdict'] == 'not_discriminable' and r45a['preferred_model'] is None
    r45b = models_discriminable(2.4, 0.3, uncertainty_db=0.85)
    print('TEST45b clearly discriminable: %r' % r45b)
    assert r45b['verdict'] == 'discriminable' and r45b['preferred_model'] == 'b'

    print('\nALL TESTS PASSED')
