"""Instrument-file conversion and provenance, without pretending to perform RF."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/shared'))
import runtime
from antenna_profiles import AntennaProfiles, parse_touchstone_s1p


class Touchstone(unittest.TestCase):
    def test_db_ma_ri_and_frequency_units_have_same_physical_result(self):
        fixtures = ('# GHz S DB R 50\n2.4 -20 90 ! comment',
                    '# MHz S MA R 50\n2400 .1 90',
                    '# kHz S RI R 50\n2400000 0 .1',
                    '# Hz S RI R 50\n2400000000 0 .1')
        for text in fixtures:
            with self.subTest(text=text):
                result = parse_touchstone_s1p(text)
                point = result['points'][0]
                self.assertEqual(point['frequency_hz'], 2.4e9)
                self.assertAlmostEqual(point['s11_db'], -20)
                self.assertAlmostEqual(point['vswr'], 1.1/.9)
                self.assertAlmostEqual(point['phase_deg'], 90)
                self.assertFalse(result['gain_calibrated'])
                self.assertFalse(result['band_calibrated'])
                self.assertEqual(result['reference_impedance_ohm'], 50)

    def test_option_defaults_and_reference_not_silently_renormalized(self):
        result = parse_touchstone_s1p('#\n2.4 .1 0')
        self.assertEqual(result['input_pair_format'], 'MA')
        self.assertEqual(result['points'][0]['frequency_hz'], 2.4e9)
        result = parse_touchstone_s1p('# MHz S RI R 75\n2400 .1 0')
        self.assertEqual(result['reference_impedance_ohm'], 75)
        self.assertAlmostEqual(result['points'][0]['reflection_magnitude'], .1)

    def test_ideal_endpoints_are_explicit_and_json_finite(self):
        result = parse_touchstone_s1p('# MHz S RI R 50\n2400 0 0\n2500 1 0')
        match, reflected = result['points']
        self.assertIsNone(match['s11_db'])
        self.assertEqual(match['endpoint'], 'PERFECT_MATCH')
        self.assertEqual(match['vswr'], 1)
        self.assertIsNone(reflected['vswr'])
        self.assertEqual(reflected['endpoint'], 'TOTAL_REFLECTION')
        json.dumps(result, allow_nan=False)

    def test_unsupported_ambiguous_nonfinite_and_nonpassive_files_rejected(self):
        inputs = ('2400 .1 0', '# THz S RI R 50\n2400 .1 0',
                  '# MHz Y RI R 50\n2400 .1 0', '# MHz S RI R 0\n2400 .1 0',
                  '[Version] 2.0\n# MHz S RI R 50\n2400 .1 0',
                  '# MHz S RI R 50\n2400 nan 0', '# MHz S MA R 50\n2400 -.1 0',
                  '# MHz S MA R 50\n2400 1.1 0', '# MHz S DB R 50\n2400 1 0',
                  '# MHz S RI R 50\n2400 .1 0\n2400 .2 0',
                  '# MHz S RI R 50\n2400 .1 0 .2 0', '# MHz S RI R 50',
                  '# MHz S RI R 50\n2400 .1 0\n# GHz S RI R 50')
        for text in inputs:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_touchstone_s1p(text)

    def test_import_persists_original_digest_and_independent_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/'data').mkdir()
            inventory = (ROOT/'data/antennas.json').read_bytes()
            (root/'data/antennas.json').write_bytes(inventory)
            ident = json.loads(inventory)[0]['id']
            manager = AntennaProfiles(root)
            content = '! Actual fixture, not a physical measurement\n# MHz S DB R 50\n2400 -20 0\n2500 -10 0\n'
            record = manager.import_touchstone({'antenna_id': ident, 'filename': 'fixture.s1p',
                                               'content': content, 'instrument': 'Test fixture VNA',
                                               'instrument_calibrated': True})
            raw_path = root/record['source_path']
            self.assertEqual(raw_path.read_bytes(), content.encode())
            snapshot = AntennaProfiles(root).snapshot()
            self.assertTrue(snapshot['touchstone_sweeps'][0]['source_integrity_verified'])
            self.assertEqual(snapshot['matching_comparison']['best_matching_trial_antenna_id'], ident)
            self.assertEqual(snapshot['matching_comparison']['measured_point']['frequency_difference_hz'], 0)
            # A distant point or a different impedance is not silently compared.
            self.assertIsNone(manager.snapshot(frequency_hz=2.7e9)['matching_comparison']['best_matching_trial_antenna_id'])
            self.assertTrue(record['instrument_calibration_declared'])
            self.assertFalse(record['measurement_verified_by_software'])
            self.assertEqual((root/'data/antennas.json').read_bytes(), inventory)
            self.assertFalse((root/'data/antenna_measurements.json').exists())
            raw_path.write_text('corrupted')
            self.assertFalse(manager.snapshot()['touchstone_sweeps'][0]['source_integrity_verified'])
            self.assertIsNone(manager.snapshot()['matching_comparison']['best_matching_trial_antenna_id'])
            for update in ({'filename':'../escape.s1p'}, {'instrument':''},
                           {'instrument_calibrated':'yes'}, {'antenna_id':'unknown'}):
                with self.subTest(update=update), self.assertRaises(ValueError):
                    manager.import_touchstone({'antenna_id':ident, 'filename':'safe.s1p',
                                               'content':content, 'instrument':'VNA', **update})


if __name__ == '__main__':
    unittest.main()
