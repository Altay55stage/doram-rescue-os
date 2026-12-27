import copy
import json
from pathlib import Path
import sys
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/signal-processing'))
from ml_signal_detector import features, predict, train_simulated, validate_model


class MLSignalBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model,cls.report=train_simulated(80,40,112,113)

    def test_independent_balanced_heldout_and_finite_metrics(self):
        report=self.report
        self.assertNotEqual(report['train_seed'],report['test_seed'])
        self.assertEqual(report['test_class_balance'],{'event':20,'noise':20})
        self.assertEqual(sum(report['confusion'].values()),40)
        self.assertEqual(report['block_samples'],16384)
        self.assertEqual(report['nfft'],1024)
        self.assertEqual(self.model['input_samples'],16384)
        for key in ('detection_rate','false_alarm_rate_per_block'):
            self.assertTrue(0<=report[key]<=1)
        self.assertIn('COLORED_NOISE',report['test_kinds'])
        for event in ('TONE','BURST'):
            for noise in ('WHITE_NOISE','COLORED_NOISE'):
                self.assertIn(event+'_IN_'+noise,report['test_kinds'])
        self.assertFalse(report['field_validated']);self.assertFalse(report['live_integration'])
        json.dumps(report,allow_nan=False)

    def test_reproducible_and_train_only_normalization(self):
        model,report=train_simulated(80,40,112,113)
        self.assertEqual(model,self.model)
        self.assertEqual(report['confusion'],self.report['confusion'])
        other,_=train_simulated(80,40,112,114)
        self.assertEqual(other,self.model)
        with self.assertRaises(ValueError):train_simulated(80,40,112,112)

    def test_iq_scale_invariance_no_mutation_and_provenance(self):
        rng=np.random.default_rng(7)
        x=rng.normal(size=16384)+1j*rng.normal(size=16384);before=x.copy()
        np.testing.assert_allclose(features(x),features(x*1e-6),atol=1e-9)
        np.testing.assert_array_equal(x,before)
        result=predict(x,self.model,'REAL')
        self.assertEqual(result['mode'],'REAL');self.assertEqual(result['training_mode'],'SIMULATED')
        self.assertEqual(result['human_presence'],'UNKNOWN');self.assertIsNone(result['distance_m'])
        self.assertEqual(result['device_type'],'UNKNOWN')

    def test_invalid_inputs_and_models(self):
        for x in (np.zeros(512,complex),np.zeros(2048),np.ones((2,1024),complex),np.array([complex(float('nan'),1)]*1024),np.zeros(262145,complex)):
            with self.assertRaises(ValueError):features(x)
        self.assertTrue(np.isfinite(features(np.zeros(2048,complex))).all())
        for name,value in [('scale',[0]*5),('weights',[float('inf')]*5),('bias',True),('threshold',1),('mean',[1]),('training_mode','REAL')]:
            invalid=copy.deepcopy(self.model);invalid[name]=value
            with self.assertRaises(ValueError):validate_model(invalid)

    def test_inference_requires_training_block_length(self):
        for length in (1024,8192,16383,16385,32768,262144):
            with self.assertRaises(ValueError):
                predict(np.zeros(length,complex),self.model,'SIMULATED')
        for value in (None,True,1024,32768,16384.0,'16384'):
            invalid=copy.deepcopy(self.model);invalid['input_samples']=value
            with self.assertRaises(ValueError):validate_model(invalid)
        invalid=copy.deepcopy(self.model);del invalid['input_samples']
        with self.assertRaises(ValueError):validate_model(invalid)
        self.assertTrue(np.isfinite(predict(np.zeros(16384,complex),self.model,'SIMULATED')['event_score']))

if __name__=='__main__':unittest.main()
