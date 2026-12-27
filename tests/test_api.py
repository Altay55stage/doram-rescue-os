"""HTTP boundaries and persistent data contract without RF hardware."""
import http.client
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import threading
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps' / 'api'))
import server
from runtime import capture_config, safe_data_path


class API(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = server.LocalServer(('127.0.0.1', 0), server.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, method, path, data=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port)
        h = {'Content-Type': 'application/json'}
        h.update(headers or {})
        connection.request(method, path, body=json.dumps(data) if data is not None else None, headers=h)
        response = connection.getresponse()
        payload = response.read()
        connection.close()
        return response.status, payload

    def test_live_inference_without_positions_is_not_a_zone(self):
        now = datetime.now(timezone.utc)
        receipt = {
            'mode': 'REAL', 'status': 'LIVE', 'receive_only': True,
            'sample_rate_sps': 10_000_000, 'updated_utc': now.isoformat(),
            'latest': {'captured_utc': now.isoformat(), 'iq_sha256': 'c' * 64,
                       'model_region_count': 3, 'dsp_status': 'ENERGY_CANDIDATE'},
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / 'data/research/b200-reference/live-torchsig.json'
            manifest.parent.mkdir(parents=True)
            with mock.patch.object(server, 'ROOT', root), mock.patch.object(server, 'lab_snapshot', return_value={}):
                manifest.write_text(json.dumps(receipt))
                self.assertEqual(server.live_torchsig_evidence()['model_region_count'], 3)
                status, body = self.request('GET', '/api/zones')
                self.assertEqual(status, 200)
                zones = json.loads(body)
                self.assertEqual(zones['non_spatial_observation_count'], 1)
                self.assertEqual(zones['zone_count'], 0)
                self.assertEqual(zones['human_presence'], 'UNKNOWN')
                for field, value in [('status', 'COMPLETE'), ('mode', 'REPLAY'),
                                     ('updated_utc', (now - timedelta(seconds=20)).isoformat())]:
                    with self.subTest(field=field):
                        manifest.write_text(json.dumps({**receipt, field: value}))
                        self.assertIsNone(server.live_torchsig_evidence())

    def test_field_ui_assets_and_static_boundary(self):
        for path in ('/', '/simple.html', '/simple.js', '/simple.css', '/field-ui.js', '/mission-map.js', '/science.js', '/rescue-ui.js', '/usrp-ble-ui.js', '/ble-ranging-ui.js', '/ble-ranging.css', '/search-map-ui.js', '/search-map.css', '/rescue.css', '/webapp.css', '/demo.css', '/pluto-ui.js', '/pluto.css', '/pluto-guidance.js', '/pluto-guidance.css', '/nvidia-reference.html',
                     '/vendor/leaflet-fullscreen/Leaflet.fullscreen.js', '/vendor/leaflet-fullscreen/leaflet.fullscreen.css', '/vendor/leaflet-fullscreen/fullscreen.png',
                     '/vendor/leaflet/leaflet.js', '/vendor/leaflet/leaflet.css'):
            with self.subTest(path=path):
                status, body = self.request('GET', path)
                self.assertEqual(status, 200)
                self.assertGreater(len(body), 100)
        for path in ('/vendor/', '/vendor/leaflet/LICENSE', '/server.py', '/mission-map.js/../server.py'):
            with self.subTest(path=path):
                self.assertEqual(self.request('GET', path)[0], 404)

    def test_native_only_monitor_lifecycle_and_capture_routes(self):
        with mock.patch.object(server, 'NATIVE_ONLY', True), \
             mock.patch.object(server, 'MONITOR_ENABLED', False), \
             mock.patch.object(server, 'NATIVE_SCAN_CANCEL', threading.Event()), \
             mock.patch.object(server, 'PROTOCOL_STATE', {'sensors': {}, 'devices': []}), \
             mock.patch.object(server, 'pluto_observer') as pluto, \
             mock.patch.object(server, 'PROTOCOL_THREAD') as native:
            native.is_alive.return_value = True
            for path, data in (
                ('/api/pluto/start', {}), ('/api/automation/start', {}),
                ('/api/ble/scan', {}), ('/api/search', {}),
                ('/api/campaign', {'mode': 'REAL'}), ('/api/capture', {'mode': 'REAL'}),
                ('/api/lab/gnuradio', {'action': 'run'}),
            ):
                with self.subTest(path=path):
                    status, payload = self.request('POST', path, data)
                    self.assertEqual(status, 409)
                    self.assertIn('Acquisition SDR', json.loads(payload)['error'])
            status, payload = self.request('POST', '/api/monitor/start', {})
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(payload)['monitor']['enabled'])
            status, payload = self.request('POST', '/api/monitor/stop', {})
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(payload)['monitor']['enabled'])
            pluto.assert_not_called()

    def test_search_mission_http_contract_and_server_measurements(self):
        from search_missions import SearchMissions
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(server, 'SEARCH_MISSIONS', SearchMissions(Path(temporary))), \
             mock.patch('protocol_sensors.measure_connected_wifi', return_value={'mode':'REAL','status':'UNAVAILABLE'}) as wifi, \
             mock.patch.object(server, 'pluto_observer') as pluto:
            status, body = self.request('POST','/api/search-missions',{'mode':'REAL','label':'API fixture'})
            self.assertEqual(status,200)
            ident=json.loads(body)['id']
            payload={'id':ident,'position':{'x_m':0,'y_m':0,'accuracy_m':1},'modules':['WIFI']}
            status, body=self.request('POST','/api/search-missions/measure',{**payload,'power_db':-40})
            self.assertEqual(status,400);wifi.assert_not_called();pluto.assert_not_called()
            status, body=self.request('POST','/api/search-missions/measure',payload)
            self.assertEqual(status,200);wifi.assert_called_once();pluto.assert_not_called()
            result=json.loads(body)
            self.assertEqual(result['human_presence'],'UNKNOWN');self.assertEqual(result['zones'],[])
            self.assertIsNone(result['anchor']);self.assertEqual(len(result['track']),1)
            self.assertEqual(self.request('GET','/api/search-missions?id='+ident)[0],200)
            for fmt,needle in [('json',b'limitations'),('html',b'<svg'),('svg',b'<svg')]:
                status,body=self.request('GET','/api/search-missions/report?id='+ident+'&format='+fmt)
                self.assertEqual(status,200);self.assertIn(needle,body)
            self.assertEqual(self.request('GET','/api/search-missions/report?id='+ident+'&format=exe')[0],400)
            self.assertEqual(self.request('GET','/api/search-missions?id=../../settings')[0],400)

    def test_search_auto_uses_three_adapters_and_persists_independent_failure(self):
        from search_missions import SearchMissions
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(server, 'SEARCH_MISSIONS', SearchMissions(Path(temporary))), \
             mock.patch.object(server, 'ACTIVE_RECEIVER', 'pluto'), \
             mock.patch('protocol_sensors.measure_connected_wifi', side_effect=RuntimeError('Wi-Fi failure')) as wifi, \
             mock.patch('protocol_sensors.scan', return_value={'mode':'REAL','sensors':{
                 'ble':{'status':'OBSERVED'},'wifi':{'status':'CACHE_ONLY'}},'devices':[]}) as native, \
             mock.patch.object(server, 'pluto_observer') as pluto:
            pluto.return_value.snapshot.return_value = {'status':'ERROR','last_error':'No IIO'}
            _, body = self.request('POST','/api/search-missions',{'mode':'REAL'})
            status, body = self.request('POST','/api/search-missions/measure',{
                'id':json.loads(body)['id'],'position':{'x_m':0,'y_m':0}})
            self.assertEqual(status, 200, body)
            states = json.loads(body)['audit'][-1]['sensor_states']
            self.assertEqual(states['WIFI']['error'], 'Wi-Fi failure')
            self.assertEqual(states['WIFI_CACHE']['status'], 'CACHE_ONLY')
            self.assertEqual(states['BLUETOOTH']['status'], 'OBSERVED')
            self.assertEqual(states['SDR']['error'], 'No IIO')
            wifi.assert_called_once()
            native.assert_called_once()
            pluto.return_value.snapshot.assert_called_once()

    def test_search_auto_uses_current_usrp_and_rejects_pre_pose_reading(self):
        from mission_sensors import read_radio
        started = '2026-12-16T12:00:00+00:00'
        channel = {'mode':'REAL','status':'MEASURED_RF_ENERGY',
                   'source_created_utc':'2026-12-16T11:59:59+00:00',
                   'source_ended_utc':'2026-12-16T12:00:04+00:00',
                   'power_dbfs_rms':-45,'samples':100}
        def snapshot():
            return {'status':'MONITORING','channels':[channel]}
        self.assertTrue(read_radio(snapshot, 'usrp', started, wait_s=0)['stale'])
        channel['source_created_utc'] = '2026-12-16T12:00:02+00:00'
        result = read_radio(snapshot, 'usrp', started, wait_s=0)
        self.assertFalse(result['stale'])
        self.assertEqual(result['latest']['receiver_sensor'], 'USRP_B200MINI')
        self.assertEqual(result['latest']['power_relative_db'], -45)

    def test_search_mission_nonreal_never_reads_hardware(self):
        from search_missions import SearchMissions
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(server,'SEARCH_MISSIONS',SearchMissions(Path(temporary))), \
             mock.patch('protocol_sensors.measure_connected_wifi') as wifi, \
             mock.patch('protocol_sensors.scan') as native, \
             mock.patch.object(server,'pluto_observer') as pluto:
            _,body=self.request('POST','/api/search-missions',{'mode':'SIMULATED'})
            ident=json.loads(body)['id']
            status,body=self.request('POST','/api/search-missions/measure',{
                'id':ident,'position':{'x_m':1,'y_m':2},'modules':['WIFI','BLUETOOTH','SDR'],
                'observations':[{'mode':'SIMULATED','source_id':'ap-fixture','source_kind':'WIFI_ACCESS_POINT',
                    'captured_utc':server.utc(),'power_db':-50,'scatter_db':1,
                    'configuration_key':'fixed','quality':{'eligible':True}}]})
            self.assertEqual(status,200);self.assertEqual(json.loads(body)['sources'][0]['zone']['status'],'UNKNOWN')
            wifi.assert_not_called();native.assert_not_called();pluto.assert_not_called()

    def test_search_mission_native_bluetooth_identity_scope_is_server_owned(self):
        from search_missions import SearchMissions
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(server,'SEARCH_MISSIONS',SearchMissions(Path(temporary))), \
             mock.patch('protocol_sensors.scan', return_value={'mode':'REAL','devices':[]}) as native, \
             mock.patch.object(server,'pluto_observer') as pluto:
            _,body=self.request('POST','/api/search-missions',{'mode':'REAL'})
            ident=json.loads(body)['id']
            p={'id':ident,'position':{'x_m':0,'y_m':0},'modules':['BLUETOOTH']}
            for _ in range(2):self.assertEqual(self.request('POST','/api/search-missions/measure',p)[0],200)
            salt=native.call_args.kwargs['identity_salt']
            self.assertEqual(len(salt),64)
            self.assertEqual(native.call_args_list[0].kwargs['identity_salt'],salt)
            pluto.assert_not_called()
            self.assertEqual(self.request('POST','/api/search-missions/measure',{**p,'identity_salt':salt})[0],400)

    def test_search_replay_preserves_real_archive_and_history(self):
        from search_missions import SearchMissions
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(server,'SEARCH_MISSIONS',SearchMissions(Path(temporary))):
            _,body=self.request('POST','/api/search-missions',{'mode':'REAL','label':'Empty real archive fixture'})
            original=json.loads(body)
            status,body=self.request('POST','/api/search-missions',{'mode':'REPLAY'})
            self.assertEqual(status,400)
            status,body=self.request('POST','/api/search-missions',{'mode':'REPLAY','source_mission_id':original['id']})
            self.assertEqual(status,200)
            replay=json.loads(body)
            self.assertEqual(replay['mode'],'REPLAY');self.assertEqual(replay['source_mission_id'],original['id'])
            status,body=self.request('GET','/api/search-missions?list=1')
            self.assertEqual(status,200);self.assertEqual(len(json.loads(body)['missions']),2)
            status,body=self.request('POST','/api/search-missions/measure',{'id':replay['id'],'position':{'x_m':0,'y_m':0},'modules':['WIFI']})
            self.assertEqual(status,400)

    def test_local_status(self):
        status, payload = self.request('GET', '/api/status')
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(payload)['capabilities']['sdr_receive_only'])
        self.assertEqual(json.loads(payload)['capabilities']['native_ble_requests_possible'], server.NATIVE_ASSIST)

    def test_lab_routes_and_instrument_persistence(self):
        status, body = self.request('GET', '/api/lab/flowgraph')
        self.assertEqual(status, 200)
        self.assertIn(b'pluto', body)
        status, body = self.request('GET', '/api/lab/recording-flowgraph')
        self.assertEqual(status, 200)
        self.assertIn(b'file_sink', body)
        with mock.patch.object(server, 'field_snapshot', return_value={'fixture': True}), \
             mock.patch.object(server, 'pluto_observer') as radio, \
             mock.patch.object(server, 'pluto_guidance') as guide:
            radio.return_value.snapshot.return_value = {'status': 'ERROR'}
            guide.return_value.snapshot.return_value = {'analysis': {'suggestion': None}}
            status, body = self.request('GET', '/api/lab')
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['bluetooth_state']['state'], 'UNKNOWN')
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(server, 'ANTENNA_MEASUREMENTS_FILE', Path(temporary) / 'records.json'):
            antenna = json.loads(server.ANTENNAS_FILE.read_text())[0]['id']
            status, body = self.request('POST', '/api/lab/antenna-measurement', {
                'antenna_id': antenna, 'frequency_hz': 2.4e9, 's11_db': -20, 'instrument': 'test fixture'})
            self.assertEqual(status, 200)
            records = json.loads(server.ANTENNA_MEASUREMENTS_FILE.read_text())
            self.assertEqual(len(records), 1)
            self.assertAlmostEqual(records[0]['vswr'], 1.1 / .9)
            self.assertIsNone(records[0]['gain_dbi'])

    def test_lab_trilateration_archives_only_valid_input(self):
        data = {'source_label': 'synthetic fixture', 'measurements': [
            {'x_m': x, 'y_m': y, 'distance_m': math.hypot(x - 3, y - 4), 'uncertainty_m': .2}
            for x, y in ((0, 0), (10, 0), (0, 10))]}
        with mock.patch.object(server, 'write_json') as save:
            status, body = self.request('POST', '/api/lab/trilateration', data)
            self.assertEqual(status, 200)
            self.assertAlmostEqual(json.loads(body)['position']['x_m'], 3, places=4)
            save.assert_called_once()
            save.reset_mock()
            data['measurements'][0]['distance_m'] = -1
            self.assertEqual(self.request('POST', '/api/lab/trilateration', data)[0], 400)
            save.assert_not_called()

    def test_rescue_workflow_cached_get_and_explicit_modes(self):
        workflow = mock.Mock()
        workflow.snapshot.return_value = {'demo': None, 'report': None}
        workflow.demo.return_value = {'mode': 'SIMULATED'}
        workflow.report.return_value = {'mode': 'REAL', 'html_url': '/local-report'}
        with mock.patch.object(server, 'rescue_workflow', return_value=workflow), \
             mock.patch.object(server, 'lab_snapshot', return_value={'radio': {'status':'ERROR'}}):
            status, body = self.request('GET', '/api/rescue-os')
            self.assertEqual(status, 200)
            self.assertIsNone(json.loads(body)['demo'])
            workflow.demo.assert_not_called()
            self.assertEqual(self.request('POST','/api/rescue-os/demo',{})[0],400)
            status, body=self.request('POST','/api/rescue-os/demo',{'mode':'SIMULATED'})
            self.assertEqual(status,200)
            workflow.demo.assert_called_once_with('SIMULATED',None)
            self.assertEqual(self.request('POST','/api/rescue-os/report',{'other':1})[0],400)
            self.assertEqual(self.request('POST','/api/rescue-os/report',{})[0],200)
        self.assertEqual(self.request('GET','/api/rescue-os/report/file?id=../../etc/passwd&format=html')[0],400)

    def test_physical_session_http_roundtrip_and_guidance_refusal(self):
        from physical_experiments import PhysicalExperiments
        from antenna_profiles import AntennaProfiles
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(server, 'PHYSICAL_EXPERIMENTS', PhysicalExperiments(temporary)), \
             mock.patch.object(server, 'ANTENNA_PROFILES', AntennaProfiles(ROOT)):
            config = {'mode': 'SIMULATED', 'kind': 'LOCALIZATION', 'source_id': 'http-test-source'}
            status, body = self.request('POST', '/api/lab/session', config)
            self.assertEqual(status, 200)
            ident = json.loads(body)['id']
            status, body = self.request('GET', '/api/lab/session?id=' + ident)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['mode'], 'SIMULATED')
            status, body = self.request('GET', '/api/lab/sessions')
            self.assertEqual(json.loads(body)[0]['id'], ident)
            for strategy in ('A', 'B', 'C'):
                status, body = self.request('POST', '/api/lab/session/guidance',
                                            {'session_id': ident, 'strategy': strategy})
                self.assertEqual(status, 200)
                self.assertIsNone(json.loads(body)['suggestion'])
            self.assertEqual(self.request('POST', '/api/lab/session/evaluate', {'session_id': ident})[0], 200)
            with mock.patch.object(server, 'pluto_observer') as radio:
                radio.return_value.snapshot.return_value = {'mode': 'REAL', 'running': False}
                self.assertEqual(self.request('POST', '/api/lab/session/capture', {'session_id': ident})[0], 400)
            self.assertEqual(self.request('GET', '/api/lab/antenna-profiles')[0], 200)
            self.assertEqual(self.request('GET', '/rescue-lab.js')[0], 200)
            self.assertEqual(self.request('POST', '/api/lab/session/guidance',
                                         {'session_id': ident, 'strategy': 'FLY'})[0], 400)

    def test_mobile_tls_credentials_are_not_scientific_downloads(self):
        for path in ('data/mobile_tls/192.168.1.1/key.pem', 'data/mobile_tls/192.168.1.1/cert.pem'):
            with self.assertRaises(ValueError):
                safe_data_path(path, must_exist=False)
            self.assertEqual(self.request('GET', '/api/download?path=' + path)[0], 400)

    def test_pluto_routes_are_cached_and_never_accept_radio_settings(self):
        observer = mock.Mock()
        observer.snapshot.return_value = {'mode': 'REAL', 'status': 'STOPPED',
            'latest': None, 'transmission_enabled': False, 'distance_m': None,
            'human_probability': None}
        with mock.patch.object(server, 'pluto_observer', return_value=observer), \
             mock.patch.object(server, 'ACTIVE_RECEIVER', 'pluto'):
            status, body = self.request('GET', '/api/pluto')
            self.assertEqual(status, 200)
            self.assertIsNone(json.loads(body)['latest'])
            observer.start.assert_not_called()
            self.assertEqual(self.request('POST', '/api/pluto/start', {'rate': 4000000})[0], 400)
            observer.start.assert_not_called()
            self.assertEqual(self.request('POST', '/api/pluto/start', {})[0], 200)
            observer.start.assert_called_once()
            self.assertEqual(self.request('POST', '/api/pluto/stop', {})[0], 200)
            observer.stop.assert_called_once()

    def test_pluto_guidance_declares_pose_before_any_new_measurement(self):
        from radio_guidance import RadioGuidance
        guide = RadioGuidance()
        observer = mock.Mock()
        observer.snapshot.return_value = {'mode': 'REAL', 'running': True}
        with mock.patch.object(server, 'PLUTO_GUIDANCE', guide), \
             mock.patch.object(server, 'pluto_observer', return_value=observer), \
             mock.patch.object(server, 'write_json'):
            self.assertEqual(self.request('GET', '/api/pluto/guidance')[0], 200)
            observer.snapshot.assert_not_called()
            config = {'frequency_hz': 2402e6, 'bandwidth_hz': 1e6,
                      'antenna_label': 'test', 'source_label': 'unconfirmed', 'controlled_source': False}
            self.assertEqual(self.request('POST', '/api/pluto/guidance/configure', config)[0], 200)
            pose = {'x_m': 0, 'y_m': 0, 'heading_deg': 0}
            self.assertEqual(self.request('POST', '/api/pluto/guidance/point', dict(pose, power_db=-40))[0], 400)
            status, body = self.request('POST', '/api/pluto/guidance/point', pose)
            self.assertEqual(status, 200)
            state = json.loads(body)
            self.assertEqual(state['collection']['status'], 'WAITING_FOR_CAPTURE')
            self.assertEqual(state['points'], [])
            self.assertIsNone(state['analysis']['suggestion'])
            self.assertEqual(self.request('POST', '/api/pluto/guidance/cancel', {})[0], 200)
            observer.start.assert_not_called()

    def test_simple_field_get_is_read_only_and_marks_old_ble_stale(self):
        from field_session import FieldSession
        observer = mock.Mock()
        observer.snapshot.return_value = {'mode': 'REAL', 'running': True, 'stale': False,
            'latest': {'captured_utc': server.utc(), 'nominal_duration_s': .128,
                       'settings': {}, 'candidates': [], 'power_relative_db': -50}}
        native = {'sensors': {'wifi': {'status': 'OBSERVED'}, 'ble': {'status': 'OBSERVED'}},
                  'counts': {'wifi_access_point_records': 5, 'ble_advertisers': 7},
                  'ended_utc': '2020-01-01T00:00:00Z'}
        with mock.patch.object(server, 'pluto_observer', return_value=observer), \
             mock.patch.object(server, 'FIELD_SESSION', FieldSession()), \
             mock.patch.object(server, 'PROTOCOL_STATE', native):
            status, body = self.request('GET', '/api/field')
            self.assertEqual(status, 200)
            result = json.loads(body)
            self.assertEqual(result['modules']['bluetooth']['status'], 'STALE')
            self.assertTrue(result['modules']['wifi']['cached'])
            self.assertIsNone(result['session']['analysis']['emitter_zone'])
            observer.start.assert_not_called()

    def test_simple_field_measure_only_records_future_observer_results(self):
        from field_session import FieldSession
        observer = mock.Mock()
        observer.snapshot.return_value = {'mode': 'REAL', 'running': True, 'stale': False}
        with mock.patch.object(server, 'pluto_observer', return_value=observer), \
             mock.patch.object(server, 'FIELD_SESSION', FieldSession()), \
             mock.patch.object(server, 'persist_field'):
            self.assertEqual(self.request('POST', '/api/field/measure', {'x_m': 0, 'y_m': 0, 'power_db': -40})[0], 400)
            status, body = self.request('POST', '/api/field/measure', {'x_m': 0, 'y_m': 0})
            self.assertEqual(status, 200)
            result = json.loads(body)
            self.assertEqual(result['collection']['status'], 'WAITING_FOR_CAPTURE')
            self.assertEqual(result['points'], [])
            self.assertEqual(self.request('POST', '/api/field/cancel', {})[0], 200)
            observer.snapshot.return_value['stale'] = True
            self.assertEqual(self.request('POST', '/api/field/measure', {'x_m': 0, 'y_m': 0})[0], 400)
            observer.start.assert_not_called()

    def test_pluto_guidance_rejects_tampered_capture_without_opening_radio(self):
        guide = mock.Mock()
        guide.snapshot.return_value = {'collection': {'status': 'WAITING_FOR_CAPTURE'}}
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(server, 'ROOT', Path(temporary)), \
             mock.patch.object(server, 'PLUTO_GUIDANCE', guide):
            file = Path(temporary) / 'data/pluto/capture-test/iq.npy'
            file.parent.mkdir(parents=True)
            file.write_bytes(b'changed after analysis')
            server.collect_pluto_guidance({'iq_path': str(file.relative_to(temporary)), 'iq_sha256': 'wrong'})
            guide.collect.assert_not_called()
            self.assertIn('Empreinte', guide.fail.call_args.args[0])

    def test_search_routes_observe_without_starting_jobs_and_set_explicit_position(self):
        collector = mock.Mock()
        collector.snapshot.return_value = {'mode': 'REAL', 'receiver': None, 'zones': [],
            'summary': {'human_presence': 'UNKNOWN'}, 'events': [], 'ai': None}
        value = {'mode': 'REAL', 'latitude_deg': 48, 'longitude_deg': 2,
                 'accuracy_m': 50, 'timestamp_s': 1, 'provenance': 'OPERATOR_DECLARED', 'fixed_station': True}
        collector.set_receiver.return_value = value
        with mock.patch.object(server, 'search_evidence', return_value=collector), \
             mock.patch.object(server, 'POSITIONING', __import__('receiver_positioning').ReceiverPositioning(collector.set_receiver, config={'source_mode': 'LOCAL_SYSTEM', 'receiver_role': 'LOCAL_SENSOR'})), \
             mock.patch.object(server, 'create_job') as create, mock.patch.object(server, 'write_json') as save:
            status, body = self.request('GET', '/api/search')
            self.assertEqual(status, 200)
            result = json.loads(body)
            self.assertEqual(result['zones'], [])
            self.assertIsNone(result['receiver'])
            self.assertEqual(result['summary']['human_presence'], 'UNKNOWN')
            self.assertFalse(result['automation']['transmission']['sdr'])
            create.assert_not_called()
            collector.set_receiver.assert_not_called()
            status, body = self.request('POST', '/api/search/receiver', value)
            self.assertEqual(status, 200)
            collector.set_receiver.assert_called_once_with(value)
            save.assert_any_call(server.ROOT / 'data/search_fixed_receiver.json', value)
            save.assert_any_call(server.ROOT / 'data/receiver_positioning.json',
                                 {'source_mode': 'DECLARED_FIXED', 'receiver_role': 'LOCAL_SENSOR'})

    def test_positioning_source_config_rejects_ground_browser_for_remote_sensor(self):
        from receiver_positioning import ReceiverPositioning
        from search_evidence import SearchEvidence
        collector = SearchEvidence()
        positioning = ReceiverPositioning(collector.set_receiver,
            config={'source_mode': 'LOCAL_SYSTEM', 'receiver_role': 'LOCAL_SENSOR'})
        with mock.patch.object(server, 'POSITIONING', positioning), \
             mock.patch.object(server, 'search_evidence', return_value=collector), \
             mock.patch.object(server, 'write_json') as save:
            collector.set_receiver({'mode': 'REAL', 'provenance': 'OPERATOR_DECLARED',
                'latitude_deg': 47.5, 'longitude_deg': 6.8, 'timestamp_s': server.time.time(),
                'accuracy_m': 150, 'fixed_station': True})
            config = {'source_mode': 'EXTERNAL_TELEMETRY', 'receiver_role': 'REMOTE_SENSOR'}
            self.assertEqual(self.request('POST', '/api/search/positioning', config)[0], 200)
            save.assert_called_once_with(server.ROOT / 'data/receiver_positioning.json', config)
            value = {'mode': 'REAL', 'latitude_deg': 47.5, 'longitude_deg': 6.8,
                     'accuracy_m': 10, 'timestamp_s': server.time.time(),
                     'provenance': 'BROWSER_STATION_GEOLOCATION'}
            self.assertEqual(self.request('POST', '/api/search/receiver', value)[0], 400)
            self.assertIsNone(collector.snapshot()['receiver'])
            value['provenance'] = 'MEASURED_TELEMETRY'
            self.assertEqual(self.request('POST', '/api/search/receiver', value)[0], 200)
            status, body = self.request('GET', '/api/search')
            result = json.loads(body)
            self.assertEqual(result['positioning']['status'], 'FIX')
            self.assertFalse(result['positioning']['browser_position_allowed'])
            self.assertEqual(len(result['receiver_track']), 1)
            self.assertFalse(result['source_position_known'])

    def test_ble_status_and_scan_boundary(self):
        decoder = mock.Mock()
        decoder.doctor.return_value = {'available': True, 'native_bluetooth_used': False}
        with mock.patch.dict(sys.modules, {'ble_decoder': decoder}), mock.patch.object(server, 'create_job', return_value='ble-test') as create:
            status, body = self.request('GET', '/api/ble/status')
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(body)['native_bluetooth_used'])
            create.assert_not_called()
            self.assertEqual(self.request('POST', '/api/ble/scan', {})[0], 202)
            create.assert_called_once_with('BLE USRP RX2', server.scan_ble)
            decoder.doctor.return_value = {'available': False}
            self.assertEqual(self.request('POST', '/api/ble/scan', {})[0], 400)

    def test_ble_decode_uses_effective_settings_and_saved_mode(self):
        decoder = mock.Mock()
        decoder.decode_file.return_value = {'mode': 'REAL', 'sources': [], 'decoded_crc_packets': 3, 'advertising_packets': 0}
        with tempfile.TemporaryDirectory(dir=server.RUNS) as directory, mock.patch.dict(sys.modules, {'ble_decoder': decoder}), mock.patch.object(server, 'BLE_LAST_RESULT', None):
            folder = Path(directory)
            raw = folder / 'capture.iq.complex64'
            raw.write_bytes(bytes(8192))
            metadata = {'mode': 'REAL', 'raw_path': str(raw.relative_to(ROOT)),
                'config': {'frequency_hz': 100e6, 'sample_rate_sps': 1e6, 'antenna_port': 'TX/RX'},
                'actual_hardware': {'frequency_hz': 2403e6, 'sample_rate_sps': 4e6, 'gain_db': 35, 'antenna_port': 'RX2'}}
            record = folder / 'record.json'
            record.write_text(json.dumps(metadata))
            status, body = self.request('POST', '/api/ble/decode', {'run_id': folder.name, 'mode': 'SIMULATED'})
            self.assertEqual(status, 200)
            result = json.loads(body)
            self.assertEqual(result['mode'], 'REAL')
            self.assertEqual(result['decoded_crc_packets'], 3)
            self.assertIsNone(result['distance_m'])
            decoder.decode_file.assert_called_once_with(raw, sample_rate_sps=4e6, frequency_hz=2403e6, mode='REAL')
            self.assertEqual(self.request('POST', '/api/ble/decode', {'run_id': '../bad'})[0], 400)
            metadata['raw_path'] = 'data/settings.json'
            record.write_text(json.dumps(metadata))
            with mock.patch.object(server, 'safe_data_path', return_value=ROOT / 'data/settings.json'):
                self.assertEqual(self.request('POST', '/api/ble/decode', {'run_id': folder.name})[0], 400)

    def test_ble_aggregation_preserves_logical_scope_and_quality(self):
        def capture(run, power):
            return {'mode': 'REAL', 'run_id': run, 'decoded_crc_packets': 5, 'advertising_packets': 4,
                    'quality': {'overflow_events': 2}, 'sources': [{'id': 'temporary', 'packet_count': 4,
                    'frequencies_hz': [2402e6], 'packet_types': {'ADV_IND': 4},
                    'relative_power_db_median': power, 'relative_power_db_range': [power-1,power+1]}]}
        result = server.aggregate_ble([capture('a',-40),capture('b',-50)])
        self.assertEqual(result['source_group_count'], 1)
        self.assertEqual(result['sources'][0]['packet_count'], 8)
        self.assertEqual(result['sources'][0]['relative_power_db_median'], -45)
        self.assertEqual(result['captures'][0]['quality']['overflow_events'], 2)
        self.assertFalse(result['native_bluetooth_used'])
        self.assertIsNone(result['human_probability'])

    def test_ble_ranging_resolves_saved_power_and_rejects_fake_refs(self):
        report = {'mode': 'REAL', 'source': 'USRP_RX2', 'captures': [{
            'mode': 'REAL', 'antenna_port': 'RX2', 'run_id': 'actual-run',
            'frequency_hz': 2403000000.0000005, 'gain_db': 35,
            'sources': [{'id': 'group', 'relative_power_db_median': -43, 'packet_count': 5}]}]}
        ref = {'report_path': 'data/validation/USRP_BLE_'+'a'*32+'.json',
               'source_id': 'group', 'run_id': 'actual-run', 'x_m': 0, 'y_m': 0,
               'relative_power_db': 100, 'known_distance_m': None}
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'report.json'
            file.write_text(json.dumps(report))
            with mock.patch.object(server, 'safe_data_path', return_value=file):
                status, body = self.request('POST', '/api/ble/ranging', {'observations': [ref]})
                self.assertEqual(status, 200)
                result = json.loads(body)
                self.assertEqual(result['observations'][0]['relative_power_db'], -43)
                self.assertEqual(result['status'], 'NEEDS_CALIBRATION')
                self.assertEqual(result['ranges'], [])
                self.assertIsNone(result['position'])
                self.assertEqual(result['measurement_mode'], 'REAL')
                self.assertEqual(result['coordinates_basis'], 'OPERATOR_DECLARED_LOCAL_METERS')
                self.assertEqual(self.request('POST', '/api/ble/ranging', {'observations': [ref, ref]})[0], 400)
                self.assertEqual(self.request('POST', '/api/ble/ranging', {'observations': [ref | {'source_id': 'invented'}]})[0], 400)
                report['mode'] = 'SIMULATED'
                file.write_text(json.dumps(report))
                self.assertEqual(self.request('POST', '/api/ble/ranging', {'observations': [ref]})[0], 400)
        for refs in ([], [ref | {'report_path': '../bad.json'}], [ref]*61):
            self.assertEqual(self.request('POST', '/api/ble/ranging', {'observations': refs})[0], 400)

    def test_rescue_routes_do_not_automatically_request_external_route(self):
        navigation = mock.Mock()
        navigation.snapshot.return_value = {'mode': 'REAL', 'targets': [], 'human_probability': None}
        navigation.set_origin.return_value = {'mode': 'REAL', 'status': 'ORIGIN_SET'}
        navigation.set_team.return_value = {'mode': 'REAL', 'status': 'TEAM_SET'}
        navigation.plan.return_value = {'route': {'status': 'NOT_REQUESTED'}, 'human_probability': None}
        mission = {'mode': 'REAL', 'poses': [], 'zones': []}
        with mock.patch.object(server, 'RESCUE', navigation), mock.patch.object(server, 'mission_evidence') as evidence:
            evidence.return_value.snapshot.return_value = mission
            status, body = self.request('GET', '/api/rescue')
            self.assertEqual(status, 200)
            self.assertIsNone(json.loads(body)['human_probability'])
            navigation.plan.assert_not_called()
            self.assertEqual(self.request('POST', '/api/rescue/origin', {'mode': 'REAL'})[0], 200)
            self.assertEqual(self.request('POST', '/api/rescue/team', {'mode': 'REAL'})[0], 200)
            self.assertEqual(self.request('POST', '/api/rescue/plan', {'source_key': 'test'})[0], 200)
            navigation.plan.assert_called_once_with('test', mission, fetch_route=False)
            self.assertEqual(self.request('POST', '/api/rescue/plan', {'source_key': 'test', 'fetch_route': 'true'})[0], 400)

    def test_ai_uses_saved_capture_provenance_and_rejects_path_escape(self):
        engine = mock.Mock()
        engine.status.return_value = {'available': True, 'human_probability': None}
        engine.analyze.return_value = {'mode': 'REAL', 'regions': [], 'human_probability': None}
        with tempfile.TemporaryDirectory(dir=server.RUNS) as directory, mock.patch.object(server, 'RF_AI', engine), mock.patch.object(server, 'AI_LAST_RESULT', None):
            folder = Path(directory)
            raw = folder / 'capture.iq.complex64'
            raw.write_bytes(bytes(8))
            metadata = {'mode': 'REAL', 'raw_path': str(raw.relative_to(ROOT)),
                        'config': {'frequency_hz': 100e6, 'sample_rate_sps': 1e6}}
            record = folder / 'record.json'
            record.write_text(json.dumps(metadata))
            status, body = self.request('POST', '/api/ai/radio', {'run_id': folder.name, 'mode': 'SIMULATED'})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['mode'], 'REAL')
            engine.analyze.assert_called_once_with(raw, mode='REAL', center_hz=100e6, sample_rate_sps=1e6)
            self.assertEqual(json.loads(self.request('GET', '/api/ai/status')[1])['last_analysis']['run_id'], folder.name)
            metadata['raw_path'] = 'data/settings.json'
            record.write_text(json.dumps(metadata))
            with mock.patch.object(server, 'safe_data_path', return_value=ROOT / 'data/settings.json'):
                self.assertEqual(self.request('POST', '/api/ai/radio', {'run_id': folder.name})[0], 400)
            self.assertEqual(self.request('POST', '/api/ai/radio', {'run_id': '../escape'})[0], 400)

    def test_monitor_lifecycle_without_implicit_radio_import_start(self):
        monitor = mock.Mock()
        monitor.snapshot.return_value = {'mode': 'REAL', 'status': 'MONITORING', 'channels': []}
        with mock.patch.object(server, 'MONITOR', monitor), mock.patch.object(server, 'MONITOR_ENABLED', True), mock.patch.object(server, 'DECODER_CACHE', {'status': 'UNAVAILABLE'}), mock.patch.object(server, 'DECODER_CHECKED', server.time.monotonic()):
            status, body = self.request('GET', '/api/monitor')
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)['monitor']['enabled'])
            monitor.start.assert_not_called()
            status, body = self.request('POST', '/api/monitor/stop', {})
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(body)['monitor']['enabled'])
            monitor.stop.assert_called_once_with(wait=True)
            with mock.patch.object(server, 'start_background_services') as start:
                self.assertEqual(self.request('POST', '/api/monitor/start', {})[0], 200)
            start.assert_called_once_with(receiver=server.ACTIVE_RECEIVER)

    def test_explicit_recording_uses_same_radio_lock(self):
        lock = mock.MagicMock()
        with mock.patch.object(server, 'RADIO_LOCK', lock), mock.patch.object(server, '_acquire_unlocked', return_value={'mode': 'REAL'}) as capture:
            self.assertEqual(server.acquire({'mode': 'REAL'}, {}), {'mode': 'REAL'})
            self.assertFalse(server.RADIO_REQUESTED.is_set())
            lock.__enter__.assert_called_once()
            lock.__exit__.assert_called_once()
            capture.assert_called_once_with({'mode': 'REAL'}, {})

    def test_recording_priority_cleared_on_error(self):
        def fail(config, job):
            self.assertTrue(server.RADIO_REQUESTED.is_set())
            raise RuntimeError('expected recording failure')
        with mock.patch.object(server, '_acquire_unlocked', side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, 'expected'):
                server.acquire({'mode': 'REAL'}, {})
        self.assertFalse(server.RADIO_REQUESTED.is_set())

    def test_native_assist_mode_is_explicit_boolean_and_receive_scope(self):
        with mock.patch.object(server, 'NATIVE_ASSIST', True), mock.patch.object(server, 'PROTOCOL_WAKE') as wake:
            self.assertEqual(self.request('POST', '/api/sensors/mode', {'allow_native_requests':'false'})[0],400)
            status, payload = self.request('POST', '/api/sensors/mode', {'allow_native_requests':False})
            self.assertEqual(status,200)
            self.assertFalse(json.loads(payload)['native_assisted_enabled'])
            wake.set.assert_called_once()
            caps=json.loads(self.request('GET','/api/status')[1])['capabilities']
            self.assertTrue(caps['receive_only'])
            self.assertTrue(caps['sdr_receive_only'])
            self.request('POST', '/api/sensors/mode', {'allow_native_requests':True})
            caps=json.loads(self.request('GET','/api/status')[1])['capabilities']
            self.assertFalse(caps['receive_only'])
            self.assertTrue(caps['sdr_receive_only'])

    def test_mission_routes_and_no_inferred_position(self):
        evidence = mock.Mock()
        evidence.snapshot.return_value = {'mode':'REAL', 'zones':[], 'poses':[], 'spatial_status':'NO_SYNCHRONIZED_POSE'}
        evidence.ingest_pose.return_value = {'x_m':1, 'y_m':2}
        evidence.ingest_bearings.return_value = {'status':'INDETERMINATE', 'human_presence':'UNKNOWN'}
        with mock.patch.object(server, 'MISSION', evidence), mock.patch.object(server, 'persist_mission'), mock.patch.object(server, 'journal_mission_input'), mock.patch.object(server, 'write_json'):
            status,payload=self.request('GET','/api/mission')
            self.assertEqual(status,200)
            self.assertEqual(json.loads(payload)['zones'],[])
            status,payload=self.request('POST','/api/mission/pose',{'x_m':1,'y_m':2})
            self.assertEqual(status,200)
            self.assertEqual(json.loads(payload)['human_presence'],'UNKNOWN')
            self.assertEqual(self.request('POST','/api/mission/bearings',{'source_key':'test'})[0],200)
            evidence.ingest_bearings.assert_called_once_with({'source_key':'test'})

    def test_mission_rejects_unproven_geometry(self):
        with mock.patch.object(server, 'MISSION', None):
            for path, body in (('/api/mission/pose',{'x_m':0,'y_m':0}),
                               ('/api/mission/pose',{'mode':'SIMULATED'}),
                               ('/api/mission/bearings',{'source_key':'tone','source_association':'FREQUENCY_ONLY'})):
                self.assertEqual(self.request('POST',path,body)[0],400)

    def test_mission_pose_and_bearings_persist_in_isolated_session(self):
        from mission_evidence import MissionEvidence
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(server,'ROOT',Path(temporary)), mock.patch.object(server,'MISSION',MissionEvidence()), mock.patch.object(server,'MISSION_SESSION','unit-test-session'):
            (Path(temporary)/'data').mkdir()
            pose={'timestamp_s':100,'x_m':0,'y_m':0,'frame_id':'unit-test-local',
                  'source':'unit-test fixture, not field telemetry','provenance':'OPERATOR_DECLARED','position_sigma_m':.5}
            self.assertEqual(self.request('POST','/api/mission/pose',pose)[0],200)
            bearings=[dict(timestamp_s=101+i,x_m=x,y_m=y,bearing_deg=angle,sigma_deg=2,
                           calibrated=True,mode='REAL',frame_id='unit-test-local',position_sigma_m=.5)
                      for i,(x,y,angle) in enumerate(((0,0,45),(20,0,315),(0,20,135)))]
            status,payload=self.request('POST','/api/mission/bearings',dict(source_key='test-reference',
                 source_association='CONTROLLED_REFERENCE',frame_id='unit-test-local',bearings=bearings))
            self.assertEqual(status,200)
            self.assertEqual(json.loads(payload)['status'],'RF_CONVERGENCE_TO_INSPECT')
            saved=json.loads((Path(temporary)/'data/missions/unit-test-session.json').read_text())
            self.assertEqual(saved['session_id'],'unit-test-session')
            self.assertEqual(saved['human_presence'],'UNKNOWN')
            self.assertEqual(len(saved['zones']),1)
            inputs=(Path(temporary)/'data/missions/unit-test-session_inputs.jsonl').read_text().splitlines()
            self.assertEqual([json.loads(line)['kind'] for line in inputs],['pose','bearings'])

    def test_rebind_and_csrf(self):
        for headers in ({'Host': 'attacker.test'}, {'Origin': 'https://evil.test'}, {'Sec-Fetch-Site': 'cross-site'}):
            self.assertEqual(self.request('GET', '/api/status', headers=headers)[0], 403)

    def test_cross_site_top_level_visit_does_not_allow_api_access(self):
        headers = {'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}
        self.assertEqual(self.request('GET', '/', headers=headers)[0], 200)
        self.assertEqual(self.request('GET', '/simple.html', headers=headers)[0], 200)
        self.assertEqual(self.request('GET', '/api/status', headers=headers)[0], 403)
        self.assertEqual(self.request('POST', '/api/automation/start', {}, headers=headers)[0], 403)

    def test_traversal_and_missing_asset(self):
        self.assertEqual(self.request('GET', '/api/download?path=../../etc/passwd')[0], 400)
        self.assertEqual(self.request('GET', '/../../README.md')[0], 404)
        self.assertEqual(self.request('GET', '/api/runs/..')[0], 400)

    def test_bad_json_shape_and_validation(self):
        for body in ([], {'gain_db': 'NaN'}, {'mode': 'TRANSMIT'}, {'duration_s': 999999}, {'gain_db': True}):
            self.assertEqual(self.request('POST', '/api/capture', body)[0], 400)

    def test_safe_symlink(self):
        path = ROOT / 'data' / 'escape-test'
        try:
            path.symlink_to('/etc/passwd')
            with self.assertRaises(ValueError):
                safe_data_path('data/escape-test')
        finally:
            path.unlink(missing_ok=True)

    def test_stream_size_limit(self):
        with self.assertRaises(ValueError):
            capture_config({'duration_s': 3600, 'sample_rate_sps': 4e6})

    def test_exponent_overflow_rejected(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.port)
        connection.request('POST', '/api/tracking', body='{"observations":[{"power_db":1e400}]}', headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
        connection.close()

    def test_actual_requested_rate_preserved(self):
        import tempfile
        from experiment_engine import record_experiment
        with tempfile.TemporaryDirectory() as folder:
            record = record_experiment(Path(folder), {'samples': 90000, 'requested_samples': 90000, 'status': 'COMPLETE', 'config': {'duration_s': .1, 'sample_rate_sps': 1000000}})
            self.assertEqual(record['status'], 'COMPLETE')
            self.assertEqual(record['samples_requested'], 90000)

    def test_headers(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.port)
        connection.request('GET', '/api/status')
        response = connection.getresponse()
        self.assertIn("frame-ancestors 'none'", response.getheader('Content-Security-Policy'))
        response.read()
        connection.close()

    def test_isac_only_explicit_local_run_and_replay_get(self):
        with mock.patch.object(server, 'nvidia_isac_report', return_value={'mode':'REPLAY','status':'NOT_RUN'}) as run:
            status, body = self.request('GET', '/api/lab/nvidia-isac')
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['mode'], 'REPLAY')
            run.assert_called_once_with()
            run.reset_mock()
            for payload in ({'action':'download'}, {'action':'run','path':'/tmp/untrusted'}):
                self.assertEqual(self.request('POST','/api/lab/nvidia-isac',payload)[0],400)
            run.assert_not_called()
            self.assertEqual(self.request('POST','/api/lab/nvidia-isac',{'action':'run'})[0],200)
            run.assert_called_once_with(run=True)
            run.reset_mock()
            self.assertEqual(self.request('POST','/api/lab/nvidia-isac',{'action':'compare'})[0],200)
            run.assert_called_once_with(compare=True)

    def test_guided_routes_delegate_only_server_owned_capture(self):
        with mock.patch.object(server,'guided_search') as get:
            search=get.return_value
            search.latest.return_value={'state':'IDLE'}
            self.assertEqual(json.loads(self.request('GET','/api/guided-search')[1])['state'],'IDLE')
            search.create.return_value={'state':'SOURCE_SELECTION','id':'fixture'}
            payload={'mode':'REAL','orientation_reference':'door'}
            self.assertEqual(self.request('POST','/api/guided-search',payload)[0],200)
            search.create.assert_called_once_with(payload)
            self.assertEqual(self.request('POST','/api/guided-search/measure',{'id':'fixture','power_db':-40})[0],400)
            self.assertEqual(self.request('POST','/api/guided-search/arrive',{'id':'fixture','x_m':4})[0],400)
            search.arrive.assert_not_called()
            search.arrive.return_value={'state':'MEASURE'}
            self.assertEqual(self.request('POST','/api/guided-search/arrive',{'id':'fixture'})[0],200)
            search.arrive.assert_called_once_with('fixture')

    def test_native_wifi_guidance_routes_never_request_sdr(self):
        batch={'mode':'REAL','source':'NATIVE_CONNECTED_WIFI','status':'MEASUREMENT_NOT_RENEWED','guidance_eligible':False,'samples':[]}
        with mock.patch.object(server,'guided_search') as get, \
             mock.patch('protocol_sensors.measure_connected_wifi', return_value=batch) as read, \
             mock.patch.object(server,'pluto_observer') as radio:
            search=get.return_value
            search.snapshot.return_value={'id':'fixture','measurement_source':'NATIVE_WIFI'}
            search.record_wifi_measurement.return_value={'id':'fixture','state':'INCONCLUSIVE','reason':'mesure non renouvelée'}
            status, body=self.request('POST','/api/guided-search/measure',{'id':'fixture'})
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)['state'],'INCONCLUSIVE')
            read.assert_called_once_with(server.ROOT)
            search.record_wifi_measurement.assert_called_once_with('fixture',batch)
            radio.assert_not_called()
            self.assertEqual(self.request('POST','/api/guided-search/measure',{'id':'fixture','bssid':'fake','rssi_dbm':-40})[0],400)
            search.report.return_value={'mode':'REAL','position_source':'OPERATOR_DECLARED_LOCAL_DISPLACEMENTS'}
            status, body=self.request('GET','/api/guided-search/report?id=fixture')
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)['position_source'],'OPERATOR_DECLARED_LOCAL_DISPLACEMENTS')
            search.report.assert_called_once_with('fixture')

    def test_wifi_permission_is_explicit_and_never_implicit_in_measurement(self):
        with mock.patch('protocol_sensors.request_wifi_location', return_value={'status':'PENDING','reason':'Répondre à macOS'}) as permission:
            self.assertEqual(self.request('POST','/api/guided-search/wifi-permission',{})[0],400)
            self.assertEqual(self.request('POST','/api/guided-search/wifi-permission',{'action':'request','bssid':'fake'})[0],400)
            permission.assert_not_called()
            status, body=self.request('POST','/api/guided-search/wifi-permission',{'action':'request'})
            self.assertEqual(status,200);self.assertEqual(json.loads(body)['status'],'PENDING')
            permission.assert_called_once_with()

    def test_native_wifi_complete_http_path_with_controlled_getter_batches(self):
        from datetime import datetime, timedelta, timezone
        from guided_search import GuidedSearch
        timeline=[datetime.now(timezone.utc)]
        powers=iter([-64,-54,-64,-64])
        def read(root):
            power=next(powers);start=timeline[0]+timedelta(seconds=.1)
            rows=[{'read_utc':(start+timedelta(seconds=i*.8)).isoformat(),'bssid':'00:11:22:33:44:55','channel':44,'rssi_dbm':power+offset,'noise_dbm':-90,'connected':True} for i,offset in enumerate([-1,0,1,0,0])]
            timeline[0]=start+timedelta(seconds=4)
            return {'mode':'REAL','source':'NATIVE_CONNECTED_WIFI','status':'OBSERVED','guidance_eligible':True,'samples':rows,'started_utc':rows[0]['read_utc'],'ended_utc':rows[-1]['read_utc']}
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch('guided_search.datetime',wraps=datetime) as clock, \
             mock.patch('protocol_sensors.measure_connected_wifi',side_effect=read), \
             mock.patch.object(server,'pluto_observer') as radio:
            clock.now.side_effect=lambda *args:timeline[0]
            service=GuidedSearch(temporary)
            with mock.patch.object(server,'guided_search',return_value=service):
                def call(action,payload):
                    status,body=self.request('POST','/api/guided-search'+action,payload)
                    self.assertEqual(status,200,body)
                    return json.loads(body)
                session=call('',{'mode':'REAL','measurement_source':'NATIVE_WIFI','orientation_reference':'Software fixture; not a physical walk','step_m':2})
                ident={'id':session['id']}
                self.assertEqual(call('/measure',ident)['state'],'MOVE_FORWARD')
                call('/arrive',ident)
                warmer=call('/measure',ident);self.assertEqual(warmer['state'],'CONTINUE');self.assertEqual(warmer['comparison']['change_db'],10)
                call('/arrive',ident)
                colder=call('/measure',ident);self.assertEqual(colder['state'],'RETURN_BEST');self.assertEqual(colder['target'],{'x_m':2.0,'y_m':0.0})
                call('/arrive',ident);self.assertEqual(call('/advance',ident)['state'],'TRY_LEFT')
                call('/arrive',ident);self.assertEqual(call('/measure',ident)['state'],'RETURN_BEST')
                call('/arrive',ident);self.assertEqual(call('/advance',ident)['state'],'TRY_RIGHT')
                status,body=self.request('GET','/api/guided-search/report?id='+session['id'])
                self.assertEqual(status,200);report=json.loads(body)
                self.assertEqual(len(report['session']['wifi_batches']),4)
                self.assertIsNone(report['distance_to_source_m'])
                self.assertEqual(report['position_provenance'],'OPERATOR_DECLARED_LOCAL_DISPLACEMENTS')
                radio.assert_not_called()



if __name__ == '__main__':
    unittest.main()
