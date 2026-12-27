import unittest, sys
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from doram import spectrum,detect_three,synthetic
class TestDSP(unittest.TestCase):
    def test_sample_shape(self):
        x=synthetic(1e6,20480)
        self.assertEqual(x.shape,(20480,))
        self.assertEqual(x.dtype,np.complex64)
    def test_spectrum(self):
        f,p=spectrum(synthetic(1e6,20480),1e6)
        self.assertEqual(len(f),2048)
        self.assertTrue(np.isfinite(p).all())
        self.assertTrue(np.all(np.diff(f)>0))
    def test_comparison(self):
        _,p=spectrum(synthetic(1e6,20480),1e6)
        masks,_,_=detect_three(p)
        self.assertEqual(set(masks),{'fixed_12db','adaptive_10db','robust_5sigma'})
        self.assertTrue(all(v.dtype==np.bool_ and len(v)==len(p) for v in masks.values()))
if __name__=='__main__': unittest.main()
