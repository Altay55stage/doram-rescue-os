"""Deterministic software checks of live RF analysis, without starting a receiver."""

import json
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/sdr-engine'))
from live_rf_analysis import analyze_b200_window


READBACK = {'sample_rate_sps': 1_000_000, 'frequency_hz': 2_402_000_000,
            'rf_bandwidth_hz': 56_000_000, 'antenna_port': 'RX2'}
TIMESTAMP = '2026-12-16T19:04:58.546942+00:00'
CHECKSUM = 'a' * 64


def fixture(length=65_536):
    rng = np.random.default_rng(16)
    return (.003 * (rng.normal(size=length) + 1j * rng.normal(size=length))).astype(np.complex64)


def evaluate(iq, **overrides):
    options = dict(captured_utc=TIMESTAMP, iq_sha256=CHECKSUM, mode='SIMULATED')
    options.update(overrides)
    return analyze_b200_window(iq, READBACK, **options)


class LiveRFAnalysisTests(unittest.TestCase):
    def test_timed_burst_is_detected_without_protocol_or_source_claims(self):
        iq = fixture()
        start, end = 12 * 2048, 15 * 2048
        iq[start:end] += .2 * np.exp(2j * np.pi * .1 * np.arange(end - start))
        original = iq.copy()
        result = evaluate(iq)
        np.testing.assert_array_equal(original, iq)
        self.assertEqual(result['mode'], 'SIMULATED')
        self.assertEqual(result['status'], 'ENERGY_CANDIDATE')
        self.assertEqual(result['captured_utc'], TIMESTAMP)
        self.assertEqual(result['input_iq_sha256'], CHECKSUM)
        strongest = result['detectors']['spectral_energy']['regions'][0]
        self.assertAlmostEqual(strongest['center_hz'], 2_402_100_000, delta=500)
        episode = result['detectors']['power_anomaly']['episodes'][0]
        self.assertAlmostEqual(episode['start_s'], start / 1e6)
        self.assertAlmostEqual(episode['end_s'], end / 1e6)
        self.assertEqual(result['protocol'], 'UNKNOWN')
        self.assertIsNone(result['source_identity'])
        self.assertIsNone(result['human_probability'])
        self.assertIsNone(result['calibrated_confidence'])
        self.assertEqual(result['ble_decoder']['status'], 'INCOMPATIBLE_SAMPLE_RATE')
        self.assertIsNone(result['ble_decoder']['crc_valid_packets'])
        self.assertEqual(result['rf_model']['status'], 'NOT_RUN')
        self.assertIn('INSUFFICIENT_INPUT_SAMPLES', result['rf_model']['reason_codes'])
        self.assertEqual(result['nvidia_isac']['status'], 'INCOMPATIBLE_INPUT')
        json.dumps(result, allow_nan=False)

    def test_noise_and_short_window_do_not_become_absence_or_certainty(self):
        result = evaluate(fixture(4096), mode='REPLAY')
        self.assertEqual(result['mode'], 'REPLAY')
        self.assertEqual(result['status'], 'NO_CANDIDATE_IN_WINDOW')
        self.assertEqual(result['detectors']['power_anomaly']['status'], 'INSUFFICIENT_BASELINE')
        self.assertFalse(result['capture_continuity_verified'])
        result = evaluate(fixture())
        self.assertEqual(result['detectors']['power_anomaly']['episodes'], [])

    def test_isolated_energy_spike_does_not_spuriously_satisfy_two_frame_gate(self):
        iq = fixture()
        start = 10 * 2048
        iq[start:start + 2048] += .15 * np.exp(2j * np.pi * .08 * np.arange(2048))
        result = evaluate(iq)
        self.assertEqual(result['detectors']['power_anomaly']['episodes'], [])
        self.assertEqual(result['detectors']['spectral_energy']['regions'], [])

    def test_clipping_abstains_and_excludes_all_regions(self):
        iq = fixture()
        iq[20_000:25_000] = 1 + 1j
        result = evaluate(iq)
        self.assertEqual(result['status'], 'ABSTAINED_CLIPPING')
        self.assertTrue(result['detectors']['spectral_energy']['quality']['clipping_detected'])
        self.assertEqual(result['detectors']['power_anomaly']['episodes'], [])
        self.assertEqual(result['detectors']['spectral_energy']['regions'], [])

    def test_compatible_ble_input_still_requires_explicit_offline_crc(self):
        iq = fixture()
        settings = {**READBACK, 'sample_rate_sps': 4_000_000}
        provenance = {'captured_utc': TIMESTAMP, 'iq_sha256': CHECKSUM, 'mode': 'SIMULATED'}
        result = analyze_b200_window(iq, settings, **provenance)
        self.assertEqual(result['ble_decoder']['status'], 'EXPLICIT_OFFLINE_DECODE_REQUIRED')
        self.assertIsNone(result['ble_decoder']['crc_valid_packets'])
        result = analyze_b200_window(iq, {**settings, 'frequency_hz': 5_220_000_000}, **provenance)
        self.assertEqual(result['ble_decoder']['status'], 'INCOMPATIBLE_CENTER_FREQUENCY')

    def test_invalid_provenance_sample_content_and_wrong_rx_port_rejected(self):
        for kwargs in ({'mode': 'MYSTERY'}, {'iq_sha256': ''}, {'captured_utc': '2026-12-16T19:04:58'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                evaluate(fixture(), **kwargs)
        for iq in (np.zeros(4096, dtype=np.complex64), np.full(4096, 2 + 0j)):
            with self.assertRaises(ValueError):
                evaluate(iq)
        with self.assertRaises(ValueError):
            analyze_b200_window(fixture(), {**READBACK, 'antenna_port': 'TX/RX'},
                                captured_utc=TIMESTAMP, iq_sha256=CHECKSUM)
