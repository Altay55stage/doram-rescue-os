import json
import platform
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/protocol-sensors'))
import protocol_sensors as sensors


def native_result():
    return {'mode':'REAL','status':'REQUIRES_NATIVE_SCAN_OPT_IN',
        'native_requests_enabled':False,'sdr_transmit_enabled':False,
        'devices':[{'id':'0123456789abcdef0123','kind':'WIFI_ACCESS_POINT',
            'type_label':'Cached access point','rssi_dbm':-64,'last_seen_utc':None,
            'freshness':'UNKNOWN_CACHED_OBSERVATION','distance_m':123,
            'bssid':'DO_NOT_EXPORT','ssid':'DO_NOT_EXPORT','raw_payload':'DO_NOT_EXPORT'}],
        'sensors':{'ble':{'status':'REQUIRES_NATIVE_SCAN_OPT_IN'},'wifi':{'status':'OBSERVED'}},
        'counts':{'ble_advertisers':999}}


class NativeSensorsTests(unittest.TestCase):
    @unittest.skipUnless(platform.system() == 'Darwin' and shutil.which('swiftc'),
                         'Native helper fault injection requires the existing Apple Swift compiler')
    def test_blocked_wifi_cache_still_returns_bounded_doctor_result(self):
        # Exercise the real Swift deadline with a deliberately blocked CoreWLAN
        # entry point. Doctor never initializes Bluetooth or performs discovery.
        source = (ROOT/'services/protocol-sensors/NativeSensors.swift').read_text()
        signature = 'func cachedWifi(includeObservations: Bool) -> ([String: Any], [[String: Any]]) {'
        self.assertIn(signature, source)
        source = source.replace(signature, signature+'\n    Thread.sleep(forTimeInterval: 20)', 1)
        with tempfile.TemporaryDirectory(prefix='doram-cache-deadline-') as directory:
            folder = Path(directory)
            swift = folder/'NativeSensors.swift'
            swift.write_text(source)
            executable = folder/'native-sensors'
            subprocess.run([shutil.which('swiftc'), str(swift), '-O',
                '-framework', 'Foundation', '-framework', 'CoreBluetooth',
                '-framework', 'CoreWLAN', '-framework', 'CryptoKit',
                '-Xlinker', '-sectcreate', '-Xlinker', '__TEXT', '-Xlinker', '__info_plist',
                '-Xlinker', str(ROOT/'services/protocol-sensors/Info.plist'),
                '-o', str(executable)], check=True, capture_output=True, timeout=60)
            started = time.monotonic()
            process = subprocess.run([str(executable), '--doctor'], check=True,
                                     capture_output=True, timeout=6)
            elapsed = time.monotonic()-started
        result = sensors._sanitize_result(json.loads(process.stdout))
        self.assertLess(elapsed, 6)
        self.assertEqual(result['status'], 'CHECK_ONLY')
        self.assertEqual(result['sensors']['wifi']['status'], 'UNAVAILABLE')
        self.assertIn('deadline', result['sensors']['wifi']['note'])
        self.assertEqual(result['sensors']['ble']['status'], 'REQUIRES_NATIVE_SCAN_OPT_IN')
        self.assertEqual(result['devices'], [])
        self.assertFalse(result['native_requests_enabled'])

    def test_reject_invalid_scan_parameters(self):
        for duration in (True,float('nan'),float('inf'),0,31,'8'):
            with self.subTest(duration=duration), self.assertRaises(ValueError):sensors.scan(duration)
        with self.assertRaises(ValueError):sensors.scan(allow_native_requests='yes')

    def test_linux_is_honest_unavailable(self):
        with patch('protocol_sensors.platform.system',return_value='Linux'):
            r=sensors.scan()
        self.assertEqual(r['mode'],'REAL')
        self.assertEqual(r['devices'],[])
        self.assertEqual(r['sensors']['ble']['status'],'UNAVAILABLE')
        self.assertIn('not implemented',r['build']['note'])

    def test_privacy_whitelist_and_unknown_distance(self):
        r=sensors._sanitize_result(native_result())
        self.assertNotIn('DO_NOT_EXPORT',json.dumps(r))
        self.assertIsNone(r['devices'][0]['distance_m'])
        self.assertIsNone(r['devices'][0]['last_seen_utc'])
        self.assertEqual(r['counts'],{'ble_advertisers':0,'wifi_access_point_records':1})
        self.assertEqual(r['devices'][0]['freshness'],'UNKNOWN_CACHED_OBSERVATION')

    def test_lab_discovery_reports_callback_timing_without_causal_claim(self):
        fixture = native_result()
        fixture['status'] = 'OBSERVED'
        fixture['devices'] = [{'id':'0123456789abcdef0123','kind':'BLE_ADVERTISER'}]
        native_ble = fixture['sensors']['ble']
        native_ble.update(scan_started_utc='2026-12-24T12:00:00Z', scan_elapsed_s=3.7,
                          first_lab_discovery_after_scan_s=0.16, secret_uuid='DO_NOT_EXPORT')
        native = sensors._sanitize_result(fixture)
        scope = ('579176a4-4226-47d3-aa2a-0bd56605bab9', '45ff7c54-4702-405a-99e9-e1e2bcdb17fb')
        with patch.object(sensors, 'lab_ble_scope', return_value=scope), patch.object(sensors, '_run', return_value=native):
            report = sensors.scan_lab_ble()
        self.assertEqual(report['first_discovery_after_scan_s'], 0.16)
        self.assertEqual(report['scan_started_utc'], '2026-12-24T12:00:00+00:00')
        self.assertEqual(report['timing_scope'], 'COREBLUETOOTH_CALLBACK_NOT_RF_PACKET')
        self.assertIsNone(report['causal_response_confirmed'])
        self.assertNotIn('DO_NOT_EXPORT', json.dumps(native))
        native_ble['first_lab_discovery_after_scan_s'] = 4.2
        self.assertNotIn('first_lab_discovery_after_scan_s', sensors._sanitize_result(fixture)['sensors']['ble'])

    def test_reject_malformed_ids_and_fake_modes(self):
        r=native_result();r['devices'][0]['id']='aa:bb:cc:dd:ee:ff'
        with self.assertRaises(ValueError):sensors._sanitize_result(r)
        r=native_result();r['mode']='SIMULATED'
        with self.assertRaises(ValueError):sensors._sanitize_result(r)
        r=native_result();r['devices'][0]['rssi_dbm']=127
        with self.assertRaises(ValueError):sensors._sanitize_result(r)

    def test_default_never_enables_native_requests_and_salt_changes(self):
        class Process:
            returncode=0
            def __init__(self,*args,**kwargs):self.args=args;self.kwargs=kwargs
            def communicate(self,**kwargs):return json.dumps(native_result()).encode(),b''
            def poll(self):return 0
        with patch('protocol_sensors.build_helper',return_value={'status':'READY','executable':'/safe/helper'}), patch('protocol_sensors.subprocess.Popen',side_effect=Process) as launch:
            sensors.scan();sensors.scan()
            first,second=launch.call_args_list
        self.assertNotIn('--native-requests',first.args[0])
        self.assertNotEqual(first.kwargs['env']['DORAM_SENSOR_SALT'],second.kwargs['env']['DORAM_SENSOR_SALT'])

    def test_trusted_mission_salt_stable_private_and_validated(self):
        class Process:
            returncode=0
            def __init__(self,*args,**kwargs):pass
            def communicate(self,**kwargs):return json.dumps(native_result()).encode(),b''
            def poll(self):return 0
        salt = 'ab'*32
        with patch('protocol_sensors.build_helper',return_value={'status':'READY','executable':'/safe/helper'}), patch('protocol_sensors.subprocess.Popen',side_effect=Process) as launch:
            first = sensors.scan(identity_salt=salt)
            second = sensors.scan(identity_salt=salt)
            self.assertEqual(launch.call_args_list[0].kwargs['env']['DORAM_SENSOR_SALT'], salt)
            self.assertEqual(launch.call_args_list[1].kwargs['env']['DORAM_SENSOR_SALT'], salt)
            self.assertNotIn(salt, json.dumps([first,second]))
        for invalid in ('', 'AB'*32, 'z'*64, 'a'*63, 12, b'a'*64):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                sensors.scan(identity_salt=invalid)

    def test_explicit_native_request_flag_and_doctor_gate(self):
        class Process:
            returncode=0
            def __init__(self,*args,**kwargs):pass
            def communicate(self,**kwargs):return json.dumps(native_result()).encode(),b''
            def poll(self):return 0
        with patch('protocol_sensors.build_helper',return_value={'status':'READY','executable':'/safe/helper'}), patch('protocol_sensors.subprocess.Popen',side_effect=Process) as launch:
            sensors.scan(allow_native_requests=True)
            self.assertIn('--native-requests',launch.call_args.args[0])
            sensors.doctor()
            self.assertIn('--doctor',launch.call_args.args[0])
            self.assertNotIn('--native-requests',launch.call_args.args[0])

    def test_stopped_scan_does_not_launch_native_process(self):
        stop=threading.Event();stop.set()
        with patch('protocol_sensors.subprocess.Popen') as launch:
            result=sensors.scan(stop_event=stop)
            launch.assert_not_called()
        self.assertEqual(result['status'],'STOPPED')

    def test_lab_scan_cancelled_before_launch(self):
        scope = ('579176a4-4226-47d3-aa2a-0bd56605bab9', '45ff7c54-4702-405a-99e9-e1e2bcdb17fb')
        for cancel_during_build in (False, True):
            with self.subTest(cancel_during_build=cancel_during_build):
                stop = threading.Event()
                if not cancel_during_build:
                    stop.set()

                def build_and_cancel():
                    stop.set()
                    return {'status': 'READY', 'executable': '/safe/helper'}

                with patch.object(sensors, 'lab_ble_scope', return_value=scope), \
                     patch.object(sensors, 'build_helper', side_effect=build_and_cancel) as build, \
                     patch.object(sensors.subprocess, 'Popen') as launch:
                    result = sensors.scan_lab_ble(stop_event=stop)

                self.assertEqual(build.call_count, int(cancel_during_build))
                launch.assert_not_called()
                self.assertEqual(result['status'], 'STOPPED')
                self.assertTrue(result['stopped'])
                self.assertEqual(result['observation_count'], 0)
                self.assertIsNone(result['error'])

    def test_lab_scan_cancelled_after_launch_without_native_output(self):
        scope = ('579176a4-4226-47d3-aa2a-0bd56605bab9', '45ff7c54-4702-405a-99e9-e1e2bcdb17fb')
        stop = threading.Event()
        timeout = subprocess.TimeoutExpired('/safe/helper', 0.1)
        process = Mock(returncode=-15)
        process.communicate.side_effect = [timeout, (b'', b'')]
        process.poll.return_value = -15

        def launch_helper(*args, **kwargs):
            stop.set()
            return process

        with patch.object(sensors, 'lab_ble_scope', return_value=scope), \
             patch.object(sensors, 'build_helper', return_value={'status': 'READY', 'executable': '/safe/helper'}), \
             patch.object(sensors.subprocess, 'Popen', side_effect=launch_helper) as launch:
            result = sensors.scan_lab_ble(stop_event=stop)

        self.assertEqual(launch.call_args.args[0], ['/safe/helper', '--duration', '4', '--native-requests', '--lab-scope'])
        self.assertEqual(launch.call_args.kwargs['env']['DORAM_BLE_LAB_SERVICE'], scope[0])
        self.assertEqual(launch.call_args.kwargs['env']['DORAM_BLE_LAB_PERIPHERAL'], scope[1])
        process.terminate.assert_called_once_with()
        self.assertEqual(result['status'], 'STOPPED')
        self.assertTrue(result['stopped'])
        self.assertIsNone(result['error'])

    def test_launch_failure_has_explicit_error(self):
        with patch('protocol_sensors.build_helper',return_value={'status':'READY','executable':'/safe/helper'}), patch('protocol_sensors.subprocess.Popen',side_effect=OSError('unavailable')):
            r=sensors.scan()
        self.assertEqual(r['status'],'ERROR')
        self.assertEqual(r['devices'],[])

if __name__=='__main__':unittest.main()
