import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import server
class Tests(unittest.TestCase):
 def test_band_values(self):
  self.assertEqual(len(server.BANDS['wifi']),3)
  self.assertEqual(len(server.BANDS['ble']),3)
 def test_simulation_run(self):
  r=server.run_scan('fm','TEST_ANTENNE',20,True)
  self.assertEqual(r['mode'],'SIMULATION')
  self.assertEqual(len(r['rows']),3)
  self.assertEqual(r['samples'],750000)
  self.assertTrue((server.RUNS/r['id']/'manifest.json').exists())
 def test_invalid_gain(self):
  with self.assertRaises(ValueError):server.run_scan('wifi','test',75,True)
 def test_bad_band(self):
  with self.assertRaises(ValueError):server.run_scan('attack','test',20,True)
if __name__=='__main__':unittest.main()
