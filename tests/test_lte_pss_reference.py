import unittest

import numpy as np

try:
    from experiments.lte_pss_reference import (
        PERIOD,
        RATE,
        SIZE,
        periodic_matches,
        reference,
    )
except ModuleNotFoundError as error:
    if error.name != 'scipy':
        raise
    raise unittest.SkipTest('SciPy is required for the optional LTE laboratory replay') from error


class LtePssTests(unittest.TestCase):
    def test_periodic_public_lte_reference_is_detected(self):
        rng = np.random.default_rng(42)
        iq = .015 * (rng.normal(size=10 * PERIOD) + 1j * rng.normal(size=10 * PERIOD))
        for start in range(377, len(iq) - SIZE, PERIOD):
            iq[start:start + SIZE] += reference(29)
        offset = 100_000
        iq *= np.exp(2j * np.pi * offset / RATE * np.arange(len(iq)))
        matches = [row for row in periodic_matches(iq, RATE, offset) if row["candidate"]]
        assert len(matches) == 1
        assert matches[0]["root"] == 29
        assert matches[0]["phase_samples"] == 377


    def test_noise_and_continuous_carrier_remain_unknown(self):
        rng = np.random.default_rng(11)
        iq = rng.normal(size=8 * PERIOD) + 1j * rng.normal(size=8 * PERIOD)
        for control in (iq, iq + 15 * np.exp(2j * np.pi * 45_000 / RATE * np.arange(len(iq)))):
            assert not any(row["candidate"] for row in periodic_matches(control, RATE, 0))


    def test_inadequate_width_and_duration_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "spectrum"):
            periodic_matches(np.ones(10000), 1_000_000, 0)
        with self.assertRaisesRegex(ValueError, "period"):
            periodic_matches(np.ones(PERIOD), RATE, 0)
