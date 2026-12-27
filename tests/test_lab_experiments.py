"""Synthetic geometry and instrument-entry validation, no physical accuracy claim."""
import copy
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/shared'))
import runtime
from lab_experiments import antenna_measurement, trilaterate


class Experiments(unittest.TestCase):
    def fixture(self):
        return {'source_label': 'Synthetic fixture', 'measurements': [
            {'x_m': x, 'y_m': y, 'distance_m': math.hypot(x - 3, y - 4), 'uncertainty_m': .2}
            for x, y in ((0, 0), (10, 0), (0, 10), (10, 10))]}

    def test_synthetic_position_and_conditional_uncertainty(self):
        result = trilaterate(self.fixture())
        self.assertAlmostEqual(result['position']['x_m'], 3, places=5)
        self.assertAlmostEqual(result['position']['y_m'], 4, places=5)
        self.assertGreater(result['uncertainty']['radius_m'], 0)
        self.assertEqual(result['mode'], 'OPERATOR_SUPPLIED_RANGES')
        self.assertNotIn('human_probability', result)

    def test_rejects_collinear_receiver_positions(self):
        obj = self.fixture()
        for i, row in enumerate(obj['measurements']):
            row.update(x_m=i, y_m=0)
        with self.assertRaises(ValueError):
            trilaterate(obj)

    def test_reflected_candidates_force_abstention(self):
        ranges = [{'x_m': x, 'y_m': y, 'distance_m': math.hypot(x, y - 2), 'uncertainty_m': .35}
                  for x, y in ((-6, 0), (6, 0), (0, 0), (-3, .5), (3, .5))]
        with self.assertRaisesRegex(ValueError, 'Positions concurrentes'):
            trilaterate({'source_label': 'Numerical reference', 'measurements': ranges})

    def test_rejects_incompatible_ranges(self):
        obj = self.fixture()
        obj['measurements'][0]['distance_m'] = 500
        with self.assertRaises(ValueError):
            trilaterate(obj)

    def test_input_validation(self):
        for key, value in (('distance_m', -1), ('uncertainty_m', 0), ('x_m', float('nan')), ('y_m', True)):
            obj = self.fixture()
            obj['measurements'][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                trilaterate(obj)
        obj = self.fixture()
        obj['measurements'] *= 10
        with self.assertRaises(ValueError):
            trilaterate(obj)
        with self.assertRaises(ValueError):
            trilaterate({'source_label': 'test', 'measurements': []})

    def test_vswr_from_instrument_s11(self):
        obj = {'antenna_id': 'a', 'frequency_hz': 2.4e9, 's11_db': -20, 'instrument': 'VNA fixture'}
        result = antenna_measurement(obj, [{'id': 'a'}])
        self.assertAlmostEqual(result['vswr'], 1.1 / .9)
        self.assertIsNone(result['gain_dbi'])
        self.assertFalse(result['calibrated_gain'])
        for key, value in (('s11_db', 0), ('s11_db', 1), ('instrument', ''), ('antenna_id', 'unknown')):
            bad = copy.deepcopy(obj)
            bad[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                antenna_measurement(bad, [{'id': 'a'}])


if __name__ == '__main__':
    unittest.main()
