import json
import math
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services' / 'sdr-engine'))
from live_monitor import CHANNELS, LiveMonitor, MAX_PLOT_BINS


def fake_record(config):
    center = config['frequency_hz']
    axis = [center + (index-512)*1000 for index in range(1024)]
    powers = [-90.] * 1024
    powers[650] = -50.
    return {'mode': 'REAL', 'status': 'COMPLETE', 'samples': 250000,
            'created_utc': '2026-11-05T00:00:00+00:00',
            'ended_utc': '2026-11-05T00:00:00.250000+00:00',
            'config': config, 'actual_hardware': config,
            'quality': {'rms': .01, 'lo_locked': True, 'overflow_events': 0},
            'analysis': {'frequency_hz': axis, 'power_db': powers, 'noise_db': -90.}}


class LiveMonitorTests(unittest.TestCase):
    def test_real_slices_bounded_and_archives_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            archive = root / 'data' / 'runs' / 'old' / 'capture.iq.complex64'
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b'historical original')
            captures = []
            enough = threading.Event()
            def capture(config, folder, stop):
                self.assertEqual(config['mode'], 'REAL')
                self.assertEqual(config['duration_s'], .25)
                self.assertEqual(config['sample_rate_sps'], 1e6)
                self.assertTrue(folder.is_relative_to(root / 'data' / 'live-buffer'))
                (folder / 'capture.iq.complex64').write_bytes(b'scratch raw')
                captures.append(config['frequency_hz'])
                return fake_record(config)
            def callback(snapshot):
                if snapshot['completed_slices'] >= 12:
                    enough.set()
            monitor = LiveMonitor(root, callback, capture_func=capture, interval_s=0)
            self.assertTrue(monitor.start())
            self.assertFalse(monitor.start())
            self.assertTrue(enough.wait(3))
            self.assertTrue(monitor.stop())
            snapshot = monitor.snapshot()
            self.assertEqual(len(snapshot['channels']), len(CHANNELS))
            self.assertFalse(snapshot['persistent_iq_recording'])
            self.assertEqual(snapshot['status'], 'STOPPED')
            self.assertGreaterEqual(snapshot['completed_slices'], 12)
            self.assertEqual(captures[:6], [center for center, _ in CHANNELS])
            self.assertEqual(archive.read_bytes(), b'historical original')
            self.assertEqual(list((root / 'data' / 'live-buffer').iterdir()), [])
            self.assertLess(len(json.dumps(snapshot)), 100000)
            self.assertEqual(json.loads((root / 'data' / 'live_status.json').read_text())['status'], 'STOPPED')
            for channel in snapshot['channels']:
                self.assertEqual(channel['status'], 'MEASURED_RF_ENERGY')
                self.assertEqual(channel['mode'], 'REAL')
                self.assertEqual(channel['power_dbfs_rms'], -40.)
                self.assertIsNone(channel['occupancy_fraction'])
                self.assertIsNone(channel['distance_m'])
                self.assertEqual(channel['source_created_utc'], '2026-11-05T00:00:00+00:00')
                self.assertLessEqual(len(channel['frequency_axis_hz']), MAX_PLOT_BINS)
                self.assertEqual(len(channel['narrowband_candidates']), 1)
            snapshot['channels'].clear()
            self.assertEqual(len(monitor.snapshot()['channels']), 6)

    def test_busy_radio_lock_does_not_start_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            lock = threading.Lock()
            lock.acquire()
            called = threading.Event()
            paused = threading.Event()
            def capture(*args):
                called.set()
                raise AssertionError('radio owner must be respected')
            def callback(snapshot):
                if snapshot['status'] == 'PAUSED_FOR_RECORDING':
                    paused.set()
            monitor = LiveMonitor(Path(temporary), callback, radio_lock=lock, capture_func=capture)
            monitor.start()
            try:
                self.assertTrue(paused.wait(2))
                started = time.monotonic()
                self.assertTrue(monitor.stop())
                self.assertLess(time.monotonic()-started, 1)
                self.assertFalse(called.is_set())
            finally:
                lock.release()

    def test_capture_holds_shared_lock_but_callback_does_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            lock = threading.Lock()
            enough = threading.Event()
            def capture(config, folder, stop):
                self.assertFalse(lock.acquire(blocking=False))
                return fake_record(config)
            def callback(snapshot):
                self.assertTrue(lock.acquire(blocking=False))
                lock.release()
                if snapshot['completed_slices']:
                    enough.set()
            monitor = LiveMonitor(Path(temporary), callback, radio_lock=lock, capture_func=capture)
            monitor.start()
            self.assertTrue(enough.wait(2))
            self.assertTrue(monitor.stop())

    def test_hardware_failure_retries_without_fake_evidence_and_cleans_scratch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            failures = threading.Event()
            calls = []
            def capture(config, folder, stop):
                calls.append(config['mode'])
                (folder / 'partial.iq.complex64').write_bytes(b'partial')
                raise RuntimeError('USB unavailable')
            def callback(snapshot):
                if snapshot['error_count'] >= 2:
                    failures.set()
            monitor = LiveMonitor(root, callback, capture_func=capture,
                                  retry_initial_s=.01, retry_max_s=.02)
            monitor.start()
            self.assertTrue(failures.wait(2))
            self.assertTrue(monitor.stop())
            snapshot = monitor.snapshot()
            self.assertEqual(snapshot['channels'], [])
            self.assertEqual(snapshot['last_error'], 'USB unavailable')
            self.assertEqual(snapshot['completed_slices'], 0)
            self.assertTrue(all(mode == 'REAL' for mode in calls))
            self.assertEqual(list((root / 'data' / 'live-buffer').iterdir()), [])

    def test_simulated_result_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            failed = threading.Event()
            def capture(config, folder, stop):
                record = fake_record(config)
                record['mode'] = 'SIMULATED'
                return record
            def callback(snapshot):
                if snapshot['error_count']:
                    failed.set()
            monitor = LiveMonitor(Path(temporary), callback, capture_func=capture)
            monitor.start()
            self.assertTrue(failed.wait(2))
            self.assertTrue(monitor.stop())
            self.assertEqual(monitor.snapshot()['channels'], [])
            self.assertIn('refuses non-REAL', monitor.snapshot()['last_error'])

    def test_retry_delay_is_bounded(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ValueError):
                LiveMonitor(Path(temporary), retry_max_s=31)


if __name__ == '__main__':
    unittest.main()
