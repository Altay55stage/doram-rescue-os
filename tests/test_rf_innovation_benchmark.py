"""Small independent checks on the numerical measurement contract."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'experiments'))
from benchmark_rf_characterization import (
    CASES,
    CENTER_HZ,
    FFT_SIZE,
    Case,
    build_reference,
    exercise,
)


class RfInnovationBenchmarkTests(unittest.TestCase):
    def test_reference_tone_frequency_power_and_duration(self):
        case = Case('tone_fixture', 'CW', offset_fraction=.21875)
        iq, truth, settings, label = build_reference(case, 912)
        repeated, _, _, label_repeat = build_reference(case, 912)
        np.testing.assert_array_equal(iq, repeated)
        self.assertEqual(label['sample_sha256'], label_repeat['sample_sha256'])
        self.assertEqual(int(truth.sum()), 9)
        self.assertTrue(label['obw_scope_valid'])
        self.assertAlmostEqual(label['expected_signal_dbfs'], 20 * np.log10(.04), places=11)
        expected = CENTER_HZ + case.offset_fraction * settings['sample_rate_sps']
        self.assertAlmostEqual(label['expected_center_hz'], expected, delta=settings['sample_rate_sps'] / iq.size)
        self.assertGreater(label['expected_obw_hz'], 0)

    def test_pairing_and_noise_control_keep_common_scoring_domain(self):
        cases = tuple(case for case in CASES if case.name in ('tone', 'noise_only', 'ofdm_saturated'))
        rows = exercise(cases, [41031])
        self.assertEqual(len(rows), 6)
        for classic, doram in zip(rows[::2], rows[1::2]):
            self.assertEqual(classic['sample_sha256'], doram['sample_sha256'])
            self.assertEqual(classic['true_duration_s'], doram['true_duration_s'])
            self.assertEqual(classic['observation_frames'], doram['observation_frames'])
            self.assertEqual(doram['mode'], 'SIMULATED')
            if classic['case'] == 'noise_only':
                self.assertEqual(doram['true_duration_s'], 0)
                self.assertIsNone(doram['width_published_hz'])
            elif classic['case'] == 'tone':
                self.assertEqual(doram['true_duration_s'], 9 * FFT_SIZE / doram['sample_rate_hz'])
            else:
                self.assertEqual(doram['bandwidth_status'], 'INVALID_CLIPPING')
                self.assertIsNone(doram['width_published_hz'])


if __name__ == '__main__':
    unittest.main()
