import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('wi2sar_reference', ROOT/'experiments/wi2sar_reference.py')
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)


class Wi2SARReferenceTests(unittest.TestCase):
    def test_official_fixture(self):
        report = reference.replay()
        self.assertEqual(report['mode'], 'REPLAY')
        self.assertFalse(report['pluto_validated'])
        row = report['results'][0]
        self.assertEqual(row['prediction']['azimuth_deg'], 180)
        self.assertEqual(row['prediction']['elevation_deg'], 30)
        self.assertLess(row['angular_error_deg'], 1e-5)
        self.assertIsNone(row['prediction']['distance_m'])
        self.assertIsNone(row['prediction']['confidence_probability'])
        self.assertEqual(report['spies_comparison']['status'], 'NOT_COMPARABLE_DATA')

    def test_angular_error_wrap_and_poles(self):
        self.assertAlmostEqual(reference.angular_error_deg((359,0),(1,0)), 2., places=9)
        self.assertAlmostEqual(reference.angular_error_deg((0,90),(200,90)), 0.)
        self.assertAlmostEqual(reference.angular_error_deg((0,0),(180,0)), 180.)

    def test_flat_or_unidentified_scalar_rejected(self):
        data = ROOT/'data/research/wi2sar'
        layout = reference.load_layout(str(data/'layout.yaml'))
        _, measured = reference.read_measured_rssi_from_file(str(data/'test.tsv'),layout)
        with self.assertRaises(ValueError):
            reference.estimate_direction(measured, [-50]*len(measured.antenna_tags), {})
        with self.assertRaises(ValueError):
            reference.estimate_direction(measured, [-50], {})

    def test_nonfinite_rejected(self):
        data = ROOT/'data/research/wi2sar'
        layout = reference.load_layout(str(data/'layout.yaml'))
        rows, measured = reference.read_measured_rssi_from_file(str(data/'test.tsv'),layout)
        rss = rows[0][1].copy()
        rss[0] = float('nan')
        with self.assertRaises(ValueError):
            reference.estimate_direction(measured,rss,{})

    def test_rotation_and_common_power_offset(self):
        data = ROOT/'data/research/wi2sar'
        layout = reference.load_layout(str(data/'layout.yaml'))
        dataset, calibration, calibration_layout = reference.load_signals(str(data/'sheet.tsv'),layout)
        beam = reference.construct_beam_pattern(dataset,calibration_layout,calibration,True)
        rows, measured = reference.read_measured_rssi_from_file(str(data/'test.tsv'),layout)
        # A common RSS power offset must not turn into a different bearing.
        predicted = reference.estimate_direction(measured,rows[0][1]+12,beam.interpolated_beam_pattern)
        self.assertEqual((predicted['azimuth_deg'],predicted['elevation_deg']),(180,30))
        # Rotate all directions across the 360° boundary, without changing RSS.
        predicted = reference.estimate_direction(measured.add_offset((200,0)),rows[0][1],beam.interpolated_beam_pattern)
        self.assertEqual((predicted['azimuth_deg'],predicted['elevation_deg']),(20,30))


if __name__ == '__main__':
    unittest.main()
