import sys, unittest
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from benchmark_v03 import analyze_iq, CENTERS, GAINS
from doram import synthetic
class BenchmarkTests(unittest.TestCase):
    def test_matrix(self):
        self.assertEqual((len(CENTERS),len(GAINS)),(3,3))
    def test_analyze(self):
        iq=synthetic(1e6, 25000)
        r=analyze_iq(iq,100e6,1e6)
        self.assertEqual(len(r['flagged_bins']),3)
        self.assertTrue(np.isfinite(r['rms']))
        self.assertEqual(r['dc_region_excluded_hz'],15000)
    def test_zeros_detected(self):
        r=analyze_iq(np.zeros(20480,dtype=np.complex64),100e6,1e6)
        self.assertTrue(r['quantized_zero_observation'])
if __name__=='__main__': unittest.main()
