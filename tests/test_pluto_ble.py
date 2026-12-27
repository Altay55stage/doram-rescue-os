"""Synthetic I/Q and mocked offline decoder only; never opens RF hardware."""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/ble-decoder'))
import pluto_ble


def fixture(root, offset=2_250_000):
    folder = Path(root) / 'data/pluto/capture-test'
    folder.mkdir(parents=True, exist_ok=True)
    n = np.arange(131072)
    values = (.05 * np.exp(2j * np.pi * offset * n / 30_720_000)).astype(np.complex64)
    path = folder / 'iq.npy'
    np.save(path, values, allow_pickle=False)
    capture = {'capture_id': 'capture-test', 'captured_utc': datetime.now(timezone.utc).isoformat(),
               'sample_count': values.size, 'iq_path': str(path.relative_to(root)),
               'iq_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
               'settings': {'frequency_hz': 2_400_000_000., 'sample_rate_sps': 30_720_000.,
                            'rf_bandwidth_hz': 18_000_000., 'gain_mode': 'manual', 'gain_db': 20.},
               'quality': {'clipping_detected': False, 'continuity_verified': False}}
    return capture, path


def decoded():
    return {'source': 'USRP_IQ_OFFLINE', 'status': 'BLE_ADVERTISING_OBSERVED',
            'advertising_packets': 2, 'source_group_count': 1,
            'limits': ['USRP I/Q only; no system Bluetooth observation is substituted.',
                       'CRC validation is not source identity.']}


def wait(worker):
    worker.thread.join(timeout=3)
    if worker.thread.is_alive():
        raise AssertionError('Mock offline worker did not finish')
    return worker.snapshot()


class PlutoBLEAdapter(unittest.TestCase):
    def test_frequency_translation_exact_resampling_and_original_preservation(self):
        with tempfile.TemporaryDirectory() as root:
            capture, path = fixture(root)
            before = path.read_bytes()
            seen = {}
            def decoder(derived, rate, center, mode, timeout_s):
                seen['path'] = derived
                self.assertEqual((rate, center, mode, timeout_s), (4_000_000, 2_402_000_000, 'REAL', 30))
                values = np.fromfile(derived, dtype='<c8')
                expected_count = int(np.ceil((131072 - 32768) * 25 / 192))
                self.assertEqual(values.size, expected_count)
                stable = values[64:-64]
                instantaneous = np.angle(stable[1:] * stable[:-1].conj()) * rate / (2 * np.pi)
                self.assertAlmostEqual(float(np.median(instantaneous)), 250_000, delta=30)
                return decoded()
            result = pluto_ble.decode_capture(capture, root, decode_fn=decoder)
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(seen['path'].exists())
            self.assertEqual(result['source'], 'PLUTO_IQ_DERIVED_OFFLINE')
            self.assertEqual(result['source_iq_sha256'], capture['iq_sha256'])
            self.assertEqual(result['source_capture_id'], 'capture-test')
            self.assertEqual((result['transform']['resample_up'], result['transform']['resample_down']), (25, 192))
            self.assertEqual(result['transform']['frequency_shift_hz'], -2_000_000)
            self.assertFalse(result['raw_iq_modified'])
            self.assertTrue(result['input_is_derived'])
            self.assertIsNone(result['distance_m'])
            self.assertIsNone(result['human_probability'])
            self.assertEqual(result['bluetooth_connection_state'], 'UNKNOWN')
            self.assertFalse(any('USRP' in line for line in result['limits']))

    def test_integrity_quality_and_coverage_gates_run_before_decoder(self):
        with tempfile.TemporaryDirectory() as root:
            original, path = fixture(root)
            decoder = mock.Mock()
            updates = [({'iq_sha256': '0' * 64}, None),
                       ({'sample_count': 2}, None),
                       ({'quality': {'clipping_detected': True}}, None),
                       ({}, {'gain_mode': 'slow_attack'}),
                       ({}, {'gain_db': float('nan')}),
                       ({}, {'frequency_hz': 2_437_000_000}),
                       ({}, {'sample_rate_sps': 30_720_001}),
                       ({'captured_utc': '2026-12-08T12:00:00'}, None)]
            for fields, settings in updates:
                capture = copy.deepcopy(original)
                capture.update(fields)
                capture['settings'].update(settings or {})
                with self.subTest(fields=fields, settings=settings), self.assertRaises(ValueError):
                    pluto_ble.decode_capture(capture, root, decode_fn=decoder)
            decoder.assert_not_called()

    def test_path_escape_and_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            capture, path = fixture(root)
            link = path.parent / 'linked.npy'
            link.symlink_to(path)
            for supplied in ('../outside/iq.npy', str(link)):
                candidate = copy.deepcopy(capture)
                candidate['iq_path'] = supplied
                with self.subTest(path=supplied), self.assertRaises(ValueError):
                    pluto_ble.decode_capture(candidate, root, decode_fn=mock.Mock())

    def test_corrupt_iq_bytes_never_reach_decoder(self):
        with tempfile.TemporaryDirectory() as root:
            capture, path = fixture(root)
            values = np.load(path, allow_pickle=False)
            values[40000] = np.nan
            np.save(path, values, allow_pickle=False)
            capture['iq_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
            decoder = mock.Mock()
            with self.assertRaisesRegex(ValueError, 'Finite'):
                pluto_ble.decode_capture(capture, root, decode_fn=decoder)
            decoder.assert_not_called()


class PlutoBLEWorker(unittest.TestCase):
    def test_get_is_read_only_busy_gate_and_fresh_current_result(self):
        entered, release = threading.Event(), threading.Event()
        def decoder(*args, **kwargs):
            entered.set()
            release.wait(2)
            return decoded()
        with tempfile.TemporaryDirectory() as root:
            capture, _ = fixture(root)
            worker = pluto_ble.PlutoBLE(root, decode_fn=decoder, doctor_fn=lambda: {'available': True})
            self.assertIsNone(worker.snapshot()['result'])
            self.assertFalse(entered.is_set())
            self.assertTrue(worker.schedule(capture))
            self.assertTrue(entered.wait(2))
            self.assertFalse(worker.schedule(capture))
            self.assertTrue(worker.snapshot()['busy'])
            self.assertIsNone(worker.snapshot()['result'])
            release.set()
            state = wait(worker)
            self.assertEqual(state['status'], 'READY')
            self.assertFalse(state['stale'])
            self.assertEqual(state['result']['advertising_packets'], 2)
            self.assertFalse(worker.schedule(capture))  # Minimum five-second cadence.
            worker.stop()
            self.assertIsNone(worker.snapshot()['result'])
            self.assertIsNotNone(worker.snapshot()['last_result'])

    def test_pinned_descriptor_survives_original_generation_retention(self):
        released = threading.Event()
        def doctor():
            released.wait(2)
            return {'available': True}
        with tempfile.TemporaryDirectory() as root:
            capture, path = fixture(root)
            decoder = mock.Mock(return_value=decoded())
            worker = pluto_ble.PlutoBLE(root, decode_fn=decoder, doctor_fn=doctor)
            self.assertTrue(worker.schedule(capture))
            path.unlink()
            released.set()
            self.assertEqual(wait(worker)['status'], 'READY')
            decoder.assert_called_once()

    def test_missing_dependency_is_soft_and_never_invokes_decoder(self):
        with tempfile.TemporaryDirectory() as root:
            capture, _ = fixture(root)
            decoder = mock.Mock()
            worker = pluto_ble.PlutoBLE(root, decode_fn=decoder,
                                       doctor_fn=lambda: {'available': False, 'error': 'Not installed'})
            self.assertTrue(worker.schedule(capture))
            state = wait(worker)
            self.assertEqual(state['status'], 'UNAVAILABLE')
            self.assertFalse(state['available'])
            self.assertTrue(state['stale'])
            self.assertIsNone(state['result'])
            decoder.assert_not_called()

    def test_failure_retains_history_but_hides_current_result(self):
        with tempfile.TemporaryDirectory() as root:
            capture, _ = fixture(root)
            clock = [0]
            decoder = mock.Mock(side_effect=[decoded(), RuntimeError('Decode failed')])
            worker = pluto_ble.PlutoBLE(root, decode_fn=decoder, doctor_fn=lambda: {'available': True},
                                       clock=lambda: clock[0])
            self.assertTrue(worker.schedule(capture))
            self.assertIsNotNone(wait(worker)['result'])
            clock[0] = 6
            self.assertTrue(worker.schedule(capture))
            state = wait(worker)
            self.assertEqual(state['status'], 'ERROR')
            self.assertEqual(state['last_error'], 'Decode failed')
            self.assertIsNotNone(state['last_result'])
            self.assertIsNone(state['result'])

    def test_stale_live_source_is_rejected_without_decoder(self):
        with tempfile.TemporaryDirectory() as root:
            capture, _ = fixture(root)
            capture['captured_utc'] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            decoder = mock.Mock()
            worker = pluto_ble.PlutoBLE(root, decode_fn=decoder)
            self.assertFalse(worker.schedule(capture))
            self.assertEqual(worker.snapshot()['status'], 'ERROR')
            decoder.assert_not_called()

    def test_output_becomes_stale_by_source_capture_time(self):
        with tempfile.TemporaryDirectory() as root:
            capture, _ = fixture(root)
            worker = pluto_ble.PlutoBLE(root, decode_fn=mock.Mock(return_value=decoded()),
                                       doctor_fn=lambda: {'available': True})
            self.assertTrue(worker.schedule(capture))
            wait(worker)
            with worker.lock:
                worker._state['last_result']['source_capture_utc'] = (
                    datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            state = worker.snapshot()
            self.assertEqual(state['status'], 'STALE')
            self.assertIsNone(state['result'])


if __name__ == '__main__':
    unittest.main()
