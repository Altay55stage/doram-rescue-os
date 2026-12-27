"""Profile declarations are not antenna identification or instrument validation."""
import copy
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/shared'))
import runtime
from antenna_profiles import AntennaProfiles, profile_inventory, validate_measurement


class Profiles(unittest.TestCase):
    def setUp(self):
        self.inventory = json.loads((ROOT / 'data/antennas.json').read_text())

    def measurement(self):
        return {'antenna_id': self.inventory[0]['id'], 'frequency_hz': 2.4e9,
                's11_db': -20, 'instrument': 'Laboratory VNA', 'instrument_calibrated': True}

    def test_claims_do_not_become_calibration_and_unknown_band_not_recommended(self):
        result = profile_inventory(self.inventory)
        profiles = {p['id']: p for p in result['profiles']}
        self.assertEqual(len(profiles), 4)
        self.assertEqual(profiles['photo-small-pair']['claimed']['quantity'], 2)
        for ident in ('photo-small-pair', 'photo-blue-logperiodic'):
            self.assertEqual(profiles[ident]['compatibility'], 'UNKNOWN')
            self.assertFalse(profiles[ident]['recommended_for_trial'])
        self.assertTrue(profiles['photo-black-logperiodic']['recommended_for_trial'])
        for item in profiles.values():
            self.assertFalse(item['gain_calibrated'])
            self.assertFalse(item['electrically_identified'])
            self.assertIsNone(item['gain_dbi'])
            self.assertIsNone(item['verified_band_hz'])
        self.assertFalse(result['electrical_detection_available'])

    def test_claimed_out_of_band_and_verified_source_gate(self):
        result = profile_inventory(self.inventory, frequency_hz=1e9)
        black = next(p for p in result['profiles'] if p['id']=='photo-black-logperiodic')
        self.assertEqual(black['compatibility'], 'CLAIMED_OUT_OF_BAND')
        self.assertFalse(black['recommended_for_trial'])
        modified = copy.deepcopy(self.inventory)
        modified[0].update(calibrated=True, frequency_min_hz=2e9, frequency_max_hz=3e9)
        # A calibrated flag alone does not establish a verified frequency sweep.
        self.assertIsNone(profile_inventory(modified)['profiles'][0]['verified_band_hz'])
        modified[0]['specification_source']='INSTRUMENT_VERIFIED_BAND'
        black=next(p for p in profile_inventory(modified)['profiles'] if p['id']==modified[0]['id'])
        self.assertEqual(black['compatibility'],'VERIFIED_IN_BAND')
        self.assertFalse(black['gain_calibrated'])

    def test_s11_ros_exact_and_gain_never_inferred(self):
        measured = validate_measurement(self.measurement(), self.inventory)
        self.assertAlmostEqual(measured['vswr'], 1.1/.9)
        self.assertFalse(measured['calibrated_gain'])
        self.assertIsNone(measured['gain_dbi'])
        self.assertTrue(measured['instrument_calibration_declared'])
        self.assertFalse(measured['measurement_verified_by_software'])
        p=next(p for p in profile_inventory(self.inventory,[measured])['profiles'] if p['id']==measured['antenna_id'])
        self.assertEqual(p['compatibility'],'CLAIMED_IN_BAND')
        self.assertIsNone(p['verified_band_hz'])
        self.assertEqual(len(p['s11_measurements']),1)

    def test_invalid_instrument_entries_and_nonfinite_values_rejected(self):
        for key,value in (('s11_db',0),('s11_db',float('nan')),('frequency_hz',True),
                          ('instrument',''),('instrument_calibrated','yes'),('measurement_kind','GAIN'),
                          ('vswr',5),('antenna_id','unknown')):
            record={**self.measurement(),key:value}
            with self.subTest(key=key),self.assertRaises(ValueError):
                validate_measurement(record,self.inventory)
        with self.assertRaises(ValueError):profile_inventory(self.inventory,mission='GPS')

    def test_selection_restarts_by_known_id_preserves_inventory_and_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'data').mkdir()
            inventory=root/'data/antennas.json';inventory.write_text(json.dumps(self.inventory));original=inventory.read_bytes()
            manager=AntennaProfiles(root)
            self.assertEqual(manager.snapshot()['selection_status'],'NOT_SELECTED')
            selection=manager.select({'antenna_id':self.inventory[0]['id'],'rx_port':'RX'})
            self.assertFalse(selection['physical_connection_verified'])
            self.assertEqual(AntennaProfiles(root).snapshot()['selection']['antenna_id'],self.inventory[0]['id'])
            manager.measure(self.measurement())
            self.assertEqual(inventory.read_bytes(),original)
            self.assertEqual(len(json.loads((root/'data/antenna_measurements.json').read_text())),1)
            for record in ({'antenna_id':'no'}, {'antenna_id':self.inventory[0]['id'],'gain_db':30}):
                with self.assertRaises(ValueError):manager.select(record)
            inventory.write_text(json.dumps(self.inventory[1:]))
            self.assertEqual(manager.snapshot()['selection_status'],'SAVED_PROFILE_MISSING')
            self.assertIsNone(manager.snapshot()['selection'])

    def test_invalid_stored_measurement_ignored_without_promotion(self):
        bad={**self.measurement(),'s11_db':2}
        p=next(p for p in profile_inventory(self.inventory,[bad])['profiles'] if p['id']==bad['antenna_id'])
        self.assertEqual(p['invalid_measurements_ignored'],1)
        self.assertEqual(p['s11_measurements'],[])


if __name__ == '__main__':unittest.main()
