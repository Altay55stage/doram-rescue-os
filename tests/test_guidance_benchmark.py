"""Synthetic verification only; these tests do not establish RF accuracy."""
import json
import math
from pathlib import Path
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / 'services/localization-engine'))
from guidance_benchmark import Field, Posterior, run_demo, run_benchmark


class Benchmark(unittest.TestCase):
    def test_seeded_demo_reproducible_and_serializable(self):
        first = run_demo(seed=42)
        self.assertEqual(first, run_demo(seed=42))
        self.assertEqual(json.loads(json.dumps(first, allow_nan=False)), first)
        self.assertEqual(first['mode'], 'SIMULATED')
        self.assertTrue(all(run['mode']=='SIMULATED' for run in first['methods'].values()))

    def test_noise_is_position_and_visit_keyed_not_call_order(self):
        field = Field(42,'noisy_multipath')
        expected = field.measure([4,8], 2)
        field.measure([14,18], 0)
        field.measure([4,8], 0)
        self.assertEqual(field.measure([4,8],2), expected)
        self.assertNotEqual(field.measure([4,8],3)['captures'], expected['captures'])
        self.assertEqual(Field(42,'noisy_multipath').measure([4,8],2), expected)

    def test_clean_fixture_localizes_without_ground_truth_input_to_policy(self):
        demo = run_demo(seed=20261209)
        for method in ('B','C'):
            metrics=demo['methods'][method]['metrics']
            self.assertLess(metrics['localization_error_m'],2)
            self.assertTrue(metrics['localization_success'])
            estimate=demo['methods'][method]['estimate']
            self.assertGreaterEqual(estimate['uncertainty_m'], math.sqrt(.5))
        self.assertIsNone(demo['methods']['A']['estimate']['uncertainty_m'])

    def test_no_source_does_not_invent_estimate(self):
        demo=run_demo(seed=42, scenario='no_source')
        self.assertIsNone(demo['source_truth'])
        self.assertIsNone(demo['estimate'])
        for run in demo['methods'].values():
            self.assertIsNone(run['estimate'])
            self.assertFalse(run['metrics']['false_positive'])
            self.assertIsNone(run['metrics']['localization_error_m'])

    def test_equal_measurement_budget_and_bounded_plane(self):
        demo=run_demo(seed=7,budget=18)
        for run in demo['methods'].values():
            self.assertEqual(len(run['samples']),18)
            self.assertEqual(run['metrics']['captures'],54)
            self.assertEqual(run['metrics']['moves'],17)
            self.assertTrue(all(0 <= s['x_m'] <= 24 and 0 <= s['y_m'] <= 24 for s in run['samples']))
            self.assertAlmostEqual(run['metrics']['simulated_duration_s'],54+run['metrics']['path_length_m'])

    def test_methods_have_distinct_trajectories(self):
        demo=run_demo(seed=42)
        trajectories = [tuple((s['x_m'],s['y_m']) for s in r['samples']) for r in demo['methods'].values()]
        self.assertEqual(len(set(trajectories)),3)

    def test_probability_normalization_and_insufficient_evidence(self):
        posterior=Posterior(.6)
        self.assertIsNone(posterior.estimate())
        field=Field(42,'clean')
        for point in ([2,2],[4,2],[4,4]):
            posterior.add(field.measure(point,0))
        self.assertAlmostEqual(float(np.sum(posterior.weight)),1)
        self.assertTrue(np.all(posterior.weight>=0))
        self.assertIsNotNone(posterior.estimate())

    def test_benchmark_rates_derive_from_per_run_results(self):
        result=run_benchmark(seeds=[1,2],scenarios=['clean','no_source'],budget=12)
        self.assertEqual(len(result['runs']),4)
        for method in ('A','B','C'):
            clean=[r['methods'][method]['metrics'] for r in result['runs'] if r['scenario']=='clean']
            expected=sum(m['localization_success'] for m in clean)/len(clean)
            self.assertEqual(result['aggregates']['clean'][method]['localization_success_rate'],expected)
            self.assertIsNone(result['aggregates']['no_source'][method]['localization_success_rate'])
            self.assertEqual(result['aggregates']['no_source'][method]['false_positive_rate'],0)

    def test_invalid_budget_seed_scenario_rejected(self):
        for budget in (True,0,61,6.5):
            with self.subTest(budget=budget),self.assertRaises(ValueError):
                run_demo(budget=budget)
        for seed in (-1,True,2**32):
            with self.subTest(seed=seed),self.assertRaises(ValueError):
                run_demo(seed=seed)
        with self.assertRaises(ValueError):run_demo(scenario='real')
        with self.assertRaises(ValueError):run_benchmark(seeds=[])
        with self.assertRaises(ValueError):run_benchmark(seeds=range(31))

if __name__=='__main__':unittest.main()
