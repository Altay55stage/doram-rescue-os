"""Synthetic geometry tests; these provide no physical RF validation."""
from copy import deepcopy
from pathlib import Path
import math
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/localization-engine'))
from search_zones import estimate_source, evaluate_estimate, initial_uncertainty_zone, prioritize_source, SCOPE

CLOCK = '2026-12-16T12:00:00+00:00'

def fixture(source='ap-a', target=(3., 4.)):
    def row(i, distance, position, purpose):
        return {'id': source+str(i), 'source_id': source, 'mode': 'SIMULATED',
                'configuration_key': 'native-wifi-channel44-antenna-fixed',
                'captured_utc': CLOCK, 'power_db': -40-20*math.log10(distance),
                'scatter_db': .3, 'quality': {'eligible': True},
                'position': {'x_m': position[0], 'y_m': position[1], 'accuracy_m': .1,
                             'provenance': 'OPERATOR_DECLARED'}, 'purpose': purpose}
    calibration = [dict(row('c'+str(i), d, (0, 0), 'CALIBRATION'), known_distance_m=d)
                   for i, d in enumerate((1, 2, 5, 10))]
    observations = [row('v'+str(i), math.dist(p, target), p, 'VALIDATION')
                    for i, p in enumerate(((0, 0), (10, 0), (0, 10), (10, 10)))]
    return observations, calibration

class SearchZoneTests(unittest.TestCase):
    def test_initial_disk_is_interpolated_with_separate_calibration(self):
        observations, refs = fixture()
        row = observations[0]
        for item in [*observations, *refs]:
            item.update(mode='REAL', association='EXACT_RADIO_IDENTITY', source_kind='WIFI_ACCESS_POINT')
        for ref in refs:
            ref['captured_utc'] = '2026-12-16T11:59:00Z'
        zone = initial_uncertainty_zone([row], refs, now_utc=CLOCK)
        self.assertEqual(zone['status'], 'CONDITIONAL_INITIAL')
        self.assertEqual(zone['receiver_center']['x_m'], row['position']['x_m'])
        self.assertEqual(zone['receiver_center']['y_m'], row['position']['y_m'])
        self.assertNotIn('estimate', zone)
        self.assertEqual(zone['uncertainty']['scope'], SCOPE)
        self.assertIsNone(zone['uncertainty']['confidence_probability'])
        self.assertEqual(zone['human_presence'], 'UNKNOWN')
        self.assertLess(zone['radio_range_m']['low'], 5.0)
        self.assertGreater(zone['radio_range_m']['high'], 5.0)
        self.assertAlmostEqual(zone['uncertainty']['radius_m'] - zone['radio_range_m']['high'], .1)
        for changed in (
                {'mode': 'REPLAY'}, {'association': 'UNKNOWN'}, {'quality': {'eligible': False}},
                {'configuration_key': 'other'}, {'source_id': 'other'}, {'power_db': -130},
                {'position': {**row['position'], 'accuracy_m': 50}},
                {'captured_utc': '2026-12-16T11:58:00Z'}):
            with self.subTest(changed=changed):
                self.assertIsNone(initial_uncertainty_zone([row | changed], refs, now_utc=CLOCK))
        self.assertIsNone(initial_uncertainty_zone([row], refs[:2], now_utc=CLOCK))
        self.assertIsNone(initial_uncertainty_zone([row], refs + [refs[-1]], now_utc=CLOCK))
        self.assertIsNone(initial_uncertainty_zone(observations[:2], refs, now_utc=CLOCK))
        contradictory = row | {'id': 'contradictory', 'power_db': row['power_db'] - 12}
        self.assertIsNone(initial_uncertainty_zone([row, contradictory], refs, now_utc=CLOCK))

    def test_one_source_local_coordinates_and_heldout_evaluation(self):
        rows, refs = fixture()
        zone = estimate_source(rows, refs)
        self.assertEqual(zone['status'], 'ESTIMATED')
        self.assertLess(evaluate_estimate(zone, {'x_m': 3, 'y_m': 4})['error_m'], .01)
        self.assertTrue(evaluate_estimate(zone, {'x_m': 3, 'y_m': 4})['covered'])
        self.assertIsNone(zone['uncertainty']['confidence_probability'])
        self.assertEqual(zone['uncertainty']['scope'], SCOPE)
        self.assertEqual(zone['human_presence'], 'UNKNOWN')
        self.assertNotIn('latitude_deg', str(zone))

    def test_two_sources_never_merge(self):
        a, ac = fixture(); b, bc = fixture('ap-b', (7, 6))
        self.assertEqual(estimate_source(a+b, ac+bc)['status'], 'UNKNOWN')
        za, zb = estimate_source(a, ac), estimate_source(b, bc)
        self.assertLess(evaluate_estimate(zb, {'x_m': 7, 'y_m': 6})['error_m'], .01)
        self.assertNotEqual(za['source_id'], zb['source_id'])

    def test_duplicate_emissions_do_not_add_positions(self):
        rows, refs = fixture()
        self.assertEqual(estimate_source(rows[:2]*8, refs)['status'], 'UNKNOWN')
        self.assertEqual(estimate_source(rows*3, refs)['unique_positions'], 4)
        cloned = rows[1] | {'id': rows[0]['id']}
        self.assertEqual(estimate_source([rows[0], cloned, *rows[2:]], refs)['status'], 'UNKNOWN')
        self.assertEqual(estimate_source(rows, refs + [refs[0]])['status'], 'UNKNOWN')

    def test_exact_live_identity_and_resolved_axes_are_required(self):
        rows, refs = fixture()
        uncertain = [r | {'position': r['position'] | {'accuracy_m': 6.}} for r in rows]
        self.assertIn('second receiver axis', estimate_source(uncertain, refs)['justification'])
        scoped = [r | {'mode': 'REAL', 'association': 'SCOPED_CACHE_PSEUDONYM'} for r in rows]
        self.assertIn('Exact radio identity', estimate_source(scoped, refs, now_utc=CLOCK)['justification'])

    def test_insufficient_flat_collinear_and_uncalibrated(self):
        rows, refs = fixture()
        cases = [(rows[:2], refs), (rows, []),
                 ([dict(r, power_db=-60) for r in rows], refs),
                 ([dict(r, position=dict(r['position'], y_m=0)) for r in rows], refs)]
        for observations, calibration in cases:
            with self.subTest(observations=observations):
                self.assertEqual(estimate_source(observations, calibration)['status'], 'UNKNOWN')

    def test_intermittent_stale_and_future_rejected(self):
        rows, refs = fixture()
        for timestamp in ('2026-12-16T11:00:00Z', '2026-12-17T12:00:00Z'):
            modified = deepcopy(rows); modified[0]['captured_utc'] = timestamp
            self.assertEqual(estimate_source(modified, refs, now_utc=CLOCK)['status'], 'UNKNOWN')

    def test_roaming_mode_config_unassigned_and_bad_quality(self):
        rows, refs = fixture()
        for changes in ({'source_id': 'roamed'}, {'mode': 'REAL'}, {'configuration_key': 'new'},
                        {'association': 'UNKNOWN'}, {'quality': {'eligible': False}}):
            modified = deepcopy(rows); modified[0].update(changes)
            self.assertEqual(estimate_source(modified, refs)['status'], 'UNKNOWN')

    def test_calibration_leakage_and_source_mismatch(self):
        rows, refs = fixture()
        contaminated = deepcopy(refs); contaminated[0]['id'] = rows[0]['id']
        self.assertEqual(estimate_source(rows, contaminated)['status'], 'UNKNOWN')
        _, other = fixture('other')
        self.assertEqual(estimate_source(rows, other)['status'], 'UNKNOWN')

    def test_walls_can_invalidate_propagation_model(self):
        rows, refs = fixture(); rows[0]['power_db'] -= 30
        self.assertEqual(estimate_source(rows, refs)['status'], 'UNKNOWN')

    def test_coverage_is_not_guaranteed_under_model_mismatch(self):
        rows, refs = fixture(target=(7, 6)); zone = estimate_source(rows, refs)
        evaluation = evaluate_estimate(zone, {'x_m': 3, 'y_m': 4})
        self.assertEqual(evaluation['covered'], False)
        self.assertGreater(evaluation['error_m'], 4)

    def test_invalid_finite_extreme_and_degenerate_fail_closed(self):
        rows, refs = fixture()
        for value in (float('nan'), float('inf'), -1e300, 1e300):
            modified = deepcopy(rows); modified[0]['power_db'] = value
            self.assertEqual(estimate_source(modified, refs)['status'], 'UNKNOWN')
        for constraints in ({'max_age_s': 0}, {'max_age_s': float('nan')}):
            self.assertEqual(estimate_source(rows, refs, mission_constraints=constraints)['status'], 'UNKNOWN')
        self.assertEqual(estimate_source([None], refs)['status'], 'UNKNOWN')

    def test_invalid_truth_does_not_export_nonfinite_error(self):
        rows, refs = fixture()
        evaluation = evaluate_estimate(estimate_source(rows, refs), {'x_m': float('nan'), 'y_m': 0})
        self.assertEqual(evaluation['status'], 'INVALID_REFERENCE')
        self.assertIsNone(evaluation['error_m'])

    def test_truth_does_not_change_fit_and_priority_is_auditable(self):
        rows, refs = fixture(); initial = estimate_source(rows, refs)
        evaluate_estimate(initial, {'x_m': 100, 'y_m': 100})
        self.assertEqual(initial, estimate_source(rows, refs))
        priority = initial['priority']
        self.assertEqual(priority['human_presence'], 'UNKNOWN')
        self.assertAlmostEqual(sum(priority['weights'].values()), 1)
        self.assertEqual(priority['score'], round(100*sum(priority['weights'][k]*v
                                 for k,v in priority['indicators'].items()), 2))

if __name__ == '__main__':
    unittest.main()
