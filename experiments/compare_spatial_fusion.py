#!/usr/bin/env python3
"""Compare classical power fitting and the live DORaM spatial estimator offline."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial import ConvexHull

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / 'services/localization-engine'
sys.path.insert(0, str(ENGINE))

from search_zones import estimate_source, evaluate_estimate

SEED = 920261225
CLOCK = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
SQUARE = np.array([[-6., -6.], [6., -6.], [6., 6.], [-6., 6.], [0., 8.]])
NARROW = np.array([[-7., 0.], [7., 0.], [0., 0.], [-4., .1], [4., -.1]])
REF_D = np.array([1., 2., 4., 7., 12., 20., 32.])
SCALE = -26.
POWER_AT_1M = -39.


@dataclass(frozen=True)
class Scenario:
    name: str
    power_sigma_db: float = .75
    pose_sigma_m: float = .08
    pose_accuracy_m: float = .24
    fault: str = 'none'
    admissible: bool = True


SCENARIOS = (
    Scenario('nominal'),
    Scenario('heteroscedastic', fault='noisy_station'),
    Scenario('strong_negative_multipath', fault='biased_station'),
    Scenario('position_uncertain', pose_sigma_m=1., pose_accuracy_m=3.0),
    Scenario('nearly_collinear', fault='near_line', admissible=False),
    Scenario('two_positions_only', fault='missing', admissible=False),
    Scenario('mixed_source_identity', fault='identity', admissible=False),
    Scenario('contradictory_ranges', fault='contradiction', admissible=False),
    Scenario('unqualified_receiver', fault='quality', admissible=False),
    Scenario('stale_capture', fault='stale', admissible=False),
    Scenario('wrong_configuration_calibration', fault='calibration', admissible=False),
    Scenario('duplicate_capture_moved', fault='duplicate', admissible=False),
)


def level(distance):
    return POWER_AT_1M + SCALE * np.log10(np.maximum(distance, .05))


def observation(index, point, power, uncertainty, scatter):
    return {
        'id': f'validation-{index}', 'source_id': 'numerical-reference-a', 'mode': 'SIMULATED',
        'association': 'EXACT_RADIO_IDENTITY', 'configuration_key': 'reference-rx',
        'purpose': 'VALIDATION', 'power_db': float(power), 'scatter_db': float(scatter),
        'captured_utc': (CLOCK + timedelta(seconds=index)).isoformat(),
        'quality': {'eligible': True},
        'position': {'x_m': float(point[0]), 'y_m': float(point[1]), 'accuracy_m': uncertainty,
                     'provenance': 'NUMERICAL_REFERENCE'},
    }


def input_trial(scenario, trial):
    # Independent RNG streams for power calibration, target truth and evaluation noise.
    # Common random numbers align conditions and both methods within each trial.
    calibration_rng = np.random.default_rng(np.random.SeedSequence([SEED, trial, 1]))
    truth_rng = np.random.default_rng(np.random.SeedSequence([SEED, trial, 2]))
    noise_rng = np.random.default_rng(np.random.SeedSequence([SEED, trial, 3]))
    truth = truth_rng.uniform(-2.5, 2.5, size=2)
    anchors = NARROW if scenario.fault == 'near_line' else SQUARE
    observed_anchors = anchors + noise_rng.normal(0., scenario.pose_sigma_m, anchors.shape)
    if scenario.fault == 'near_line':
        observed_anchors[:, 1] = anchors[:, 1]
    sigma = np.full(len(anchors), scenario.power_sigma_db)
    if scenario.fault == 'noisy_station':
        sigma[0] = 4.
    power = level(np.linalg.norm(anchors - truth, axis=1)) + noise_rng.normal(size=len(anchors)) * sigma
    rows = [observation(i, point, reading, scenario.pose_accuracy_m, sd)
            for i, (point, reading, sd) in enumerate(zip(observed_anchors, power, sigma))]
    refs = [
        observation(i - len(REF_D) - 30, (0., 0.), p, 0., .45)
        | {'id': f'calibration-{i}', 'purpose': 'CALIBRATION', 'known_distance_m': float(d)}
        for i, (p, d) in enumerate(zip(level(REF_D) + calibration_rng.normal(0., .45, len(REF_D)), REF_D))
    ]
    match scenario.fault:
        case 'biased_station':
            rows[0]['power_db'] -= 6.
        case 'missing':
            rows = rows[:2]
        case 'identity':
            rows[0]['source_id'] = 'numerical-reference-b'
            rows[0]['power_db'] = float(level(np.linalg.norm(anchors[0] - np.array([6., 5.]))))
        case 'contradiction':
            rows[0]['power_db'] -= 25.
            rows[2]['power_db'] += 12.
        case 'quality':
            rows[0]['quality']['eligible'] = False
            rows[0]['power_db'] -= 12.
        case 'stale':
            rows[0]['captured_utc'] = (CLOCK - timedelta(seconds=160)).isoformat()
            rows[0]['power_db'] += 8.
        case 'calibration':
            for ref in refs:
                ref['configuration_key'] = 'independent-different-gain'
                ref['power_db'] += 7.
        case 'duplicate':
            rows[1]['id'] = rows[0]['id']
            rows[1]['power_db'] = rows[0]['power_db']
    return truth, rows, refs


def classical(rows, refs, truth):
    """Unweighted nonlinear least squares in dB, with estimated covariance."""
    if len(rows) < 3:
        return None
    xy = np.array([[r['position']['x_m'], r['position']['y_m']] for r in rows])
    power = np.array([r['power_db'] for r in rows])
    distance = np.array([r['known_distance_m'] for r in refs])
    levels = np.array([r['power_db'] for r in refs])
    design = np.column_stack((np.ones(len(refs)), np.log10(distance)))
    intercept, slope = np.linalg.lstsq(design, levels, rcond=None)[0]

    def residual(point):
        return intercept + slope * np.log10(np.maximum(np.linalg.norm(xy - point, axis=1), .05)) - power

    center = xy.mean(axis=0)
    # Search both sides of any nearly collinear trajectory and retain the best fit.
    starts = [center, *(center + offset for offset in ((-3., 0.), (3., 0.), (0., -3.), (0., 3.)))]
    fits = [least_squares(residual, start) for start in starts]
    fit = min((f for f in fits if f.success), key=lambda f: f.cost, default=None)
    if fit is None or np.linalg.matrix_rank(fit.jac) < 2:
        return None
    floor = np.mean((levels - design @ [intercept, slope]) ** 2)
    variance = max(floor, 1., 2. * fit.cost / (len(rows) - 2))
    covariance = variance * np.linalg.inv(fit.jac.T @ fit.jac)
    offset = truth - fit.x
    covered = float(offset @ np.linalg.solve(covariance, offset)) <= 5.991
    return {'error_m': float(np.linalg.norm(offset)), 'covered': covered,
            'area_m2': float(math.pi * 5.991 * math.sqrt(np.linalg.det(covariance)))}


def doram(rows, refs, truth):
    result = estimate_source(rows, refs, now_utc=CLOCK + timedelta(seconds=5))
    if result['status'] != 'ESTIMATED':
        return None, result['justification']
    evaluation = evaluate_estimate(result, dict(zip(('x_m', 'y_m'), truth)))
    area = ConvexHull([[vertex['x_m'], vertex['y_m']] for vertex in result['polygon']]).volume
    return {'error_m': evaluation['error_m'], 'covered': evaluation['covered'], 'area_m2': float(area)}, None


def summary(records, admissible):
    accepted = [item for item in records if item is not None]
    errors = [item['error_m'] for item in accepted]
    hits = sum(item['covered'] for item in accepted)
    within_2m = sum(error <= 2. for error in errors)
    return {
        'trials': len(records), 'estimated': len(accepted), 'abstained': len(records) - len(accepted),
        'false_zone_on_inadmissible_case': len(accepted) if not admissible else None,
        'within_2m_all_trials': within_2m / len(records), 'area_cover_all_trials': hits / len(records),
        'coverage_given_estimate': hits / len(accepted) if accepted else None,
        'conditional_rmse_m': float(np.sqrt(np.mean(np.square(errors)))) if accepted else None,
        'conditional_median_area_m2': float(np.median([item['area_m2'] for item in accepted])) if accepted else None,
    }


def benchmark(count):
    cases = {}
    detail = []
    for case in SCENARIOS:
        rows = []
        for trial in range(count):
            truth, observations, refs = input_trial(case, trial)
            baseline = classical(observations, refs, truth)
            robust, reason = doram(observations, refs, truth)
            rows.append({'scenario': case.name, 'trial': trial, 'admissible': case.admissible,
                         'classical': baseline, 'doram': robust, 'doram_abstention_reason': reason})
        paired = [r for r in rows if r['classical'] is not None and r['doram'] is not None]
        delta = np.array([r['classical']['error_m'] - r['doram']['error_m'] for r in paired])
        rng = np.random.default_rng(SEED + 1)
        bootstrap = rng.choice(delta, size=(5000, len(delta)), replace=True).mean(axis=1) if len(delta) else []
        cases[case.name] = {
            'admissible': case.admissible,
            'classical': summary([r['classical'] for r in rows], case.admissible),
            'doram': summary([r['doram'] for r in rows], case.admissible),
            'matched_accepted': {
                'trials': len(paired),
                'mean_error_reduction_m': float(np.mean(delta)) if paired else None,
                'mean_error_reduction_bootstrap_95_pct_m': np.percentile(bootstrap, [2.5, 97.5]).tolist()
                if paired else None,
            },
        }
        detail.extend(rows)
    return {'mode': 'SIMULATED', 'scope': 'OFFLINE_NUMERICAL_REFERENCE', 'seed': SEED,
            'algorithm_sha256': hashlib.sha256((ENGINE / 'search_zones.py').read_bytes()).hexdigest(),
            'trial_script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'classical': 'unweighted power residuals, nonlinear least squares, local covariance ellipse',
            'doram': 'production quality/provenance/age gate and calibrated intersection of sensitivity rings',
            'zone_probabilities': 'classical nominal ellipse; DORaM polygon is conditional without probability',
            'calibration': '7 independent known-distance readings per trial, disjoint noise stream and identifiers',
            'truth_usage': 'target position is only used to score estimates and zone coverage',
            'limitations': ['Synthetic single source with declared faults and local coordinates',
                            'No RF propagation, antenna, absolute location or confidence calibration proven',
                            'Classical baseline intentionally models power with equal weights and no metadata gates'],
            'scenarios': cases}, detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trials', type=int, default=64)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error('--trials must be positive')
    aggregate, detail = benchmark(args.trials)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, result in [('results.json', aggregate), ('trials.json', detail)]:
        (args.output / name).write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    print(f'{len(detail)} paired simulated cases written to {args.output}')


if __name__ == '__main__':
    main()
