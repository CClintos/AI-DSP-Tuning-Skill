# loudness.py -- ISO 226:2003 equal-loudness contours, and what they say
# about voicing at the level you actually listen at.
#
# The ear loses bass faster than midrange as the level drops: a balance that
# sounds right at 85 phon sounds thin at 65. A target curve is voiced at some
# level; played quieter, its bass reads lighter by the difference between the
# two contours (relative to 1 kHz). This module computes that difference. It
# is a MODEL of an average listener, used only to propose a voicing option for
# a blind A/B -- never a correction, and never a reason to boost on its own.
#
# Table: ISO 226:2003, Table 1 (frequency, alpha_f, L_U, T_f), 20 Hz-12.5 kHz.
# Valid 20-90 phon (to 80 phon above 4 kHz); outside that range the contour is
# extrapolated and labelled so.
import numpy as np

ISO_F = np.array([20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630,
                  800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500],
                 dtype=float)
ISO_AF = np.array([0.532, 0.506, 0.480, 0.455, 0.432, 0.409, 0.387, 0.367, 0.349, 0.330, 0.315,
                   0.301, 0.288, 0.276, 0.267, 0.259, 0.253, 0.250, 0.246, 0.244, 0.243, 0.243,
                   0.243, 0.242, 0.242, 0.245, 0.254, 0.271, 0.301])
ISO_LU = np.array([-31.6, -27.2, -23.0, -19.1, -15.9, -13.0, -10.3, -8.1, -6.2, -4.5, -3.1, -2.0,
                   -1.1, -0.4, 0.0, 0.3, 0.5, 0.0, -2.7, -4.1, -1.0, 1.7, 2.5, 1.2, -2.1, -7.1,
                   -11.2, -10.7, -3.1])
ISO_TF = np.array([78.5, 68.7, 59.5, 51.1, 44.0, 37.5, 31.5, 26.5, 22.1, 17.9, 14.4, 11.4, 8.6,
                   6.2, 4.4, 3.0, 2.2, 2.4, 3.5, 1.7, -1.3, -4.2, -6.0, -5.4, -1.5, 6.0, 12.6,
                   13.9, 12.3])
VALID_PHON = (20.0, 90.0)


def contour_table(phon):
    """SPL (dB) of the `phon` equal-loudness contour at the 29 ISO frequencies."""
    phon = float(phon)
    af = 4.47e-3 * (10.0 ** (0.025 * phon) - 1.15) + \
        (0.4 * 10.0 ** ((ISO_TF + ISO_LU) / 10.0 - 9.0)) ** ISO_AF
    return 10.0 / ISO_AF * np.log10(af) - ISO_LU + 94.0


def _interp(freqs, values):
    f = np.clip(np.asarray(freqs, dtype=float), ISO_F[0], ISO_F[-1])
    return np.interp(np.log10(f), np.log10(ISO_F), values)


def contour_db(freqs, phon):
    """The contour on any grid, log-interpolated and held flat past 20 Hz / 12.5 kHz."""
    return _interp(freqs, contour_table(phon))


def threshold_db(freqs):
    """Threshold of hearing (T_f), dB SPL."""
    return _interp(freqs, ISO_TF)


def compensation_db(freqs, listening_phon, reference_phon):
    """How much louder each frequency must be, relative to 1 kHz, for a
    balance voiced at reference_phon to sound the same at listening_phon.
    Positive in the bass when listening quieter than the reference."""
    lis = contour_table(listening_phon) - listening_phon
    ref = contour_table(reference_phon) - reference_phon
    return _interp(freqs, lis - ref)


def in_valid_range(phon):
    return VALID_PHON[0] <= float(phon) <= VALID_PHON[1]


# --------------------------------------------------------------------------
# LOUDNESS MATCHING FOR A BLIND A/B. Two versions of a tune must play equally
# LOUD, not equally strong in some weighted power sum. A power sum is
# dominated by wherever the level is highest -- in a car, the bass -- while
# loudness adds up compressed contributions across the ear's bands, of which
# the bass occupies few. Checked against ISO 532-1 (Zwicker, stationary,
# diffuse field, pink programme through the default in-car target at 80 dB)
# on nine typical tune changes, the old audibility-weighted power sum was off
# by 0.76 dB rms and 1.56 dB at worst (a +4 dB bass shelf read +1.85 dB
# louder; ISO 532-1 says +0.29), and it under-read presence changes (+2 dB at
# 2.2 kHz read +0.27; ISO 532-1 says +0.58). The model below was within
# 0.11 dB of ISO 532-1 on all nine, and moves by 0.1 dB or less between 70
# and 90 dB. It is a model checked against a standard, not a listening test.

def erb_number(freqs):
    """ERB-rate (Cam) of a frequency in Hz (Glasberg and Moore)."""
    return 21.4 * np.log10(4.37 * np.asarray(freqs, dtype=float) / 1000.0 + 1.0)


def phon_from_spl(freqs, spl_db):
    """ISO 226:2003 loudness level (phon) of a narrow band at spl_db."""
    af, lu, tf = _interp(freqs, ISO_AF), _interp(freqs, ISO_LU), _interp(freqs, ISO_TF)
    bf = ((0.4 * 10 ** ((np.asarray(spl_db, dtype=float) + lu) / 10.0 - 9.0)) ** af
          - (0.4 * 10 ** ((tf + lu) / 10.0 - 9.0)) ** af + 0.005135)
    return 40.0 * np.log10(np.maximum(bf, 1e-12)) + 94.0


def sones_from_phon(phon):
    """Loudness in sones: doubles per 10 phon above 40, falls faster below."""
    phon = np.asarray(phon, dtype=float)
    return np.where(phon >= 40.0, 2.0 ** ((phon - 40.0) / 10.0),
                    (np.maximum(phon, 0.0) / 40.0) ** 2.642)


def programme_sones(freqs, level_db, band=(40.0, 16000.0), step=0.25):
    """Loudness (sones) of pink programme whose level per log-spaced bin is
    level_db (dB SPL): the power in each ERB-wide band becomes a loudness
    level (ISO 226) and the bands are summed along the ERB-rate scale.
    `freqs` must be log-spaced (the common grid, or a masked part of it)."""
    f = np.asarray(freqs, dtype=float)
    cum = np.concatenate(([0.0], np.cumsum(10 ** (np.asarray(level_db, dtype=float) / 10.0))))
    z = np.arange(erb_number(band[0]), erb_number(band[1]) + 1e-9, step)
    fc = (10 ** (z / 21.4) - 1.0) * 1000.0 / 4.37
    half = 0.5 * 24.7 * (4.37 * fc / 1000.0 + 1.0)
    lo = np.searchsorted(f, np.maximum(fc - half, f[0]))
    hi = np.searchsorted(f, np.minimum(fc + half, f[-1]))
    band_spl = 10.0 * np.log10(np.maximum(cum[hi] - cum[lo], 1e-30))
    return float(np.sum(sones_from_phon(phon_from_spl(fc, band_spl))) * step)


def equal_loudness_change_db(freqs, before_db, after_db, level_db=80.0, band=(40.0, 16000.0), programme="pink"):
    """dB by which `after` is LOUDER than `before` (positive = after louder):
    minus the broadband gain that makes `after` exactly as loud as `before`,
    with `before` playing at level_db overall. Use it to level-match two
    versions of a tune for a blind A/B. Traces are responses on the log grid
    (absolute level is not needed; level_db sets it)."""
    f = np.asarray(freqs, dtype=float)
    b, a = np.asarray(before_db, dtype=float), np.asarray(after_db, dtype=float)
    tilt = programme_tilt(f, programme)
    b, a = b + tilt, a + tilt
    ok = np.isfinite(a) & np.isfinite(b)
    f, b, a = f[ok], b[ok], a[ok]
    sel = (f >= band[0]) & (f <= band[1])
    if np.count_nonzero(sel) < 8:
        raise ValueError('no finite data in the loudness band')
    cal = level_db - 10.0 * np.log10(np.sum(10 ** (b[sel] / 10.0)))
    target = programme_sones(f, b + cal, band)
    lo, hi = -12.0, 12.0
    for _ in range(32):
        mid = 0.5 * (lo + hi)
        if programme_sones(f, a + cal + mid, band) > target:
            hi = mid
        else:
            lo = mid
    return float(-0.5 * (lo + hi))


def programme_tilt(freqs, programme):
    """Assumed programme per octave relative to pink. No IEC calibration."""
    f = np.asarray(freqs, dtype=float)
    if programme == 'pink':
        return np.zeros_like(f)
    if programme == 'music':
        return -3.0 * np.log2(np.maximum(1.0, f / 1000.0))
    raise ValueError('expected pink or music')


def equivalent_pink_level(freqs, response, dbc, programme='pink'):
    """ERB model equivalent flat pink level, a relative phon proxy only.

    Normalize the measured pink response and a flat reference to the same
    C-weighted power before comparing their integrated loudness. The music
    option models a programme change at fixed gain after that calibration.
    """
    f = np.geomspace(40., 12500., 400)
    x = np.asarray(freqs, float)
    y = np.asarray(response, float)
    good = np.isfinite(x) & np.isfinite(y) & (x > 0)
    x, y = x[good], y[good]
    gaps = np.diff(np.log2(np.clip(x, 40., 12500.)))
    if (len(x) < 8 or x[0] > 40 or x[-1] < 12500 or np.any(np.diff(x) <= 0)
            or np.any(gaps > .5) or not np.isfinite(dbc)):
        raise ValueError('need a continuous 40 Hz to 12.5 kHz pink response')
    trace = np.interp(np.log(f), np.log(x), y)
    c = 20 * np.log10((12200 * f)**2 / ((f*f + 20.6**2) * (f*f + 12200**2))) + .06

    def calibrated(db):
        return db + dbc - 10 * np.log10(np.sum(10**((db+c)/10)))

    flat = calibrated(np.zeros_like(f))
    observed = calibrated(trace) + programme_tilt(f, programme)
    delta = equal_loudness_change_db(f, flat, observed, level_db=flat[0]+10*np.log10(len(f)),
                                    band=(40., 12500.))
    if abs(delta) >= 11.999:
        raise ValueError('spectrum outside the loudness model matching range')
    return float(dbc + delta)


def bark(freqs):
    f = np.asarray(freqs, float)
    return 13 * np.arctan(.00076*f) + 3.5*np.arctan((f/7500.)**2)


def excitation_pattern(freqs, noise_db):
    """Asymmetric masker envelope proxy. Use max to avoid counting
    correlated neighbouring RTA bands several times. Never fill data gaps."""
    z = bark(freqs)
    levels = np.asarray(noise_db, float)
    live = np.isfinite(levels)
    out = np.full_like(levels, np.nan)
    if live.any():
        dz = z[live, None] - z[live]
        slope = np.clip(24 - .35 * (levels[live] - 35), 5., 24.)
        out[live] = np.max(levels[live] - np.abs(dz)*np.where(dz > 0, slope, 27.), axis=1)
    return out


def brightness(freqs, measured, target, support):
    """Target-relative upper-band checks. Dimensionless sharpness proxy,
    not DIN acum. Assumes a common log grid and a pink test signal."""
    f = np.asarray(freqs, float)
    db, ref = np.asarray(measured, float), np.asarray(target, float)
    live = np.asarray(support, bool) & np.isfinite(db) & np.isfinite(ref)
    body = (f >= 1000) & (f <= 4000)
    hiss = (f >= 5500) & (f <= 9000)
    band = (f >= 1000) & (f <= 9000)
    if (body.sum() < 8 or hiss.sum() < 4 or not live[band].all()
            or f[band].min() > 1100 or f[band].max() < 8500
            or np.max(np.diff(np.log2(f[band]))) > .35):
        return {'status': 'missing_evidence'}
    z = bark(f[band])
    w = z * np.exp(.17 * np.maximum(z - 15.8, 0.))
    def index(curve):
        return float(np.average(w, weights=10**((curve[band]-np.mean(curve[body]))*.03)))
    residual = db - ref
    excess = float(np.mean(residual[hiss]) - np.mean(residual[body]))
    return {'status': 'advisory', 'sharpness_proxy': round(index(db), 3),
            'target_sharpness_proxy': round(index(ref), 3),
            'sibilance_excess_db': round(excess, 2), 'check_sibilance': excess >= 2.,
            'model': '1-9 kHz compressed Bark-weighted index (not acum). Listen for excess S sounds '
                     'when 5.5-9 kHz exceeds 1-4 kHz by 2 dB relative to target.'}
