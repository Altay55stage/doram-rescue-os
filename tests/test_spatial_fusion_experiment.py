"""Check the independent fixtures used in the offline spatial comparison."""
import unittest

try:
    from experiments.compare_spatial_fusion import SCENARIOS, classical, doram, input_trial
except ModuleNotFoundError as error:
    if error.name not in {'numpy', 'scipy'}:
        raise
    SCENARIOS = ()


@unittest.skipUnless(SCENARIOS, 'requires NumPy and SciPy')
class SpatialFusionExperimentTests(unittest.TestCase):
    def setUp(self):
        self.cases = {case.name: case for case in SCENARIOS}

    def test_nominal_reference_uses_disjoint_calibration_and_validation(self):
        truth, rows, refs = input_trial(self.cases['nominal'], 0)
        self.assertTrue({row['id'] for row in rows}.isdisjoint(ref['id'] for ref in refs))
        self.assertTrue(all(row['mode'] == 'SIMULATED' for row in rows + refs))
        self.assertGreaterEqual(len(refs), 3)
        robust, reason = doram(rows, refs, truth)
        self.assertIsNone(reason)
        self.assertLess(classical(rows, refs, truth)['error_m'], 2.)
        self.assertLess(robust['error_m'], 2.)

    def test_both_methods_receive_same_faulty_rows(self):
        for name in ('mixed_source_identity', 'wrong_configuration_calibration', 'duplicate_capture_moved'):
            with self.subTest(case=name):
                truth, rows, refs = input_trial(self.cases[name], 0)
                self.assertIsNotNone(classical(rows, refs, truth))
                robust, reason = doram(rows, refs, truth)
                self.assertIsNone(robust)
                self.assertTrue(reason)
