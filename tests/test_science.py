import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
for name in ('localization-engine','detection-engine','signal-processing'):
    sys.path.insert(0,str(ROOT/'services'/name))
from localization_engine import track,triangulate
from detection_engine import benchmark,detect_windows,analyze_spectrum
from signal_processing import analyze_file

class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.ref={'frequency_hz':100e6,'tolerance_hz':2000,'source_label':'lab tone','controlled_source':True}
        self.obs=[{'timestamp_s':float(i),'frequency_hz':100e6,'power_db':-60+i*.5,'noise_db':-90,'mode':'SIMULATED'} for i in range(20)]

    def test_power_trend_never_claims_motion_or_distance(self):
        result=track(self.obs,self.ref)
        self.assertEqual(result['trend'],'POWER_INCREASING')
        self.assertEqual(len(result['approaches']),3)
        self.assertEqual(result['motion'],'UNKNOWN')
        self.assertIsNone(result['distance_m'])
        self.assertEqual(result['tracking_status'],'TRACKED')
        self.assertEqual(len(result['accepted']),20)

    def test_frequency_alone_is_not_identity(self):
        self.ref['controlled_source']=False
        result=track(self.obs,self.ref)
        self.assertEqual(result['attribution'],'attribution non établie')
        self.assertEqual(result['tracking_status'],'FREQUENCY_CANDIDATE_ONLY')

    def test_reject_invalid_noisy_wrong_frequency_and_mixed_modes(self):
        bad=[dict(self.obs[-1],timestamp_s=20,power_db=-89),
             dict(self.obs[-1],timestamp_s=21,frequency_hz=101e6),
             dict(self.obs[-1],timestamp_s=22,mode='REAL'),
             dict(self.obs[-1],timestamp_s=23,power_db=-5),
             dict(self.obs[-1],timestamp_s=float('nan'))]
        result=track(self.obs+bad,self.ref)
        self.assertEqual(len(result['rejected']),5)
        self.assertEqual(result['tracking_status'],'LOST')

    def test_silence_and_gap_explicit(self):
        silent=[dict(o,power_db=-90) for o in self.obs]
        self.assertEqual(track(silent,self.ref)['tracking_status'],'LOST')
        self.obs[-1]['timestamp_s']=100
        self.assertEqual(track(self.obs,self.ref)['tracking_status'],'GAPS_PRESENT')

    def test_calibrated_distance_conditional(self):
        self.ref['calibration']={'power_at_reference_db':-50,'reference_distance_m':1,'path_loss_exponent':2,'sigma_db':3,'same_configuration':True}
        result=track(self.obs,self.ref)
        self.assertGreater(result['distance_m'],0)
        self.assertLess(result['distance_95_interval_m'][0],result['distance_m'])
        self.assertGreater(result['distance_95_interval_m'][1],result['distance_m'])
        self.ref['controlled_source']=False
        self.assertIsNone(track(self.obs,self.ref)['distance_m'])

    def test_recorded_gain_changes_rejected_and_missing_config_unknown(self):
        self.assertEqual(track(self.obs,self.ref)['configuration_status'],'UNKNOWN')
        config={'gain_db':20,'sample_rate_sps':1e6,'antenna_port':'RX2','antenna_label':'lab antenna'}
        observations=[dict(o,config=dict(config)) for o in self.obs]
        self.ref['config']=dict(config)
        result=track(observations,self.ref)
        self.assertEqual(result['configuration_status'],'RECORDED_SETTINGS_UNCHANGED')
        observations[-1]['config']['gain_db']=30
        result=track(observations,self.ref)
        self.assertEqual(len(result['rejected']),1)
        self.assertEqual(result['rejected'][0]['reason'],'acquisition configuration changed')
        self.assertEqual(result['tracking_status'],'LOST')
        self.ref['calibration']={'power_at_reference_db':-50,'reference_distance_m':1,'path_loss_exponent':2,'sigma_db':3,'same_configuration':True}
        self.assertIsNone(track(observations,self.ref)['distance_m'])

    def test_configuration_compared_across_observations_without_reference_settings(self):
        observations=[dict(o,gain_db=20) for o in self.obs]
        observations[-1]['gain_db']=40
        result=track(observations,self.ref)
        self.assertEqual(len(result['accepted']),19)
        self.assertEqual(result['rejected'][0]['reason'],'acquisition configuration changed')

    def test_tracking_rejects_bad_reference(self):
        with self.assertRaises(ValueError):track(self.obs,{'frequency_hz':float('inf'),'tolerance_hz':5})

class BearingTests(unittest.TestCase):
    def setUp(self):
        self.bearings=[{'x_m':0,'y_m':0,'bearing_deg':45,'sigma_deg':2,'calibrated':True,'mode':'SIMULATED'},
                       {'x_m':20,'y_m':0,'bearing_deg':315,'sigma_deg':2,'calibrated':True,'mode':'SIMULATED'}]

    def test_calibrated_intersection_and_uncertainty(self):
        result=triangulate(self.bearings)
        self.assertEqual(result['status'],'ESTIMATED')
        self.assertAlmostEqual(result['position']['x_m'],10)
        self.assertAlmostEqual(result['position']['y_m'],10)
        self.assertIsNone(result['gps'])
        self.assertTrue(all(v>0 for v in result['ellipse_95_axes_m']))

    def test_parallel_and_backward_bearings_rejected(self):
        self.bearings[1]['bearing_deg']=45
        self.assertEqual(triangulate(self.bearings)['status'],'UNKNOWN')
        self.bearings[1]['bearing_deg']=135
        self.assertEqual(triangulate(self.bearings)['status'],'UNKNOWN')

    def test_orientation_without_calibration_rejected(self):
        self.bearings[0]['calibrated']=False
        with self.assertRaises(ValueError):triangulate(self.bearings)

class DetectorTests(unittest.TestCase):
    def test_ground_truth_counts_repeatable(self):
        first=benchmark(5,3);second=benchmark(5,3)
        self.assertEqual(first['mode'],'SIMULATED')
        self.assertIsNone(first['winner'])
        for left,right in zip(first['methods'],second['methods']):
            for key in ('tp','fp','fn','tn','precision','recall','conditions'):
                self.assertEqual(left[key],right[key])
            self.assertEqual(sum(left[k] for k in ('tp','fp','fn','tn')),3*120)
            self.assertGreaterEqual(left['cpu_s'],0)
            self.assertGreater(left['peak_traced_python_bytes'],0)
            self.assertEqual(left['tp']+left['fn'],3*22)

    def test_robust_detector_suppresses_isolated_impulse(self):
        power=np.full(80,-90.)
        power[20]=-70;power[40:45]=-70
        result=detect_windows(power)
        self.assertTrue(result['calibrated_energy'][20])
        self.assertFalse(result['robust_temporal'][20])
        self.assertTrue(result['robust_temporal'][41])

    def test_selected_spectrum_tone_consolidated_with_provenance(self):
        frequencies=100e6+np.fft.fftshift(np.fft.fftfreq(2048,1e-6))
        power=np.full(2048,-100.)
        index=int(np.argmin(abs(frequencies-100125000)))
        power[index-1:index+2]=[-82,-75,-82]
        result=analyze_spectrum({'frequency_hz':frequencies.tolist(),'power_db':power.tolist(),'mode':'REAL'},100e6,1e6)
        self.assertEqual(result['provenance'],'REAL')
        self.assertEqual(result['status'],'ESTIMATED')
        self.assertIsNone(result['precision'])
        self.assertIsNone(result['recall'])
        for method in result['methods']:
            self.assertEqual(method['event_count'],1)
            self.assertEqual(method['flagged_bins'],3)
            self.assertAlmostEqual(method['events'][0]['frequency_hz'],100125000)
            self.assertAlmostEqual(method['events'][0]['bandwidth_hz'],3*1e6/2048)

    def test_spectrum_noise_dc_and_edges_excluded(self):
        frequencies=100e6+np.fft.fftshift(np.fft.fftfreq(2048,1e-6))
        power=np.full(2048,-100.)
        baseline=analyze_spectrum({'frequency_hz':frequencies,'power_db':power},100e6,1e6)
        self.assertTrue(all(m['event_count']==0 for m in baseline['methods']))
        power[1023:1026]=-60;power[1:4]=-60;power[-4:-1]=-60
        result=analyze_spectrum({'frequency_hz':frequencies,'power_db':power},100e6,1e6)
        self.assertTrue(all(m['event_count']==0 for m in result['methods']))

    def test_spectrum_rejects_nonfinite_and_missing_config_half(self):
        frequencies=np.arange(32,dtype=float)+1e8
        power=np.full(32,-100.)
        power[10]=float('nan')
        with self.assertRaises(ValueError):analyze_spectrum({'frequency_hz':frequencies,'power_db':power})
        power[10]=-100
        with self.assertRaises(ValueError):analyze_spectrum({'frequency_hz':frequencies,'power_db':power},center_hz=1e8)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):benchmark(trials=201)
        with self.assertRaises(ValueError):detect_windows([float('nan')]*10)

class ReplayTests(unittest.TestCase):
    def test_tone_replayed_chunked_and_trailing_samples_counted(self):
        rate=1e6;n=100003
        rng=np.random.default_rng(4)
        tone=(.1*np.exp(2j*np.pi*125000*np.arange(n)/rate)+.001*(rng.normal(size=n)+1j*rng.normal(size=n))).astype('<c8')
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'test.complex64';tone.tofile(path)
            result=analyze_file(path,{'frequency_hz':100e6,'sample_rate_sps':rate,'mode':'SIMULATED'})
        idx=int(np.argmax(result['power_db']))
        self.assertAlmostEqual(result['frequency_hz'][idx],100125000,delta=rate/2048)
        self.assertEqual(result['samples'],n)
        self.assertEqual(result['discarded_fft_tail_samples'],n%2048)
        self.assertGreater(len(result['waterfall']),1)
        self.assertIsNone(result['quality']['overflow_count'])
        self.assertEqual(result['mode'],'SIMULATED')

    def test_historical_replay_without_claiming_ground_truth(self):
        files=sorted((ROOT/'donnees_originales'/'petite_antenne').rglob('*.complex64'))
        if not files:self.skipTest('historical captures unavailable')
        protocol=json.loads((files[0].parent/'protocol.json').read_text())
        capture=json.loads(files[0].with_suffix('.json').read_text())
        result=analyze_file(files[0],{'frequency_hz':capture['center_hz'],'sample_rate_sps':protocol['sample_rate_sps'],'mode':'REAL'})
        self.assertGreater(result['samples'],4096)
        self.assertEqual(result['quality']['metadata_status'],'UNKNOWN_FOR_RAW_REPLAY')

    def test_replay_stop_before_start_and_between_chunks(self):
        class StopAfterFirstChunk:
            calls=0
            def is_set(self):
                self.calls+=1
                return self.calls>1
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'long.iq'
            np.ones(100000,dtype='<c8').tofile(path)
            config={'frequency_hz':1e8,'sample_rate_sps':1e6,'mode':'SIMULATED'}
            stop=threading.Event();stop.set()
            empty=analyze_file(path,config,stop_event=stop)
            self.assertEqual(empty['status'],'STOPPED')
            self.assertEqual(empty['samples'],0)
            self.assertIsNone(empty['noise_db'])
            partial=analyze_file(path,config,stop_event=StopAfterFirstChunk())
            self.assertEqual(partial['status'],'STOPPED')
            self.assertEqual(partial['samples'],2048*16)
            self.assertEqual(partial['source_samples'],100000)
            self.assertEqual(len(partial['waterfall']),1)
            self.assertTrue(partial['interrupted'])

    def test_waterfall_and_events_memory_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'many_windows.iq'
            np.ones(600000,dtype='<c8').tofile(path)
            result=analyze_file(path,{'frequency_hz':1e8,'sample_rate_sps':1e6,'nfft':128})
            self.assertEqual(len(result['waterfall']),256)
            self.assertEqual(result['samples'],600000)
            self.assertGreater(result['waterfall_time_s'][0],0)

    def test_raw_replay_requires_metadata_and_complete_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'bad.iq';path.write_bytes(b'abc')
            with self.assertRaises(ValueError):analyze_file(path,{'frequency_hz':1e8,'sample_rate_sps':1e6})
            with self.assertRaises(ValueError):analyze_file(path,{})

if __name__=='__main__':unittest.main()
