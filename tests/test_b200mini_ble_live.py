"""Verify the live adapter with synthetic buffers and a mock offline decoder."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/ble-decoder'))
import b200mini_ble


class B200miniBLETests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(root)
        self.path = self.root / 'data/b200mini/controlled-fixture/iq.npy'
        self.path.parent.mkdir(parents=True)
        self.samples = np.full(8192, .125 + .25j, dtype=np.complex64)
        np.save(self.path, self.samples, allow_pickle=False)
        self.proof = {
            'mode': 'REAL', 'operation': 'CAPTURE', 'status': 'COMPLETE', 'backend': 'UHD',
            'receive_only': True, 'captured_utc': datetime.now(timezone.utc).isoformat(),
            'connection_id': 'fixture', 'iq_path': str(self.path.relative_to(self.root)),
            'iq_sha256': hashlib.sha256(self.path.read_bytes()).hexdigest(), 'sample_count': self.samples.size,
            'settings': {'frequency_hz': 2_426_000_000.0000005, 'sample_rate_sps': 4_000_000,
                         'rf_bandwidth_hz': 4_000_000, 'gain_mode': 'manual', 'antenna_port': 'RX2'},
            'quality': {'clipping_detected': False, 'continuity_verified': True, 'uhd_metadata_errors': 0},
        }
        self.decoder = Mock(side_effect=self.decode)
        self.worker = b200mini_ble.B200miniBLE(self.root, decode_fn=self.decoder,
                                             doctor_fn=lambda: {'available': True}, interval_s=0)
        self.addCleanup(self.worker.stop, True)

    def decode(self, path, rate, frequency, mode, timeout_s):
        self.assertEqual((rate, frequency, mode, timeout_s), (4_000_000, 2_426_000_000, 'REAL', 6))
        payload = path.read_bytes()
        self.assertEqual(payload, self.samples.tobytes())
        return {'crc_validation': b200mini_ble.CRC_PROOF, 'input_sha256': hashlib.sha256(payload).hexdigest(),
                'elapsed_s': .01, 'sources': [
                    {'id': 'private-pseudonym', 'packet_count': 2, 'frequencies_hz': [frequency]},
                    {'id': 'private-pseudonym-2', 'packet_count': 20, 'frequencies_hz': [2_480_000_000]},
                ]}

    def complete(self):
        self.worker.thread.join(timeout=3)
        self.assertFalse(self.worker.thread.is_alive())
        return self.worker.snapshot()

    def test_result_links_exact_archive_and_keeps_only_tuned_channel_counts(self):
        original = self.path.read_bytes()
        self.assertTrue(self.worker.schedule(self.proof))
        state = self.complete()
        self.assertEqual(state['status'], 'READY')
        self.assertEqual(state['crc_packets_total'], 2)
        result = state['result']
        self.assertEqual(result['channel'], 38)
        self.assertEqual(result['advertising_packets'], 2)
        self.assertEqual(result['source_iq_sha256'], self.proof['iq_sha256'])
        self.assertEqual(result['bluetooth_connection_state'], 'UNKNOWN')
        self.assertNotIn('private-pseudonym', json.dumps(state))
        self.assertEqual(original, self.path.read_bytes())
        self.assertFalse(self.decoder.call_args.args[0].exists())
        self.assertFalse(self.worker.schedule(self.proof))
        with patch.object(b200mini_ble, '_age', return_value=16):
            stale = self.worker.snapshot()
            self.assertEqual(stale['status'], 'STALE')
            self.assertIsNone(stale['result'])

    def test_quality_settings_and_freshness_abstain_without_starting_decoder(self):
        stale = (datetime.now(timezone.utc) - timedelta(seconds=16)).isoformat()
        for change in (
            {'captured_utc': stale}, {'captured_utc': '2026-01-01T00:00:00'}, {'mode': 'REPLAY'},
            {'quality': self.proof['quality'] | {'continuity_verified': False}},
            {'quality': self.proof['quality'] | {'uhd_metadata_errors': 1}},
            {'settings': self.proof['settings'] | {'sample_rate_sps': 1_000_000}},
            {'settings': self.proof['settings'] | {'sample_rate_sps': 10_000_000}},
            {'settings': self.proof['settings'] | {'rf_bandwidth_hz': 2_000_000}},
        ):
            with self.subTest(change=change):
                self.assertFalse(self.worker.schedule(self.proof | change))
        self.decoder.assert_not_called()

    def test_hash_failure_abstains_and_keeps_original(self):
        self.assertTrue(self.worker.schedule(self.proof | {'iq_sha256': 'a' * 64}))
        state = self.complete()
        self.assertEqual(state['status'], 'ERROR')
        self.assertEqual(state['failed_decodes'], 1)
        self.assertIsNone(state['result'])
        self.decoder.assert_not_called()

    def test_missing_dependency_is_not_zero_decoded_packets(self):
        self.worker.doctor_fn = lambda: {'available': False}
        self.assertTrue(self.worker.schedule(self.proof))
        state = self.complete()
        self.assertEqual(state['status'], 'UNAVAILABLE')
        self.assertIsNone(state['result'])
        self.assertEqual(state['completed_decodes'], 0)
        self.decoder.assert_not_called()

    def test_no_matching_advertisement_is_a_valid_negative_window(self):
        def absent(*args, **kwargs):
            return self.decode(*args, **kwargs) | {'sources': []}
        self.decoder.side_effect = absent
        self.assertTrue(self.worker.schedule(self.proof))
        state = self.complete()
        self.assertEqual(state['completed_decodes'], 1)
        self.assertEqual(state['result']['status'], 'NO_VALIDATED_ADVERTISING')
        self.assertIs(state['result']['crc_valid'], False)

    def test_stop_hides_an_inflight_result_and_does_not_queue(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(2))
            return self.decode(*args, **kwargs)

        self.decoder.side_effect = blocking
        self.assertTrue(self.worker.schedule(self.proof))
        self.assertTrue(started.wait(2))
        self.assertFalse(self.worker.schedule(self.proof | {'iq_sha256': 'a' * 64}))
        self.worker.stop()
        self.assertIsNone(self.worker.snapshot()['result'])
        release.set()
        state = self.complete()
        self.assertEqual(state['status'], 'STOPPED')
        self.assertIsNone(state['result'])
        self.assertFalse(self.worker.schedule(self.proof))


if __name__ == '__main__':
    unittest.main()
