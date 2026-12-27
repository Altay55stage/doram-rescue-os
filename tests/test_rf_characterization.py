"""Synthetic RF fixtures; no hardware and no claim of protocol validation."""
import json
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/sdr-engine'))
from rf_characterization import compare_detectors

FFT = 2048
RATE = 30_720_000
CONFIG = {'frequency_hz': 2.4e9, 'sample_rate_sps': RATE, 'rf_bandwidth_hz': 18e6}


def fixture(width_hz=None, offset=3e6):
    rng = np.random.default_rng(42)
    frames = 64
    values = .0001*(rng.normal(size=frames*FFT)+1j*rng.normal(size=frames*FFT))
    truth = np.zeros(frames, dtype=bool)
    truth[24:30] = True
    count = 6*FFT
    t = np.arange(count)/RATE
    if width_hz is None:
        burst = .03*np.exp(2j*np.pi*offset*t)
    else:
        frequency = np.fft.fftfreq(count, 1/RATE)
        shaped = rng.normal(size=count)+1j*rng.normal(size=count)
        shaped[np.abs(frequency) > width_hz/2] = 0
        burst = np.fft.ifft(shaped)
        burst *= .03/np.sqrt(np.mean(np.abs(burst)**2))
        burst *= np.exp(2j*np.pi*offset*t)
    values[24*FFT:30*FFT] += burst
    return values, truth


class RFCharacterization(unittest.TestCase):
    def test_tone_frequency_power_and_shared_truth_domain(self):
        values, truth = fixture(offset=1e6)
        original = values.copy()
        result = compare_detectors(values, CONFIG, truth, 'SIMULATED')
        self.assertEqual(result['mode'], 'SIMULATED')
        self.assertEqual(result['protocol'], 'UNKNOWN')
        self.assertIsNone(result['classification_confidence'])
        np.testing.assert_array_equal(values, original)
        self.assertAlmostEqual(result['occupied_bandwidth_99']['center_hz'], 2.401e9, delta=RATE/FFT)
        self.assertLess(result['occupied_bandwidth_99']['width_hz'], 100000)
        for method in result['methods'].values():
            self.assertGreater(method['metrics']['true_positive_frames'], 0)
            self.assertEqual(method['metrics']['eligible_frames'], 46)
            self.assertEqual(method['metrics']['false_positive_frames'], 0)
        json.dumps(result, allow_nan=False)

    def test_known_two_mhz_burst_is_not_bluetooth_proof(self):
        values, truth = fixture(2e6)
        result = compare_detectors(values, CONFIG, truth, 'SIMULATED')
        occupied = result['occupied_bandwidth_99']
        self.assertIsNotNone(occupied)
        self.assertAlmostEqual(occupied['width_hz'], 2e6, delta=.15e6)
        self.assertEqual(result['protocol'], 'UNKNOWN')
        self.assertEqual(result['temporal']['bluetooth_state'], 'UNKNOWN')
        self.assertTrue(result['temporal']['events'])

    def test_twenty_mhz_exceeds_observed_filter_and_has_no_obw_claim(self):
        values, truth = fixture(20e6, offset=0)
        result = compare_detectors(values, CONFIG, truth, 'SIMULATED')
        self.assertEqual(result['occupied_bandwidth_status'], 'PARTIAL_BAND_NOT_MEASURABLE')
        self.assertIsNone(result['occupied_bandwidth_99'])
        self.assertTrue(all(not event['width_valid'] for event in result['temporal']['events']))

    def test_energy_in_dc_guard_or_outside_usable_band_cannot_inflate_width(self):
        for offset, width, status in (
            (0., None, 'DC_EXCLUSION_NOT_MEASURABLE'),
            (0., 500_000, 'DC_EXCLUSION_NOT_MEASURABLE'),
            (10e6, None, 'OUTSIDE_USABLE_BAND_NOT_MEASURABLE'),
        ):
            with self.subTest(offset=offset, width=width):
                samples, truth = fixture(width_hz=width, offset=offset)
                result = compare_detectors(samples, CONFIG, truth, 'SIMULATED')
                self.assertGreater(result['methods']['energy']['active_frames'], 0)
                self.assertEqual(result['occupied_bandwidth_status'], status)
                self.assertIsNone(result['occupied_bandwidth_99'])

    def test_outer_noise_residual_does_not_make_a_valid_occupied_width(self):
        rate = 10e6
        rng = np.random.default_rng(2502)
        count = 8*FFT
        frequencies = np.fft.fftshift(np.fft.fftfreq(count, 1/rate))
        signal = np.zeros(count, dtype=complex)
        bins = np.abs(frequencies - frequencies[np.argmin(abs(frequencies - 2.7e6))]) <= 1e6
        signal[bins] = np.exp(2j*np.pi*rng.random(bins.sum()))
        burst = np.fft.ifft(np.fft.ifftshift(signal))
        burst *= .04/np.sqrt(np.mean(np.abs(burst)**2))
        n = 48*FFT
        values = .04 * 10**(-12/20) / np.sqrt(2) * (rng.normal(size=n) + 1j*rng.normal(size=n))
        values[20*FFT:28*FFT] += burst
        config = {**CONFIG, 'sample_rate_sps': rate, 'rf_bandwidth_hz': 56e6}
        result = compare_detectors(values, config, provenance='SIMULATED')
        self.assertGreater(result['methods']['energy']['active_frames'], 0)
        self.assertEqual(result['occupied_bandwidth_status'], 'OUTER_ENERGY_SENSITIVE_NOT_MEASURABLE')
        self.assertIsNone(result['occupied_bandwidth_99'])

    def test_noise_and_metrics_without_truth(self):
        values, _ = fixture()
        values = values[:16*FFT].copy()
        values = np.tile(values, 4)
        result = compare_detectors(values, CONFIG, provenance='REPLAY')
        for method in result['methods'].values():
            self.assertEqual(method['active_frames'], 0)
            self.assertIsNone(method['metrics'])
        self.assertIsNone(result['occupied_bandwidth_99'])
        self.assertFalse(result['physical_continuity_verified'])

    def test_clipping_and_invalid_inputs_are_not_silent(self):
        values, truth = fixture()
        values[24*FFT:30*FFT] *= 100
        result = compare_detectors(values, CONFIG, truth, 'SIMULATED')
        self.assertTrue(result['temporal']['quality']['clipping_detected'])
        self.assertEqual(result['occupied_bandwidth_status'], 'INVALID_CLIPPING')
        self.assertIsNone(result['signal_to_reference_db'])
        for sample in (np.zeros(64*FFT, complex), np.ones(64*FFT), np.ones(FFT, complex)):
            with self.assertRaises(ValueError):
                compare_detectors(sample, CONFIG)
        for config in ({}, {**CONFIG, 'sample_rate_sps': float('nan')}, {**CONFIG, 'frequency_hz': True}):
            with self.assertRaises(ValueError):
                compare_detectors(values, config)
        with self.assertRaises(ValueError):
            compare_detectors(values, CONFIG, truth, 'REAL')
        with self.assertRaises(ValueError):
            compare_detectors(values, CONFIG, truth[:-1], 'SIMULATED')
        with self.assertRaises(ValueError):
            compare_detectors(values, CONFIG, provenance='APPROXIMATE_REAL')


if __name__ == '__main__':
    unittest.main()
