"""Lab truth/provenance, repeated-run statistics and source-gated guidance."""
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packages/shared'))
import runtime
from physical_experiments import PhysicalExperiments, classify_bluetooth, detection_metrics, wilson


class PhysicalExperimentsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.service=PhysicalExperiments(self.root);self.index=0

    def tearDown(self):
        self.temp.cleanup()

    def config(self,mode='SIMULATED',identified=True):
        config={'mode':mode,'kind':'LOCALIZATION','source_id':'lab-beacon',
                'ground_truth':{'x_m':3.,'y_m':4.,'reference':'independent measured ruler','uncertainty_m':.1}}
        if identified:
            config['source_identity']={'method':'CONTROLLED_FIXTURE','evidence':'lab unit with measured on/off sequence'}
        return config

    def observation(self,mode='SIMULATED',**values):
        self.index+=1
        start=datetime.now(timezone.utc)-timedelta(seconds=5)
        obj={'mode':mode,'source_id':'lab-beacon','captured_utc':start.isoformat(),
             'ended_utc':(start+timedelta(seconds=1)).isoformat(),
             'capture_sha256':hashlib.sha256(str(self.index).encode()).hexdigest(),
             'settings':{'frequency_hz':2402e6,'sample_rate_sps':4e6,'rf_bandwidth_hz':4e6,'gain_db':20,'gain_mode':'manual'},
             'truth':{'source_present':True},'position':{'x_m':0.,'y_m':0.},'power_db':-60.,'scatter_db':1.5,
             'source_attribution':{'method':'CONTROLLED_ON_OFF','evidence':'controlled reference unit on/off contrast'}}
        obj.update(values)
        return obj

    def test_hash_provenance_persistence_and_duplicates(self):
        session=self.service.create(self.config('REAL')); ident=session['id']
        folder=self.root/'data/captures';folder.mkdir();path=folder/'lab.iq';path.write_bytes(b'actual recorded fixture')
        obj=self.observation('REAL',capture_path='data/captures/lab.iq',capture_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        result=self.service.append(ident,obj)
        self.assertTrue(result['observations'][0]['integrity_verified'])
        self.assertFalse(result['evaluation']['field_validated'])
        self.assertEqual(len(PhysicalExperiments(self.root).snapshot(ident)['observations']),1)
        with self.assertRaises(ValueError):self.service.append(ident,obj)
        with self.assertRaises(ValueError):self.service.append(ident,self.observation('SIMULATED'))
        with self.assertRaises(ValueError):self.service.append(ident,self.observation('REAL',capture_path='/etc/hosts'))
        path.write_bytes(b'changed')
        with self.assertRaises(ValueError):self.service.append(ident,{**obj,'capture_sha256':'a'*64})

    def test_detection_counts_unknowns_confidence_and_latency(self):
        records=[]
        for present,detected in ((True,True),(True,False),(False,True),(False,False)):
            o=self.observation(truth={'source_present':present},detectors={m:{'detected':detected} for m in ('energy','adaptive_reference_window','robust_temporal')})
            records.append(o)
        start=records[0]['captured_utc']; t=datetime.fromisoformat(start)
        records[0]['truth'].update(source_onset_utc=(t+timedelta(seconds=.1)).isoformat(),timing_reference='SAME_CAPTURE')
        records[0]['detectors']['energy']['detected_utc']=(t+timedelta(seconds=.35)).isoformat()
        records.append(self.observation(truth={}))
        result=detection_metrics(records)['energy']
        self.assertEqual([result[k] for k in ('TP','FP','FN','TN','excluded')],[1,1,1,1,1])
        self.assertAlmostEqual(result['latency_median_s'],.25)
        self.assertEqual(result['latency_samples'],1)
        records[0]['truth']['timing_reference']='OTHER_CAPTURE'
        self.assertIsNone(detection_metrics(records)['energy']['latency_median_s'])
        self.assertGreater(wilson(0,10)[1],.27)
        self.assertIsNone(wilson(0,0))

    def test_bt_truth_never_becomes_classifier_prediction(self):
        ident=self.service.create(self.config())['id']
        self.service.append(ident,self.observation(truth={'source_present':True,'bluetooth_state':'CLASSIC_CONNECTED'},
                                                 decoded={'protocol':'Classic','crc_valid':True,'pdu_type':'DATA'}))
        result=self.service.append(ident,self.observation(truth={'source_present':True,'bluetooth_state':'BLE_CONNECTED_TRAFFIC'},
                                                 decoded={'protocol':'BLE','crc_valid':True,'pdu_type':'ADV_IND'}))
        matrix=result['evaluation']['bluetooth_confusion_matrix']
        self.assertEqual(matrix['CLASSIC_CONNECTED']['UNKNOWN'],1)
        self.assertEqual(matrix['BLE_CONNECTED_TRAFFIC']['BLE_ADVERTISING'],1)
        self.assertEqual(result['evaluation']['bluetooth_connection_state'],'UNKNOWN')
        self.assertEqual(classify_bluetooth({'decoded':{'protocol':'BLE','crc_valid':False,'pdu_type':'ADV_IND'}})['state'],'UNKNOWN')

    def test_unknown_source_uncalibrated_and_unstable_refuse_guidance(self):
        ident=self.service.create(self.config(identified=False))['id']
        for _ in range(3):self.service.append(ident,self.observation())
        for method in ('A','B','C'):
            self.assertIsNone(self.service.guidance(ident,method)['suggestion'])
        ident=self.service.create(self.config())['id']
        for _ in range(3):self.service.append(ident,self.observation())
        self.assertIsNone(self.service.guidance(ident,'B')['suggestion'])
        self.assertIsNone(self.service.guidance(ident,'C')['suggestion'])
        with self.assertRaises(ValueError):self.service.guidance(ident,'DRONE')

    def test_calibration_reserved_then_three_realistic_strategies(self):
        ident=self.service.create(self.config())['id']
        for d in (1,2,4):
            self.service.append(ident,self.observation(purpose='CALIBRATION',known_distance_m=d,power_db=-40-20*np.log10(d)))
        for x,y in ((0,0),(2,0),(2,2)):
            d=np.hypot(x-3,y-4)
            for i in range(3):
                self.service.append(ident,self.observation(position={'x_m':x,'y_m':y},power_db=-40-20*np.log10(d)+.05*i))
        for method in ('B','C'):
            result=self.service.guidance(ident,method)
            self.assertEqual(result['status'],'EXPERIMENTAL_CONDITIONAL_GUIDANCE')
            self.assertIsNotNone(result['suggestion'])
            self.assertIsNotNone(result['estimate']['uncertainty_m'])
            self.assertFalse(result['drone_commands_enabled'])
        a=self.service.guidance(ident,'A');self.assertIn(a['status'],('EXPERIMENTAL_GUIDANCE','UNCERTAIN'))
        self.assertIsNone(a['estimate'])
        # Altering held-out source truth cannot change navigation.
        original=self.service.guidance(ident,'B')['suggestion']
        path=self.service._folder(ident)/'session.json'
        import json
        cfg=json.loads(path.read_text());cfg['config']['ground_truth']['x_m']=100;path.write_text(json.dumps(cfg))
        self.assertEqual(original,self.service.guidance(ident,'B')['suggestion'])
        self.service.append(ident,self.observation(source_attribution={}))
        self.assertIsNone(self.service.guidance(ident,'B')['suggestion'])

    def calibrated_session(self, *, mode='SIMULATED', validation_truth=True):
        ident = self.service.create(self.config(mode))['id']
        for d in (1, 2, 4):
            self.service.append(ident, self.observation(mode, purpose='CALIBRATION',
                                known_distance_m=d, power_db=-40-20*np.log10(d)))
        for x, y in ((0, 0), (2, 0), (2, 2)):
            distance = np.hypot(x-3, y-4)
            for i in range(3):
                self.service.append(ident, self.observation(mode, position={'x_m': x, 'y_m': y},
                                    truth=({'source_present': validation_truth}
                                           if validation_truth is not None else {}),
                                    power_db=-40-20*np.log10(distance)+.05*i))
        return ident

    def test_validation_presence_labels_do_not_gate_or_change_guidance(self):
        import json
        ident = self.calibrated_session()
        original = {method: self.service.guidance(ident, method) for method in ('A', 'B', 'C')}
        # Counterfactual scoring truth is unavailable to the estimator.
        for path in self.service._folder(ident).glob('observation_*.json'):
            row = json.loads(path.read_text())
            if row.get('purpose', 'VALIDATION') == 'VALIDATION':
                row['truth'] = {'source_present': False}
                path.write_text(json.dumps(row))
        for method in ('A', 'B', 'C'):
            self.assertEqual(original[method], self.service.guidance(ident, method))
        ident_without_labels = self.calibrated_session(validation_truth=None)
        for method in ('A', 'B', 'C'):
            result = self.service.guidance(ident_without_labels, method)
            self.assertEqual(result['estimate'], original[method]['estimate'])
            self.assertEqual(result['suggestion'], original[method]['suggestion'])

    def test_same_observation_comparison_reports_heldout_errors_and_no_path_claim(self):
        import json
        ident = self.calibrated_session()
        comparison = self.service.evaluate(ident)['same_observation_guidance']
        self.assertEqual(comparison['mode'], 'SIMULATED')
        self.assertEqual(comparison['execution'], 'OFFLINE_SHADOW_ON_RECORDED_PREFIXES')
        self.assertFalse(comparison['path_efficiency_validated'])
        self.assertFalse(comparison['independent_trials'])
        self.assertFalse(comparison['field_validated'])
        self.assertLessEqual(len(comparison['checkpoints']), 12)
        self.assertIsNone(comparison['summaries']['A']['median_error_m'])
        last = comparison['checkpoints'][-1]
        self.assertEqual(last['input_capture_count'], 12)
        self.assertEqual(last['through_observation_id'], 'observation_0012')
        b, c = last['methods']['B'], last['methods']['C']
        self.assertEqual(b['estimate'], c['estimate'])
        self.assertIsNotNone(b['error_m'])
        self.assertIsNotNone(b['estimate']['uncertainty_m'])
        path = self.service._folder(ident)/'session.json'
        cfg = json.loads(path.read_text())
        cfg['config']['ground_truth']['x_m'] = 100
        path.write_text(json.dumps(cfg))
        changed = self.service.evaluate(ident)['same_observation_guidance']['checkpoints'][-1]
        self.assertEqual(changed['input_capture_digest'], last['input_capture_digest'])
        self.assertEqual(changed['estimator_input_digest'], last['estimator_input_digest'])
        for method in ('A', 'B', 'C'):
            self.assertEqual(changed['methods'][method]['estimate'], last['methods'][method]['estimate'])
            self.assertEqual(changed['methods'][method]['suggestion'], last['methods'][method]['suggestion'])
        self.assertGreater(changed['methods']['B']['error_m'], b['error_m'])
        for path in self.service._folder(ident).glob('observation_*.json'):
            row = json.loads(path.read_text())
            if row.get('purpose', 'VALIDATION') == 'VALIDATION':
                row['truth']['source_present'] = False
                path.write_text(json.dumps(row))
        absent = self.service.evaluate(ident)['same_observation_guidance']
        self.assertGreater(absent['summaries']['B']['false_estimates_when_source_absent'], 0)
        self.assertIsNone(absent['summaries']['B']['median_error_m'])
        self.assertEqual(absent['checkpoints'][-1]['estimator_input_digest'], last['estimator_input_digest'])

    def test_prefix_comparison_never_uses_later_calibration(self):
        ident = self.service.create(self.config())['id']
        for x, y in ((0, 0), (2, 0), (2, 2)):
            for _ in range(3):
                self.service.append(ident, self.observation(position={'x_m': x, 'y_m': y}))
        for d in (1, 2, 4):
            self.service.append(ident, self.observation(purpose='CALIBRATION', known_distance_m=d,
                                                       power_db=-40-20*np.log10(d)))
        result = self.service.evaluate(ident)['same_observation_guidance']
        self.assertEqual(result['summaries']['B']['point_estimates'], 0)
        self.assertEqual(result['summaries']['C']['point_estimates'], 0)
        self.assertIn('calibration', result['checkpoints'][-1]['methods']['B']['reason'])
        self.assertIsNotNone(self.service.guidance(ident, 'B')['estimate'])

    def test_offline_freshness_bypass_does_not_weaken_live_guard(self):
        ident = self.calibrated_session()
        session, records = self.service._records(ident)
        session['mode'] = 'REAL'
        for row in records:
            row['captured_utc'] = (datetime.fromisoformat(row['captured_utc'])-timedelta(days=1)).isoformat()
        live = self.service._guidance(session, records, 'B')
        self.assertIsNone(live['suggestion'])
        self.assertIn('stale', live['reason'])
        offline = self.service._compare_strategies(session, records)
        self.assertEqual(offline['mode'], 'REAL')
        self.assertIn('OFFLINE', offline['execution'])
        self.assertGreater(offline['summaries']['B']['point_estimates'], 0)
        self.assertFalse(offline['drone_commands_enabled'])

    def test_automatic_or_missing_gain_mode_cannot_calibrate_or_guide(self):
        for gain_mode in ('slow_attack', 'fast_attack', None):
            with self.subTest(gain_mode=gain_mode):
                ident = self.service.create(self.config())['id']
                settings = self.observation()['settings']
                if gain_mode is None:
                    del settings['gain_mode']
                else:
                    settings['gain_mode'] = gain_mode
                # The generic observation API preserves such records for analysis,
                # but must not authorize RSS calibration or movement guidance.
                for distance in (1, 2, 4):
                    self.service.append(ident, self.observation(
                        settings=settings, purpose='CALIBRATION', known_distance_m=distance,
                        power_db=-40-20*np.log10(distance)))
                for x, level in ((0, -60), (2, -40)):
                    for _ in range(3):
                        self.service.append(ident, self.observation(
                            settings=settings, position={'x_m': x, 'y_m': 0}, power_db=level))
                self.assertIsNone(self.service.snapshot(ident)['evaluation']['calibration'])
                for strategy in ('A', 'B', 'C'):
                    result = self.service.guidance(ident, strategy)
                    self.assertEqual(result['status'], 'UNKNOWN')
                    self.assertIn('manual gain mode required', result['reason'])
                    self.assertIsNone(result['estimate'])
                    self.assertIsNone(result['suggestion'])
                comparison = self.service.evaluate(ident)['same_observation_guidance']
                for strategy in ('A', 'B', 'C'):
                    self.assertEqual(comparison['summaries'][strategy]['point_estimates'], 0)
                    self.assertEqual(comparison['summaries'][strategy]['movement_suggestions'], 0)

    def test_settings_finite_geometry_and_bounds(self):
        for bad in ({},self.config()|{'mode':'UNKNOWN'},self.config()|{'source_id':''}):
            with self.assertRaises(ValueError):self.service.create(bad)
        ident=self.service.create(self.config())['id'];self.service.append(ident,self.observation())
        with self.assertRaises(ValueError):self.service.append(ident,self.observation(power_db=float('nan')))
        with self.assertRaises(ValueError):self.service.append(ident,self.observation(settings={'frequency_hz':2402e6,'sample_rate_sps':4e6,'rf_bandwidth_hz':4e6,'gain_db':30}))
        with self.assertRaises(ValueError):self.service.snapshot('../../etc')
        for extra in ({'truth':[]},{'decoded':None},{'detectors':{'energy':False}},{'purpose':'CALIBRATION'}):
            with self.assertRaises(ValueError):self.service.append(ident,self.observation(**extra))
        self.assertEqual(len(self.service.snapshot(ident)['observations']),1)

    def test_tracking_band_context_and_identity_method_match(self):
        cfg=self.config()|{'tracking_band':{'frequency_hz':2402e6,'bandwidth_hz':2e6}}
        ident=self.service.create(cfg)['id']
        result=self.service.append(ident,self.observation())
        context=result['observations'][0]['power_context']
        self.assertEqual(context['scope'],'TRACKING_BAND')
        self.assertEqual(context['tracking_band']['frequency_hz'],2402e6)
        with self.assertRaises(ValueError):
            self.service.append(ident,self.observation(source_attribution={'method':'DECODED_IDENTIFIER','evidence':'fixture evidence incompatible'}))
        cfg['source_identity']={'method':'DECODED_IDENTIFIER','evidence':'independent decoded identifier provenance'}
        other=self.service.create(cfg)['id']
        with self.assertRaises(ValueError):self.service.append(other,self.observation())
        self.service.append(other,self.observation(source_attribution={'method':'DECODED_IDENTIFIER','evidence':'same source identifier'}))
        for band in ({'frequency_hz':2402e6},{'frequency_hz':True,'bandwidth_hz':2e6},
                     {'frequency_hz':2402e6,'bandwidth_hz':21e6}):
            with self.assertRaises(ValueError):self.service.create(self.config()|{'tracking_band':band})

    def test_metric_trilateration_and_heldout_error_and_repeated_runs(self):
        ident=self.service.create(self.config())['id']
        reference={'method':'MEASURED_RANGES','instrument':'ruler','calibration_reference':'ruler verified against reference metre','uncertainty_basis':'0.1 m standard uncertainty'}
        rows=[{'x_m':x,'y_m':y,'distance_m':float(np.hypot(x-3,y-4)),'uncertainty_m':.1} for x,y in ((0,0),(10,0),(0,10),(10,10))]
        result=self.service.trilateration(ident,{'measurements':rows,'range_reference':reference})
        self.assertLess(result['reference_error_m'],.001)
        self.assertIn('NOT_ANGLE',result['technique'])
        with self.assertRaises(ValueError):self.service.trilateration(ident,{'measurements':rows,'range_reference':reference|{'method':'CALIBRATED_RSS'}})
        self.service.append(ident,self.observation(estimate={'x_m':4,'y_m':4,'uncertainty_m':2,'strategy':'B'}))
        comparison=self.service.compare_runs([ident]);self.assertEqual(comparison['aggregates']['B']['runs'],1)
        self.assertAlmostEqual(comparison['aggregates']['B']['mean_error_m'],1.)
        with self.assertRaises(ValueError):self.service.compare_runs([ident,ident])

if __name__=='__main__':unittest.main()
