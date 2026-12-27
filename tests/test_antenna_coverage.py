"""Synthetic regression fixtures for the range model, never RF proof."""

import copy
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/shared'))
import runtime
from antenna_coverage import coverage_for_observation, evaluate_coverage
from antenna_profiles import AntennaProfiles


class CoverageTests(unittest.TestCase):
    profile = 'photo-black-logperiodic'
    hardware = {'receiver_id': 'B200mini:test', 'rx_port': 'RX2', 'connection_id': 'mock'}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'data').mkdir()
        inventory = ROOT / 'data/antennas.json'
        (self.root / 'data/antennas.json').write_bytes(inventory.read_bytes())
        self.manager = AntennaProfiles(self.root)
        self.manager.select({'antenna_id': self.profile, 'rx_port': 'RX2'})
        self.setup = self.manager.confirm_setup({
            'antenna_id': self.profile, 'physically_connected': True,
            'bearing_deg': 90, 'cable_id': 'test-cable', 'cable_loss_db': .75,
        }, self.hardware)
        self.observation = {
            'mode': 'REAL', 'band_eligible': True, 'antenna_port': 'RX2', 'terrain_id': 'test-site',
            'receiver_id': self.hardware['receiver_id'], 'connection_id': self.hardware['connection_id'],
            'antenna_confirmed_utc': self.setup['confirmation']['confirmed_utc'],
            'receiver': {'longitude_deg': 6.8, 'latitude_deg': 47.5, 'accuracy_m': 1},
            'frequency_hz': 2.402e9, 'gain_db': 30, 'sample_rate_sps': 1e6, 'rf_bandwidth_hz': 1e6,
        }
        self.calibration = {
            **{key: self.observation[key] for key in ('frequency_hz', 'gain_db', 'sample_rate_sps',
                                                       'rf_bandwidth_hz', 'terrain_id', 'receiver_id')},
            'id': 'synthetic-fixture', 'mode': 'REAL', 'kind': 'REFERENCE_BEACON_RANGE',
            'antenna_id': self.profile, 'rx_port': 'RX2', 'directivity': 'DIRECTIONAL', 'beamwidth_deg': 60,
            'cable_id': 'test-cable', 'cable_loss_db': .75, 'reference_source_id': 'test-beacon',
            'reference_eirp_dbm': 0, 'antenna_gain_dbi': 7, 'sensitivity_dbm': -84,
            'instrument_uncertainty_db': 2,
        }
        directory = self.root / 'data/antenna_rf_calibrations/fixture'
        self.evidence_dir = directory / 'evidence'
        self.evidence_dir.mkdir(parents=True)
        for field in ('sensitivity_evidence_sha256', 'antenna_gain_evidence_sha256',
                      'beamwidth_evidence_sha256', 'pattern_evidence_sha256'):
            self.calibration[field] = self.save_evidence(field)
        for role, distances, angles in [('fit', [2, 4, 8, 24], [0, 0, 0, 0]),
                                         ('holdout', [3, 5, 9, 20], [0, -25, 25, 0])]:
            records = []
            for distance, angle in zip(distances, angles):
                row = {'distance_m': distance, 'rssi_dbm': -64-20*math.log10(distance),
                       'bearing_offset_deg': angle}
                records.append({**row, 'evidence_sha256': self.save_evidence(role, **row)})
            self.calibration[role] = records
        self.calibration_file = directory / 'calibration.json'
        self.calibration_file.write_text(json.dumps(self.calibration))

    def save_evidence(self, role, **row):
        # The test only checks format and provenance gates. These are mock values.
        data = json.dumps({'mode': 'REAL', 'calibration_id': 'synthetic-fixture', 'role': role,
                           'measured_utc': '2026-01-01T10:00:00Z', 'instrument': 'test-double',
                           'raw_artifact_reference': 'test-double.irrelevant', **row}).encode()
        fingerprint = hashlib.sha256(data).hexdigest()
        (self.evidence_dir / (fingerprint + '.json')).write_bytes(data)
        return fingerprint

    def test_setup_survives_readback_but_requires_confirmation_after_reconnect(self):
        self.assertEqual(self.setup['status'], 'OPERATOR_CONFIRMED')
        self.assertFalse(self.setup['physical_connection_verified'])
        self.assertEqual(AntennaProfiles(self.root).setup(self.hardware)['status'], 'OPERATOR_CONFIRMED')
        self.assertEqual(self.manager.setup({**self.hardware, 'connection_id': 'new'})['status'],
                         'CONFIRMATION_REQUIRED')
        self.assertEqual(self.manager.setup({**self.hardware, 'rx_port': 'TX/RX'})['status'], 'PORT_MISMATCH')
        self.assertEqual(self.manager.setup({**self.hardware, 'connected': False})['status'],
                         'RECEIVER_OR_PORT_UNKNOWN')

    def test_no_calibration_yields_no_radius_even_with_setup(self):
        result = evaluate_coverage(None, self.setup, self.observation)
        self.assertEqual(result['status'], 'RANGE_UNKNOWN')
        self.assertIsNone(result['geometry'])
        self.assertIsNone(result['radius_m'])

    def test_independent_calibration_yields_conditional_sector_and_heldout_errors(self):
        result = coverage_for_observation(self.root, self.setup, self.observation)
        self.assertEqual(result['status'], 'CALIBRATED_CONDITIONAL')
        self.assertAlmostEqual(result['radius_m'], 10)
        self.assertEqual(result['beamwidth_deg'], 60)
        ring = result['geometry']['coordinates'][0]
        self.assertEqual(ring[0], [6.8, 47.5])
        self.assertEqual(ring[-1], ring[0])
        self.assertTrue(all(lon > ring[0][0] for lon, _ in ring[1:-1]))
        interval = result['uncertainty']['radius_interval_m']
        self.assertLess(interval[0], 10)
        self.assertGreater(interval[1], 10)
        self.assertAlmostEqual(result['uncertainty']['holdout_mae_db'], 0)

    def test_omnidirectional_model_uses_ring_and_ignores_declared_direction(self):
        result = evaluate_coverage({**self.calibration, 'directivity': 'OMNIDIRECTIONAL'}, self.setup, self.observation)
        self.assertEqual(result['status'], 'CALIBRATED_CONDITIONAL')
        self.assertIsNone(result['beamwidth_deg'])
        self.assertIsNone(result['orientation_deg'])
        self.assertNotEqual(result['geometry']['coordinates'][0][0], [6.8, 47.5])

    def test_frequency_gain_missing_pose_stale_setup_and_nonreal_fail_closed(self):
        for changes in ({'frequency_hz': 2.403e9}, {'gain_db': 32}, {'receiver': None},
                        {'receiver': {**self.observation['receiver'], 'accuracy_m': 20}},
                        {'connection_id': 'new'}, {'antenna_confirmed_utc': 'previous'},
                        {'mode': 'REPLAY'}, {'band_eligible': False}, {'terrain_id': 'other-site'}):
            with self.subTest(changes=changes):
                result = evaluate_coverage(self.calibration, self.setup, {**self.observation, **changes})
                self.assertEqual(result['status'], 'RANGE_UNKNOWN')

    def test_tampered_evidence_and_extrapolation_fail_closed(self):
        fingerprint = self.calibration['holdout'][0]['evidence_sha256']
        (self.evidence_dir/(fingerprint + '.json')).write_text('{}')
        self.assertEqual(coverage_for_observation(self.root, self.setup, self.observation)['status'],
                         'RANGE_UNKNOWN')
        far_cutoff = {**self.calibration, 'sensitivity_dbm': -120}
        self.assertEqual(evaluate_coverage(far_cutoff, self.setup, self.observation)['status'],
                         'RANGE_UNKNOWN')
        duplicated = copy.deepcopy(self.calibration)
        duplicated['holdout'][0]['evidence_sha256'] = duplicated['fit'][0]['evidence_sha256']
        self.assertEqual(evaluate_coverage(duplicated, self.setup, self.observation)['status'],
                         'RANGE_UNKNOWN')


if __name__ == '__main__':
    unittest.main()
