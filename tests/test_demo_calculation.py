"""Cross-language parity of the displayed demo calculation and Python backend."""
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/localization-engine'))
from localization_engine import triangulate

NODE = shutil.which('node')
SCRIPT = """
const fs=require('node:fs');
const map=require('./apps/web/mission-map.js');
const request=JSON.parse(fs.readFileSync(0,'utf8'));
const result=request.kind==='snapshot'
  ? map.getDemoSnapshot(request.progress,{bearingNoiseDeg:request.noise})
  : map.solveBearings(request.bearings);
process.stdout.write(JSON.stringify(result));
"""


def javascript(request):
    result = subprocess.run([NODE, '-e', SCRIPT], input=json.dumps(request),
                            text=True, capture_output=True, cwd=ROOT,
                            check=True, timeout=10)
    return json.loads(result.stdout)


@unittest.skipUnless(NODE, 'Node.js required for JavaScript/Python numerical parity')
class DemoCalculationTests(unittest.TestCase):
    def assert_parity(self, actual, bearings):
        expected = triangulate(bearings)
        self.assertEqual(actual['status'], expected['status'])
        self.assertEqual(actual['mode'], 'SIMULATED')
        self.assertEqual(actual['status'], 'ESTIMATED')
        np.testing.assert_allclose(
            [actual['position']['x_m'], actual['position']['y_m']],
            [expected['position']['x_m'], expected['position']['y_m']],
            rtol=1e-9, atol=1e-8)
        for key in ('covariance_m2', 'ellipse_95_axes_m', 'residual_m'):
            np.testing.assert_allclose(actual[key], expected[key], rtol=1e-9, atol=1e-7)
        # Eigenvector signs may differ while describing the same ellipse.
        vectors = np.array(actual['ellipse_vectors'])
        axes = np.array(actual['ellipse_95_axes_m'])
        np.testing.assert_allclose(vectors @ np.diag(axes**2/5.991) @ vectors.T,
                                   actual['covariance_m2'], rtol=1e-9, atol=1e-7)

    def test_displayed_scenarios_match_backend_from_same_observations(self):
        for progress in (.43, .60, .80):
            for noise in (3, 6, 12):
                with self.subTest(progress=progress, noise=noise):
                    snapshot = javascript({'kind': 'snapshot', 'progress': progress, 'noise': noise})
                    calculation = snapshot['calculation']
                    self.assertGreaterEqual(len(calculation['bearings']), 3)
                    self.assert_parity(calculation, calculation['bearings'])
                    self.assertAlmostEqual(snapshot['zone']['x_m'], calculation['position']['x_m'])
                    self.assertAlmostEqual(snapshot['zone']['y_m'], calculation['position']['y_m'])
                    np.testing.assert_allclose(snapshot['zone']['ellipse_95_axes_m'],
                                               calculation['ellipse_95_axes_m'])

    def test_independent_target_and_changed_bearing_change_estimate(self):
        target = (550, 400)
        bearings = []
        for index, (x, y) in enumerate(((0, 0), (1000, 0), (0, 1000))):
            bearings.append({'x_m': x, 'y_m': y,
                'bearing_deg': math.degrees(math.atan2(target[0]-x, target[1]-y)) % 360,
                'sigma_deg': 3, 'calibrated': True, 'mode': 'SIMULATED', 'timestamp_s': index})
        exact = javascript({'kind': 'solve', 'bearings': bearings})
        self.assert_parity(exact, bearings)
        np.testing.assert_allclose([exact['position']['x_m'], exact['position']['y_m']],
                                   target, atol=1e-8)
        bearings[1]['bearing_deg'] += 2
        perturbed = javascript({'kind': 'solve', 'bearings': bearings})
        self.assert_parity(perturbed, bearings)
        self.assertGreater(math.hypot(perturbed['position']['x_m']-target[0],
                                     perturbed['position']['y_m']-target[1]), 1)

    def test_degenerate_geometry_and_insufficient_demo_data_do_not_make_zone(self):
        bearings = [{'x_m': x, 'y_m': 0, 'bearing_deg': 0, 'sigma_deg': 3,
                     'calibrated': True, 'mode': 'SIMULATED'} for x in (0, 10, 20)]
        actual = javascript({'kind': 'solve', 'bearings': bearings})
        self.assertEqual(actual['status'], triangulate(bearings)['status'])
        self.assertEqual(actual['status'], 'UNKNOWN')
        self.assertIsNone(actual['position'])
        early = javascript({'kind': 'snapshot', 'progress': .30, 'noise': 6})
        self.assertEqual(early['calculation']['status'], 'INSUFFICIENT_DATA')
        self.assertIsNone(early['zone'])


if __name__ == '__main__':
    unittest.main()
