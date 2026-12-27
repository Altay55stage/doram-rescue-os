import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]/'src'))
import numpy as np
from field_v05 import evaluate,quality,compare,FREQS
class TestFieldV05(unittest.TestCase):
 def test_bands(self):
  self.assertEqual(len(FREQS['wifi']),3)
  self.assertEqual(len(FREQS['ble']),3)
 def test_quality_zero_not_loss(self):
  q=quality(np.array([0,0,1+1j,1+0j],dtype=np.complex64))
  self.assertEqual(q['exact_zero_fraction_observation_only'],.5)
  self.assertFalse(q['usb_loss_verified'])
 def test_analyze(self):
  rng=np.random.default_rng(11)
  x=(rng.normal(size=8192)+1j*rng.normal(size=8192)).astype(np.complex64)*.01
  a,_,_,_=evaluate(x,1e6)
  self.assertEqual(len(a['flagged_bins']),3)
 def test_pairs(self):
  base={'band':'wifi','frequency_hz':2412e6,'repeat':1,'analysis':{'max_excess_db':3.,'mean_positive_excess_db':1.,'flagged_bins':{'fixed_12db':1,'adaptive_10db':2,'robust_5sigma':3}}}
  ctrl=dict(base,condition='control')
  test=dict(base,condition='test',analysis=dict(base['analysis'],max_excess_db=8.))
  paired=compare([ctrl,test]);self.assertEqual(len(paired),1)
  self.assertEqual(paired[0]['test_minus_control_max_excess_db'],5.)
if __name__=='__main__':unittest.main()
