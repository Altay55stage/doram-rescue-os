"""Seeded SIMULATED comparison of local RF search policies, never flight control.

The simulator grants a calibrated path-loss model to B/C. Real indoor RSS rarely
obeys that model: these results are conditional software experiments only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import statistics

import numpy as np

MODE = 'SIMULATED'
METHODS = {'A': 'Professor warm/cold with hysteresis',
           'B': 'Calibrated RSS grid posterior + greedy pursuit',
           'C': 'Same posterior + active predictive-variance sampling'}
LIMITS = [
    'SIMULATED data only: no physical reception, phone identification or human detection.',
    'B/C know the assumed reference power, path-loss exponent and noise scale; these require real calibration.',
    'The grid posterior assumes independent Gaussian errors; multipath violates this model.',
    'The active score uses predictive variance as an information surrogate, not exact mutual information.',
    'No method is presumed superior. Success and coverage are measured against simulated ground truth.',
]
EXTENT = 24.0
STEP = 2.0
NOISE_FLOOR_DB = -95.0
REFERENCE_DB = -35.0


def _rng(seed, *parts):
    key = '|'.join(map(str, (int(seed), *parts))).encode()
    return np.random.default_rng(int.from_bytes(hashlib.sha256(key).digest()[:8], 'little'))


def _valid_budget(budget):
    if isinstance(budget, bool) or not isinstance(budget, int) or not 6 <= budget <= 60:
        raise ValueError('budget must be an integer from 6 to 60')
    return budget


class Field:
    """One fixed source and field realization shared by all methods for a seed."""
    def __init__(self, seed, scenario):
        if scenario not in ('clean', 'noisy_multipath', 'no_source'):
            raise ValueError('Unknown scenario')
        self.seed, self.scenario = int(seed), scenario
        self.source = None if scenario == 'no_source' else _rng(seed, 'source').uniform(7, 19, 2)
        self.noise_db = 0.6 if scenario == 'clean' else 2.5
        self.phase = _rng(seed, 'phase').uniform(0, 2 * math.pi, 3)

    def level(self, point):
        point = np.asarray(point)
        if self.source is None:
            return NOISE_FLOOR_DB
        d = max(float(np.linalg.norm(point - self.source)), 1.0)
        power = REFERENCE_DB - 20 * math.log10(d)
        if self.scenario == 'noisy_multipath':
            x, y = point
            a, b, c = self.phase
            power += 5 * math.sin(.8*x+a)*math.cos(.7*y+b) + 2.5*math.sin(1.7*y+c)
        return max(NOISE_FLOOR_DB, power)

    def measure(self, point, visit):
        # Visit number is LOCAL to a position. A policy cannot change another
        # policy's noise stream by visiting unrelated positions first.
        x, y = [float(v) for v in point]
        rng = _rng(self.seed, 'measurement', f'{x:.5f}', f'{y:.5f}', visit)
        captures = self.level(point) + rng.normal(0, self.noise_db, 3)
        median = float(np.median(captures))
        scatter = max(1.5, 1.4826 * float(np.median(np.abs(captures - median))))
        return {'x_m': x, 'y_m': y, 'power_db': median, 'scatter_db': scatter,
                'captures': [float(v) for v in captures], 'mode': MODE,
                'detected': median - NOISE_FLOOR_DB >= 6,
                'source_association': 'KNOWN_SIMULATION_FIXTURE'}


class Posterior:
    def __init__(self, noise_db):
        axis = np.arange(0, EXTENT + .01, 1.0)
        xx, yy = np.meshgrid(axis, axis)
        self.grid = np.column_stack((xx.ravel(), yy.ravel()))
        self.log_weight = np.zeros(len(self.grid))
        self.weight = np.full(len(self.grid), 1 / len(self.grid))
        self.sigma = max(1.5, noise_db)
        self.updates = 0
        self.detected_positions = set()

    def predict(self, point):
        d = np.maximum(1, np.linalg.norm(self.grid - point, axis=1))
        return REFERENCE_DB - 20 * np.log10(d)

    def add(self, sample):
        if not sample['detected']:
            return
        point = np.array([sample['x_m'], sample['y_m']])
        prediction = self.predict(point)
        sigma = math.hypot(self.sigma, sample['scatter_db'])
        self.log_weight -= .5 * ((sample['power_db'] - prediction) / sigma) ** 2
        shifted = self.log_weight - self.log_weight.max()
        weight = np.exp(shifted)
        self.weight = weight / weight.sum()
        self.updates += 1
        self.detected_positions.add(tuple(point))

    def estimate(self):
        if len(self.detected_positions) < 3:
            return None
        center = np.sum(self.grid * self.weight[:, None], axis=0)
        radius = np.linalg.norm(self.grid - center, axis=1)
        order = np.argsort(radius)
        index = min(int(np.searchsorted(np.cumsum(self.weight[order]), .95)), len(order)-1)
        return {'x_m': float(center[0]), 'y_m': float(center[1]),
                'uncertainty_m': float(radius[order[index]] + math.sqrt(.5)),
                'grid_cell_enclosure_m': math.sqrt(.5),
                'uncertainty_label': 'Conditional 95% grid-posterior circle plus half-cell diagonal; not physical accuracy',
                'method': 'CALIBRATED_MODEL_GRID_POSTERIOR'}

    def map_point(self):
        return self.grid[int(np.argmax(self.weight))]


def _neighbors(point):
    values = [np.asarray(point) + STEP*np.array(d) for d in ((1,0),(0,1),(-1,0),(0,-1))]
    return [p for p in values if np.all(p >= 0) and np.all(p <= EXTENT)]


def _choose_posterior(point, posterior, visits, active):
    candidates = _neighbors(point)
    target = posterior.map_point()
    scores = []
    for p in candidates:
        key = tuple(p)
        if active:
            predicted = posterior.predict(p)
            mean = float(predicted @ posterior.weight)
            variance = float(((predicted-mean)**2) @ posterior.weight)
            # Diminishing novelty penalty prevents indefinitely revisiting one
            # uncertain location; progress is only a deterministic tie breaker.
            score = math.log1p(variance / posterior.sigma**2) - .55*visits.get(key, 0) - .001*float(np.linalg.norm(p-target))
        else:
            score = -float(np.linalg.norm(p-target)) - .3*visits.get(key, 0)
        scores.append(score)
    return candidates[int(np.argmax(scores))]


def _run(field, method, budget):
    posterior = Posterior(field.noise_db)
    point = np.array([2., 2.])
    samples, visits = [], {}
    direction = np.array([0., 1.])
    best_point, best_power = point.copy(), -math.inf
    reference_sample = None
    best_sample = None
    path_length = 0.0
    first_arrival = None
    first_localization_time = None
    for step in range(budget):
        key = tuple(point)
        visit = visits.get(key, 0)
        sample = field.measure(point, visit)
        visits[key] = visit + 1
        sample['measurement_index'] = step
        samples.append(sample)
        posterior.add(sample)
        if field.source is not None and np.linalg.norm(point-field.source) <= 2 and first_arrival is None:
            first_arrival = step
        if sample['detected'] and sample['power_db'] > best_power:
            best_power, best_point = sample['power_db'], point.copy()
            best_sample = sample
        interim = posterior.estimate() if method != 'A' else ({'x_m':float(best_point[0]),'y_m':float(best_point[1])} if len(posterior.detected_positions)>=3 else None)
        if first_localization_time is None and interim is not None and field.source is not None:
            if np.linalg.norm(np.array([interim['x_m'],interim['y_m']])-field.source) <= 2:
                first_localization_time = 3*(step+1)+path_length
        if step == budget - 1:
            break
        if method == 'A':
            # Hold the last statistically distinct level as a reference. Small
            # improvements accumulate across steps rather than forcing turns at
            # every noisy pair. A significant fall returns to the best receiver
            # point and changes axis, matching the supervisor's search rule.
            if reference_sample is None:
                reference_sample = sample
            change = sample['power_db'] - reference_sample['power_db']
            threshold = max(3., 2 * math.hypot(sample['scatter_db'], reference_sample['scatter_db']))
            if change < -threshold:
                next_point = best_point.copy()
                direction = np.array([-direction[1], direction[0]])
                reference_sample = best_sample or sample
            else:
                if change > threshold:
                    reference_sample = sample
                next_point = point + STEP*direction
            if np.any(next_point < 0) or np.any(next_point > EXTENT):
                direction = np.array([-direction[1], direction[0]])
                reference_sample = best_sample or sample
                next_point = best_point.copy()
                if np.linalg.norm(next_point-point) < .1:
                    next_point = point + STEP*direction
                if np.any(next_point < 0) or np.any(next_point > EXTENT):
                    next_point = _neighbors(point)[0]
        elif step < 3:
            # Common noncollinear initialization for posterior methods.
            next_point = [np.array([4.,2.]), np.array([4.,4.]), np.array([2.,4.])][step]
        else:
            next_point = _choose_posterior(point, posterior, visits, method == 'C')
        path_length += float(np.linalg.norm(next_point-point))
        point = next_point
    estimate = posterior.estimate() if method != 'A' else None
    detected = [s for s in samples if s['detected']]
    if method == 'A' and len({(s['x_m'],s['y_m']) for s in detected}) >= 3:
        estimate = {'x_m': float(best_point[0]), 'y_m': float(best_point[1]),
                    'uncertainty_m': None, 'method': 'STRONGEST_RECEIVER_POSITION_HEURISTIC',
                    'uncertainty_label': 'No source-position uncertainty model for warm/cold'}
    source = field.source
    error = float(np.linalg.norm(np.array([estimate['x_m'],estimate['y_m']])-source)) if source is not None and estimate else None
    receiver_error = float(np.linalg.norm(point-source)) if source is not None else None
    radius = estimate.get('uncertainty_m') if estimate else None
    covered = error <= radius if error is not None and radius is not None else None
    metrics = {'localization_error_m': error, 'final_receiver_distance_m': receiver_error,
               'moves': len(samples)-1, 'measurement_positions': len(visits),
               'captures': 3*len(samples), 'path_length_m': path_length,
               'simulated_duration_s': 3*len(samples)+path_length,
               'first_within_2m_measurement': first_arrival,
               'simulated_time_to_within_2m_s': None,
               'simulated_time_to_localization_s': first_localization_time,
               'localization_success': error is not None and error <= 2,
               'receiver_reached_source': first_arrival is not None,
               'false_positive': source is None and estimate is not None,
               'conditional_95pct_circle_covers_truth': covered}
    if first_arrival is not None:
        traversed = sum(math.hypot(samples[i]['x_m']-samples[i-1]['x_m'], samples[i]['y_m']-samples[i-1]['y_m']) for i in range(1,first_arrival+1))
        metrics['simulated_time_to_within_2m_s'] = 3*(first_arrival+1)+traversed
    return {'mode': MODE, 'method': method, 'label': METHODS[method],
            'samples': samples, 'estimate': estimate, 'metrics': metrics}


def run_demo(seed=20261209, scenario='clean', budget=24):
    """Run three policies on the same simulated field and measurement budget."""
    _valid_budget(budget)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**32-1:
        raise ValueError('seed must be an unsigned 32-bit integer')
    field = Field(seed, scenario)
    methods = {key: _run(field, key, budget) for key in METHODS}
    selected = methods['C']
    return {'mode': MODE, 'seed': seed, 'scenario': scenario, 'budget': budget,
            'samples': selected['samples'], 'estimate': selected['estimate'],
            'source_truth': None if field.source is None else {'x_m': float(field.source[0]), 'y_m': float(field.source[1])},
            'selected_method': 'C', 'methods': methods,
            'metrics': {key: run['metrics'] for key,run in methods.items()},
            'model': {'reference_power_db': REFERENCE_DB, 'path_loss_exponent': 2,
                      'noise_floor_db': NOISE_FLOOR_DB, 'measurement_noise_std_db': field.noise_db,
                      'grid_spacing_m': 1, 'step_m': STEP, 'area_size_m': EXTENT,
                      'time_assumption': '3 seconds per position plus travel at 1 m/s'},
            'limitations': list(LIMITS)}


def _wilson(successes, count):
    if not count:
        return None
    z=1.96
    fraction=successes/count
    denominator=1+z*z/count
    center=(fraction+z*z/(2*count))/denominator
    half=z*math.sqrt(fraction*(1-fraction)/count+z*z/(4*count*count))/denominator
    return [max(0.,center-half),min(1.,center+half)]


def run_benchmark(seeds=range(10), scenarios=('clean','noisy_multipath','no_source'), budget=24):
    seeds = list(seeds)
    if not seeds or len(seeds) > 30:
        raise ValueError('One to thirty seeds required')
    scenarios = list(scenarios)
    if not scenarios or len(scenarios) > 3 or len(set(scenarios)) != len(scenarios):
        raise ValueError('One to three distinct scenarios required')
    results = [run_demo(seed, scenario, budget) for scenario in scenarios for seed in seeds]
    aggregates = {}
    for scenario in scenarios:
        aggregates[scenario] = {}
        for method in METHODS:
            metrics = [r['methods'][method]['metrics'] for r in results if r['scenario']==scenario]
            errors = [m['localization_error_m'] for m in metrics if m['localization_error_m'] is not None]
            coverage = [m['conditional_95pct_circle_covers_truth'] for m in metrics if m['conditional_95pct_circle_covers_truth'] is not None]
            aggregates[scenario][method] = {
                'runs': len(metrics), 'mean_error_m': statistics.mean(errors) if errors else None,
                'localization_success_rate': statistics.mean(m['localization_success'] for m in metrics) if scenario!='no_source' else None,
                'false_positive_rate': statistics.mean(m['false_positive'] for m in metrics) if scenario=='no_source' else None,
                'false_positive_rate_wilson_95pct': _wilson(sum(m['false_positive'] for m in metrics),len(metrics)) if scenario=='no_source' else None,
                'conditional_circle_coverage_rate': statistics.mean(coverage) if coverage else None,
                'mean_path_length_m': statistics.mean(m['path_length_m'] for m in metrics),
                'mean_simulated_duration_s': statistics.mean(m['simulated_duration_s'] for m in metrics),
                'mean_time_to_localization_s_among_successful': statistics.mean(m['simulated_time_to_localization_s'] for m in metrics if m['simulated_time_to_localization_s'] is not None) if any(m['simulated_time_to_localization_s'] is not None for m in metrics) else None,
            }
    return {'mode': MODE, 'seeds': seeds, 'scenarios': scenarios, 'budget_per_method': budget,
            'methods': METHODS, 'aggregates': aggregates, 'runs': results,
            'metric_definitions': {'localization_success':'Estimated point within 2 m of simulated source',
                'false_positive':'An estimate is emitted in a no-source trial',
                'coverage':'True source inside conditional 95% grid posterior circle; null for A',
                'simulated_duration':'3 seconds per position plus path length at 1 m/s; not measured runtime'},
            'limitations': list(LIMITS)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seeds', type=int, default=10)
    parser.add_argument('--budget', type=int, default=24)
    args=parser.parse_args()
    result=run_benchmark(range(args.seeds), budget=args.budget)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2))
    print(json.dumps({'mode':MODE,'output':str(args.output),'aggregates':result['aggregates']},ensure_ascii=False,indent=2))

if __name__=='__main__':
    main()
