"""Contract tests for the sequential UHD scheduler and scoped BLE diagnostic."""
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_b200mini_integration import server  # Initializes repository import paths.
from b200mini_observation import ARCHIVE_LIMIT_ENV, MINIMUM_FREE_BYTES, B200miniObservation
from controlled_b200mini import classify_usb, mac_usb_devices
import protocol_sensors


class Worker:
    running = False

    def __init__(self):
        self.calls = []
        self.failure = None
        self.usb = 'PRESENT'
        self.instance = 'first'
        self.operation = {}
        self.latest = None

    def snapshot(self):
        return {'usb': {'status': self.usb, 'instance': self.instance}, 'last_operation': self.operation,
                'latest': self.latest, 'connected': self.usb == 'PRESENT'}

    def start(self, action, settings, *, on_window=None):
        self.calls.append((action, settings))
        number = len(self.calls)
        path = f'data/b200mini/controlled-{number}/capture.json'
        (self.root / path).parent.mkdir()
        self.operation = {'operation': action.upper(), 'status': 'COMPLETE', 'receipt_path': path}
        if action == 'observe' and self.failure:
            self.operation.update(status='FAILED', error=self.failure)
        elif action == 'observe':
            for index, frequency in enumerate([2_402_000_000, 2_426_000_000, 2_480_000_000]):
                stamp = datetime.now(timezone.utc).isoformat()
                self.latest = {**self.operation, 'captured_utc': stamp, 'ended_utc': stamp,
                               'settings': {'frequency_hz': frequency, 'sample_rate_sps': 1_000_000},
                               'nominal_duration_s': 0.065536, 'capture_path': path,
                               'channel': index + 37, 'iq_sha256': f'{number * 3 + index:064x}',
                               'batch_id': f'batch-{number}', 'timings_s': {}, 'device_first_sample_s': index / 10}
                on_window(self.latest)
            time.sleep(.015)

    def stop(self, wait=False):
        self.running = False


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.worker = Worker()
        self.worker.root = self.root
        self.proofs = []
        self.observed = threading.Event()

        def analyze(proof):
            self.proofs.append(proof)
            if len(self.proofs) == 3:
                self.observed.set()
            return {'protocol': 'UNKNOWN'}

        self.observer = B200miniObservation(self.root, lambda: self.worker, analyze, usb_poll_s=.01)
        self.addCleanup(self.observer.stop, True)

    def test_archive_quota_can_expand_without_changing_the_storage_reserve(self):
        with patch.dict(os.environ, {ARCHIVE_LIMIT_ENV: '22000'}):
            observer = B200miniObservation(self.root, lambda: self.worker, Mock())
            self.assertEqual(observer.snapshot()['archive_limit'], 22_000)
            self.assertEqual(observer.snapshot()['minimum_free_bytes'], MINIMUM_FREE_BYTES)
        for setting in ('not-an-integer', '0', '50001'):
            with self.subTest(setting=setting), patch.dict(os.environ, {ARCHIVE_LIMIT_ENV: setting}):
                with self.assertRaisesRegex(ValueError, ARCHIVE_LIMIT_ENV):
                    B200miniObservation(self.root, lambda: self.worker, Mock())

    def test_opt_in_persists_and_runs_ordered_real_windows_until_paused(self):
        self.observer.start()
        self.assertFalse(self.observer.running)
        self.assertEqual(self.worker.calls, [])
        self.observer.set_enabled(True)
        self.assertTrue(self.observed.wait(3))
        self.observer.stop(wait=True)
        self.assertFalse(self.observer.running)
        calls = self.worker.calls[:]
        self.assertEqual([item['settings']['frequency_hz'] for item in self.proofs[:3]],
                         [2_402_000_000, 2_426_000_000, 2_480_000_000])
        self.assertTrue(all(p['settings']['sample_rate_sps'] == 1_000_000 for p in self.proofs))
        self.assertEqual(calls[0], ('diagnose', None))
        self.assertFalse(self.observer.snapshot()['continuous'])
        self.assertEqual(self.observer.snapshot()['status'], 'PAUSED')
        self.assertTrue(B200miniObservation(self.root, lambda: self.worker, None).enabled)
        self.observer.set_enabled(False)
        self.assertFalse(B200miniObservation(self.root, lambda: self.worker, None).enabled)

    def test_capture_error_ends_scheduler_without_retry(self):
        self.worker.failure = 'overflow'
        self.observer.set_enabled(True)
        self.observer.thread.join(3)
        state = self.observer.snapshot()
        self.assertEqual(state['status'], 'ERROR')
        self.assertEqual(state['error'], 'overflow')
        self.assertFalse(state['running'])
        self.assertEqual(len(self.worker.calls), 2)
        self.assertEqual(self.proofs, [])

    def test_coverage_counts_silent_time_during_device_reopen(self):
        self.observer.thread = Mock()
        self.observer.started_monotonic = 100.0
        self.observer.session.update(window_count=10, sampled_duration_s=5,
                                     channel_sampled_s={'37': 3, '38': 2})
        with patch('b200mini_observation.time.monotonic', return_value=125.0):
            state = self.observer.snapshot()
        self.assertEqual(state['elapsed_s'], 25.0)
        self.assertEqual(state['duty_cycle'], .20)
        self.assertEqual(state['channel_coverage'], {'37': .12, '38': .08})
        self.assertEqual(state['window_count'], 10)

    def wait_for(self, condition):
        until = time.monotonic() + 2
        while not condition():
            self.assertLess(time.monotonic(), until, self.observer.snapshot())
            time.sleep(.005)

    def test_replug_recovers_with_one_new_diagnostic_and_keeps_counters(self):
        self.worker.usb = 'ABSENT'
        self.observer.set_enabled(True)
        self.wait_for(lambda: self.observer.snapshot()['status'] == 'WAITING_FOR_USB')
        self.assertEqual(self.worker.calls, [])
        self.worker.usb = 'PRESENT'
        self.wait_for(lambda: self.observer.snapshot()['window_count'] >= 1)
        self.worker.usb = 'ABSENT'
        self.wait_for(lambda: self.observer.snapshot()['status'] == 'WAITING_FOR_USB')
        count = self.observer.snapshot()['window_count']
        self.worker.instance = 'second'
        self.worker.usb = 'PRESENT'
        self.wait_for(lambda: self.observer.snapshot()['window_count'] > count)
        self.assertEqual(sum(action == 'diagnose' for action, _ in self.worker.calls), 2)

    def test_quick_replug_changes_instance_even_when_usb_stays_present(self):
        self.observer.set_enabled(True)
        self.wait_for(lambda: self.observer.snapshot()['window_count'] >= 1)
        self.worker.instance = 'newly-enumerated'
        self.wait_for(lambda: sum(action == 'diagnose' for action, _ in self.worker.calls) == 2)

    def test_pause_while_unplugged_blocks_recovery(self):
        self.worker.usb = 'ABSENT'
        self.observer.set_enabled(True)
        self.wait_for(lambda: self.observer.snapshot()['status'] == 'WAITING_FOR_USB')
        self.observer.stop(wait=True)
        self.worker.usb = 'PRESENT'
        self.assertFalse(self.observer.running)
        self.assertEqual(self.observer.snapshot()['status'], 'PAUSED')
        self.assertFalse(self.worker.calls)


class UsbIdentityTests(unittest.TestCase):
    def test_only_exact_serial_or_single_b200mini_bootloader_is_eligible(self):
        startup = (0x2500, 0x0021, '0000000004BE', 'WestBridge ', 'boot')
        other_fx3 = (0x04b4, 0x00f3, 'unknown', 'WestBridge ', 'other')
        other_usrp = (0x2500, 0x0021, '1234567', 'USRP B200mini', 'not-mine')
        target = (0x2500, 0x0021, '0000000', 'USRP B200mini', 'ready')
        self.assertEqual(classify_usb([other_fx3, other_usrp])['status'], 'ABSENT')
        self.assertEqual(classify_usb([startup, startup])['status'], 'ABSENT')
        self.assertEqual(classify_usb([startup, other_fx3])['status'], 'BOOTSTRAP')
        self.assertEqual(classify_usb([startup, target]), {'status': 'PRESENT', 'instance': 'ready'})

    def test_macos_usb_session_is_read_from_nested_device(self):
        device = {'idVendor': 0x2500, 'idProduct': 0x0021, 'USB Serial Number': '0000000',
                  'USB Product Name': 'USRP B200mini', 'sessionID': 12345}
        self.assertEqual(classify_usb(mac_usb_devices([{'IORegistryEntryChildren': [device]}])),
                         {'status': 'PRESENT', 'instance': '12345'})


class LabBleTests(unittest.TestCase):
    def test_disabled_without_two_configured_ids(self):
        with patch.dict(protocol_sensors.os.environ, {}, clear=True), patch.object(protocol_sensors, '_run') as worker:
            self.assertIsNone(protocol_sensors.lab_ble_scope())
            with self.assertRaises(ValueError):
                protocol_sensors.scan_lab_ble()
        worker.assert_not_called()

    def test_verified_scope_and_no_response_are_explicit(self):
        settings = {'DORAM_BLE_LAB_SERVICE': '579176a4-4226-47d3-aa2a-0bd56605bab9',
                    'DORAM_BLE_LAB_PERIPHERAL': '45ff7c54-4702-405a-99e9-e1e2bcdb17fb'}
        result = {'status': 'OBSERVED', 'sensors': {'ble': {'authorization': 'AUTHORIZED'}}, 'devices': []}
        with patch.dict(protocol_sensors.os.environ, settings), patch.object(protocol_sensors, '_run', return_value=result) as worker:
            report = protocol_sensors.scan_lab_ble()
        worker.assert_called_once_with(4, None, True, lab_scope=tuple(settings.values()))
        self.assertEqual(report['status'], 'NO_RESPONSE')
        self.assertEqual(report['observation_count'], 0)
