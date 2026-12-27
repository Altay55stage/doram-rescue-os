"""Software-controlled batches test the native branch, not physical RF accuracy."""
from datetime import datetime, timedelta, timezone
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packages/shared'))
import runtime
from guided_search import GuidedSearch

BSSID='00:11:22:33:44:55'

class GuidedWifiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.service=GuidedSearch(self.root)
        self.session=self.service.create({'mode':'REAL','measurement_source':'NATIVE_WIFI','orientation_reference':'Door straight ahead','step_m':2})
    def tearDown(self):self.temp.cleanup()
    def batch(self,power=-64,*,bssid=BSSID,channel=44,constant=False):
        now=datetime.now(timezone.utc);start=now-timedelta(seconds=4)
        # Simulate the five seconds spent reading the getters after arrival.
        path=self.service._path(self.session['id']);obj=json.loads(path.read_text());obj['measurement_started_utc']=(start-timedelta(seconds=1)).isoformat();path.write_text(json.dumps(obj))
        levels=[power]*5 if constant else [power-1,power,power+1,power,power]
        rows=[{'read_utc':(start+timedelta(seconds=i*.8)).isoformat(),'bssid':bssid,'channel':channel,'rssi_dbm':v,'noise_dbm':-90,'connected':True,'frequency_hz':5220e6,'announced_width_hz':80e6} for i,v in enumerate(levels)]
        return {'mode':'REAL','source':'NATIVE_CONNECTED_WIFI','status':'OBSERVED','guidance_eligible':True,'samples':rows,'started_utc':start.isoformat(),'ended_utc':now.isoformat(),'rf_timestamp_known':False}
    def measure(self,power,**kwargs):return self.service.record_wifi_measurement(self.session['id'],self.batch(power,**kwargs))
    def arrive(self):return self.service.arrive(self.session['id'])
    def test_create_and_full_forward_reverse_left_right_persistent_report(self):
        self.assertEqual(self.session['state'],'BASELINE');self.assertIsNone(self.session['physical_session_id'])
        result=self.measure(-64);self.assertEqual(result['state'],'MOVE_FORWARD');self.assertEqual(result['target'],{'x_m':2.,'y_m':0.})
        self.arrive();result=self.measure(-54);self.assertEqual(result['state'],'CONTINUE');self.assertEqual(result['comparison']['change_db'],10)
        self.arrive();result=self.measure(-64);self.assertEqual(result['state'],'RETURN_BEST');self.assertEqual(result['target'],{'x_m':2.,'y_m':0.})
        self.arrive();result=self.service.advance(self.session['id']);self.assertEqual(result['state'],'TRY_LEFT')
        self.arrive();result=self.measure(-64);self.assertEqual(result['state'],'RETURN_BEST')
        self.arrive();result=self.service.advance(self.session['id']);self.assertEqual(result['state'],'TRY_RIGHT');self.assertEqual(result['target'],{'x_m':2.,'y_m':-2.})
        report=self.service.report(self.session['id']);self.assertEqual(len(report['session']['wifi_batches']),4)
        self.assertIsNone(report['distance_to_source_m']);self.assertEqual(report['position_provenance'],'OPERATOR_DECLARED_LOCAL_DISPLACEMENTS')
        self.assertTrue((self.root/'data/guided_search'/('report_'+self.session['id']+'.json')).exists())
        loaded=GuidedSearch(self.root).snapshot(self.session['id']);self.assertEqual(loaded['native_source']['bssid'],BSSID)
        self.assertEqual(loaded['last_wifi_batch']['samples'][0]['channel'],44)
    def test_first_measurement_even_strong_has_no_estimated_direction(self):
        first=self.measure(-41)
        self.assertEqual(first['state'],'MOVE_FORWARD')
        self.assertEqual(first['direction_status'],'UNKNOWN_EXPLORATORY')
        self.assertEqual(first['label'],'DÉPLACEMENT TEST')
        self.assertIn('Direction inconnue',first['reason'])
        self.assertIn('-41',first['reason'])
        self.arrive();warmer=self.measure(-31)
        self.assertEqual(warmer['state'],'CONTINUE')
        self.assertEqual(warmer['direction_status'],'RSSI_TREND')

    def test_constant_values_refuse_and_fresh_varying_batch_recovers(self):
        result=self.measure(-64,constant=True);self.assertEqual(result['state'],'INCONCLUSIVE');self.assertIsNone(result['target']);self.assertIn('non renouvelée',result['reason'])
        self.assertFalse(result['last_wifi_batch']['accepted'])
        result=self.measure(-64);self.assertEqual(result['state'],'MOVE_FORWARD');self.assertEqual(len(result['wifi_batches']),2)
    def test_nonsignificant_change_retains_readings_without_guiding(self):
        self.measure(-64);self.arrive();result=self.measure(-63)
        self.assertEqual(result['state'],'INCONCLUSIVE');self.assertFalse(result['comparison']['significant']);self.assertIsNone(result['target'])
        result=self.measure(-54);self.assertEqual(result['state'],'CONTINUE')
    def test_roaming_requires_new_search_never_compares_other_bssid(self):
        self.measure(-64);self.arrive();result=self.measure(-54,bssid='aa:bb:cc:dd:ee:ff')
        self.assertEqual(result['state'],'SIGNAL_LOST');self.assertIsNone(result['target']);self.assertIsNone(result['best']);self.assertTrue(result['wifi_restart_required'])
        result=self.measure(-50);self.assertEqual(result['state'],'SIGNAL_LOST');self.assertIsNone(result['target'])
    def test_channel_switch_and_within_batch_roaming(self):
        self.measure(-64);self.arrive();result=self.measure(-54,channel=48)
        self.assertEqual(result['last_wifi_batch']['acceptance_status'],'CHANNEL_CHANGED')
        self.setUpFresh()
        batch=self.batch();batch['samples'][2]['bssid']='aa:bb:cc:dd:ee:ff'
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertEqual(result['last_wifi_batch']['acceptance_status'],'ROAMING')
    def setUpFresh(self):
        self.session=self.service.create({'mode':'REAL','measurement_source':'NATIVE_WIFI','orientation_reference':'Door'})
    def test_missing_identity_and_disconnection(self):
        result=self.measure(-64,bssid=None);self.assertEqual(result['state'],'SIGNAL_LOST');self.assertIsNone(result['native_source'])
        batch=self.batch();batch['samples'][-1]['connected']=False
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertEqual(result['last_wifi_batch']['acceptance_status'],'DISCONNECTED')
        result=self.measure(-64);self.assertEqual(result['state'],'MOVE_FORWARD')
    def test_stale_and_prearrival_and_duplicate_readings(self):
        batch=self.batch();batch['samples'][0]['read_utc']=(datetime.now(timezone.utc)-timedelta(seconds=30)).isoformat()
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertEqual(result['last_wifi_batch']['acceptance_status'],'STALE')
        batch=self.batch();batch['samples'][1]['read_utc']=batch['samples'][0]['read_utc']
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertEqual(result['last_wifi_batch']['acceptance_status'],'STALE')
        batch=self.batch();path=self.service._path(self.session['id']);obj=json.loads(path.read_text());obj['measurement_started_utc']=datetime.now(timezone.utc).isoformat();path.write_text(json.dumps(obj))
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertEqual(result['last_wifi_batch']['acceptance_status'],'STALE')
    def test_stored_arrow_expires_after_long_walk_then_new_baseline(self):
        self.measure(-64);path=self.service._path(self.session['id']);obj=json.loads(path.read_text());obj['wifi_last_read_utc']=(datetime.now(timezone.utc)-timedelta(seconds=61)).isoformat();path.write_text(json.dumps(obj))
        result=self.service.snapshot(self.session['id']);self.assertEqual(result['state'],'SIGNAL_LOST');self.assertIsNone(result['target']);self.assertIsNone(result['best'])
        with self.assertRaises(ValueError):self.arrive()
        result=self.measure(-54);self.assertEqual(result['state'],'MOVE_FORWARD')
    def test_quality_instability_and_untrusted_result_refused(self):
        batch=self.batch();batch['samples'][0]['noise_dbm']=-65
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertEqual(result['last_wifi_batch']['acceptance_status'],'LOW_SNR')
        batch=self.batch();batch['samples'][0]['rssi_dbm']=-110
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertFalse(result['last_wifi_batch']['accepted'])
        batch=self.batch();batch['guidance_eligible']=False
        result=self.service.record_wifi_measurement(self.session['id'],batch);self.assertIsNone(result['target'])
        batch=self.batch();batch['source']='browser'
        with self.assertRaises(ValueError):self.service.record_wifi_measurement(self.session['id'],batch)
    def test_within_read_roaming_and_driver_status_latch_restart(self):
        self.measure(-64);self.arrive()
        batch=self.batch(-54);batch['samples'][0]['bssid_after_read']='aa:bb:cc:dd:ee:ff'
        result=self.service.record_wifi_measurement(self.session['id'],batch)
        self.assertTrue(result['wifi_restart_required']);self.assertIsNone(result['best'])
        self.setUpFresh();batch=self.batch();batch['status']='CHANNEL_CHANGED';batch['guidance_eligible']=False
        result=self.service.record_wifi_measurement(self.session['id'],batch)
        self.assertTrue(result['wifi_restart_required']);self.assertIsNone(result['target'])
    def test_missing_noise_and_instant_repeated_getters_refused(self):
        batch=self.batch();batch['samples'][0]['noise_dbm']=None
        result=self.service.record_wifi_measurement(self.session['id'],batch)
        self.assertEqual(result['last_wifi_batch']['acceptance_status'],'INVALID_QUALITY')
        batch=self.batch();batch['samples'][1]['read_utc']=(datetime.fromisoformat(batch['samples'][0]['read_utc'])+timedelta(milliseconds=5)).isoformat()
        result=self.service.record_wifi_measurement(self.session['id'],batch)
        self.assertEqual(result['last_wifi_batch']['acceptance_status'],'STALE')

    def test_native_never_reuses_sdr_or_accepts_measurements_while_moving(self):
        with self.assertRaises(ValueError):self.service.advance(self.session['id'])
        self.measure(-64)
        with self.assertRaises(ValueError):self.service.record_wifi_measurement(self.session['id'],self.batch())
        with self.assertRaises(ValueError):self.service.create({'mode':'SIMULATED','measurement_source':'NATIVE_WIFI','orientation_reference':'Door'})

if __name__=='__main__':unittest.main()
