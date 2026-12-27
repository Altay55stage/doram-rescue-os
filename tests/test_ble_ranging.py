"""Independent geometric witnesses for conditional USRP BLE ranging."""
import importlib.util
import math
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('ble_ranging', ROOT/'services/localization-engine/ble_ranging.py')
ble = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ble)


def observation(index, x, y, distance, *, known=True, noise=0):
    return {'mode': 'REAL', 'source_id': 'test-source', 'run_id': f'run-{index}',
            'frequency_hz': 2402e6, 'gain_db': 35, 'x_m': x, 'y_m': y,
            'relative_power_db': -40-20*math.log10(distance)+noise,
            'known_distance_m': distance if known else None}


class RangingTests(unittest.TestCase):
    def references(self):
        return [observation(i, 0, 0, d) for i, d in enumerate((1, 2, 4))]

    def test_no_reference_or_generic_default(self):
        rows = [observation(i, i, 0, i+1, known=False) for i in range(4)]
        result = ble.analyze(rows)
        self.assertEqual(result['status'], 'NEEDS_CALIBRATION')
        self.assertEqual(result['ranges'], [])
        self.assertIsNone(result['model'])
        self.assertIsNone(result['human_probability'])
        self.assertEqual(ble.analyze([])['status'], 'NEEDS_CALIBRATION')

    def test_calibration_recovers_model_and_held_out_range(self):
        result = ble.analyze(self.references()+[observation(3, 0, 0, 3, known=False)])
        self.assertEqual(result['status'], 'CALIBRATED_RANGE')
        self.assertAlmostEqual(result['model']['n'], 2)
        self.assertAlmostEqual(result['model']['reference_power_db'], -40)
        self.assertAlmostEqual(result['ranges'][-1]['distance_m'], 3)
        self.assertLess(result['ranges'][-1]['lower_m'], 3)
        self.assertGreater(result['ranges'][-1]['upper_m'], 3)
        self.assertGreaterEqual(result['model']['sensitivity_db'], 6)
        self.assertIn('NOT_CONFIDENCE', result['distance_interval_kind'])

    def test_independent_position_witness(self):
        # One fixed emitter at (3,4), independent Euclidean truth distances.
        anchors = [(0, 0), (3, 3), (9, 4), (3, 12)]
        rows = [observation(i, x, y, math.hypot(3-x, 4-y)) for i, (x, y) in enumerate(anchors)]
        result = ble.analyze(rows)
        self.assertEqual(result['status'], 'POSITION_ESTIMATED')
        self.assertAlmostEqual(result['position']['x_m'], 3, places=5)
        self.assertAlmostEqual(result['position']['y_m'], 4, places=5)
        self.assertLess(result['position']['residual_rms_m'], 1e-5)
        self.assertIsNone(result['position']['confidence_probability'])

    def test_collinear_positions_not_a_2d_fix(self):
        rows = [observation(i, x, 0, math.hypot(x-1, 2)) for i, x in enumerate((0, 1, 6))]
        result = ble.analyze(rows)
        self.assertEqual(result['status'], 'INSUFFICIENT_GEOMETRY')
        self.assertIsNone(result['position'])
        self.assertEqual(len(result['ranges']), 3)

    def test_reference_span_and_slope_rejection(self):
        for distances in ((1, 1, 1), (1, 1.2, 1.5)):
            self.assertEqual(ble.analyze([observation(i, 0, 0, d) for i, d in enumerate(distances)])['status'], 'NEEDS_CALIBRATION')
        rows = self.references()
        for row in rows:
            row['relative_power_db'] *= -1
        self.assertEqual(ble.analyze(rows)['status'], 'NEEDS_CALIBRATION')

    def test_noisy_reference_sensitivity_and_repeat_capture(self):
        rows = [observation(i, 0, 0, d, noise=noise) for i, (d, noise) in enumerate(((1, 2), (2, -2), (4, 1), (8, -1)))]
        result = ble.analyze(rows)
        self.assertEqual(result['status'], 'CALIBRATED_RANGE')
        self.assertGreater(result['model']['rmse_db'], 0)
        for row in result['ranges']:
            self.assertLess(row['lower_m'], row['distance_m'])
            self.assertGreater(row['upper_m'], row['distance_m'])
        with self.assertRaises(ValueError):
            ble.analyze(rows+[dict(rows[0])])

    def test_scope_provenance_and_numeric_bounds(self):
        for key, value in (('source_id', 'other'), ('frequency_hz', 2426e6), ('gain_db', 36),
                           ('mode', 'SIMULATED'), ('x_m', float('nan')), ('x_m', 1001),
                           ('known_distance_m', 0), ('relative_power_db', True)):
            rows = self.references()
            rows[1][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                ble.analyze(rows)
        with self.assertRaises(ValueError):
            ble.analyze([observation(i, 0, 0, 1) for i in range(61)])


if __name__ == '__main__':
    unittest.main()
