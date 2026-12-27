"""Bounded automation orchestration; no live RF, OS radio or AI subprocess."""
import collections
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps/api'))
import server


class AutoReception(unittest.TestCase):
    def test_operation_start_has_no_position_or_perimeter_prerequisite(self):
        handler = mock.Mock()
        handler.respond.side_effect = lambda value: value
        route = '/api/operation/start'
        with mock.patch.object(server, 'OPERATION_RUN', None), \
             mock.patch.object(server, 'CONTROLLED_B200MINI', None), \
             mock.patch.object(server, 'CONTROLLED_PLUTO', None), \
             mock.patch.object(server, 'B200MINI_OBSERVATION', None), \
             mock.patch.object(server, 'NATIVE_ONLY', True), \
             mock.patch.object(server, 'pause_native_observations'), \
             mock.patch.object(server, 'start_background_services') as launch:
            for payload in ({'planning_radius_m': 0}, {'planning_radius_m': True},
                            {'planning_radius_m': 25.5}, {'gain_db': 30}, {'perimeter': []}):
                with self.assertRaises(ValueError):
                    server.Handler.post_route(handler, route, payload)
            launch.assert_not_called()
            self.assertEqual(server.Handler.post_route(handler, route, {}), {'active': True})
            launch.assert_called_once_with(receiver=server.ACTIVE_RECEIVER, adaptive=True)
            self.assertEqual(server.OPERATION_RUN['planning_radius_m'], 250)
            self.assertNotIn('planning_area', server.OPERATION_RUN)

    def test_planning_area_has_position_provenance_and_no_coverage_claims(self):
        fix = dict(mode='REAL', status='CURRENT', latitude_deg=47.0, longitude_deg=6.0,
                   accuracy_m=35.0, provenance='MACOS_CORELOCATION', timestamp_s=123.0)
        self.assertEqual(server.operation_planning_radius({'planning_radius_m': 350}), 350)
        self.assertEqual(server.proposed_operation_area(server.operation_pose(fix), 350),
                         {'kind': 'PLANNING_AREA', 'radius_m': 350,
                          'center': {key: value for key, value in fix.items() if key != 'status'}})
        for invalid in (None, {**fix, 'mode': 'REPLAY'}, {**fix, 'status': 'STALE'}):
            self.assertIsNone(server.proposed_operation_area(server.operation_pose(invalid), 350))

    def state(self):
        return {'enabled': True, 'status': 'STARTING', 'next_scan_at_s': 0,
                'completed_passes': 0, 'error': None, 'ai_status': 'NOT_YET_CHECKED', 'ai_error': None}

    def test_scheduler_does_not_overlap_or_ignore_pause_and_deadline(self):
        decoder = mock.Mock()
        decoder.doctor.return_value = {'available': True}
        with mock.patch.object(server, 'AUTO_STATE', self.state()), \
             mock.patch.object(server, 'MONITOR_ENABLED', True), \
             mock.patch.object(server, 'ACTIVE', None), \
             mock.patch.object(server, 'JOBS', {}), \
             mock.patch.object(server, 'create_job', return_value='auto-one') as create, \
             mock.patch.dict(sys.modules, {'ble_decoder': decoder}):
            self.assertEqual(server.automatic_tick(now=100), 'auto-one')
            create.assert_called_once_with(server.AUTO_BLE_KIND, server._run_automatic_pass)
            self.assertIsNone(server.automatic_tick(now=120))
            server.AUTO_STATE['next_scan_at_s'] = 0
            with mock.patch.object(server, 'ACTIVE', 'manual'), mock.patch.object(server, 'JOBS', {'manual': {'kind': 'capture', 'status': 'running'}}):
                self.assertIsNone(server.automatic_tick(now=180))
                self.assertEqual(server.AUTO_STATE['status'], 'WAITING_FOR_RADIO_JOB')
            with mock.patch.object(server, 'MONITOR_ENABLED', False):
                self.assertIsNone(server.automatic_tick(now=180))
            server.AUTO_STATE['enabled'] = False
            self.assertIsNone(server.automatic_tick(now=180))
            self.assertEqual(create.call_count, 1)

    def test_unavailable_decoder_retries_with_bound_no_fake_pass(self):
        decoder = mock.Mock()
        decoder.doctor.return_value = {'available': False}
        with mock.patch.object(server, 'AUTO_STATE', self.state()), \
             mock.patch.object(server, 'MONITOR_ENABLED', True), mock.patch.object(server, 'ACTIVE', None), \
             mock.patch.object(server, 'create_job') as create, \
             mock.patch.dict(sys.modules, {'ble_decoder': decoder}):
            self.assertIsNone(server.automatic_tick(now=100))
            self.assertEqual(server.AUTO_STATE['status'], 'DECODER_UNAVAILABLE')
            self.assertEqual(server.AUTO_STATE['next_scan_at_s'], 160)
            create.assert_not_called()
            flags = server.automation_status()['transmission']
            self.assertFalse(flags['sdr'])
            self.assertFalse(flags['wifi_injection'])
            self.assertFalse(flags['bluetooth_injection'])

    def test_automatic_capture_decodes_then_removes_only_owned_raw(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'data') as directory:
            runs = Path(directory) / 'runs'; runs.mkdir()
            manual = runs / 'manual'; manual.mkdir()
            (manual / 'capture.iq.complex64').write_bytes(b'untouched manual IQ')
            calls = []
            def acquire(config, job):
                ident = 'auto-' + str(len(calls)); calls.append(config)
                folder = runs / ident; folder.mkdir()
                raw = folder / 'capture.iq.complex64'; raw.write_bytes(bytes(8192))
                record = {'id': ident, 'mode': 'REAL', 'raw_path': str(raw.relative_to(ROOT)),
                          'config': config, 'actual_hardware': config, 'samples': 1024,
                          'raw_files': [{'path': raw.name, 'bytes': 8192, 'sha256': 'testhash'}]}
                server.write_json(folder / 'request.json', {'config': config})
                server.write_json(folder / 'record.json', record)
                return record
            def decode(ident):
                self.assertTrue((runs / ident / 'capture.iq.complex64').is_file(), 'decode must precede cleanup')
                return {'mode': 'REAL', 'run_id': ident, 'decoded_crc_packets': 4,
                        'advertising_packets': 3, 'sources': [], 'quality': {}}
            job = {'id': 'd'*32, 'stop_event': threading.Event()}
            report = ROOT / 'data/validation' / ('USRP_BLE_' + job['id'] + '.json')
            try:
                with mock.patch.object(server, 'RUNS', runs), mock.patch.object(server, 'acquire', side_effect=acquire), \
                     mock.patch.object(server, 'decode_ble_record', side_effect=decode), \
                     mock.patch.object(server, '_automatic_ai') as ai, \
                     mock.patch.object(server, 'AUTO_ARTIFACTS', collections.deque()), \
                     mock.patch.object(server, 'BLE_LAST_RESULT', None):
                    result = server.scan_ble(job, automatic=True)
                    self.assertEqual(result['decoded_crc_packets'], 12)
                    self.assertTrue(result['automatic'])
                    self.assertFalse(result['raw_retained'])
                    self.assertEqual(ai.call_count, 1)
                    self.assertEqual(len(calls), 3)
                    for folder in runs.glob('auto-*'):
                        self.assertFalse((folder / 'capture.iq.complex64').exists())
                        record = json.loads((folder / 'record.json').read_text())
                        self.assertFalse(record['raw_retained'])
                        self.assertTrue(record['removed_raw_files'])
                    self.assertEqual((manual / 'capture.iq.complex64').read_bytes(), b'untouched manual IQ')
            finally:
                report.unlink(missing_ok=True)

    def test_partial_failed_capture_raw_is_also_removed(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'data') as directory:
            runs = Path(directory) / 'runs'; runs.mkdir()
            def acquire(config, job):
                folder = runs / 'partial'; folder.mkdir()
                server.write_json(folder / 'request.json', {'config': config})
                (folder / 'capture.iq.complex64').write_bytes(b'partial raw')
                raise ValueError('controlled RF acquisition failure')
            with mock.patch.object(server, 'RUNS', runs), mock.patch.object(server, 'acquire', side_effect=acquire), \
                 mock.patch.object(server, 'AUTO_ARTIFACTS', collections.deque()):
                with self.assertRaisesRegex(ValueError, 'controlled RF'):
                    server.scan_ble({'id': 'e'*32, 'stop_event': threading.Event()}, automatic=True)
                self.assertFalse((runs / 'partial/capture.iq.complex64').exists())
                self.assertEqual(len(server.AUTO_ARTIFACTS), 1)

    def test_retention_is_bounded_to_thirty_own_entries(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'data') as directory:
            runs = Path(directory) / 'runs'; runs.mkdir()
            historical = runs / 'historical'; historical.mkdir()
            (historical / 'keep').write_text('historical')
            with mock.patch.object(server, 'RUNS', runs), mock.patch.object(server, 'AUTO_ARTIFACTS', collections.deque()):
                for index in range(31):
                    job = f'{index:032x}'
                    folder = runs / str(index); folder.mkdir()
                    server.write_json(folder / 'request.json', {'config': {'automatic_capture_job_id': job}})
                    server._retain_automatic_artifacts(None, [folder], job)
                self.assertEqual(len(server.AUTO_ARTIFACTS), 30)
                self.assertFalse((runs / '0').exists())
                self.assertTrue((runs / '1').exists())
                self.assertTrue((historical / 'keep').exists())

    def test_ai_once_per_five_minutes_and_no_device_claim(self):
        model = mock.Mock()
        model.status.return_value = {'available': True}
        model.analyze.return_value = {'mode': 'REAL', 'scope': 'RF_EVENT_REGION', 'human_probability': None}
        record = {'id': 'run', 'raw_path': 'not-resolved', 'actual_hardware': {'frequency_hz': 2403e6, 'sample_rate_sps': 4e6}}
        with mock.patch.object(server, 'AUTO_STATE', self.state()), mock.patch.object(server, 'AUTO_AI_CHECKED_AT', float('-inf')), \
             mock.patch.object(server, 'AI_LAST_RESULT', None), mock.patch.object(server, 'rf_ai', return_value=model), \
             mock.patch.object(server, 'safe_data_path', return_value=Path('/fixture')), \
             mock.patch.object(server.time, 'monotonic', side_effect=[100., 110., 401.]):
            server._automatic_ai(record); server._automatic_ai(record); server._automatic_ai(record)
            self.assertEqual(model.analyze.call_count, 2)
            self.assertEqual(server.AI_LAST_RESULT['scope'], 'RF_EVENT_REGION')
            self.assertIsNone(server.AI_LAST_RESULT['human_probability'])

    def test_native_pause_cancels_active_scan_and_resume_keeps_old_event_cancelled(self):
        first_started, old_release, second_started = threading.Event(), threading.Event(), threading.Event()
        first_cancel, next_cancel, stopped = threading.Event(), threading.Event(), threading.Event()
        calls = []
        def scan(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                first_started.set()
                self.assertTrue(kwargs['stop_event'].wait(2))
                self.assertTrue(old_release.wait(2))
                return {'mode': 'REAL', 'status': 'CANCELLED_RESULT_MUST_NOT_PUBLISH'}
            second_started.set()
            kwargs['stop_event'].wait(2)
            return {'mode': 'REAL', 'status': 'SECOND_CANCELLED'}
        sensor = mock.Mock(); sensor.scan.side_effect = scan
        with mock.patch.object(server, 'NATIVE_SCAN_CANCEL', first_cancel), \
             mock.patch.object(server, 'NATIVE_SCAN_ACTIVE', threading.Event()), \
             mock.patch.object(server, 'SERVICES_STOP', stopped), \
             mock.patch.object(server, 'PROTOCOL_WAKE', threading.Event()), \
             mock.patch.object(server, 'MONITOR_ENABLED', True), \
             mock.patch.object(server, 'NATIVE_ASSIST', True), \
             mock.patch.object(server, 'PROTOCOL_STATE', {'mode': 'REAL', 'status': 'PREVIOUS'}), \
             mock.patch.dict(sys.modules, {'protocol_sensors': sensor}):
            thread = threading.Thread(target=server._native_observation_loop)
            thread.start()
            try:
                self.assertTrue(first_started.wait(1))
                server.MONITOR_ENABLED = False
                server.pause_native_observations()
                self.assertTrue(first_cancel.is_set())
                self.assertEqual(server.automation_status()['native_scan_status'], 'STOPPING')
                self.assertEqual(server.PROTOCOL_STATE['status'], 'PAUSED')
                self.assertTrue(server.NATIVE_ASSIST, 'pause must preserve the user assistance preference')
                # Resume before the old helper completes: its event must stay set.
                server.MONITOR_ENABLED = True
                server._resume_native_observations()
                next_cancel = server.NATIVE_SCAN_CANCEL
                self.assertIsNot(next_cancel, first_cancel)
                self.assertFalse(next_cancel.is_set())
                self.assertTrue(first_cancel.is_set())
                old_release.set()
                self.assertTrue(second_started.wait(1))
                self.assertEqual(server.PROTOCOL_STATE['status'], 'PAUSED', 'cancelled results must not replace the paused snapshot')
                self.assertTrue(all(c['allow_native_requests'] for c in calls))
            finally:
                stopped.set(); first_cancel.set(); next_cancel.set(); old_release.set()
                server.PROTOCOL_WAKE.set(); thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_native_loop_does_not_start_scans_while_monitor_paused(self):
        stop, wake = threading.Event(), threading.Event()
        sensor = mock.Mock()
        with mock.patch.object(server, 'SERVICES_STOP', stop), mock.patch.object(server, 'PROTOCOL_WAKE', wake), \
             mock.patch.object(server, 'MONITOR_ENABLED', False), \
             mock.patch.object(server, 'NATIVE_SCAN_CANCEL', threading.Event()), \
             mock.patch.dict(sys.modules, {'protocol_sensors': sensor}):
            thread = threading.Thread(target=server._native_observation_loop)
            thread.start()
            try:
                # Let the loop pass its guard and enter the wake wait.
                self.assertFalse(stop.wait(.05))
                sensor.scan.assert_not_called()
            finally:
                stop.set(); wake.set(); thread.join(timeout=1)
            self.assertFalse(thread.is_alive())

    def test_automation_and_monitor_stop_routes_cancel_native_without_disabling_preference(self):
        handler = mock.Mock()
        handler.respond.side_effect = lambda value: value
        for route in ('/api/automation/stop', '/api/monitor/stop'):
            with self.subTest(route=route), mock.patch.object(server, 'AUTO_STATE', self.state()), \
                 mock.patch.object(server, 'NATIVE_SCAN_CANCEL', threading.Event()), \
                 mock.patch.object(server, 'PROTOCOL_WAKE', threading.Event()), \
                 mock.patch.object(server, 'NATIVE_ASSIST', True), \
                 mock.patch.object(server, 'MONITOR_ENABLED', True), \
                 mock.patch.object(server, 'MONITOR', mock.Mock()), \
                 mock.patch.object(server, 'ACTIVE', None), \
                 mock.patch.object(server, 'PROTOCOL_STATE', {'mode': 'REAL'}), \
                 mock.patch.object(server, 'monitor_status', return_value={'paused': True}):
                server.Handler.post_route(handler, route, {})
                self.assertTrue(server.NATIVE_SCAN_CANCEL.is_set())
                self.assertFalse(server.MONITOR_ENABLED)
                self.assertTrue(server.NATIVE_ASSIST)
                self.assertEqual(server.PROTOCOL_STATE['status'], 'PAUSED')


if __name__ == '__main__':
    unittest.main()
