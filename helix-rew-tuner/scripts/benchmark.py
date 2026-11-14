#!/usr/bin/env python3
"""Deterministic synthetic guard suite for robust DSP fitting."""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import tunelib


def make_guard(name, actual, operator, expected):
    comparisons = {
        "==": lambda a, b: a == b,
        "!=": lambda a, b: a != b,
        "<": lambda a, b: a < b,
        "<=": lambda a, b: a <= b,
        ">": lambda a, b: a > b,
        ">=": lambda a, b: a >= b,
    }
    if operator not in comparisons:
        raise ValueError("unsupported guard operator: %s" % operator)
    return {
        "name": name,
        "passed": bool(comparisons[operator](actual, expected)),
        "actual": actual,
        "operator": operator,
        "expected": expected,
    }


def _frequencies():
    return np.geomspace(100.0, 10000.0, 401)


def _fit_metrics(freqs, deviations, fit_band, bands, mask=None, conf=None):
    """Comparable position outcomes for legacy and robust fitters."""
    deviations = np.atleast_2d(np.asarray(deviations, dtype=float))
    selected = (freqs >= fit_band[0]) & (freqs <= fit_band[1])
    if mask is not None:
        mask_array = np.asarray(mask, dtype=bool)
        if mask_array.ndim == 1:
            selected = selected & mask_array
    weights = np.ones(len(freqs), dtype=float)
    if conf is not None:
        conf_array = np.asarray(conf, dtype=float)
        if conf_array.ndim == 1:
            weights *= np.clip(conf_array, 0.0, 1.0)
    weights = weights[selected]
    cascade = sum((tunelib.peaking_db(freqs, *band) for band in bands),
                  np.zeros_like(freqs))

    def score(trace):
        values = np.asarray(trace)[selected]
        denom = max(float(np.sum(weights)), 1e-12)
        return float(np.sqrt(np.sum(weights * values ** 2) / denom))

    before = [score(trace) for trace in deviations]
    after = [score(trace + cascade) for trace in deviations]
    improvements = np.asarray(before) - np.asarray(after)
    return {
        "median_improvement_db": round(float(np.median(improvements)), 3),
        "worst_position_change_db": round(float(np.min(improvements)), 3),
        "bands_used": len(bands),
        "headroom_cost_db": round(float(sum(max(0.0, band[2]) for band in bands)), 3),
        "refused": not bool(bands),
    }


def _compare_fitters(freqs, deviations, fit_band, n_bands_max, mask=None,
                     conf=None, robust_fitter=tunelib.fit_peq_robust,
                     improve_pct=3.0, max_worst_loss_db=0.25):
    deviations = np.atleast_2d(np.asarray(deviations, dtype=float))
    mean_trace = np.mean(deviations, axis=0)
    legacy_bands, _legacy_report = tunelib.fit_peq(
        freqs, mean_trace, fit_band, n_bands_max=n_bands_max,
        mask=mask, conf=conf, improve_pct=improve_pct)
    robust_bands, robust_report = robust_fitter(
        freqs, deviations, fit_band, n_bands_max=n_bands_max,
        mask=mask, conf=conf, improve_pct=improve_pct,
        max_worst_loss_db=max_worst_loss_db)
    comparison = {
        "legacy": _fit_metrics(
            freqs, deviations, fit_band, legacy_bands, mask=mask, conf=conf),
        "robust": _fit_metrics(
            freqs, deviations, fit_band, robust_bands, mask=mask, conf=conf),
    }
    return legacy_bands, robust_bands, robust_report, comparison


def stable_peaks_case(fitter=tunelib.fit_peq_robust):
    freqs = _frequencies()
    peak = tunelib.peaking_db(freqs, 800.0, 0.8, 4.0)
    deviations = np.vstack([peak, 0.9 * peak, 1.1 * peak])
    _legacy, bands, report, comparison = _compare_fitters(
        freqs, deviations, (200.0, 6000.0), n_bands_max=2,
        robust_fitter=fitter, improve_pct=3.0)
    minimum_improvement = min(
        before - after for before, after in zip(
            report["position_scores_before"], report["position_scores_after"]))
    return {
        "id": "stable_peaks",
        "metrics": {
            "bands": bands,
            "bands_used": report["bands_used"],
            "minimum_position_improvement_db": round(minimum_improvement, 3),
            "legacy_vs_robust": comparison,
        },
        "guards": [
            make_guard("shared peak receives a filter", report["bands_used"], ">=", 1),
            make_guard("every position improves", round(minimum_improvement, 3), ">", 0.0),
            make_guard("shared correction is a cut",
                       max((band[2] for band in bands), default=0.0), "<", 0.0),
        ],
    }


def wandering_nulls_case():
    freqs = _frequencies()
    traces = [tunelib.peaking_db(freqs, center, 5.0, -10.0)
              for center in (700.0, 1800.0, 4200.0)]
    consistency = tunelib.spatial_consistency(
        freqs, traces, alignment_band=(200.0, 6000.0))
    aligned = np.vstack(traces) - np.asarray(
        consistency["level_offsets_db"])[:, None]
    _legacy, bands, report, comparison = _compare_fitters(
        freqs, aligned, (200.0, 6000.0), mask=consistency["mask"],
        conf=consistency["conf"], n_bands_max=2, improve_pct=3.0)
    rejected_fraction = round(float(np.mean(~consistency["mask"])), 3)
    boosts = sum(1 for _f, _q, gain in bands if gain > 0.0)
    return {
        "id": "wandering_nulls",
        "metrics": {
            "bands": bands,
            "bands_used": report["bands_used"],
            "boosts": boosts,
            "spatially_rejected_fraction": rejected_fraction,
            "legacy_vs_robust": comparison,
        },
        "guards": [
            make_guard("wandering nulls lose authority", rejected_fraction, ">=", 0.1),
            make_guard("wandering nulls receive no boost", boosts, "==", 0),
            make_guard("no filter budget spent on wandering nulls",
                       report["bands_used"], "==", 0),
        ],
    }


def level_offsets_case():
    freqs = _frequencies()
    shape = (tunelib.peaking_db(freqs, 300.0, 1.2, -4.0)
             + tunelib.peaking_db(freqs, 2500.0, 1.8, 3.0))
    expected = np.asarray([-2.0, 0.0, 2.0])
    consistency = tunelib.spatial_consistency(
        freqs, [shape - 2.0, shape, shape + 2.0],
        alignment_band=(200.0, 6000.0))
    actual = np.asarray(consistency["level_offsets_db"])
    max_error = round(float(np.max(np.abs(actual - expected))), 3)
    trusted_fraction = round(float(np.mean(consistency["mask"])), 3)
    return {
        "id": "level_offsets",
        "metrics": {
            "level_offsets_db": [round(float(value), 3) for value in actual],
            "maximum_offset_error_db": max_error,
            "trusted_fraction": trusted_fraction,
        },
        "guards": [
            make_guard("level offsets are recovered", max_error, "<=", 0.05),
            make_guard("identical shapes remain authoritative", trusted_fraction, ">=", 0.99),
        ],
    }


def confidence_blocked_lr_matching_case():
    freqs = _frequencies()
    target = np.zeros_like(freqs)
    partner = tunelib.peaking_db(freqs, 3000.0, 8.0, 4.0)
    confidence = np.ones_like(freqs)
    confidence[(freqs >= 2000.0) & (freqs <= 4500.0)] = 0.0
    bands, report = tunelib.fit_peq(
        freqs, target, (200.0, 8000.0), n_bands_max=3,
        partner_target_db=partner, partner_weight=3.0,
        partner_band=(700.0, 5000.0), conf=confidence)
    return {
        "id": "confidence_blocked_lr_matching",
        "metrics": {
            "bands": bands,
            "bands_used": report["bands_used"],
            "partner_mismatch_after": report["partner_mismatch_after"],
        },
        "guards": [
            make_guard("zero-confidence L/R mismatch spends no filter",
                       report["bands_used"], "==", 0),
        ],
    }


def worst_position_harm_case():
    freqs = _frequencies()
    peak = tunelib.peaking_db(freqs, 1000.0, 1.0, 4.0)
    dip = tunelib.peaking_db(freqs, 1000.0, 1.0, -1.0)
    deviations = np.vstack([peak, peak, dip])
    permissive, permissive_report = tunelib.fit_peq_robust(
        freqs, deviations, (200.0, 6000.0), n_bands_max=1,
        improve_pct=3.0, max_worst_loss_db=10.0)
    _legacy, guarded, guarded_report, comparison = _compare_fitters(
        freqs, deviations, (200.0, 6000.0), n_bands_max=1,
        improve_pct=3.0, max_worst_loss_db=0.25)
    candidate_loss = permissive_report["worst_position_loss_db"]
    return {
        "id": "worst_position_harm",
        "metrics": {
            "permissive_bands": permissive,
            "permissive_worst_position_loss_db": candidate_loss,
            "guarded_bands": guarded,
            "rejected_candidate_worst_loss_db":
                guarded_report["rejected_candidate_worst_loss_db"],
            "legacy_vs_robust": comparison,
        },
        "guards": [
            make_guard("fixture exposes a harmful mean-improving candidate",
                       len(permissive), ">=", 1),
            make_guard("candidate exceeds declared worst-position limit",
                       candidate_loss, ">", 0.25),
            make_guard("worst-position guard rejects candidate", len(guarded), "==", 0),
            make_guard("worst-position rejection is reported",
                       guarded_report["rejected_worst_position"], "==", True),
        ],
    }


def _synthetic_car(rng, freqs):
    """A real tonal fault shared by every seat + per-position combs/modes/noise."""
    real = []
    for _ in range(rng.integers(3, 6)):
        real.append((10 ** rng.uniform(np.log10(80), np.log10(8000)),
                     rng.uniform(0.8, 3.0), rng.uniform(2.0, 6.0)))
    for _ in range(rng.integers(1, 3)):
        real.append((10 ** rng.uniform(np.log10(150), np.log10(6000)),
                     rng.uniform(0.7, 1.5), -rng.uniform(1.5, 4.0)))
    fault = tunelib.cascade_db(freqs, real)

    def position():
        y = np.zeros_like(freqs)
        for _ in range(2):
            tau = rng.uniform(0.25e-3, 2.0e-3)
            y += 20 * np.log10(np.abs(
                1 + rng.uniform(0.3, 0.7) * np.exp(-2j * np.pi * freqs * tau)))
        for _ in range(3):
            y += tunelib.peaking_db(freqs, 10 ** rng.uniform(np.log10(40), np.log10(300)),
                                    rng.uniform(3, 10), rng.uniform(-8, 5))
        return y + rng.normal(0, 0.3, len(freqs))

    return fault, position


def heldout_tuning_quality_case(n_cars=6):
    """Does the EQ fitted from three positions help seats it never measured?

    Synthetic cars: a real fault every seat shares plus seat-specific
    reflection combs and cabin modes. The fit sees three positions (the path
    pipeline.py propose takes); it is scored on eight unseen ones and on the
    real fault alone. Floors sit below measured performance so a regression
    in how the fitter chooses filters fails here instead of in someone's car.
    """
    freqs = np.geomspace(20.0, 20000.0, int(round(np.log2(1000.0) * 96)) + 1)
    band = (60.0, 12000.0)
    held_gains, true_gains, boosts = [], [], []
    for car in range(n_cars):
        rng = np.random.default_rng(4200 + car)
        fault, position = _synthetic_car(rng, freqs)
        fit_positions = np.vstack([fault + position() for _ in range(3)])
        held = [fault + position() for _ in range(8)]
        bands, _report = tunelib.fit_peq_robust(
            freqs, fit_positions, band, n_bands_max=5, fit_smoothed=True)
        eq = tunelib.cascade_db(freqs, bands)
        held_gains.append(float(np.mean(
            [tunelib.audibility_score(freqs, h, band=band)
             - tunelib.audibility_score(freqs, h + eq, band=band) for h in held])))
        true_gains.append(tunelib.audibility_score(freqs, fault, band=band)
                          - tunelib.audibility_score(freqs, fault + eq, band=band))
        boosts.append(sum(max(0.0, g) for _f, _q, g in bands))
    mean_held = round(float(np.mean(held_gains)), 3)
    worst_held = round(float(np.min(held_gains)), 3)
    mean_true = round(float(np.mean(true_gains)), 3)
    return {
        "id": "heldout_tuning_quality",
        "metrics": {
            "mean_unseen_position_gain_db": mean_held,
            "worst_car_unseen_position_gain_db": worst_held,
            "mean_real_fault_gain_db": mean_true,
            "mean_total_boost_db": round(float(np.mean(boosts)), 2),
        },
        "guards": [
            make_guard("unseen seats improve on average", mean_held, ">=", 0.35),
            make_guard("no car is made worse at unseen seats", worst_held, ">=", -0.05),
            make_guard("the real shared fault is reduced", mean_true, ">=", 0.5),
        ],
    }


def _narrow_peak_car(rng, freqs):
    """_synthetic_car plus one to three narrow resonances every seat shares
    (Q 4-8, +3..7 dB). Real cabins have them; the broad-fault generator
    (Q 0.8-3) does not, so it cannot tell a fit that sees them from one that
    smears them."""
    fault, position = _synthetic_car(rng, freqs)
    peaks = [(float(10 ** rng.uniform(np.log10(60.0), np.log10(8000.0))),
              float(rng.uniform(4.0, 8.0)), float(rng.uniform(3.0, 7.0)))
             for _ in range(int(rng.integers(1, 4)))]
    return fault + tunelib.cascade_db(freqs, peaks), position, peaks


def narrow_peaks_single_run_case(n_cars=8):
    """One moving-mic run through pipeline.propose, on cars with narrow peaks.

    This is the path most tunes take, end to end: the capture is written as a
    REW text export (the power mean of 24 mic positions) and read back by
    `propose`, so the lens, the gates, the parked boosts and the final checks
    are all exercised. What `propose` would write (its kept bands) is scored,
    level-free, at eight positions it never saw. A narrow peak counts as
    "clear" when the capture itself shows it 4 dB or more above target at 1/6
    octave (one sitting in a broad dip is not a fault to cut), and as
    "reduced" when the kept bands cut 2 dB or more at its frequency. Floors
    sit below measured performance: a change that stops the single-run path
    seeing narrow peaks, or lets it harm unseen seats, fails here."""
    import os
    import tempfile

    import measure
    import pipeline
    freqs = np.geomspace(20.0, 20000.0, int(round(np.log2(1000.0) * 96)) + 1)
    band = (60.0, 16000.0)
    target = measure.load_target(pipeline.ASSETS_DEFAULT_TARGET, freqs)
    mids = (freqs >= 300.0) & (freqs <= 3000.0)

    def score(dev):
        return tunelib.audibility_score(freqs, dev - float(np.median(dev[mids])), band=band)
    held_gains, seat_gains, cuts_at_peaks, n_bands = [], [], [], []
    with tempfile.TemporaryDirectory() as tmp:
        for car in range(n_cars):
            rng = np.random.default_rng(9100 + car)
            fault, position, peaks = _narrow_peak_car(rng, freqs)
            run = 10.0 * np.log10(np.mean([10.0 ** ((fault + position()) / 10.0)
                                           for _ in range(24)], axis=0))
            held = [fault + position() for _ in range(8)]
            path = os.path.join(tmp, 'System Sum %d.txt' % car)
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('* RTA moving-mic capture, pink noise, 64 averages\n* Freq(Hz) SPL(dB)\n')
                fh.writelines('%.3f %.3f\n' % (a, b) for a, b in zip(freqs, target + 80.0 + run))
            report = pipeline.propose(pipeline.build_parser().parse_args([
                'propose', '--measurement', path, '--capture', 'mmm', '--target', 'default',
                '--dsp-rate', '96000', '--out', os.devnull]))
            kept = [(b['f_hz'], b['q'], b['gain_db']) for b in report['proposal']['bands']]
            eq = tunelib.cascade_db(freqs, kept)
            gains = [score(h) - score(h + eq) for h in held]
            held_gains.append(float(np.mean(gains)))
            seat_gains.extend(gains)
            n_bands.append(len(kept))
            seen = tunelib.resolution_smooth(freqs, run - float(np.median(run[mids])))
            for F, _Q, _G in peaks:
                at = int(np.argmin(np.abs(freqs - F)))
                if band[0] <= F <= 8000.0 and seen[at] >= 4.0:
                    cuts_at_peaks.append(float(-eq[at]))
    mean_held = round(float(np.mean(held_gains)), 3)
    worst_held = round(float(np.min(held_gains)), 3)
    clear = len(cuts_at_peaks)
    hit_rate = round(sum(c >= 2.0 for c in cuts_at_peaks) / float(clear), 3) if clear else 1.0
    return {
        "id": "narrow_peaks_single_run",
        "metrics": {
            "mean_unseen_position_gain_db": mean_held,
            "worst_car_unseen_position_gain_db": worst_held,
            "worst_seat_gain_db": round(float(np.min(seat_gains)), 3),
            "clear_narrow_peaks": clear,
            "clear_narrow_peaks_reduced_fraction": hit_rate,
            "mean_cut_at_clear_peaks_db": round(float(np.mean(cuts_at_peaks)), 2) if clear else 0.0,
            "mean_bands_kept": round(float(np.mean(n_bands)), 2),
        },
        "guards": [
            make_guard("unseen seats improve on average", mean_held, ">=", 0.65),
            make_guard("no car is made worse at unseen seats", worst_held, ">=", -0.05),
            make_guard("no unseen seat is made clearly worse",
                       round(float(np.min(seat_gains)), 3), ">=", -0.4),
            make_guard("clear narrow peaks are reduced", hit_rate, ">=", 0.85),
        ],
    }


CASE_RUNNERS = [
    stable_peaks_case,
    wandering_nulls_case,
    level_offsets_case,
    confidence_blocked_lr_matching_case,
    worst_position_harm_case,
    heldout_tuning_quality_case,
    narrow_peaks_single_run_case,
]


def run_benchmarks(case_runners=None):
    cases = []
    failures = []
    for runner in case_runners or CASE_RUNNERS:
        case = runner()
        case["passed"] = all(guard["passed"] for guard in case["guards"])
        cases.append(case)
        for guard in case["guards"]:
            if not guard["passed"]:
                failures.append({
                    "case": case["id"],
                    "guard": guard["name"],
                    "actual": guard["actual"],
                    "operator": guard["operator"],
                    "expected": guard["expected"],
                })
    passed = sum(1 for case in cases if case["passed"])
    return {
        "benchmark": "helix-rew-tuner-robust-fitting",
        "deterministic": True,
        "passed": not failures,
        "summary": {"total": len(cases), "passed": passed,
                    "failed": len(cases) - passed},
        "cases": cases,
        "failures": failures,
    }


def main(argv=None, case_runners=None):
    parser = argparse.ArgumentParser(
        description="Run deterministic synthetic guards for robust DSP fitting.")
    parser.add_argument("--json", action="store_true", help="emit structured JSON")
    args = parser.parse_args(argv)
    report = run_benchmarks(case_runners=case_runners)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for case in report["cases"]:
            print("[%s] %s" % ("pass" if case["passed"] else "FAIL", case["id"]))
            for guard in case["guards"]:
                print("  [%s] %s: %r %s %r" % (
                    "pass" if guard["passed"] else "FAIL", guard["name"],
                    guard["actual"], guard["operator"], guard["expected"]))
        print("%d/%d cases passed" % (
            report["summary"]["passed"], report["summary"]["total"]))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
