"""Receive-only integration boundaries exercised without opening UHD hardware."""
import importlib
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'apps/api')]
import server
import b200mini_backend as b200


CAPTURE = {
    'action': 'capture',
    'frequency_hz': 2_450_000_000,
    'gain_db': 25,
    'sample_rate_sps': 1_000_000,
}


class B200miniRoutes(unittest.TestCase):
    def setUp(self):
        self.handler = Mock()
        self.handler.respond.side_effect = lambda value, status=200: (status, value)
        self.controller = Mock()

    def post(self, payload):
        return server.Handler.post_route(self.handler, '/api/b200mini/controlled', payload)

    def test_native_only_cannot_diagnose_or_capture(self):
        with patch.object(server, 'NATIVE_ONLY', True), patch.object(server, 'ACTIVE_RECEIVER', 'b200mini'), \
             patch.object(server, 'controlled_b200mini', return_value=self.controller):
            for payload in ({'action': 'diagnose'}, CAPTURE):
                with self.assertRaises(BlockingIOError):
                    self.post(payload)
        self.controller.start.assert_not_called()

    def test_rx_route_rejects_unknown_fields(self):
        with patch.object(server, 'NATIVE_ONLY', False), patch.object(server, 'ACTIVE_RECEIVER', 'b200mini'), \
             patch.object(server, 'controlled_b200mini', return_value=self.controller):
            for payload in ({**CAPTURE, 'tx': True}, {**CAPTURE, 'antenna': 'TX/RX'},
                            {**CAPTURE, 'serial': 'other'}, {'action': 'transmit'}):
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    self.post(payload)
        self.controller.start.assert_not_called()

    def test_valid_capture_goes_to_controlled_receiver(self):
        self.controller.start.return_value = {'running': True}
        with patch.object(server, 'NATIVE_ONLY', False), patch.object(server, 'ACTIVE_RECEIVER', 'b200mini'), \
             patch.object(server, 'controlled_b200mini', return_value=self.controller):
            self.assertEqual(self.post(CAPTURE), (202, {'running': True}))
        self.controller.start.assert_called_once()

    def test_stop_routes_to_controller(self):
        self.controller.snapshot.return_value = {'running': False}
        with patch.object(server, 'NATIVE_ONLY', False), patch.object(server, 'ACTIVE_RECEIVER', 'b200mini'), \
             patch.object(server, 'controlled_b200mini', return_value=self.controller):
            self.assertEqual(self.post({'action': 'stop'}), (200, {'running': False}))
        self.controller.stop.assert_called_once()
        self.controller.start.assert_not_called()

    def test_b200mini_startup_only_starts_native_observations(self):
        thread = Mock()
        thread.is_alive.return_value = True
        legacy_monitor = Mock()
        with tempfile.TemporaryDirectory() as root, patch.object(server, 'ROOT', Path(root)), \
             patch.object(server, 'B200MINI_OBSERVATION', None), patch.object(server, 'NATIVE_ONLY', False), \
             patch.object(server, 'ACTIVE_RECEIVER', 'pluto'), patch.object(server, 'MONITOR_ENABLED', False), patch.object(server, 'SERVICES_STOP', threading.Event()), \
             patch.object(server, 'MONITOR', legacy_monitor), patch.object(server, 'PROTOCOL_THREAD', thread), \
             patch.object(server, '_resume_native_observations') as native, \
             patch.object(server, 'receiver_positioning') as positioning, \
             patch.object(server, 'controlled_b200mini', return_value=self.controller) as b200_control:
            server.start_background_services('b200mini')
            self.assertEqual(server.ACTIVE_RECEIVER, 'b200mini')
        native.assert_called_once()
        positioning.return_value.start.assert_called_once()
        legacy_monitor.start.assert_not_called()
        b200_control.assert_not_called()

    def test_select_receiver_refuses_to_interrupt_capture(self):
        watcher = SimpleNamespace(running=True)
        with patch.object(server, 'ACTIVE_RECEIVER', 'b200mini'), \
             patch.object(server, 'CONTROLLED_B200MINI', watcher), \
             patch.object(server, 'CONTROLLED_PLUTO', None):
            with self.assertRaises(BlockingIOError):
                server.Handler.post_route(self.handler, '/api/sdr/receiver', {'receiver': 'pluto'})
            self.assertEqual(server.ACTIVE_RECEIVER, 'b200mini')

    def test_select_b200mini_stops_pluto_observer_without_opening_uhd(self):
        pluto = Mock()
        with patch.object(server, 'ACTIVE_RECEIVER', 'pluto'), patch.object(server, 'PLUTO', pluto), \
             patch.object(server, 'CONTROLLED_B200MINI', None), patch.object(server, 'CONTROLLED_PLUTO', None), \
             patch.object(server, 'ACTIVE', None), patch.object(server, 'RADIO_LOCK', threading.Lock()), \
             patch.object(server, 'fail_pluto_collections') as fail_pluto, \
             patch.object(server, 'controlled_b200mini') as b200_control:
            response = server.Handler.post_route(self.handler, '/api/sdr/receiver', {'receiver': 'b200mini'})
            self.assertEqual(response, (200, {'active_receiver': 'b200mini'}))
        pluto.stop.assert_called_once_with(wait=True)
        fail_pluto.assert_called_once()
        b200_control.assert_not_called()


class B200miniControllerTests(unittest.TestCase):
    def test_diagnose_respects_shared_hardware_lock(self):
        controlled = importlib.import_module('controlled_b200mini')
        with tempfile.TemporaryDirectory() as root:
            lock = threading.Lock()
            with lock, patch.object(controlled.subprocess, 'Popen') as launch:
                controller = controlled.ControlledB200mini(Path(root), lock)
                with self.assertRaises(BlockingIOError):
                    controller.start('diagnose')
            launch.assert_not_called()
            with patch.object(controller, '_usb_inventory', return_value={'status': 'ABSENT'}):
                self.assertFalse(controller.snapshot()['running'])

    def test_disconnect_invalidates_previous_hardware_diagnostic(self):
        controlled = importlib.import_module('controlled_b200mini')
        with tempfile.TemporaryDirectory() as root:
            controller = controlled.ControlledB200mini(Path(root), threading.Lock())
            controller.verified = True
            with patch.object(controller, '_usb_inventory', side_effect=[
                    {'status': 'PRESENT'}, {'status': 'ABSENT'}, {'status': 'PRESENT'}]):
                self.assertTrue(controller.snapshot()['capture_ready'])
                self.assertEqual(controller.snapshot()['status'], 'DISCONNECTED')
                self.assertFalse(controller.snapshot()['capture_ready'])

    def test_archive_loads_completed_real_capture_only(self):
        controlled = importlib.import_module('controlled_b200mini')
        for provenance, status, expected in (('REAL', 'COMPLETE', True),
                                             ('SIMULATED', 'COMPLETE', False),
                                             ('REAL', 'CANCELLED', False)):
            with self.subTest(provenance=provenance, status=status), tempfile.TemporaryDirectory() as root:
                root = Path(root)
                folder = root / 'data/b200mini/controlled-fixture'
                folder.mkdir(parents=True)
                (folder / 'capture.json').write_text(json.dumps({'operation': 'CAPTURE', 'status': status}))
                (folder / 'analysis.json').write_text(json.dumps({'mode': provenance, 'serial': '0000000'}))
                np.save(folder / 'iq.npy', np.array([.01 + .01j], dtype=np.complex64), allow_pickle=False)
                controller = controlled.ControlledB200mini(root, threading.Lock())
                with patch.object(controller, '_usb_inventory', return_value={'status': 'PRESENT'}):
                    state = controller.snapshot()
                    self.assertEqual(state['latest'] is not None, expected)
                    self.assertFalse(state['capture_ready'])

    def test_cancel_reaps_worker_releases_radio_and_never_publishes_capture(self):
        controlled = importlib.import_module('controlled_b200mini')
        usb = {'status': 'PRESENT'}
        running = threading.Event()
        process = Mock()
        process.poll.side_effect = lambda: running.set()
        manager = unittest.mock.MagicMock()
        manager.__enter__.return_value = process
        radio = threading.Lock()
        with tempfile.TemporaryDirectory() as root:
            controller = controlled.ControlledB200mini(Path(root), radio)
            controller.verified = True
            with patch.object(controller, '_usb_inventory', return_value=usb), \
                 patch.object(controlled.subprocess, 'Popen', return_value=manager):
                controller.start('capture', {key: value for key, value in CAPTURE.items() if key != 'action'})
                try:
                    self.assertTrue(running.wait(2))
                    self.assertTrue(radio.locked())
                finally:
                    controller.stop(wait=True)
                state = controller.snapshot()
                self.assertEqual(state['last_operation']['status'], 'CANCELLED')
                self.assertIsNone(state['latest'])
                self.assertFalse(state['running'])
            self.assertFalse(radio.locked())
        process.send_signal.assert_called_once_with(controlled.signal.SIGINT)
        process.wait.assert_called_once()


class B200miniSpectralAnalysis(unittest.TestCase):
    def test_existing_receive_only_backend_remains_usable_with_injected_device(self):
        config = b200.RxConfig(count=4096)
        input_iq = np.full((1, config.count), .01 + .02j, dtype=np.complex64)
        device = Mock()
        device.recv_num_samps.return_value = input_iq
        result = b200.acquire(config, device=device)
        self.assertEqual(result.shape, (config.count,))
        self.assertEqual(result.dtype, np.complex64)
        self.assertFalse(np.shares_memory(result, input_iq))
        device.set_rx_antenna.assert_called_once_with('RX2', 0)
        device.recv_num_samps.assert_called_once_with(
            num_samps=config.count, freq=config.center_hz, rate=1_000_000.0, channels=[0], gain=config.gain_db)
        device.get_tx_stream.assert_not_called()

    def test_short_backend_capture_cannot_be_treated_as_complete(self):
        device = Mock()
        device.recv_num_samps.return_value = np.ones(4095, dtype=np.complex64)
        with self.assertRaises(RuntimeError):
            b200.acquire(b200.RxConfig(count=4096), device=device)

    def test_known_tone_peak_is_at_applied_center_plus_offset(self):
        center, rate, size, offset = 2_450_000_000, 1_000_000, 4096, 125_000
        iq = np.exp(2j * np.pi * np.arange(size * 2) * offset / rate).astype(np.complex64)
        result = b200.spectrum(iq, rate, center, nfft=size)
        peak = int(np.argmax(result['power_relative_db']))
        self.assertAlmostEqual(result['frequency_hz'][peak], center + offset, delta=rate / size)
        self.assertFalse(result['calibrated_dbm'])


class B200miniFiniteUHDTests(unittest.TestCase):
    def fake_binding(self):
        types = SimpleNamespace(
            DeviceAddr=lambda value: value,
            TuneRequest=lambda value: value,
            StreamMode=SimpleNamespace(num_done='num_done', stop_cont='stop_cont'),
            StreamCMD=lambda mode: SimpleNamespace(mode=mode),
            RXMetadata=lambda: SimpleNamespace(error_code='none', strerror=lambda: 'overflow'),
            RXMetadataErrorCode=SimpleNamespace(none='none'),
        )
        address = Mock()
        address.to_dict.return_value = {'serial': '0000000', 'product': 'B200mini'}
        device = Mock()
        device.get_rx_antennas.return_value = ['TX/RX', 'RX2']
        device.get_rx_freq.return_value = 2_449_999_998
        device.get_rx_rate.return_value = 1_000_000
        device.get_rx_gain.return_value = 24.5
        device.get_rx_bandwidth.return_value = 8_000_000
        device.get_rx_antenna.return_value = 'RX2'
        device.get_rx_sensor_names.return_value = []
        stream = device.get_rx_stream.return_value
        count = 0

        def recv(target, metadata, timeout):
            nonlocal count
            n = min(1024, target.shape[1])
            freq_offset = 517 * 1_000_000 / 4096
            indices = np.arange(count, count + n)
            target[0, :n] = .25 * np.exp(2j * np.pi * indices * freq_offset / 1_000_000)
            count += n
            return n

        stream.recv.side_effect = recv
        usrp = SimpleNamespace(MultiUSRP=Mock(return_value=device),
                               StreamArgs=lambda host, wire: SimpleNamespace(host=host, wire=wire))
        uhd = SimpleNamespace(types=types, usrp=usrp, find=Mock(return_value=[address]),
                              get_version_string=lambda: 'fixture-only')
        return uhd, device, stream

    def test_batch_keeps_one_device_and_one_stream_for_three_finite_windows(self):
        uhd, device, stream = self.fake_binding()
        with tempfile.TemporaryDirectory() as output:
            root = Path(output)
            folder = root / 'batch-observer'
            result = b200.run_controlled(folder, 'observe', b200.RxConfig(count=4096),
                                         loader=lambda: uhd, windows=3)
            self.assertEqual((result['status'], result['window_count']), ('COMPLETE', 3))
            uhd.usrp.MultiUSRP.assert_called_once()
            device.get_rx_stream.assert_called_once()
            device.set_rx_rate.assert_called_once()
            self.assertEqual(device.set_rx_freq.call_count, 3)
            self.assertEqual([call.args[0].mode for call in stream.issue_stream_cmd.call_args_list],
                             ['num_done'] * 3)
            for index, (channel, _) in enumerate(b200.OBSERVATION_CHANNELS):
                archive = root / f'controlled-observer-{index:02d}'
                record = json.loads((archive / 'capture.json').read_text())
                self.assertEqual(record['channel'], channel)
                self.assertEqual(record['iq_sha256'], sha256((archive / 'iq.npy').read_bytes()).hexdigest())
                self.assertIn('rx_s', record['timings_s'])
            device.get_tx_stream.assert_not_called()

    def test_adaptive_observation_uses_one_device_for_three_readback_profiles(self):
        uhd, device, _ = self.fake_binding()
        device.set_rx_rate.side_effect = lambda value, _: setattr(device.get_rx_rate, 'return_value', value)
        device.set_rx_freq.side_effect = lambda value, _: setattr(device.get_rx_freq, 'return_value', value)
        with tempfile.TemporaryDirectory() as output:
            path = Path(output)
            result = b200.run_controlled(path / 'batch-profiles', 'observe', b200.RxConfig(count=4096),
                                         loader=lambda: uhd, windows=12, adaptive=True)
            self.assertEqual((result['status'], result['window_count']), ('COMPLETE', 12))
            receipts = [json.loads(p.read_text()) for p in sorted(path.glob('controlled-*/capture.json'))]
            self.assertEqual(receipts[5]['settings']['sample_rate_sps'], 4e6)
            self.assertEqual(receipts[11]['settings']['sample_rate_sps'], 10e6)
            self.assertEqual(receipts[6]['settings']['sample_rate_sps'], 1e6)
            self.assertEqual(receipts[11]['settings']['wire_format'], 'sc8')
            self.assertEqual(receipts[11]['nominal_wire_payload_bytes'], 8192)
            uhd.usrp.MultiUSRP.assert_called_once()
            device.get_tx_stream.assert_not_called()

    def test_selective_retention_preserves_real_derived_windows_and_all_fast_iq(self):
        uhd, device, _ = self.fake_binding()
        device.set_rx_rate.side_effect = lambda value, _: setattr(device.get_rx_rate, 'return_value', value)
        device.set_rx_freq.side_effect = lambda value, _: setattr(device.get_rx_freq, 'return_value', value)
        with tempfile.TemporaryDirectory() as output:
            root = Path(output)
            path = root / 'data/b200mini'
            result = b200.run_controlled(path / 'batch-selective', 'observe', b200.RxConfig(count=4096),
                                         loader=lambda: uhd, windows=12, adaptive=True, retain_baseline_every=16)
            self.assertEqual((result['status'], result['window_count']), ('COMPLETE', 12))
            receipts = [json.loads(p.read_text()) for p in sorted(path.glob('controlled-*/capture.json'))]
            self.assertEqual([r['iq_retained'] for r in receipts],
                             [True, True, True, False, True, True, False, False, False, False, False, True])
            folder = path / 'controlled-selective-10'
            controller = importlib.import_module('controlled_b200mini').ControlledB200mini(root, threading.Lock())
            proof = controller._analysis(folder, receipts[10])
            self.assertFalse((folder / 'iq.npy').exists())
            self.assertIsNone(proof['iq_path'])
            self.assertIsNone(proof['iq_sha256'])
            self.assertEqual(proof['iq_file_bytes'], 0)
            with patch.object(server, 'ROOT', root), patch.object(server, 'antenna_profiles'), \
                    patch.object(server, 'search_evidence'), patch.object(server, 'OPERATION_RUN', None):
                analysis = server.process_b200mini_window({**proof, 'connection_id': 'test'})
            self.assertTrue(server.b200_window_digest_matches(proof, analysis, analysis=True))
            self.assertFalse(analysis['iq_retained'])
            self.assertEqual(analysis['input_samples'], 4096)
            self.assertEqual(analysis['mode'], 'REAL')
            self.assertIsNone(controller._analysis(folder, {**receipts[10], 'iq_samples_sha256': '0' * 64}))
            for index in (4, 5, 11):
                fast = path / f'controlled-selective-{index:02d}' / 'iq.npy'
                self.assertEqual(receipts[index]['iq_sha256'], sha256(fast.read_bytes()).hexdigest())

    def test_mismatched_high_rate_is_retried_only_at_baseline(self):
        uhd, device, _ = self.fake_binding()
        # Device always reports 1 MS/s even when asked for 4 MS/s.
        with tempfile.TemporaryDirectory() as output:
            path = Path(output)
            result = b200.run_controlled(path / 'batch-fallback', 'observe', b200.RxConfig(count=4096),
                                         loader=lambda: uhd, windows=7, adaptive=True)
            self.assertEqual((result['status'], result['window_count']), ('COMPLETE', 7))
            self.assertEqual([x['profile'] for x in result['profile_errors']], ['BLE_4M'])
            record = json.loads((path / 'controlled-fallback-04' / 'capture.json').read_text())
            self.assertEqual(record['requested_profile'], 'BLE_4M')
            self.assertEqual(record['settings']['profile'], 'BASELINE')
            self.assertEqual(b200.observation_profile(34, True, {'BLE_4M'}), 'BASELINE')

    def test_adjacent_fast_bursts_reuse_tuning_and_retry_a_complete_zero_burst_only_once(self):
        uhd, device, stream = self.fake_binding()
        device.set_rx_rate.side_effect = lambda value, _: setattr(device.get_rx_rate, 'return_value', value)
        device.set_rx_freq.side_effect = lambda value, _: setattr(device.get_rx_freq, 'return_value', value)
        real_recv = stream.recv.side_effect
        read_count = 0

        def recv(target, metadata, timeout):
            nonlocal read_count
            read_count += 1
            if 17 <= read_count <= 20:  # First 4096-sample BLE burst after four baseline windows.
                target[0, :1024] = 0
                return 1024
            return real_recv(target, metadata, timeout)

        stream.recv.side_effect = recv
        with tempfile.TemporaryDirectory() as output:
            path = Path(output)
            result = b200.run_controlled(path / 'batch-retry', 'observe', b200.RxConfig(count=4096),
                                         loader=lambda: uhd, windows=7, adaptive=True)
            first = json.loads((path / 'controlled-retry-04' / 'capture.json').read_text())
            second = json.loads((path / 'controlled-retry-05' / 'capture.json').read_text())
        self.assertEqual((result['status'], result['window_count']), ('COMPLETE', 7))
        self.assertEqual(result['profile_errors'], [])
        self.assertEqual(first['discarded_fast_burst']['profile'], 'BLE_4M')
        self.assertEqual(first['settings']['sample_rate_sps'], 4e6)
        self.assertNotIn('discarded_fast_burst', second)
        self.assertNotIn('tune_s', second['timings_s'])
        self.assertEqual(stream.issue_stream_cmd.call_count, 8)
        self.assertEqual(device.get_rx_stream.call_count, 3)
        device.get_tx_stream.assert_not_called()

    def test_second_invalid_fast_burst_is_archived_only_as_a_baseline_fallback(self):
        uhd, device, _ = self.fake_binding()
        device.set_rx_rate.side_effect = lambda value, _: setattr(device.get_rx_rate, 'return_value', value)
        calls = []
        real_receive = b200.receive_burst

        def receive(config, stream, binding, rate, receipt):
            calls.append(rate)
            if rate == 4e6:
                raise b200.InvalidRxSamples('invalid sample fixture')
            return real_receive(config, stream, binding, rate, receipt)

        with tempfile.TemporaryDirectory() as output, patch.object(b200, 'receive_burst', side_effect=receive):
            path = Path(output)
            result = b200.run_controlled(path / 'batch-retry', 'observe', b200.RxConfig(count=4096),
                                         loader=lambda: uhd, windows=7, adaptive=True)
            record = json.loads((path / 'controlled-retry-04' / 'capture.json').read_text())
        self.assertEqual((result['status'], result['window_count']), ('COMPLETE', 7))
        self.assertEqual(calls, [1e6] * 4 + [4e6] * 2 + [1e6] * 3)
        self.assertEqual(record['discarded_fast_burst']['profile'], 'BLE_4M')
        self.assertEqual(record['fallback']['profile'], 'BLE_4M')
        self.assertEqual(record['settings']['sample_rate_sps'], 1e6)

    def test_next_rx_can_run_during_archive_and_publishes_in_order(self):
        uhd, _, _ = self.fake_binding()
        second_rx = threading.Event()
        real_receive = b200.receive_burst
        real_archive = b200.archive_observation_window
        published = []

        def receive(config, stream, binding, rate, receipt):
            if receipt['window_index'] == 1:
                second_rx.set()
            return real_receive(config, stream, binding, rate, receipt)

        def archive(folder, receipt, iq, settings):
            if receipt['window_index'] == 0:
                self.assertTrue(second_rx.wait(timeout=2))
            real_archive(folder, receipt, iq, settings)
            published.append(receipt['window_index'])

        with tempfile.TemporaryDirectory() as output, patch.object(b200, 'receive_burst', side_effect=receive), \
                patch.object(b200, 'archive_observation_window', side_effect=archive):
            result = b200.run_controlled(Path(output) / 'batch-pipeline', 'observe',
                                         b200.RxConfig(count=4096), loader=lambda: uhd, windows=3)
        self.assertEqual((result['status'], result['window_count']), ('COMPLETE', 3))
        self.assertEqual(published, [0, 1, 2])

    def test_archive_failure_stops_batch_without_publishing_a_capture(self):
        uhd, _, stream = self.fake_binding()
        with tempfile.TemporaryDirectory() as output, patch.object(
                b200, 'archive_capture', side_effect=OSError('disk write failed')):
            result = b200.run_controlled(Path(output) / 'batch-failure', 'observe',
                                         b200.RxConfig(count=4096), loader=lambda: uhd, windows=3)
            self.assertEqual((result['status'], result['window_count']), ('FAILED', 0))
            self.assertIn('disk write failed', result['error'])
            self.assertLessEqual(stream.issue_stream_cmd.call_count, 2)
            self.assertFalse(list(Path(output).glob('controlled-*/capture.json')))

    def test_diagnostic_probes_only_the_expected_serial(self):
        uhd, _, _ = self.fake_binding()
        with tempfile.TemporaryDirectory() as output:
            receipt = b200.run_controlled(Path(output), 'diagnose', b200.RxConfig(), loader=lambda: uhd)
            self.assertEqual(receipt['status'], 'COMPLETE')
            self.assertFalse((Path(output) / 'iq.npy').exists())
            self.assertFalse((Path(output) / 'analysis.json').exists())
        uhd.find.assert_called_once_with('type=b200,serial=0000000')
        uhd.usrp.MultiUSRP.assert_not_called()

    def test_bootstrap_discovery_targets_b200mini_and_filters_returned_serial(self):
        uhd, _, _ = self.fake_binding()
        uhd.find.return_value = [SimpleNamespace(to_dict=lambda: {'product': 'B200mini', 'serial': 'other'})]
        with tempfile.TemporaryDirectory() as output:
            receipt = b200.run_controlled(Path(output), 'diagnose', b200.RxConfig(),
                                        loader=lambda: uhd, usb_bootstrap=True)
        self.assertEqual(receipt['status'], 'FAILED')
        uhd.find.assert_called_once_with('type=b200,serial=0000000,vid=2500,pid=0021')
        uhd.usrp.MultiUSRP.assert_not_called()

    def test_finite_rx_capture_archives_readback_hash_fft_and_waterfall(self):
        uhd, device, stream = self.fake_binding()
        config = b200.RxConfig(count=4096, gain_db=25)
        with tempfile.TemporaryDirectory() as output:
            out = Path(output)
            receipt = b200.run_controlled(out, 'capture', config, loader=lambda: uhd)
            self.assertEqual(receipt['status'], 'COMPLETE', receipt.get('error'))
            self.assertEqual(receipt['mode'], 'REAL')
            self.assertTrue(receipt['receive_only'])
            self.assertEqual(receipt['sample_count'], config.count)
            self.assertEqual(receipt['settings']['gain_db'], 24.5)
            self.assertEqual(receipt['settings']['frequency_hz'], 2_449_999_998)
            self.assertEqual(receipt['iq_sha256'], sha256((out / 'iq.npy').read_bytes()).hexdigest())
            actual = np.load(out / 'iq.npy', allow_pickle=False)
            self.assertEqual(actual.shape, (config.count,))
            self.assertEqual(actual.dtype, np.complex64)
            result = json.loads((out / 'analysis.json').read_text())
            self.assertFalse(result['quality']['clipping_detected'])
            self.assertTrue(result['temporal']['waterfall']['power_relative_db'])
            chart = result['spectrum']
            peak = int(np.argmax(chart['power_relative_db']))
            self.assertAlmostEqual(chart['frequency_hz'][peak], 2_449_999_998 + 517 * 1e6 / 4096, delta=245)
        uhd.usrp.MultiUSRP.assert_called_once_with('type=b200,serial=0000000')
        device.set_rx_antenna.assert_called_once_with('RX2', 0)
        device.get_tx_stream.assert_not_called()
        stream.issue_stream_cmd.assert_called_once()
        command = stream.issue_stream_cmd.call_args.args[0]
        self.assertEqual(command.mode, 'num_done')
        self.assertEqual(command.num_samps, config.count)
        self.assertEqual(stream.recv.call_count, 4)

    def test_uhd_metadata_error_stops_burst_and_publishes_no_iq(self):
        uhd, device, stream = self.fake_binding()

        def overflow(target, metadata, timeout):
            metadata.error_code = 'overflow'
            return 0

        stream.recv.side_effect = overflow
        with tempfile.TemporaryDirectory() as output:
            out = Path(output)
            receipt = b200.run_controlled(out, 'capture', b200.RxConfig(count=4096), loader=lambda: uhd)
            self.assertEqual(receipt['status'], 'FAILED')
            self.assertIn('overflow', receipt['error'])
            self.assertFalse((out / 'iq.npy').exists())
            self.assertFalse((out / 'analysis.json').exists())
        self.assertEqual([call.args[0].mode for call in stream.issue_stream_cmd.call_args_list],
                         ['num_done', 'stop_cont'])
        stream.recv.assert_called_once()
        device.get_tx_stream.assert_not_called()

    def test_controlled_rx_rejects_high_rate_or_shared_antenna_before_configuring(self):
        uhd, device, _ = self.fake_binding()
        for config in (b200.RxConfig(sample_rate=1_000_001), b200.RxConfig(antenna='TX/RX')):
            with self.subTest(config=config), self.assertRaises(ValueError):
                b200.acquire_with_readback(config, device, uhd)
        device.set_rx_rate.assert_not_called()
        device.get_rx_stream.assert_not_called()


if __name__ == '__main__':
    unittest.main()
