import json
from pathlib import Path
import sys
import unittest
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services'/'signal-processing'))
from weak_signals import WeakSignalDetector


class WeakSignalsTests(unittest.TestCase):
    def noise(self,rng,n=65536,scale=.01):
        return (scale*(rng.normal(size=n)+1j*rng.normal(size=n))/np.sqrt(2)).astype(np.complex64)

    def process(self,detector,x,**kwargs):
        return detector.process(x,**dict(dict(center_hz=2412e6,sample_rate_sps=1e6,gain_db=20),**kwargs))

    def test_noise_false_alarm_and_broadband_step(self):
        rng=np.random.default_rng(34);detector=WeakSignalDetector(mode='SIMULATED')
        alerts=0
        for i in range(30):
            result=self.process(detector,self.noise(rng,scale=.01 if i<15 else .05))
            alerts+=len(result['candidates'])
        self.assertEqual(alerts,0)
        self.assertEqual(result['device_type'],'UNKNOWN')
        self.assertIsNone(result['distance_m'])
        json.dumps(result,allow_nan=False)

    def test_weak_tone_detected_and_persistent_without_mutating_raw(self):
        rng=np.random.default_rng(11);detector=WeakSignalDetector(mode='SIMULATED')
        # Tone total power is 20 dB below total receiver noise; FFT integrates
        # a stationary narrow tone into a few bins rather than pretending RF SNR.
        for _ in range(4):
            x=self.noise(rng)
            x+=(.001*np.exp(2j*np.pi*125000*np.arange(len(x))/1e6)).astype(np.complex64)
            original=x.copy();result=self.process(detector,x)
            np.testing.assert_array_equal(x,original)
        near=[c for c in result['candidates'] if abs(c['frequency_hz']-2412125000)<2000]
        self.assertTrue(near)
        self.assertIn('PERSISTENT_INTEGRATED_ENERGY',near[0]['methods'])
        self.assertGreater(near[0]['estimated_noise_excess_db'],4.5)

    def test_short_burst_survives_long_average(self):
        rng=np.random.default_rng(5);x=self.noise(rng,n=262144)
        start=128*1024;indices=np.arange(2048)
        x[start:start+len(indices)]+=(.004*np.exp(2j*np.pi*175000*indices/1e6)).astype(np.complex64)
        result=self.process(WeakSignalDetector(mode='SIMULATED'),x)
        near=[c for c in result['candidates'] if abs(c['frequency_hz']-2412175000)<3000]
        self.assertTrue(near)
        self.assertIn('BRIEF_BURST_ENERGY',near[0]['methods'])
        self.assertLess(near[0]['estimated_noise_excess_db'],6)

    def test_dc_rejection_tail_and_reset(self):
        rng=np.random.default_rng(3);detector=WeakSignalDetector(mode='SIMULATED')
        first=self.process(detector,np.ones(500,dtype=np.complex64)*.2)
        self.assertEqual(first['status'],'BUFFERING')
        self.assertEqual(first['retained_tail_samples'],500)
        result=self.process(detector,self.noise(rng)+.2)
        self.assertFalse(result['configuration_reset'])
        self.assertEqual(result['candidates'],[])
        result=self.process(detector,self.noise(rng),gain_db=25)
        self.assertTrue(result['configuration_reset'])
        self.assertEqual(result['temporal_windows'],1)
        self.assertLess(result['retained_tail_samples'],1024)

    def test_unobserved_gap_does_not_join_fft_samples(self):
        detector=WeakSignalDetector(mode='SIMULATED')
        first=self.process(detector,np.ones(600,dtype=np.complex64)*.1)
        self.assertEqual(first['retained_tail_samples'],600)
        detector.mark_discontinuity()
        after=self.process(detector,np.ones(600,dtype=np.complex64)*-.1)
        self.assertEqual(after['status'],'BUFFERING')
        self.assertEqual(after['fft_frames'],0)
        self.assertEqual(after['retained_tail_samples'],600)

    def test_invalid_and_empty_input(self):
        detector=WeakSignalDetector()
        for x in (np.array([np.nan+1j]),np.zeros((2,3),complex),np.ones(5),np.zeros(1_048_577,np.complex64)):
            with self.assertRaises(ValueError):self.process(detector,x)
        result=self.process(detector,np.empty(0,np.complex64))
        self.assertEqual(result['status'],'BUFFERING')
        json.dumps(result,allow_nan=False)
        for kwargs in ({'gain_db':float('inf')},{'sample_rate_sps':0},{'center_hz':True}):
            with self.assertRaises(ValueError):self.process(detector,np.zeros(1024,np.complex64),**kwargs)
