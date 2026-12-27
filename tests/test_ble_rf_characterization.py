"""Numerical, receiver-relative offset checks independent of hardware and packet parser."""
import unittest

import numpy as np

try:
    from scipy.special import ndtr

    from experiments import characterize_ble_reference as rf
except ModuleNotFoundError as error:
    if error.name != 'scipy':
        raise
    raise unittest.SkipTest('SciPy is required for the optional BLE laboratory replay') from error


def lab_wave(offset_hz, noise_rms=.001):
    rng = np.random.default_rng(103)
    start, symbols = 1800, 320
    # Generate the Gaussian-smoothed NRZ pulse by integrating a continuous
    # Gaussian over every symbol interval. Average at 16 points per ADC sample.
    header_bits = ''.join(f'{octet:08b}'[::-1] for octet in bytes.fromhex('aad6be898e'))
    signs = np.r_[2*np.array([int(bit) for bit in header_bits])-1,
                  rng.choice([-1, 1], symbols-len(header_bits))]
    positions = (np.arange(64*symbols)+.5)/64
    boundaries = np.arange(symbols+1)
    sigma = np.sqrt(np.log(2))/np.pi
    cumulative = ndtr((positions[:, None] - boundaries) / sigma)
    shaping = np.sum((cumulative[:, :-1] - cumulative[:, 1:])*signs, axis=1)
    instantaneous = offset_hz + 250_000*shaping.reshape(-1, 16).mean(axis=1)
    phase = np.r_[0, np.cumsum(2*np.pi*instantaneous[:-1]/4_000_000)]
    iq = noise_rms/np.sqrt(2)*(rng.normal(size=6000)+1j*rng.normal(size=6000))
    iq[start:start+len(phase)] += .12*np.exp(1j*phase)
    return iq, start, len(phase)


class BLERFCharacterizationTests(unittest.TestCase):
    def test_recovers_signed_cfo_in_known_header_and_refines_decoder_position(self):
        for cfo in [-23_000, 0, 32_000]:
            with self.subTest(cfo=cfo):
                iq, start, _ = lab_wave(cfo)
                estimated = rf.estimate_center(iq, start+61)
                self.assertIsNotNone(estimated)
                self.assertAlmostEqual(estimated['cfo_hz'], cfo, delta=1000)
                self.assertAlmostEqual(estimated['packet_start_sample'], start, delta=1)
                self.assertGreater(estimated['header_fit_r2'], .98)

    def test_timing_of_constant_tone_or_noise_is_not_attributed_to_marker(self):
        rng = np.random.default_rng(777)
        origin = np.arange(6000)
        for data in (np.exp(1j*origin*.3), rng.normal(size=6000)+1j*rng.normal(size=6000)):
            self.assertIsNone(rf.estimate_center(data, 1800))

    def test_width_has_visible_snr_and_local_background_guards(self):
        iq, start, count = lab_wave(10_000)
        width = rf.estimate_width(iq, start, count)
        self.assertEqual(width['width_status'], 'CONDITIONAL_ESTIMATE')
        self.assertGreater(width['width_99_hz'], 700_000)
        self.assertLess(width['width_99_hz'], 1_300_000)
        iq, start, count = lab_wave(10_000, noise_rms=.04)
        self.assertEqual(rf.estimate_width(iq, start, count)['width_status'], 'LOW_SIGNAL_TO_REFERENCE')
        self.assertEqual(rf.estimate_width(iq, 20, count)['width_status'], 'NO_TWO_LOCAL_REFERENCES')
        iq[start] = 1+0j
        self.assertEqual(rf.estimate_width(iq, start, count)['width_status'], 'CLIPPING')


if __name__ == '__main__':
    unittest.main()
