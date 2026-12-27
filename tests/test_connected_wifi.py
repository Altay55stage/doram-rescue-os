"""Connected AP getter quality checks; synthetic rows are software tests only."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import copy
import json
import subprocess
import sys
import unittest
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/protocol-sensors'))
import protocol_sensors as native

class ConnectedWifiTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.payload={'mode':'REAL','source':'NATIVE_CONNECTED_WIFI','samples':[
            {'read_utc':(self.now-timedelta(seconds=(4-i)*.8)).isoformat(),'connected':True,
             'bssid':'aa:bb:cc:dd:ee:ff','channel':44,'channel_band':'5GHZ',
             'frequency_hz':5220000000,'announced_width_hz':80000000,
             'rssi_dbm':v,'noise_dbm':-90} for i,v in enumerate([-65,-64,-64,-63,-64])]}
    def result(self): return native.summarize_connected_wifi(self.payload, self.now)
    def test_connected_source_statistics_and_no_rf_timestamp_claim(self):
        result=self.result();self.assertEqual(result['status'],'OBSERVED');self.assertTrue(result['guidance_eligible'])
        self.assertEqual(result['rssi_dbm'],-64);self.assertEqual(result['scatter_db'],0)
        self.assertEqual(result['snr_db'],26);self.assertEqual(result['bssid'],'aa:bb:cc:dd:ee:ff')
        self.assertFalse(result['rf_timestamp_known']);self.assertIsNone(result['rf_observed_utc'])
        self.assertEqual(result['timestamp_scope'],'GETTER_READ_TIME_NOT_RF_SAMPLE_TIME')
    def test_identical_getters_refuse_guidance(self):
        for row in self.payload['samples']:row['rssi_dbm']=-64
        result=self.result();self.assertEqual(result['status'],'MEASUREMENT_NOT_RENEWED');self.assertFalse(result['guidance_eligible'])
    def test_hidden_identity_and_roaming_are_distinct_refusals(self):
        original=copy.deepcopy(self.payload)
        for row in self.payload['samples']:row['bssid']=None
        self.assertEqual(self.result()['status'],'IDENTITY_UNAVAILABLE')
        self.payload=original;self.payload['samples'][3]['bssid']='aa:bb:cc:dd:ee:01'
        self.assertEqual(self.result()['status'],'ROAMING')
    def test_mid_getter_roaming_disconnect_and_channel_changes_refused(self):
        original=copy.deepcopy(self.payload)
        self.payload['samples'][2]['bssid_after_read']='aa:bb:cc:dd:ee:01'
        self.assertEqual(self.result()['status'],'ROAMING')
        self.payload=copy.deepcopy(original);self.payload['samples'][2]['connected']=False
        self.assertEqual(self.result()['status'],'DISCONNECTED')
        self.payload=original;self.payload['samples'][2].update(channel=48,frequency_hz=5240000000)
        self.assertEqual(self.result()['status'],'CHANNEL_CHANGED')
    def test_stale_future_or_same_time_not_fresh(self):
        self.assertEqual(native.summarize_connected_wifi(self.payload,self.now+timedelta(seconds=60))['status'],'STALE')
        self.assertEqual(native.summarize_connected_wifi(self.payload,self.now-timedelta(seconds=60))['status'],'STALE')
        self.payload['samples'][1]['read_utc']=self.payload['samples'][0]['read_utc']
        with self.assertRaises(ValueError):self.result()
    def test_noise_and_spread_quality_gate(self):
        original=copy.deepcopy(self.payload)
        for row in self.payload['samples']:row['noise_dbm']=-68
        self.assertEqual(self.result()['status'],'LOW_QUALITY')
        self.payload=original
        for i,row in enumerate(self.payload['samples']):row['rssi_dbm']=-100+i*10
        self.assertEqual(self.result()['status'],'UNSTABLE')
    def test_malformed_identity_level_grid_or_provenance_rejected(self):
        for key,value in [('bssid','invalid'),('rssi_dbm',float('nan')),('frequency_hz',2402000000),('announced_width_hz',1)]:
            with self.subTest(key=key):
                payload=copy.deepcopy(self.payload);payload['samples'][0][key]=value
                with self.assertRaises(ValueError):native.summarize_connected_wifi(payload,self.now)
        with self.assertRaises(ValueError):native.summarize_connected_wifi({'mode':'SIMULATED','source':'NATIVE_CONNECTED_WIFI','samples':self.payload['samples']},self.now)
    def test_native_launch_is_connected_only_and_never_rf_control(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            executable=Path(temp)/'DORaMSensors.app/Contents/MacOS/DORaMSensors'
            def launch(args, **kwargs):
                self.assertEqual(args[:3],['/usr/bin/open','-g','-n'])
                self.assertIn('--connected-wifi',args)
                self.assertNotIn('--native-requests',args);self.assertNotIn('--request-wifi-location',args)
                Path(args[-1]).write_text(json.dumps(self.payload))
                return subprocess.CompletedProcess(args,0,b'',b'')
            with patch.object(native,'build_helper',return_value={'status':'READY','executable':str(executable)}),patch.object(native.subprocess,'run',side_effect=launch):
                self.assertTrue(native.measure_connected_wifi(ROOT)['guidance_eligible'])
            self.assertEqual(list((Path(temp)/'connected_reads').glob('*.json')),[])
    def test_busy_and_failed_native_work_do_not_guide(self):
        import tempfile
        native._CONNECTED_WIFI_LOCK.acquire()
        try:self.assertEqual(native.measure_connected_wifi()['status'],'BUSY')
        finally:native._CONNECTED_WIFI_LOCK.release()
        with patch.object(native,'build_helper',return_value={'status':'UNAVAILABLE','note':'No native helper'}):
            self.assertFalse(native.measure_connected_wifi()['guidance_eligible'])
        with tempfile.TemporaryDirectory() as temp:
            executable=Path(temp)/'DORaMSensors.app/Contents/MacOS/DORaMSensors'
            with patch.object(native,'build_helper',return_value={'status':'READY','executable':str(executable)}),patch.object(native.subprocess,'run',side_effect=subprocess.TimeoutExpired([],10)):
                self.assertFalse(native.measure_connected_wifi()['guidance_eligible'])
        self.assertFalse(native._CONNECTED_WIFI_LOCK.locked())
    def test_permission_is_explicit_launchservices_and_does_not_read_coordinates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            app=Path(temp)/'DORaMSensors.app'
            executable=app/'Contents/MacOS/DORaMSensors';executable.parent.mkdir(parents=True)
            def launch(args, **kwargs):
                self.assertEqual(args[:2],['/usr/bin/open','-n'])
                self.assertIn('--request-wifi-location', args)
                path=Path(args[-1]);self.assertEqual(path.parent,Path(temp)/'permissions')
                path.write_text(json.dumps({'status':'AUTHORIZED','coordinates_requested':False}))
                return subprocess.CompletedProcess(args,0,b'',b'')
            with patch.object(native,'build_helper',return_value={'status':'READY','executable':str(executable)}),patch.object(native.subprocess,'run',side_effect=launch):
                result=native.request_wifi_location(ROOT)
            self.assertEqual(result['status'],'AUTHORIZED');self.assertFalse(result['coordinates_requested'])
        source=(ROOT/'services/protocol-sensors/NativeSensors.swift').read_text()
        self.assertNotIn('startUpdatingLocation()',source)
        self.assertNotIn('requestLocation()',source)

    def test_bounded_options(self):
        for opts in ({'samples':1},{'samples':True},{'interval_s':0},{'interval_s':float('inf')}):
            with self.assertRaises(ValueError):native.measure_connected_wifi(**opts)

if __name__=='__main__':unittest.main()
