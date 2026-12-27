import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from validation_v04 import clusters, score_one, synthetic_spectrum, run_synthetic
import numpy as np

class ValidationV04(unittest.TestCase):
    def test_synthetic_repeatable(self):
        a,i=synthetic_spectrum(42,12,True)
        b,j=synthetic_spectrum(42,12,True)
        self.assertEqual(i,j)
        np.testing.assert_array_equal(a,b)
    def test_cluster(self):
        a=np.zeros(512,bool);a[[100,101,200]]=True
        self.assertEqual(len(clusters(a)),2)
        self.assertEqual(score_one(a,100),(True,1))
    def test_noise_no_alarm(self):
        self.assertEqual(score_one(np.zeros(512,bool)),(False,0))
    def test_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows=run_synthetic(tmp,5)
            self.assertEqual(len(rows),9)
            self.assertTrue((Path(tmp)/'rapport_validation.md').is_file())
            self.assertTrue((Path(tmp)/'validation.png').is_file())
if __name__=='__main__': unittest.main()
