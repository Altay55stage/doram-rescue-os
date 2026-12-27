"""Synthetic sample tests only: no USB discovery, radio access or live-data writes."""
import json
from pathlib import Path
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/sdr-engine'))
from spectral_events import analyze_temporal

RATE = 30_720_000
CENTER = 2_400_000_000
FFT = 2048


def noise(frames=32, scale=.0001):
    rng = np.random.default_rng(5914)
    size = FFT*frames
    return scale*(rng.normal(size=size)+1j*rng.normal(size=size))


def analyze(values, **kw):
    return analyze_temporal(values, RATE, CENTER, 18_000_000, **kw)


class TemporalTests(unittest.TestCase):
    def test_isolated_burst_keeps_original_frame_times_and_unknown_identity(self):
        values = noise()
        times = np.arange(values.size)/RATE
        values[4*FFT:11*FFT] += .05*np.exp(2j*np.pi*2_010_000*times[4*FFT:11*FFT])
        result = analyze(values)
        self.assertTrue(result['events'])
        event = result['events'][0]
        self.assertAlmostEqual(event['center_hz'], CENTER+2_010_000, delta=RATE/FFT)
        self.assertAlmostEqual(event['start_s'], 4*FFT/RATE)
        self.assertAlmostEqual(event['end_s'], 11*FFT/RATE)
        self.assertAlmostEqual(event['nominal_duration_s'], 7*FFT/RATE)
        self.assertFalse(event['duration_truncated'])
        self.assertFalse(event['duration_valid'])
        self.assertTrue(event['width_valid'])
        self.assertEqual(event['protocol'], 'UNKNOWN')
        self.assertEqual(event['bluetooth_state'], 'UNKNOWN')
        self.assertIsNone(result['hopping_rate_hz'])
        self.assertFalse(result['continuity_verified'])
        json.dumps(result, allow_nan=False)

    def test_preview_is_bounded_and_preserves_a_short_burst(self):
        values = noise(frames=256)
        times = np.arange(values.size)/RATE
        values[40*FFT:42*FFT] += .05*np.exp(2j*np.pi*2_010_000*times[40*FFT:42*FFT])
        result = analyze(values, max_time_rows=16, max_frequency_bins=32)
        self.assertEqual(len(result['waterfall']['time_s']), 16)
        self.assertEqual(len(result['waterfall']['frequency_hz']), 32)
        self.assertEqual(np.shape(result['waterfall']['power_relative_db']), (16, 32))
        strongest = np.unravel_index(np.argmax(result['waterfall']['power_relative_db']), (16, 32))
        self.assertEqual(strongest[0], 2)
        self.assertEqual(result['frame_count'], 256)
        self.assertEqual(result['events'][0]['frame_count'], 2)

    def test_low_snr_noise_does_not_create_persistent_candidates(self):
        self.assertEqual(analyze(noise(frames=128))['events'], [])

    def test_dc_peak_is_not_an_emitter(self):
        self.assertEqual(analyze(noise()+.1)['events'], [])

    def test_continuous_tone_duration_is_truncated(self):
        values = noise()
        times = np.arange(values.size)/RATE
        values += .05*np.exp(2j*np.pi*3_000_000*times)
        result = analyze(values)
        self.assertTrue(result['events'][0]['duration_truncated'])
        self.assertFalse(result['events'][0]['duration_valid'])

    def test_burst_wider_than_useful_band_does_not_get_valid_width(self):
        values = noise()
        # A generated 20 MHz noise burst exceeds the 16.2 MHz useful window.
        rng = np.random.default_rng(125)
        size = 8*FFT
        frequencies = np.fft.fftfreq(size, 1/RATE)
        spectrum = rng.normal(size=size)+1j*rng.normal(size=size)
        spectrum[np.abs(frequencies)>10_000_000] = 0
        burst = np.fft.ifft(spectrum)
        burst *= .08/np.sqrt(np.mean(np.abs(burst)**2))
        values[4*FFT:12*FFT] += burst
        result = analyze(values)
        self.assertTrue(result['events'])
        self.assertTrue(all(not event['width_valid'] for event in result['events']))
        self.assertTrue(all(event['touches_frequency_edge'] for event in result['events']))

    def test_clipping_invalidates_candidate_width(self):
        values = noise()
        times = np.arange(values.size)/RATE
        values += 1.5*np.exp(2j*np.pi*3_000_000*times)
        result = analyze(values)
        self.assertTrue(result['quality']['clipping_detected'])
        self.assertTrue(result['events'])
        self.assertTrue(all(not event['width_valid'] for event in result['events']))

    def test_invalid_inputs_are_not_silent_results(self):
        for values in (np.zeros(4096, complex), np.ones(4096),
                       np.ones(2048, complex), np.full(4096, complex(float('nan'), 0))):
            with self.subTest(shape=values.shape):
                with self.assertRaises(ValueError):
                    analyze(values)
        for args in ((0, CENTER, 18e6), (RATE, float('inf'), 18e6), (RATE, CENTER, 1)):
            with self.assertRaises(ValueError):
                analyze_temporal(noise(), *args)
        for options in ({'max_time_rows': 65}, {'max_frequency_bins': 129}, {'max_time_rows': True}):
            with self.assertRaises(ValueError):
                analyze(noise(), **options)


if __name__ == '__main__':
    unittest.main()
