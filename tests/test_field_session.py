"""Synthetic clock-controlled tests of real-observer collection boundaries."""
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/localization-engine'))
import field_session
from field_session import FieldSession

NOW = datetime(2026, 12, 8, 18, tzinfo=timezone.utc)
SETTINGS = {'gain_mode': 'manual', 'gain_db': 20, 'frequency_hz': 2400e6,
            'sample_rate_sps': 30720000, 'rf_bandwidth_hz': 18e6}


def capture(index, power=-50, **changes):
    result = {'capture_id': f'fixture-{index}', 'captured_utc': (NOW + timedelta(seconds=index)).isoformat(),
              'settings': copy.deepcopy(SETTINGS), 'quality': {'clipping_detected': False},
              'power_relative_db': power, 'nominal_duration_s': .128}
    result.update(changes)
    return result


class FieldCollection(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(field_session, 'now', return_value=NOW + timedelta(seconds=4))
        patch.start()
        self.addCleanup(patch.stop)
        self.session = FieldSession()

    def measure(self, x, start=1, power=-50):
        self.session.begin({'x_m': x, 'y_m': 0}, NOW)
        for index in range(start, start+3):
            self.session.collect(capture(index, power))

    def test_requires_three_future_unique_captures(self):
        self.session.begin({'x_m': 0, 'y_m': 0}, NOW)
        self.assertFalse(self.session.collect(capture(-1)))
        self.assertFalse(self.session.collect(capture(1)))
        self.assertFalse(self.session.collect(capture(1)))
        self.assertFalse(self.session.collect(capture(2, -40)))
        self.assertEqual(self.session.snapshot()['points'], [])
        self.assertTrue(self.session.collect(capture(3, -60)))
        point = self.session.snapshot()['points'][0]
        self.assertEqual(point['power_relative_db'], -50)
        self.assertAlmostEqual(point['nominal_duration_s'], .384)

    def test_client_cannot_supply_power_or_nonfinite_pose(self):
        for payload in ({'x_m': 0, 'y_m': 0, 'power_relative_db': -20},
                        {'x_m': True, 'y_m': 0}, {'x_m': float('nan'), 'y_m': 0}):
            with self.assertRaises(ValueError):
                self.session.begin(payload, NOW)

    def test_measurement_cannot_be_replaced_mid_collection(self):
        self.session.begin({'x_m': 0, 'y_m': 0}, NOW)
        with self.assertRaises(ValueError):
            self.session.begin({'x_m': 1, 'y_m': 0}, NOW)

    def test_clipping_and_variable_gain_are_rejected(self):
        self.session.begin({'x_m': 0, 'y_m': 0}, NOW)
        for changes in ({'quality': {'clipping_detected': True}},
                        {'settings': {**SETTINGS, 'gain_mode': 'slow_attack'}}):
            with self.assertRaises(ValueError):
                self.session.collect(capture(1, **changes))
        self.assertEqual(self.session.snapshot()['points'], [])

    def test_settings_change_invalidates_comparison(self):
        self.measure(0)
        self.session.begin({'x_m': 1, 'y_m': 0}, NOW)
        with self.assertRaises(ValueError):
            self.session.collect(capture(4, settings={**SETTINGS, 'gain_db': 30}))

    def test_same_position_does_not_create_spatial_result(self):
        self.measure(0)
        self.measure(0, start=4, power=-30)
        self.assertIsNone(self.session.snapshot()['analysis']['strongest_point_id'])

    def test_loudest_receiver_point_never_becomes_emitter_or_person(self):
        self.measure(0)
        self.measure(2, start=4, power=-40)
        analysis = self.session.snapshot()['analysis']
        self.assertEqual(analysis['strongest_point_id'], 2)
        for key in ('direction', 'emitter_zone', 'distance_m', 'human_probability'):
            self.assertIsNone(analysis[key])

    def test_small_difference_is_not_promoted(self):
        self.measure(0)
        self.measure(1, start=4, power=-49)
        self.assertEqual(self.session.snapshot()['analysis']['status'], 'NO_CLEAR_DIFFERENCE')

    def test_timeout_and_cancel_never_save_partial_point(self):
        self.session.begin({'x_m': 0, 'y_m': 0}, NOW)
        self.session.collect(capture(1))
        state = self.session.snapshot(NOW + timedelta(seconds=91))
        self.assertEqual(state['collection']['status'], 'ERROR')
        self.assertEqual(state['points'], [])
        self.assertEqual(self.session.cancel()['collection']['status'], 'IDLE')

    def test_origin_is_explicit_and_locked_after_measurement(self):
        origin = {'latitude_deg': 47.5, 'longitude_deg': 6.8, 'accuracy_m': 20}
        self.assertIn('OPERATOR', self.session.set_origin(origin)['origin']['provenance'])
        self.measure(0)
        with self.assertRaises(ValueError):
            self.session.set_origin(origin)
        self.assertIsNone(self.session.reset()['origin'])

    def test_stale_and_future_capture_rejected(self):
        self.session.begin({'x_m': 0, 'y_m': 0}, NOW - timedelta(seconds=100))
        with self.assertRaises(ValueError):
            self.session.collect(capture(-95))
        with self.assertRaises(ValueError):
            self.session.collect(capture(20))


if __name__ == '__main__':
    unittest.main()
