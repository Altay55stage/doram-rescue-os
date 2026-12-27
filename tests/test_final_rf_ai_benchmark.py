"""Verify held-out reference construction and event accounting without MPS."""
import unittest

import numpy as np

from experiments.evaluate_final_rf_ai import (
    CENTER, SAMPLES, SEED, agreement, exclusive_match, fuse, make_rect, make_tile,
)


class FinalRfAiBenchmark(unittest.TestCase):
    def test_numeric_reference_is_reproducible_with_two_distinct_emitters(self):
        tile, targets = make_tile('filtered_qpsk', -3, 3, np.random.default_rng(SEED))
        replicate, replicate_targets = make_tile('filtered_qpsk', -3, 3, np.random.default_rng(SEED))
        self.assertEqual(tile.shape, (SAMPLES,))
        self.assertEqual(tile.dtype, np.dtype('<c8'))
        self.assertEqual(tile.tobytes(), replicate.tobytes())
        self.assertEqual(targets, replicate_targets)
        self.assertEqual(len(targets), 2)
        self.assertGreater(targets[0]['low_hz'], CENTER)
        self.assertLess(targets[1]['high_hz'], CENTER)

    def test_artifacts_have_no_target_emission(self):
        for artifact in ('noise', 'dc', 'impulses', 'clipping'):
            with self.subTest(artifact=artifact):
                tile, truth = make_tile(artifact, None, 0, np.random.default_rng(SEED))
                self.assertEqual(tile.shape, (SAMPLES,))
                self.assertEqual(truth, [])

    def test_time_and_frequency_matching_is_exclusive(self):
        truth = make_rect(.001, .007, CENTER+20_000, CENTER+40_000)
        late = make_rect(.008, .015, truth['low_hz'], truth['high_hz'])
        detuned = make_rect(.001, .007, CENTER+40_000, CENTER+80_000)
        self.assertEqual(agreement(late, truth), 0)
        self.assertEqual(agreement(detuned, truth), 0)
        self.assertEqual(exclusive_match([truth, truth, late, detuned], [truth]),
                         {'tp': 1, 'fp': 3, 'fn': 0})
        self.assertEqual(fuse([truth, truth, late, detuned], [truth]), [truth])
        self.assertEqual(fuse([truth], []), [])
