"""Offline regression checks for the real Wi-Fi comparison pipeline."""
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / 'experiments/gnuradio/compare_wifi_traffic.py'
SPEC = importlib.util.spec_from_file_location('compare_wifi_traffic', SCRIPT)
wifi = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wifi)


class WifiIQComparisonTests(unittest.TestCase):
    def test_seeded_schedule_and_exact_balanced_probability(self):
        schedule = wifi.paired_schedule()
        self.assertEqual(schedule.count(wifi.PHASES), 3)
        self.assertEqual(schedule.count(wifi.PHASES[::-1]), 3)
        self.assertEqual(schedule, wifi.paired_schedule())
        self.assertAlmostEqual(wifi.randomization_probability(np.ones(6), schedule), .1)
        self.assertEqual(wifi.randomization_probability(np.zeros(6), schedule), 1.0)

    def test_native_gateway_must_match_private_dhcp_route(self):
        route = '   gateway: 192.168.10.1\n interface: en0\n'
        with patch.object(wifi.subprocess, 'check_output', side_effect=[route, '192.168.10.1']):
            self.assertEqual(wifi.own_gateway('en0'), '192.168.10.1')
        with (patch.object(wifi.subprocess, 'check_output', side_effect=[route, '192.168.10.2']),
              self.assertRaisesRegex(ValueError, 'gateways must agree')):
            wifi.own_gateway('en0')
        with (patch.object(wifi.subprocess, 'check_output', return_value=route),
              self.assertRaisesRegex(ValueError, 'does not use')):
            wifi.own_gateway('en9')

    def test_iq_hash_and_dc_guard(self):
        count = wifi.NFFT * 16
        phase = np.arange(count) * (2j * np.pi * 64 / wifi.NFFT)
        iq = (np.exp(phase) * .1).astype(np.complex64)
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / 'synthetic'
            run.mkdir()
            run.with_suffix('.log').write_text('[WARN] Synthetic overrun\n{\n"limits": "overruns"\n}\n')
            raw = run / 'samples.cf32'
            receipt = {
                'iq_file': raw.name, 'iq_sha256': None,
                'complex_samples': count, 'started_utc': '2026-01-01T00:00:00+00:00',
                'nominal_sampled_duration_s': count / wifi.RATE,
                'settings_readback': {'sample_rate_sps': wifi.RATE},
                'fraction_near_full_scale_component': 0, 'graph_sha256': 'fixture',
            }

            def measure(samples):
                raw.write_bytes(samples.tobytes())
                receipt['iq_sha256'] = hashlib.sha256(raw.read_bytes()).hexdigest()
                (run / 'receipt.json').write_text(json.dumps(receipt))
                return wifi.measure_run(run)

            with patch.object(wifi, 'SAMPLES', count):
                reference = measure(iq)
                with_dc = measure((iq + .35).astype(np.complex64))
                self.assertAlmostEqual(reference['frame_power_dbfs_p10_p50_p90_p99'][2], -20, places=2)
                self.assertAlmostEqual(with_dc['frame_power_dbfs_p10_p50_p90_p99'][2], -20, places=2)
                self.assertEqual(reference['uhd_diagnostics'], ['[WARN] Synthetic overrun'])
                raw.write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, 'I/Q hash mismatch'):
                    wifi.measure_run(run)


if __name__ == '__main__':
    unittest.main()
