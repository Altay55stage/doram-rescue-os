"""Software evidence only: synthetic fixtures do not validate RF localization."""
from pathlib import Path
import math
import sys
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packages/shared'))
import runtime
from search_missions import SearchMissions
from ble_decoder import PIN

class SearchMissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.store=SearchMissions(self.root)
    def tearDown(self): self.tmp.cleanup()
    def start(self,mode='SIMULATED',**kw): return self.store.create(dict(mode=mode,**kw))['id']
    def payload(self,x=0,y=0,source='a',power=-50,**kw):
        return {'position':{'x_m':x,'y_m':y,'accuracy_m':.1},'modules':['WIFI'],
                'observations':[dict(mode='SIMULATED',source_id=source,source_kind='WIFI_ACCESS_POINT',
                    power_db=power,scatter_db=1,captured_utc=datetime.now(timezone.utc).isoformat(),
                    configuration_key='fixed',quality={'eligible':True},**kw)]}
    def test_idle_and_persistence(self):
        self.assertEqual(self.store.snapshot()['status'],'IDLE')
        i=self.start();self.store.collect(i,self.payload())
        self.assertEqual(SearchMissions(self.root).snapshot(i)['sources'][0]['source_id'],'a')
    def test_multiple_emissions_not_multiple_sources(self):
        i=self.start()
        for p in (self.payload(),self.payload(2),self.payload(2,2)): self.store.collect(i,p)
        s=self.store.snapshot(i)
        self.assertEqual(len(s['sources']),1);self.assertEqual(s['sources'][0]['zone']['status'],'UNKNOWN')
        self.assertEqual(s['human_presence'],'UNKNOWN');self.assertIsNone(s['anchor'])
    def test_distinct_sources_not_merged(self):
        i=self.start()
        self.store.collect(i,self.payload(source='a'));self.store.collect(i,self.payload(source='b'))
        self.assertEqual(len(self.store.snapshot(i)['sources']),2)
    def test_unassigned_observations_preserved(self):
        i=self.start();s=self.store.collect(i,self.payload(source=None))
        self.assertEqual(len(s['sources']),0);self.assertEqual(s['events'][0]['association'],'UNKNOWN')
    def test_real_client_injection_refused_before_read(self):
        i=self.start('REAL')
        with self.assertRaises(ValueError): self.store.validate_collect(i,self.payload())
    def test_modes_cannot_mix(self):
        with self.assertRaises(ValueError): self.start('REPLAY')
    def test_invalid_positions_bounds_and_ids(self):
        i=self.start();p=self.payload();p['position']['x_m']=float('nan')
        with self.assertRaises(ValueError):self.store.collect(i,p)
        with self.assertRaises(ValueError):self.store.snapshot('../../settings')
        with self.assertRaises(ValueError):self.store.create({'bounds':{'min_x_m':1,'max_x_m':0,'min_y_m':0,'max_y_m':2}})
    def test_duplicate_capture_not_reassigned_to_new_pose(self):
        i=self.start();p=self.payload();self.store.collect(i,p);p['position']['x_m']=2
        s=self.store.collect(i,p);self.assertEqual(len(s['events']),1)
    def test_truth_and_human_confirmation_separate(self):
        i=self.start();self.store.collect(i,self.payload())
        s=self.store.set_truth(i,{'source_id':'a','position':{'x_m':3,'y_m':4}})
        self.assertEqual(s['sources'][0]['zone']['status'],'UNKNOWN')
        s=self.store.confirm(i,{'source_id':'a','status':'CONFIRMED','note':'Operator visually checked'})
        self.assertEqual(s['sources'][0]['human_presence'],'UNKNOWN')
        self.assertEqual(s['sources'][0]['confirmation']['status'],'CONFIRMED')
    def test_calibration_requires_separate_measurements(self):
        i=self.start();s=self.store.collect(i,self.payload())
        with self.assertRaises(ValueError):self.store.calibrate(i,{'observation_id':s['events'][0]['id'],'known_distance_m':2})
    def test_report_and_geographic_anchor_explicit(self):
        i=self.start(anchor={'latitude_deg':47,'longitude_deg':6,'accuracy_m':15,'x_axis_bearing_deg':90})
        self.store.collect(i,self.payload())
        r=self.store.report(i)
        self.assertIn('SIMULATED',r['html']);self.assertIn('<svg',r['svg'])
        self.assertTrue((self.root/r['paths']['json']).exists())
        self.assertEqual(r['snapshot']['anchor']['provenance'],'OPERATOR_DECLARED')
    def wifi(self,bssid='aa:bb:cc:dd:ee:ff',eligible=True):
        t=datetime.now(timezone.utc).isoformat()
        return {'mode':'REAL','status':'OBSERVED','guidance_eligible':eligible,'bssid':bssid,'ended_utc':t,
            'channel':44,'frequency_hz':5220000000,'announced_width_hz':80000000,'rssi_dbm':-64,'scatter_db':1,
            'samples':[{'bssid':bssid,'bssid_after_read':bssid,'connected':True,'channel':44,'read_utc':t,'rssi_dbm':-64+n%2} for n in range(5)]}
    def test_wifi_roaming_and_stale_refused(self):
        i=self.start('REAL');p={'position':{'x_m':0,'y_m':0},'modules':['WIFI']}
        w=self.wifi();s=self.store.collect(i,p,wifi=w);self.assertEqual(len(s['sources']),1)
        w=self.wifi('aa:bb:cc:dd:ee:01');s=self.store.collect(i,p,wifi=w);self.assertEqual(len(s['sources']),2)
        self.assertTrue(any(a['action']=='BSSID_CHANGED' for a in s['audit']))
        w=self.wifi();w['samples'][0]['bssid_after_read']='aa:bb:cc:dd:ee:01'
        s=self.store.collect(i,p,wifi=w);self.assertIsNone(s['events'][-1]['source_id'])
        w=self.wifi();w['ended_utc']='2020-01-01T00:00:00+00:00'
        s=self.store.collect(i,p,wifi=w);self.assertFalse(s['events'][-1]['quality']['eligible'])
    def test_calibrated_zone_and_independent_error(self):
        import math
        i=self.start()
        for d in (1,2,4):
            p=self.payload(x=d,y=-4,power=-40-20*math.log10(d));p['purpose']='CALIBRATION'
            s=self.store.collect(i,p)
            self.store.calibrate(i,{'observation_id':s['events'][-1]['id'],'known_distance_m':d})
        for x,y in ((0,0),(6,0),(0,6),(6,6)):
            self.store.collect(i,self.payload(x,y,power=-40-20*math.log10(math.hypot(x-2,y-2))))
        before=self.store.snapshot(i)['sources'][0]['zone']
        self.assertEqual(before['status'],'ESTIMATED')
        s=self.store.set_truth(i,{'source_id':'a','position':{'x_m':2,'y_m':2}})
        self.assertEqual(s['sources'][0]['zone']['estimate'],before['estimate'])
        self.assertLess(s['sources'][0]['evaluation']['error_m'],.1)
        self.assertTrue(s['sources'][0]['evaluation']['covered'])

    def test_initial_disk_in_live_snapshot_disappears_on_replay(self):
        # A controlled fixture exercises the live receipt schema with no RF acquisition.
        ident = self.start('REAL')
        request = {'position': {'x_m': 0, 'y_m': 0, 'accuracy_m': .1}, 'modules': ['WIFI']}
        for distance in (1, 2, 5, 10):
            wifi = self.wifi()
            wifi['rssi_dbm'] = -40 - 20 * math.log10(distance)
            state = self.store.collect(ident, request | {'purpose': 'CALIBRATION'}, wifi=wifi)
            self.store.calibrate(ident, {'observation_id': state['events'][-1]['id'], 'known_distance_m': distance})
        wifi = self.wifi()
        wifi['rssi_dbm'] = -54
        state = self.store.collect(ident, request, wifi=wifi, receiver_provenance='MEASURED_TELEMETRY')
        self.assertEqual(state['sources'][0]['zone']['status'], 'UNKNOWN')
        self.assertEqual(state['sources'][0]['initial_zone']['status'], 'CONDITIONAL_INITIAL')
        self.assertEqual(state['sources'][0]['initial_zone']['receiver_center']['provenance'], 'MEASURED_TELEMETRY')
        self.assertEqual(state['zones'], [])
        replay = self.store.create({'mode': 'REPLAY', 'source_mission_id': ident})
        self.assertIsNone(replay['sources'][0]['initial_zone'])

    def test_bad_historical_row_does_not_poison_new_estimate(self):
        import math
        i=self.start()
        for d in (1,2,4):
            p=self.payload(x=d,y=-4,power=-40-20*math.log10(d));p['purpose']='CALIBRATION'
            s=self.store.collect(i,p)
            self.store.calibrate(i,{'observation_id':s['events'][-1]['id'],'known_distance_m':d})
        self.store.collect(i,self.payload(1,1,power=-20))
        m=self.store._load(i);m['events'][-1]['quality']['eligible']=False;self.store._save(m)
        for x,y in ((0,0),(6,0),(0,6),(6,6)):
            self.store.collect(i,self.payload(x,y,power=-40-20*math.log10(math.hypot(x-2,y-2))))
        m=self.store._load(i)
        # REAL clock filtering tested without claiming these fixtures are real RF.
        for row in m['events']+m['calibration']:row['mode']='REAL'
        m['mode']='REAL';m['events'][3]['captured_utc']='2020-01-01T00:00:00+00:00'
        self.store._save(m)
        s=self.store.snapshot(i)['sources'][0]
        self.assertEqual(s['zone']['status'],'ESTIMATED')
        self.assertEqual(s['excluded_count'],1)
        self.assertEqual(len(self.store.snapshot(i)['events']),8)
    def test_replay_imports_archived_real_only_and_cannot_collect(self):
        i=self.start('REAL');p={'position':{'x_m':0,'y_m':0},'modules':['WIFI']}
        real=self.store.collect(i,p,wifi=self.wifi())
        replay=self.store.create({'mode':'REPLAY','source_mission_id':i})
        self.assertEqual(replay['events'][0]['evidence_sha256'],real['events'][0]['evidence_sha256'])
        self.assertEqual(replay['events'][0]['captured_utc'],real['events'][0]['captured_utc'])
        self.assertEqual(replay['events'][0]['original_mode'],'REAL')
        self.assertEqual(replay['sources'][0]['freshness'],'REPLAY_ARCHIVED_ELIGIBLE')
        with self.assertRaises(ValueError):self.store.collect(replay['id'],p)
        sim=self.start()
        with self.assertRaises(ValueError):self.store.create({'mode':'REPLAY','source_mission_id':sim})
    def test_mission_constraint_requires_justification(self):
        with self.assertRaises(ValueError):self.start(mission_constraints={'search_relevance':1})
        with self.assertRaises(ValueError):self.start(mission_constraints={'search_relevance':2,'justification':'Known search area'})
        i=self.start(mission_constraints={'search_relevance':.5,'justification':'Known search area'})
        self.assertEqual(self.store.snapshot(i)['mission_constraints']['search_relevance'],.5)

    def test_strict_mutation_keys(self):
        with self.assertRaises(ValueError):self.store.create({'extra':1})
        i=self.start()
        for method in ('calibrate','set_truth','confirm'):
            with self.assertRaises(ValueError):getattr(self.store,method)(i,{'extra':1})
        p=self.payload(source=23)
        with self.assertRaises(ValueError):self.store.collect(i,p)

    def test_ble_scope_no_crossscan_merge(self):
        i=self.start('REAL');p={'position':{'x_m':0,'y_m':0},'modules':['BLUETOOTH','SDR']}
        for scope in ('scan1','scan2'):
            self.store.collect(i,p,native={'mode':'REAL','identity_scope':scope,'devices':[{'id':'pseudonym','kind':'BLE_ADVERTISER','last_seen_utc':datetime.now(timezone.utc).isoformat(),'rssi_dbm':-60}]},radio={'captured_utc':datetime.now(timezone.utc).isoformat()})
        s=self.store.snapshot(i);self.assertEqual(len(s['sources']),2)
        self.assertTrue(all(x['zone']['status']=='UNKNOWN' for x in s['sources']))
        self.assertEqual(sum(r['source_id'] is None for r in s['events']),0)
        self.assertEqual(len(s['incidents']),2)

    def test_auto_wifi_cache_rows_are_unpositioned_and_sensor_failures_are_reported(self):
        i = self.start('REAL')
        p = {'position': {'x_m': 2, 'y_m': 4}, 'modules': ['WIFI', 'BLUETOOTH', 'SDR']}
        stamp = datetime.now(timezone.utc).isoformat()
        wifi = {'kind': 'WIFI_ACCESS_POINT', 'observed_at_utc': stamp, 'last_seen_utc': stamp,
                'channel': 44, 'frequency_hz': 5_220_000_000, 'announced_width_hz': 80_000_000, 'rssi_dbm': -62}
        native = {'mode': 'REAL', 'identity_scope': 'fixture-cache', 'devices': [
            dict(wifi, id='a' * 20, identity_redacted_by_os=False),
            dict(wifi, id='b' * 20, identity_redacted_by_os=True)]}
        self.assertEqual(self.store.collect(i, p, native=native)['events'], [])
        sensor_states = {'bluetooth': {'status': 'ERROR', 'error': 'Adapter unavailable'}}
        s = self.store.collect(i, p, native=dict(native, include_wifi_cache=True), sensor_states=sensor_states)
        known, redacted = s['events']
        self.assertEqual(known['source_id'], 'wifi-cache:fixture-cache:' + 'a' * 20)
        self.assertIsNone(redacted['source_id'])
        self.assertEqual(len(s['sources']), 1)
        for row in s['events']:
            self.assertIsNone(row['captured_utc'])
            self.assertIsNone(row['position'])
            self.assertIsNone(row['measured_width_hz'])
            self.assertEqual(row['retrieved_utc'], stamp)
            self.assertEqual(row['announced_width_hz'], 80_000_000)
            self.assertEqual(row['power_unit'], 'dBm')
            self.assertFalse(row['quality']['eligible'])
        self.assertEqual(s['sources'][0]['positions'], 0)
        self.assertEqual(s['sources'][0]['zone']['status'], 'UNKNOWN')
        self.assertEqual(s['audit'][-1]['position']['y_m'], 4)
        self.assertEqual(self.store.report(i)['snapshot']['audit'][-1]['sensor_states'], sensor_states)

    def radio(self):
        now = datetime.now(timezone.utc)
        return {'mode': 'REAL', 'stale': False,
                'measurement_started_utc': (now - timedelta(seconds=1)).isoformat(),
                'latest': {'captured_utc': now.isoformat(), 'capture_id': 'fixture-pluto',
                           'iq_sha256': 'a' * 64, 'power_relative_db': -42, 'nominal_duration_s': 0.1,
                           'settings': {'frequency_hz': 2_402_000_000, 'rf_bandwidth_hz': 4_000_000},
                           'candidates': [{'center_hz': 2_402_000_000, 'width_hz': 800_000,
                                           'bandwidth_valid': True, 'above_floor_db': 7},
                                          {'center_hz': 2_404_000_000, 'width_hz': 100_000,
                                           'bandwidth_valid': False, 'above_floor_db': 8}]}}

    def test_only_same_capture_ble_evidence_enriches_existing_position(self):
        i = self.start('REAL')
        p = {'position': {'x_m': 2, 'y_m': 0}, 'modules': ['SDR']}
        radio = self.radio()
        latest = radio['latest']
        result = {'mode': 'REAL', 'source': 'PLUTO_IQ_DERIVED_OFFLINE', 'source_iq_sha256': 'b' * 64,
                  'source_capture_id': latest['capture_id'], 'source_capture_utc': latest['captured_utc'],
                  'decoder': 'alphafox02/blue-dragon', 'source_commit': PIN,
                  'crc_validation': 'DECODER_FLAGS_AND_INDEPENDENT_ADVERTISING_CRC24',
                  'raw_iq_modified': False, 'native_bluetooth_used': False,
                  'decoded_crc_packets': 1, 'advertising_packets': 1,
                  'sources': [{'packet_count': 1, 'packet_types': {'ADV_IND': 1}}]}
        decoded = {'status': 'READY', 'stale': False, 'busy': False, 'result': result}
        self.assertNotIn('decoded', self.store.collect(i, p, radio=radio, decoded=decoded)['events'][0])
        p['position']['x_m'] = 5
        result['source_iq_sha256'] = latest['iq_sha256']
        s = self.store.collect(i, p, radio=radio, decoded=decoded)
        self.assertEqual(len(s['events']), 1)
        row = s['events'][0]
        self.assertEqual(row['decoded']['protocol'], 'BLE')
        self.assertEqual(row['decoded']['connection_state'], 'UNKNOWN')
        self.assertEqual(row['position']['x_m'], 2)
        self.assertIsNone(row['source_id'])
        self.assertFalse(row['quality']['eligible'])
        self.assertEqual(row['duration_s'], 0.1)
        self.assertEqual(row['spectral_candidates'][0]['measured_width_hz'], 800_000)
        self.assertIsNone(row['spectral_candidates'][1]['measured_width_hz'])

    def test_usrp_records_monitor_provenance(self):
        i = self.start('REAL')
        p = {'position': {'x_m': 0, 'y_m': 0}, 'modules': ['SDR']}
        radio = self.radio()
        radio['latest'] = {'captured_utc': radio['latest']['captured_utc'], 'power_relative_db': -48,
                           'receiver_sensor': 'USRP_B200MINI', 'samples': 10_000,
                           'settings': {'frequency_hz': 2_437_000_000, 'sample_rate_sps': 1_000_000, 'bandwidth_hz': 1_000_000}}
        row = self.store.collect(i, p, radio=radio)['events'][0]
        self.assertEqual(row['sensor'], 'USRP_B200MINI')
        self.assertEqual(row['receiver_bandwidth_hz'], 1_000_000)
        self.assertEqual(row['duration_s'], .01)
        self.assertEqual(row['power_unit'], 'dBFS')
        self.assertIsNone(row['measured_width_hz'])
        self.assertIsNone(row['capture_sha256'])

if __name__=='__main__':unittest.main()
