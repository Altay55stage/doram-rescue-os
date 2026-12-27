import unittest

from experiments.compare_rx_scheduling import (
    BASE,
    BLE,
    LENGTH,
    ML,
    evaluate,
    references,
    run,
)

TIMING = {'batch_overhead_s': 1.8, 'profile_switch_s': .04, 'tune_s': .005, 'window_overhead_s': .003}


class SchedulingComparisonTests(unittest.TestCase):
    def test_control_paths_are_equivalent_without_failures(self):
        outages, _ = references('healthy_CONTROL', seed=0)
        self.assertEqual(run('fixed_mixed', TIMING, outages), run('backoff', TIMING, outages))

    def test_permanent_fast_failure_recovers_observation_without_fabricating_profiles(self):
        outages, events = references('unavailable_10M', seed=0)
        fixed, fixed_failures = run('fixed_mixed', TIMING, outages)
        adaptive, adaptive_failures = run('backoff', TIMING, outages)
        before, after = evaluate(fixed, events), evaluate(adaptive, events)
        self.assertLess(adaptive_failures['invalid_attempts'], fixed_failures['invalid_attempts'])
        self.assertGreater(after['coverage_pct'], before['coverage_pct'])
        self.assertFalse(any(profile == ML for profile, _, _, _ in adaptive))
        self.assertTrue(any(profile == BLE for profile, _, _, _ in adaptive))
        self.assertTrue(all(0 <= start < end <= LENGTH for _, _, start, end in adaptive))

    def test_event_eligibility_requires_matching_channel_profile_and_overlap(self):
        windows = [(BLE, 37, .1, .2), (BLE, 38, .3, .4), (BASE, 37, .42, .61)]
        events = [(BLE, 37, .05, .18), (BLE, 38, .4, .45), (BASE, 37, .50, .51),
                  (BLE, 39, .03, .4), (ML, 37, .05, .18)]
        observed = evaluate(windows, events)['eligible_events']
        self.assertEqual(observed[BLE]['available'], 1)
        self.assertAlmostEqual(observed[BLE]['latency_p50_ms'], 55)
        self.assertEqual(observed[BASE]['available'], 0)
        self.assertEqual(observed[ML]['available'], 0)
        self.assertIsNone(observed[ML]['latency_p95_ms'])
