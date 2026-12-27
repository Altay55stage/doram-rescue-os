"""Server-owned I/Q binding tests. Fixtures are synthetic, never RF evidence."""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packages/shared'))
import runtime
from capture_binding import capture_observation, bound_ble_advertising
from ble_decoder import PIN
from physical_experiments import PhysicalExperiments
from radio_guidance import band_level
from rescue_workflow import RescueWorkflow


class CaptureBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=PhysicalExperiments(self.root);self.workflow=RescueWorkflow(self.root)
        folder=self.root/'data/pluto/capture-fixture';folder.mkdir(parents=True)
        self.path=folder/'iq.npy'
        self.values=self.iq()
        np.save(self.path,self.values)
        now=datetime.now(timezone.utc)-timedelta(seconds=1)
        self.latest={'captured_utc':now.isoformat(),'sample_count':len(self.values),
                     'iq_path':str(self.path.relative_to(self.root)),
                     'iq_sha256':hashlib.sha256(self.path.read_bytes()).hexdigest(),
                     'quality':{'clipping_detected':False},
                     'settings':{'frequency_hz':2400e6,'sample_rate_sps':4e6,
                                 'rf_bandwidth_hz':4e6,'gain_db':20,'gain_mode':'manual'}}
        self.radio={'mode':'REAL','status':'CAPTURING','running':True,'stale':False,'last_error':None,'latest':self.latest}

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def iq():
        n=524288;rate=4e6;rng=np.random.default_rng(20261209)
        values=.0001*(rng.standard_normal(n)+1j*rng.standard_normal(n))
        t=np.arange(n)/rate
        # First 32 frames are noise only, followed by a known software fixture burst.
        values[65536:458752]+=.03*np.exp(2j*np.pi*1e6*t[65536:458752])
        return values.astype(np.complex64)

    def session(self,kind='RF_DETECTION',mode='REAL',identified=True,tracking=None):
        config={'mode':mode,'kind':kind,'source_id':'lab-fixture'}
        if identified:
            config['source_identity']={'method':'CONTROLLED_FIXTURE','evidence':'operator controlled laboratory fixture'}
        if tracking:
            config['tracking_band']=tracking
        return self.store.create(config)['id']

    def request(self,ident,**values):
        result={'session_id':ident,'position':{'x_m':0.,'y_m':0.},
                'truth':{'source_present':True,'bluetooth_state':'BLE_CONNECTED_TRAFFIC'},
                'source_attribution':{'method':'CONTROLLED_ON_OFF','evidence':'independent on/off protocol'}}
        result.update(values);return result

    def decoded_fixture(self):
        # Software-only worker-contract fixture: never a measured RF claim.
        return {'status':'READY','stale':False,'busy':False,'result':{
            'mode':'REAL','source':'PLUTO_IQ_DERIVED_OFFLINE',
            'source_iq_sha256':self.latest['iq_sha256'],
            'source_capture_id':self.latest['capture_id'],
            'source_capture_utc':self.latest['captured_utc'],
            'decoder':'alphafox02/blue-dragon','source_commit':PIN,
            'crc_validation':'DECODER_FLAGS_AND_INDEPENDENT_ADVERTISING_CRC24',
            'raw_iq_modified':False,'native_bluetooth_used':False,
            'decoded_crc_packets':1,'advertising_packets':1,
            'sources':[{'packet_count':1,'packet_types':{'ADV_IND':1}}]}}

    def test_only_same_capture_independently_crc_checked_ble_advertising_bound(self):
        self.latest['capture_id']='capture-software-fixture'
        ident=self.session(kind='BLUETOOTH')
        snapshot=self.decoded_fixture()
        original=copy.deepcopy(snapshot)
        result=capture_observation(self.store,self.workflow,self.radio,self.request(ident),
                                   decoded_evidence=snapshot)
        row=result['observations'][0]
        self.assertEqual(row['bluetooth_classification']['state'],'BLE_ADVERTISING')
        self.assertEqual(row['bluetooth_classification']['connection_state'],'UNKNOWN')
        self.assertEqual(row['decoded']['capture_sha256'],self.latest['iq_sha256'])
        self.assertEqual(row['decoded']['classic_state'],'UNKNOWN')
        self.assertNotIn('sources',row['decoded'])
        self.assertEqual(snapshot,original)

    def test_stale_mismatched_incomplete_and_other_pdus_do_not_classify(self):
        self.latest['capture_id']='capture-software-fixture'
        snapshot=self.decoded_fixture()
        deltas=[{'status':'STALE'},{'stale':True},{'busy':True},{'result':None}]
        for delta in deltas:
            with self.subTest(delta=delta):
                self.assertIsNone(bound_ble_advertising(snapshot|delta,self.latest,self.latest['iq_sha256']))
        report=snapshot['result']
        deltas=[{'source_iq_sha256':'a'*64},{'source_capture_id':'capture-other'},
                {'source_capture_utc':'2026-01-01T00:00:00+00:00'},
                {'source':'NATIVE_BLE'},{'source_commit':'unknown'},
                {'crc_validation':'FLAGS_ONLY'},{'decoded_crc_packets':0},
                {'advertising_packets':True},{'raw_iq_modified':True},
                {'native_bluetooth_used':True},{'sources':[]},
                {'sources':[{'packet_count':1,'packet_types':{'SCAN_REQ':1}}]},
                {'sources':[{'packet_count':1,'packet_types':{'ADV_EXT_IND':1}}]},
                {'sources':[{'packet_count':1,'packet_types':{'ADV_IND':True}}]},
                {'sources':[{'packet_count':1,'packet_types':{'ADV_IND':2}}]}]
        for delta in deltas:
            with self.subTest(delta=delta):
                self.assertIsNone(bound_ble_advertising(snapshot|{'result':report|delta},self.latest,self.latest['iq_sha256']))
        for missing in report:
            if missing=='sources':continue
            altered=copy.deepcopy(report);del altered[missing]
            with self.subTest(missing=missing):
                self.assertIsNone(bound_ble_advertising(snapshot|{'result':altered},self.latest,self.latest['iq_sha256']))

    def test_hash_verified_raw_power_and_same_iq_detector_decisions(self):
        ident=self.session()
        result=capture_observation(self.store,self.workflow,self.radio,self.request(ident))
        row=result['observations'][0]
        expected=10*np.log10(np.mean(np.abs(self.values[32768:])**2))
        self.assertAlmostEqual(row['power_db'],float(expected),places=4)
        self.assertEqual(row['capture_sha256'],self.latest['iq_sha256'])
        self.assertEqual(hashlib.sha256((self.root/row['capture_path']).read_bytes()).hexdigest(),row['capture_sha256'])
        self.assertTrue(row['integrity_verified'])
        self.assertIn('BACKEND_COMPUTED_FROM_SHA256_IQ',row['note'])
        self.assertEqual(set(row['detectors']),{'energy','adaptive_reference_window','robust_temporal'})
        self.assertTrue(row['detectors']['energy']['detected'])
        self.assertEqual(row['bluetooth_classification']['state'],'UNKNOWN')
        self.assertEqual(row['scatter_db'],100)
        self.assertIsNone(self.store.guidance(ident,'A')['suggestion'])
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio,self.request(ident))

    def test_client_cannot_inject_power_hash_settings_or_decoded_identity(self):
        ident=self.session()
        for field,value in (('power_db',100),('scatter_db',0),('capture_sha256','a'*64),
                            ('capture_path','data/other.iq'),('settings',{}),
                            ('decoded',{'protocol':'BLE','crc_valid':True,'pdu_type':'ADV_IND'})):
            with self.subTest(field=field),patch.object(self.workflow,'preserve_capture',wraps=self.workflow.preserve_capture) as preserve:
                with self.assertRaises(ValueError):
                    capture_observation(self.store,self.workflow,self.radio,self.request(ident,**{field:value}))
                preserve.assert_not_called()
        self.assertEqual(self.store.snapshot(ident)['observations'],[])

    def test_stopped_stale_future_timestamp_and_unknown_quality_rejected(self):
        ident=self.session()
        cases=[{'running':False},{'stale':True},{'status':'ERROR'},{'last_error':'USB disconnect'}]
        for age in (31,-10):
            latest=copy.deepcopy(self.latest)
            latest['captured_utc']=(datetime.now(timezone.utc)-timedelta(seconds=age)).isoformat()
            cases.append({'latest':latest})
        for quality in ({},{'clipping_detected':True},{'clipping_detected':None}):
            cases.append({'latest':{**self.latest,'quality':quality}})
        for captured in ('not-a-timestamp','2026-01-01T00:00:00'):
            cases.append({'latest':{**self.latest,'captured_utc':captured}})
        for delta in cases:
            with self.subTest(delta=delta),patch.object(self.workflow,'preserve_capture',wraps=self.workflow.preserve_capture) as preserve:
                with self.assertRaises(ValueError):
                    capture_observation(self.store,self.workflow,self.radio|delta,self.request(ident))
                preserve.assert_not_called()
        self.assertEqual(self.store.snapshot(ident)['observations'],[])

    def test_nonreal_session_and_receiver_provenance_rejected(self):
        for mode in ('REPLAY','SIMULATED'):
            ident=self.session(mode=mode)
            with self.assertRaises(ValueError):
                capture_observation(self.store,self.workflow,self.radio,self.request(ident))
        ident=self.session()
        for mode in ('SIMULATED','REPLAY','UNKNOWN',None):
            with self.subTest(radio_mode=mode):
                with self.assertRaises(ValueError):
                    capture_observation(self.store,self.workflow,self.radio|{'mode':mode},self.request(ident))
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio|{'latest':self.latest|{'mode':'SIMULATED'}},self.request(ident))

    def test_raw_tamper_and_invalid_iq_refused_without_trial_record(self):
        ident=self.session()
        self.path.write_bytes(b'changed source')
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio,self.request(ident))
        self.assertEqual(self.store.snapshot(ident)['observations'],[])
        np.save(self.path,np.ones(524288,dtype=np.float32))
        self.latest['iq_sha256']=hashlib.sha256(self.path.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio,self.request(ident))
        self.assertEqual(self.store.snapshot(ident)['observations'],[])

    def test_localization_requires_tracking_manual_gain_and_snr(self):
        ident=self.session(kind='LOCALIZATION')
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio,self.request(ident))
        tracking={'frequency_hz':2401e6,'bandwidth_hz':200000}
        ident=self.session(kind='LOCALIZATION',tracking=tracking)
        result=capture_observation(self.store,self.workflow,self.radio,self.request(ident))
        row=result['observations'][0]
        expected,_=band_level(self.values,self.latest,tracking)
        self.assertAlmostEqual(row['power_db'],expected,places=7)
        self.assertEqual(row['power_context']['scope'],'TRACKING_BAND')
        self.assertLessEqual(row['scatter_db'],3)
        # One capture cannot authorize guidance, even with a strong tracked band.
        self.assertIsNone(self.store.guidance(ident,'A')['suggestion'])
        other=self.session(kind='LOCALIZATION',tracking=tracking)
        latest=copy.deepcopy(self.latest);latest['settings']['gain_mode']='slow_attack'
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio|{'latest':latest},self.request(other))
        off_tone=self.session(kind='LOCALIZATION',tracking={'frequency_hz':2399e6,'bandwidth_hz':200000})
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio,self.request(off_tone))
        outside=self.session(kind='LOCALIZATION',tracking={'frequency_hz':2402e6,'bandwidth_hz':2e6})
        with self.assertRaises(ValueError):
            capture_observation(self.store,self.workflow,self.radio,self.request(outside))

    def test_global_energy_without_source_identity_never_authorizes_guidance(self):
        ident=self.session(identified=False)
        result=capture_observation(self.store,self.workflow,self.radio,self.request(ident,source_attribution={}))
        row=result['observations'][0]
        self.assertIn('WHOLE_CAPTURE_RF_ENERGY_NOT_SOURCE_ATTRIBUTED',row['note'])
        self.assertEqual(row['power_context']['scope'],'UNSPECIFIED_WINDOW_NOT_SOURCE_SPECIFIC')
        for strategy in ('A','B','C'):
            decision=self.store.guidance(ident,strategy)
            self.assertIsNone(decision['suggestion'])
            self.assertEqual(decision['status'],'UNKNOWN')


if __name__=='__main__':unittest.main()
