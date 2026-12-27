import importlib.util
import math
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('nvidia_reference', ROOT / 'experiments/nvidia_reference.py')
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)


class ReferenceTests(unittest.TestCase):
    def test_pairing_does_not_impute_missing_or_nonfinite_values(self):
        rows = [{'range_m': 5, 'track_peak_range_m': 7, 'x_m': None},
                {'range_m': 5, 'track_peak_range_m': None},
                {'range_m': float('nan'), 'track_peak_range_m': 3},
                {'range_m': True, 'track_peak_range_m': 3}]
        score = reference.score(rows)
        self.assertEqual(score['paired_rows'], 1)
        self.assertEqual(score['excluded_rows'], 3)
        self.assertEqual(score['range_rmse_m'], 2)

    def test_no_pairs_is_unknown(self):
        self.assertIsNone(reference.score([])['range_rmse_m'])

    @unittest.skipUnless((ROOT / 'data/research/nvidia-aerial-isac/targets.jsonl').exists(), 'Download pinned labels first')
    def test_downloaded_reference_is_separate_from_live_claims(self):
        result, page = reference.build(ROOT / 'data/research/nvidia-aerial-isac')
        self.assertEqual(result['overall']['paired_rows'], 554)
        self.assertTrue(math.isclose(result['overall']['range_rmse_m'], 1.9978271366220535, abs_tol=1e-10))
        self.assertFalse(result['doram_live_performance'])
        self.assertFalse(result['model_trained'])
        self.assertFalse(result['iq_downloaded'])
        self.assertEqual(len(result['files_sha256']), 5)
        self.assertIn('ils ne sont pas des détections dans ta salle', page)


if __name__ == '__main__':
    unittest.main()
