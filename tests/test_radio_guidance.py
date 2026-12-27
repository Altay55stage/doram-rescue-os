"""Synthetic, hardware-free evidence for local RF guidance quality gates."""
import copy
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import sys
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/localization-engine'))
from radio_guidance import RadioGuidance, analyze_points, band_level


NOW = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
SETTINGS = {'sample_rate_sps': 30_720_000., 'frequency_hz': 2_400_000_000.,
            'rf_bandwidth_hz': 18_000_000., 'gain_mode': 'manual', 'gain_db': 20.}
SESSION = {'frequency_hz': 2_402_000_000., 'bandwidth_hz': 1_000_000.,
           'antenna_label': 'synthetic fixture antenna', 'source_label': 'synthetic controlled tone',
           'controlled_source': True}


def iq(amplitude=.08, seed=40):
    rng = np.random.default_rng(seed)
    t = np.arange(65536)/SETTINGS['sample_rate_sps']
    return (amplitude*np.exp(2j*np.pi*2_000_000*t)
            + .001*(rng.normal(size=t.size)+1j*rng.normal(size=t.size))).astype(np.complex64)


def latest(index=0, **changes):
    result = {'captured_utc': (NOW+timedelta(seconds=index)).isoformat(),
              'capture_id': f'synthetic-capture-{index}', 'sample_count': 65536,
              'quality': {'clipping_detected': False}, 'settings': copy.deepcopy(SETTINGS),
              'iq_sha256': 'synthetic-fixture-not-a-real-file'}
    result.update(changes)
    return result


def point_group(x, y, power, start, distance=None, scatter=0):
    return [{'x_m': x, 'y_m': y, 'power_db': power+offset,
             'known_distance_m': distance,
             'captured_utc': (NOW+timedelta(seconds=start+i)).isoformat()}
            for i, offset in enumerate((-scatter, 0, scatter))]


class SpatialAnalysis(unittest.TestCase):
    def test_unconfirmed_source_never_gets_direction_or_distance(self):
        points = point_group(0, 0, -50, 0, 1)+point_group(1, 0, -40, 3, 2)
        result = analyze_points(points, {**SESSION, 'controlled_source': False})
        self.assertEqual(result['status'], 'SOURCE_UNCONFIRMED')
        self.assertIsNone(result['suggestion'])
        self.assertIsNone(result['distance_m'])
        self.assertIsNone(result['gps'])
        self.assertFalse(result['drone_commands_enabled'])

    def test_two_samples_per_pose_do_not_form_a_ready_position(self):
        points = point_group(0, 0, -50, 0)[:2]+point_group(1, 0, -40, 3)[:2]
        result = analyze_points(points, SESSION)
        self.assertEqual(result['status'], 'INSUFFICIENT_DATA')
        self.assertFalse(any(g['ready'] for g in result['position_groups']))
        self.assertIsNone(result['suggestion'])

    def test_increase_proposes_same_direction_in_local_frame(self):
        result = analyze_points(point_group(0, 0, -60, 0)+point_group(0, 2, -50, 3), SESSION)
        self.assertEqual(result['status'], 'EXPERIMENTAL_GUIDANCE')
        self.assertEqual(result['suggestion']['x_m'], 0)
        self.assertEqual(result['suggestion']['y_m'], 3)
        self.assertIsNone(result['gps'])
        self.assertIsNone(result['distance_m'])

    def test_decrease_returns_to_previous_better_point(self):
        result = analyze_points(point_group(1, 1, -40, 0)+point_group(2, 1, -50, 3), SESSION)
        self.assertEqual(result['suggestion']['x_m'], 1)
        self.assertEqual(result['suggestion']['y_m'], 1)
        self.assertIn('perpendiculaire', result['suggestion']['label'])

    def test_noisy_small_change_is_uncertain(self):
        result = analyze_points(point_group(0, 0, -50, 0, scatter=5)
                                +point_group(0, 2, -45, 3, scatter=5), SESSION)
        self.assertEqual(result['status'], 'UNCERTAIN')
        self.assertIsNone(result['suggestion'])

    def test_short_baseline_is_rejected(self):
        result = analyze_points(point_group(0, 0, -60, 0)+point_group(.1, 0, -40, 3), SESSION)
        self.assertEqual(result['status'], 'INSUFFICIENT_BASELINE')
        self.assertIsNone(result['suggestion'])

    def test_noncollinear_gradient_matches_known_plane(self):
        points = []
        for i, (x, y) in enumerate(((0, 0), (2, 0), (0, 2), (2, 2))):
            points += point_group(x, y, -60+8*x+6*y, 3*i)
        result = analyze_points(points, SESSION)
        self.assertEqual(result['status'], 'EXPERIMENTAL_GUIDANCE')
        np.testing.assert_allclose(result['gradient_db_per_m'], [8, 6], atol=1e-10)
        self.assertAlmostEqual(result['suggestion']['x_m'], 2.8)
        self.assertAlmostEqual(result['suggestion']['y_m'], 2.6)

    def test_revisited_point_is_the_latest_position(self):
        points = point_group(0, 0, -50, 0)+point_group(0, 1, -40, 3)+point_group(0, 0, -50, 6)
        result = analyze_points(points, SESSION)
        self.assertEqual(result['position_groups'][-1]['x_m'], 0)
        self.assertEqual(result['position_groups'][-1]['y_m'], 0)
        self.assertEqual(result['suggestion']['y_m'], 1)

    def test_calibration_has_conditional_interval_not_field_accuracy(self):
        points = []
        for i, distance in enumerate((1, 2, 4)):
            points += point_group(i, 0, -40-20*math.log10(distance), 3*i, distance)
        result = analyze_points(points, SESSION)
        self.assertAlmostEqual(result['distance_m'], 4)
        self.assertLess(result['distance_interval_m'][0], 4)
        self.assertGreater(result['distance_interval_m'][1], 4)
        self.assertEqual(result['calibration']['status'], 'CONDITIONAL_MODEL_NOT_FIELD_VALIDATED')
        self.assertAlmostEqual(result['calibration']['path_loss_exponent'], 2)

    def test_calibration_needs_three_distances_with_twofold_span(self):
        for distances in ((1, 1, 4), (1, 1.2, 1.5)):
            points = []
            for i, d in enumerate(distances):
                points += point_group(i, 0, -40-20*math.log10(d), 3*i, d)
            self.assertIsNone(analyze_points(points, SESSION)['distance_m'])

    def test_incomplete_latest_pose_clears_previous_guidance_and_calibration(self):
        points = []
        for i, d in enumerate((1, 2, 4)):
            points += point_group(i, 0, -40-20*math.log10(d), 3*i, d)
        self.assertIsNotNone(analyze_points(points, SESSION)['distance_m'])
        points += point_group(3, 0, -55, 9)[:1]
        result = analyze_points(points, SESSION)
        self.assertEqual(result['status'], 'INSUFFICIENT_DATA')
        self.assertIsNone(result['distance_m'])
        self.assertIsNone(result['distance_interval_m'])
        self.assertIsNone(result['suggestion'])


class RealCaptureGates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = iq()

    def setUp(self):
        self.guide = RadioGuidance()
        self.guide.configure(SESSION)
        self.pose = {'x_m': 0., 'y_m': 0., 'heading_deg': 0., 'known_distance_m': None}

    def add(self, capture=None, pose=None):
        return self.guide.add(capture or latest(), self.samples, pose or self.pose,
                              now=NOW+timedelta(seconds=10))

    def test_real_band_power_is_not_peak_normalized_and_scales_with_amplitude(self):
        p1, noise1 = band_level(iq(.04), latest(), SESSION)
        p2, noise2 = band_level(iq(.08), latest(), SESSION)
        self.assertAlmostEqual(p2-p1, 20*math.log10(2), delta=.03)
        self.assertAlmostEqual(noise1, noise2, delta=.2)
        self.assertGreater(p2-noise2, 6)

    def test_accepted_point_keeps_capture_identity_and_declared_pose(self):
        state = self.add()
        point = state['points'][0]
        self.assertEqual(point['capture_id'], 'synthetic-capture-0')
        self.assertEqual(point['position_source'], 'OPERATOR_DECLARED')
        self.assertEqual(point['mode'], 'REAL')
        self.assertIsNone(state['analysis']['gps'])
        state['points'][0]['power_db'] = 999
        self.assertNotEqual(self.guide.snapshot()['points'][0]['power_db'], 999)

    def test_duplicate_capture_is_rejected(self):
        self.add()
        with self.assertRaisesRegex(ValueError, 'déjà utilisée'):
            self.add()

    def test_stale_and_future_capture_are_rejected(self):
        for seconds in (-31, 13):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(ValueError, 'ancienne'):
                self.add(latest(captured_utc=(NOW+timedelta(seconds=seconds)).isoformat()))

    def test_invalid_quality_and_agc_are_rejected(self):
        for patch in ({'quality': {'clipping_detected': True}}, {'quality': {}},
                      {'settings': {**SETTINGS, 'gain_mode': 'slow_attack'}}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.add(latest(**patch))

    def test_changed_gain_or_heading_is_rejected(self):
        self.add()
        with self.assertRaisesRegex(ValueError, 'Réglages modifiés'):
            self.add(latest(1, settings={**SETTINGS, 'gain_db': 21.}))
        with self.assertRaisesRegex(ValueError, 'Orientation modifiée'):
            self.add(latest(1), {**self.pose, 'heading_deg': 90})

    def test_time_order_must_increase(self):
        self.add(latest(1))
        with self.assertRaisesRegex(ValueError, 'croissant'):
            self.add(latest(0))

    def test_browser_supplied_power_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'puissance cliente refusée'):
            self.add(pose={**self.pose, 'power_db': -30})

    def test_dc_and_outside_band_are_rejected(self):
        for frequency in (SETTINGS['frequency_hz'], 2_412_000_000.):
            with self.subTest(frequency=frequency), self.assertRaisesRegex(ValueError, 'tronquée ou proche du DC'):
                band_level(self.samples, latest(), {**SESSION, 'frequency_hz': frequency})

    def test_missing_session_and_low_signal_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Configurer'):
            RadioGuidance().add(latest(), self.samples, self.pose, now=NOW)
        with self.assertRaisesRegex(ValueError, 'marge de 6 dB'):
            self.guide.add(latest(), iq(0), self.pose, now=NOW)

    def test_calibration_distance_cannot_change_at_same_pose(self):
        self.add(pose={**self.pose, 'known_distance_m': 2})
        with self.assertRaisesRegex(ValueError, 'Distance témoin incohérente'):
            self.add(latest(1), {**self.pose, 'known_distance_m': 3})


class CollectionLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = iq()

    def setUp(self):
        self.guide = RadioGuidance()
        self.guide.configure(SESSION)
        self.pose = {'x_m': 0., 'y_m': 0., 'heading_deg': 0., 'known_distance_m': None}
        self.clock_patch = mock.patch('radio_guidance.datetime', wraps=datetime)
        self.clock = self.clock_patch.start()
        self.clock.now.return_value = NOW+timedelta(seconds=10)
        self.addCleanup(self.clock_patch.stop)

    def test_collection_only_accepts_three_new_captures_after_declared_pose(self):
        state = self.guide.begin_collection(self.pose, now=NOW)
        self.assertEqual(state['collection']['status'], 'WAITING_FOR_CAPTURE')
        self.assertFalse(self.guide.collect(latest(-1), self.samples))
        self.assertEqual(len(self.guide.points), 0)
        for i in (1, 2, 3):
            self.assertTrue(self.guide.collect(latest(i), self.samples))
        state = self.guide.snapshot(now=NOW+timedelta(seconds=10))
        self.assertEqual(state['collection']['status'], 'COMPLETE')
        self.assertEqual(state['collection']['collected_captures'], 3)
        self.assertEqual([p['capture_id'] for p in state['points']],
                         ['synthetic-capture-1', 'synthetic-capture-2', 'synthetic-capture-3'])
        self.assertFalse(self.guide.collect(latest(4), self.samples))
        self.assertEqual(len(self.guide.points), 3)

    def test_new_pose_cannot_replace_an_active_collection(self):
        self.guide.begin_collection(self.pose, now=NOW)
        with self.assertRaisesRegex(ValueError, 'Mesure déjà en cours'):
            self.guide.begin_collection({**self.pose, 'x_m': 1}, now=NOW)

    def test_cancel_stops_future_capture_collection(self):
        self.guide.begin_collection(self.pose, now=NOW)
        self.assertTrue(self.guide.collect(latest(1), self.samples))
        self.guide.cancel()
        self.assertFalse(self.guide.collect(latest(2), self.samples))
        self.assertEqual(len(self.guide.points), 1)
        self.assertEqual(self.guide.snapshot()['collection']['status'], 'CANCELLED')
        self.assertIsNone(self.guide.snapshot()['analysis']['suggestion'])

    def test_configuration_reset_clears_collection_and_previous_points(self):
        self.guide.begin_collection(self.pose, now=NOW)
        self.assertTrue(self.guide.collect(latest(1), self.samples))
        state = self.guide.configure({**SESSION, 'antenna_label': 'second synthetic antenna'})
        self.assertEqual(state['points'], [])
        self.assertEqual(state['collection']['status'], 'IDLE')
        self.assertEqual(state['collection']['collected_captures'], 0)
        self.assertFalse(self.guide.collect(latest(2), self.samples))

    def test_invalid_capture_fails_without_incrementing_collection(self):
        self.guide.begin_collection(self.pose, now=NOW)
        self.assertFalse(self.guide.collect(latest(1, quality={'clipping_detected': True}), self.samples))
        state = self.guide.snapshot()
        self.assertEqual(state['collection']['status'], 'ERROR')
        self.assertEqual(state['collection']['collected_captures'], 0)
        self.assertEqual(len(state['points']), 0)

    def test_collection_deadline_stops_without_reading_new_samples(self):
        self.guide.begin_collection(self.pose, now=NOW)
        self.clock.now.return_value = NOW+timedelta(seconds=91)
        self.assertFalse(self.guide.collect(latest(90), self.samples))
        self.assertEqual(self.guide.snapshot()['collection']['status'], 'ERROR')
        self.assertEqual(len(self.guide.points), 0)

    def test_stale_snapshot_masks_old_advice_and_distance(self):
        self.guide.points = (point_group(0, 0, -60, 0)
                             +point_group(0, 1, -40, 3))
        self.assertIsNotNone(self.guide.snapshot(now=NOW+timedelta(seconds=10))['analysis']['suggestion'])
        state = self.guide.snapshot(now=NOW+timedelta(seconds=66))
        self.assertEqual(state['analysis']['status'], 'STALE')
        self.assertIsNone(state['analysis']['suggestion'])
        self.assertIsNone(state['analysis']['distance_m'])

    def test_pending_collection_masks_advice_before_first_new_capture(self):
        self.guide.points = (point_group(0, 0, -60, 0)
                             +point_group(0, 1, -40, 3))
        state = self.guide.begin_collection({**self.pose, 'y_m': 2}, now=NOW+timedelta(seconds=10))
        self.assertEqual(state['analysis']['status'], 'AWAITING_NEW_POINT')
        self.assertIsNone(state['analysis']['suggestion'])


if __name__ == '__main__':
    unittest.main()
