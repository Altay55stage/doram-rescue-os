"""Pluto analysis/lifecycle tests: generated I/Q and injected workers only.

No test imports GNU Radio, discovers USB devices, or opens hardware.
"""
import copy
import fcntl
import hashlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'packages/shared'), str(ROOT / 'services/sdr-engine')]
import pluto_observer
from pluto_observer import PlutoObserver, summarize


RATE = 30_720_000
CENTER = 2_400_000_000
SIZE = 65_536


def metadata(size=SIZE, timestamp=None):
    # Provenance value is a fixture exercising the production input contract;
    # these generated samples are never written to project measurement data.
    return {'mode': 'real_rx', 'sample_count': size,
            'started_utc': timestamp or datetime.now(timezone.utc).isoformat(),
            'device_readback': {'sample_rate_sps': str(RATE),
                                'frequency_hz': str(CENTER),
                                'rf_bandwidth_hz': '18000000',
                                'gain': '20.000000 dB', 'gain_mode': 'manual'}}


def generated_iq(offset_hz=2_000_000, dc=0):
    rng = np.random.default_rng(1804)
    time_axis = np.arange(SIZE) / RATE
    noise = .001 * (rng.normal(size=SIZE) + 1j * rng.normal(size=SIZE))
    return (dc + noise + .03 * np.exp(2j * np.pi * offset_hz * time_axis)).astype(np.complex64)


def await_state(observer, condition, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = observer.snapshot()
        if condition(value):
            return value
        time.sleep(.005)
    raise AssertionError('Expected observer state not reached: ' + repr(observer.snapshot()))


class PlutoAnalysis(unittest.TestCase):
    def test_device_readback_drives_axes_and_measurement_units(self):
        record = metadata()
        before = copy.deepcopy(record)
        result = summarize(generated_iq(), record)
        self.assertEqual(record, before)
        self.assertEqual(result['sample_count'], SIZE)
        self.assertAlmostEqual(result['nominal_duration_s'], SIZE / RATE)
        self.assertEqual(result['settings']['frequency_hz'], CENTER)
        self.assertEqual(result['settings']['sample_rate_sps'], RATE)
        self.assertEqual(result['settings']['gain_mode'], 'manual')
        self.assertEqual(result['settings']['gain_db'], 20)
        axis = result['spectrum']['frequency_hz']
        self.assertEqual(len(axis), 512)
        self.assertTrue(all(left < right for left, right in zip(axis, axis[1:])))
        self.assertGreaterEqual(axis[0], CENTER - RATE / 2)
        self.assertLess(axis[-1], CENTER + RATE / 2)
        self.assertAlmostEqual(max(result['spectrum']['power_relative_db']), 0)
        self.assertEqual(result['spectrum']['unit'], 'RELATIVE_PEAK_NORMALIZED_DB')
        self.assertIsNone(result['quality']['overflow_events'])
        self.assertFalse(result['quality']['continuity_verified'])
        self.assertFalse(result['detector']['pfa_validated'])

    def test_readback_drift_and_incomplete_delivery_are_rejected(self):
        record = metadata()
        record['settings_check'] = {'stable': False, 'status': 'DRIFT'}
        with self.assertRaisesRegex(ValueError, 'settings changed'):
            summarize(generated_iq(), record)
        record = metadata()
        record['delivery_quality'] = {'delivered_count_matches': False}
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            summarize(generated_iq(), record)
        record['delivery_quality'] = {'delivered_count_matches': True,
                                      'overflow_events': None, 'continuity_verified': False}
        record['settings_check'] = {'stable': True, 'status': 'MATCHED_ENDPOINTS'}
        quality = summarize(generated_iq(), record)['quality']
        self.assertEqual(quality['parameter_stability'], 'MATCHED_ENDPOINTS')
        self.assertIsNone(quality['overflow_events'])
        self.assertFalse(quality['continuity_verified'])

    def test_narrowband_candidate_is_not_a_protocol_or_person(self):
        result = summarize(generated_iq(), metadata())
        strongest = result['candidates'][0]
        self.assertAlmostEqual(strongest['center_hz'], CENTER + 2_000_000,
                               delta=RATE / 2048)
        self.assertGreater(strongest['above_floor_db'], 20)
        self.assertTrue(strongest['cfar_supported'])
        self.assertEqual(strongest['protocol'], 'UNKNOWN')
        self.assertNotIn('distance_m', strongest)
        self.assertNotIn('human_probability', strongest)

    def test_four_msps_cfar_window_keeps_eligible_bins_and_detects_off_dc_tone(self):
        rate = 4_000_000
        record = metadata()
        record['device_readback'].update(sample_rate_sps=str(rate), rf_bandwidth_hz='3000000')
        rng = np.random.default_rng(591)
        times = np.arange(SIZE) / rate
        noise = .001 * (rng.normal(size=SIZE) + 1j * rng.normal(size=SIZE))
        for offset in (100_000, 200_000):
            with self.subTest(offset_hz=offset):
                iq = (noise + .03 * np.exp(2j * np.pi * offset * times)).astype(np.complex64)
                result = summarize(iq, record)
                self.assertEqual(result['detector']['status'], 'ADAPTED_WINDOW_TO_SPAN')
                self.assertGreater(result['detector']['eligible_bins'], 0)
                self.assertLess(result['detector']['guard_half_width_hz'], 1e6)
                strongest = result['candidates'][0]
                self.assertAlmostEqual(strongest['center_hz'], CENTER + offset,
                                       delta=rate / 2048)
                self.assertIs(strongest['cfar_supported'], True)
                self.assertGreater(result['detector']['cfar_bins'], 0)

    def test_rf_band_narrower_than_fft_resolution_is_refused(self):
        record = metadata()
        record['device_readback']['rf_bandwidth_hz'] = '1000'
        with self.assertRaisesRegex(ValueError, 'narrower than FFT resolution'):
            summarize(generated_iq(), record)

    def test_clipping_invalidates_every_bandwidth(self):
        iq = generated_iq()
        iq[32768:34000] = 1.0 + 1.0j
        result = summarize(iq, metadata())
        self.assertTrue(result['quality']['clipping_detected'])
        self.assertGreater(result['quality']['near_scale_limit_fraction'], .001)
        self.assertTrue(result['candidates'])
        self.assertFalse(any(row['bandwidth_valid'] for row in result['candidates']))

    def test_near_dc_is_excluded_from_candidates(self):
        result = summarize(generated_iq(offset_hz=0, dc=.1), metadata())
        exclusion = 2 * RATE / 2048
        self.assertTrue(all(abs(row['center_hz'] - CENTER) > exclusion
                            for row in result['candidates']))

    def test_candidates_and_preview_stay_bounded(self):
        rng = np.random.default_rng(42)
        times = np.arange(SIZE) / RATE
        iq = .0001 * (rng.normal(size=SIZE) + 1j * rng.normal(size=SIZE))
        for offset in np.linspace(-7_500_000, 7_500_000, 22):
            iq += .005 * np.exp(2j * np.pi * offset * times)
        result = summarize(iq, metadata())
        self.assertEqual(len(result['candidates']), 12)
        self.assertEqual(len(result['spectrum']['frequency_hz']), 512)
        self.assertLess(len(json.dumps(result)), 40_000)

    def test_rejects_nonfinite_zero_wrong_length_and_fake_provenance(self):
        good = generated_iq()
        nonfinite = good.copy()
        nonfinite[-1] = np.nan + 1j
        wrong_count = metadata(SIZE + 1)
        simulated = metadata()
        simulated['mode'] = 'SIMULATED'
        for samples, record in ((nonfinite, metadata()),
                                (np.zeros(SIZE, np.complex64), metadata()),
                                (good, wrong_count), (good, simulated),
                                (good.real, metadata()), (good[:500], metadata(500))):
            with self.subTest(record=record['mode'], count=len(samples)):
                with self.assertRaises(ValueError):
                    summarize(samples, record)

    def test_rejects_invalid_readback_and_naive_time(self):
        good = generated_iq()
        for key, value in (('sample_rate_sps', 'nan'), ('frequency_hz', '-1'),
                           ('rf_bandwidth_hz', '0')):
            record = metadata()
            record['device_readback'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                summarize(good, record)
        with self.assertRaisesRegex(ValueError, 'timezone'):
            summarize(good, metadata(timestamp='2026-12-08T10:00:00'))


class PlutoLifecycle(unittest.TestCase):
    def setUp(self):
        # Injected workers must not share the real observer's acquisition lock.
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)

    def test_faster_defaults_keep_capture_bounded_and_do_not_claim_continuity(self):
        state = PlutoObserver(self.root).snapshot()
        self.assertEqual(state['interval_s'], 1)
        self.assertEqual(state['acquisition']['requested_samples'], 3_932_160)
        self.assertEqual(state['acquisition']['idle_between_captures_s'], 1)
        self.assertFalse(state['acquisition']['continuous'])
        self.assertIsNone(state['acquisition']['verified_rf_coverage_fraction'])
        self.assertIsNone(state['acquisition']['completion_interval_s'])
        self.assertIsNone(state['acquisition']['nominal_sample_fraction_of_completion_interval'])

    def test_cycle_timing_is_measured_but_not_promoted_to_rf_coverage(self):
        latest = summarize(generated_iq(), metadata())
        observer = PlutoObserver(self.root, capture=lambda: latest)
        observer.start()
        try:
            state = await_state(observer, lambda row: row['completed_captures'] >= 2)
            timing = state['acquisition']
            self.assertGreaterEqual(timing['completion_interval_s'], 1)
            self.assertGreaterEqual(timing['capture_and_analysis_wall_s'], 0)
            self.assertAlmostEqual(timing['nominal_sample_fraction_of_completion_interval'],
                                   latest['nominal_duration_s'] / timing['completion_interval_s'])
            self.assertIsNone(timing['verified_rf_coverage_fraction'])
            self.assertGreater(timing['nominal_unobserved_wall_s'], 0)
            self.assertGreaterEqual(timing['counted_delivered_samples'], 2 * SIZE)
            self.assertGreater(timing['total_nominal_sample_time_s'], 0)
            self.assertEqual(state['consecutive_errors'], 0)
            self.assertFalse(timing['continuous'])
        finally:
            observer.stop()

    def test_error_uses_interruptible_backoff_not_healthy_one_second_cadence(self):
        observer = PlutoObserver(self.root, capture=mock.Mock(side_effect=RuntimeError('USB absent')))
        waits = []
        def finish_after_wait(delay):
            waits.append(delay)
            observer._stop.set()
        with mock.patch.object(observer._stop, 'wait', side_effect=finish_after_wait):
            observer._run()
        self.assertEqual(waits, [5])
        self.assertEqual(observer.snapshot()['completed_captures'], 0)
        self.assertEqual(observer.snapshot()['failed_captures'], 1)
        self.assertEqual(observer.snapshot()['consecutive_errors'], 1)
        self.assertEqual(observer.snapshot()['retry_after_s'], 5)

    def test_repeated_error_backoff_is_bounded_and_success_resets_it(self):
        latest = summarize(generated_iq(), metadata())
        capture = mock.Mock(side_effect=[RuntimeError('USB absent')] * 4 + [latest])
        observer = PlutoObserver(self.root, capture=capture, max_consecutive_errors=5)
        waits = []
        def finish_after_fifth_wait(delay):
            waits.append(delay)
            if len(waits) == 5:
                observer._stop.set()
        with mock.patch.object(observer._stop, 'wait', side_effect=finish_after_fifth_wait):
            observer._run()
        self.assertEqual(waits, [5, 10, 20, 30, 1])
        state = observer.snapshot()
        self.assertEqual(state['failed_captures'], 4)
        self.assertEqual(state['completed_captures'], 1)
        self.assertEqual(state['consecutive_errors'], 0)
        self.assertIsNone(state['retry_after_s'])
        self.assertIsNotNone(state['last_failure_utc'])

    def test_default_budget_stops_after_three_failures_without_another_wait(self):
        capture = mock.Mock(side_effect=RuntimeError('USB absent'))
        observer = PlutoObserver(self.root, capture=capture)
        with mock.patch.object(observer._stop, 'wait', return_value=False) as wait:
            observer._run()
        state = observer.snapshot()
        self.assertEqual(capture.call_count, 3)
        self.assertEqual([call.args[0] for call in wait.call_args_list], [5, 10])
        self.assertEqual(state['status'], 'ERROR')
        self.assertFalse(state['running'])
        self.assertTrue(state['retry_exhausted'])
        self.assertTrue(state['stale'])
        self.assertIsNone(state['retry_after_s'])
        self.assertEqual(state['last_error'], 'USB absent')

    def test_manual_restart_resets_budget_and_retains_history(self):
        latest = summarize(generated_iq(), metadata())
        capture = mock.Mock(side_effect=RuntimeError('USB absent'))
        observer = PlutoObserver(self.root, capture=capture, max_consecutive_errors=1)
        observer.start()
        observer._thread.join(timeout=3)
        self.assertTrue(observer.snapshot()['retry_exhausted'])
        capture.side_effect = None
        capture.return_value = latest
        self.assertTrue(observer.start())
        try:
            state = await_state(observer, lambda row: row['completed_captures'] == 1)
            self.assertFalse(state['retry_exhausted'])
            self.assertEqual(state['consecutive_errors'], 0)
            self.assertEqual(state['failed_captures'], 1)
            self.assertIsNotNone(state['last_failure_utc'])
        finally:
            observer.stop()

    def test_retry_budget_rejects_unbounded_or_noninteger_values(self):
        for value in (0, 11, -1, True, 2.5, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                PlutoObserver(self.root, max_consecutive_errors=value)

    def test_snapshots_never_start_capture_and_are_independent_copies(self):
        capture = mock.Mock()
        observer = PlutoObserver(self.root, capture=capture)
        for _ in range(3):
            result = observer.snapshot()
            self.assertEqual(result['status'], 'STOPPED')
            self.assertTrue(result['stale'])
            self.assertIsNone(result['latest'])
            self.assertIsNone(result['age_s'])
            self.assertFalse(result['transmission_enabled'])
            self.assertIsNone(result['distance_m'])
            self.assertIsNone(result['human_probability'])
        result['receiver']['model'] = 'modified by a consumer'
        self.assertEqual(observer.snapshot()['receiver']['model'], 'PLUTO')
        capture.assert_not_called()

    def test_failure_retains_last_capture_but_marks_it_stale(self):
        latest = summarize(generated_iq(), metadata())
        capture = mock.Mock(side_effect=[latest, RuntimeError('USB unavailable')])
        observer = PlutoObserver(self.root, capture=capture, interval_s=1)
        self.assertTrue(observer.start())
        try:
            self.assertFalse(observer.start())
            measured = await_state(observer, lambda row: row['completed_captures'] == 1)
            self.assertFalse(measured['stale'])
            failed = await_state(observer, lambda row: row['status'] == 'ERROR')
            self.assertEqual(failed['last_error'], 'USB unavailable')
            self.assertEqual(failed['latest'], latest)
            self.assertEqual(failed['completed_captures'], 1)
            self.assertTrue(failed['stale'])
        finally:
            observer.stop()
        stopped = observer.snapshot()
        self.assertFalse(stopped['running'])
        self.assertEqual(stopped['status'], 'STOPPED')
        self.assertTrue(stopped['stale'])

    def test_old_capture_age_is_not_reset_by_publication(self):
        old = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        latest = summarize(generated_iq(), metadata(timestamp=old))
        observer = PlutoObserver(self.root, capture=lambda: latest)
        observer.start()
        try:
            state = await_state(observer, lambda row: row['completed_captures'] == 1)
            self.assertGreaterEqual(state['age_s'], 120)
            self.assertTrue(state['stale'])
        finally:
            observer.stop()

    def test_shared_radio_owner_prevents_capture_and_stop_is_responsive(self):
        lock = threading.Lock()
        capture = mock.Mock()
        with lock:
            observer = PlutoObserver(self.root, radio_lock=lock, capture=capture)
            observer.start()
            started = time.monotonic()
            observer.stop()
            self.assertLess(time.monotonic() - started, .8)
        capture.assert_not_called()
        self.assertEqual(observer.snapshot()['status'], 'STOPPED')

    def test_external_acquisition_lock_skips_capture_without_using_retry_budget(self):
        latest = summarize(generated_iq(), metadata())
        capture = mock.Mock(return_value=latest)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / 'data/pluto/acquisition.lock'
            path.parent.mkdir(parents=True)
            with path.open('a+b') as external:
                fcntl.flock(external.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                observer = PlutoObserver(root, capture=capture)
                waits = []
                def release_then_finish(delay):
                    waits.append(delay)
                    if len(waits) == 1:
                        capture.assert_not_called()
                        state = observer.snapshot()
                        self.assertTrue(state['acquisition_lock_busy'])
                        self.assertEqual(state['failed_captures'], 0)
                        self.assertEqual(state['consecutive_errors'], 0)
                        fcntl.flock(external.fileno(), fcntl.LOCK_UN)
                    else:
                        observer._stop.set()
                with mock.patch.object(observer._stop, 'wait', side_effect=release_then_finish):
                    observer._run()
            self.assertEqual(waits, [1, 1])
            capture.assert_called_once()
            self.assertEqual(observer.snapshot()['completed_captures'], 1)
            self.assertFalse(observer.snapshot()['acquisition_lock_busy'])
            with path.open('a+b') as available:
                # The observer also releases its file lock on normal shutdown.
                fcntl.flock(available.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_cancelled_subprocess_is_killed_and_scratch_removed(self):
        process = mock.Mock()
        process.poll.return_value = None
        process.communicate.return_value = ('', '')
        with tempfile.TemporaryDirectory() as temporary:
            observer = PlutoObserver(Path(temporary))
            observer._stop.set()
            with mock.patch.object(pluto_observer.subprocess, 'Popen', return_value=process):
                with self.assertRaisesRegex(RuntimeError, 'annulée'):
                    observer._capture_process()
            process.kill.assert_called_once()
            process.communicate.assert_called_once_with(timeout=3)
            self.assertEqual(list((Path(temporary) / 'data/pluto').iterdir()), [])

    def test_timed_out_subprocess_is_killed_and_never_promoted_to_measurement(self):
        process = mock.Mock()
        process.poll.return_value = None
        process.communicate.return_value = ('', '')
        with tempfile.TemporaryDirectory() as temporary:
            observer = PlutoObserver(Path(temporary), timeout_s=1)
            with mock.patch.object(pluto_observer.subprocess, 'Popen', return_value=process), \
                 mock.patch.object(pluto_observer.time, 'monotonic', side_effect=[0, 2]):
                with self.assertRaisesRegex(TimeoutError, 'délai'):
                    observer._capture_process()
            process.kill.assert_called_once()
            self.assertIsNone(observer.snapshot()['latest'])
            self.assertEqual(list((Path(temporary) / 'data/pluto').iterdir()), [])

    def test_successful_publication_has_consistent_immutable_paths_and_sha256(self):
        iq = generated_iq()
        record = metadata()
        def fake_process(command, **kwargs):
            self.assertEqual(command[command.index('--samples') + 1], '3932160')
            self.assertNotIn('--manual-gain', command)
            self.assertNotIn('--configure', command)
            self.assertNotIn('--rate', command)
            self.assertNotIn('--frequency', command)
            output = Path(command[command.index('--output') + 1])
            np.save(output / 'iq.npy', iq, allow_pickle=False)
            (output / 'capture.json').write_text(json.dumps(record))
            process = mock.Mock()
            process.returncode = 0
            process.poll.return_value = 0
            process.communicate.return_value = ('', '')
            return process
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            observer = PlutoObserver(root)
            with mock.patch.object(pluto_observer.subprocess, 'Popen', side_effect=fake_process):
                first = observer._capture_process()
                first_iq = (root / first['iq_path']).read_bytes()
                first_metadata = (root / first['capture_path']).read_bytes()
                second = observer._capture_process()
            self.assertNotEqual(first['capture_id'], second['capture_id'])
            self.assertNotEqual(first['capture_path'], second['capture_path'])
            self.assertEqual((root / first['iq_path']).read_bytes(), first_iq)
            self.assertEqual((root / first['capture_path']).read_bytes(), first_metadata)
            for result in (first, second):
                path = root / result['iq_path']
                expected_hash = hashlib.sha256(path.read_bytes()).hexdigest()
                saved_metadata = json.loads((root / result['capture_path']).read_text())
                saved_analysis = json.loads((path.parent / 'analysis.json').read_text())
                self.assertEqual(result['iq_sha256'], expected_hash)
                self.assertEqual(saved_metadata['iq_sha256'], expected_hash)
                self.assertEqual(saved_analysis['iq_sha256'], expected_hash)
                self.assertEqual(saved_analysis['capture_id'], result['capture_id'])
                self.assertEqual(json.loads((path.parent / '.doram-owned.json').read_text()),
                                 {'kind': 'PLUTO_LIVE_SNAPSHOT'})
                self.assertEqual(path.parent.name, result['capture_id'])
            self.assertEqual(list((root / 'data/pluto').glob('snapshot-*')), [])

    def test_retention_prunes_only_old_owned_generations(self):
        iq = generated_iq()
        record = metadata()
        def fake_process(command, **kwargs):
            output = Path(command[command.index('--output') + 1])
            np.save(output / 'iq.npy', iq, allow_pickle=False)
            (output / 'capture.json').write_text(json.dumps(record))
            process = mock.Mock()
            process.returncode = 0
            process.poll.return_value = 0
            process.communicate.return_value = ('', '')
            return process
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / 'data/pluto'
            folder.mkdir(parents=True)
            unowned = folder / 'capture-historical'
            unowned.mkdir()
            (unowned / 'iq.npy').write_bytes(b'historical original')
            wrong_marker = folder / 'capture-other-kind'
            wrong_marker.mkdir()
            (wrong_marker / '.doram-owned.json').write_text('{"kind":"OTHER"}')
            malformed = folder / 'capture-malformed'
            malformed.mkdir()
            (malformed / '.doram-owned.json').write_text('not JSON')
            external = root / 'external-archive'
            external.mkdir()
            (external / '.doram-owned.json').write_text('{"kind":"PLUTO_LIVE_SNAPSHOT"}')
            (external / 'original.bin').write_bytes(b'do not delete symlink target')
            link = folder / 'capture-linked'
            link.symlink_to(external, target_is_directory=True)
            observer = PlutoObserver(root)
            with mock.patch.object(pluto_observer.subprocess, 'Popen', side_effect=fake_process):
                results = [observer._capture_process() for _ in range(4)]
            self.assertFalse((folder / results[0]['capture_id']).exists())
            self.assertTrue(all((folder / result['capture_id']).is_dir() for result in results[1:]))
            self.assertEqual((unowned / 'iq.npy').read_bytes(), b'historical original')
            self.assertTrue(wrong_marker.is_dir())
            self.assertTrue(malformed.is_dir())
            self.assertTrue(link.is_symlink())
            self.assertEqual((external / 'original.bin').read_bytes(), b'do not delete symlink target')
            self.assertEqual(list(folder.glob('snapshot-*')), [])

    def test_rejects_unbounded_worker_configuration(self):
        for params in ({'interval_s': 0}, {'interval_s': 121},
                       {'timeout_s': 0}, {'timeout_s': 31},
                       {'samples': 65535}, {'samples': 4_000_001},
                       {'samples': True}, {'samples': 1048576.0}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                PlutoObserver(self.root, **params)


if __name__ == '__main__':
    unittest.main()
