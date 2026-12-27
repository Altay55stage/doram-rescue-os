"""Focused unit tests for the Electronic Observation Engine."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/sdr-engine'))
import electronic_observation as eo


class TestElectronicObservation(unittest.TestCase):
    def test_mode_controller_defaults_passive_and_requires_auth(self):
        ctrl = eo.ObservationModeController()
        snap = ctrl.snapshot()
        self.assertEqual(snap['mode'], 'PASSIF')
        self.assertFalse(snap['tx_audit']['rescue_os_tx_enabled'])
        with self.assertRaises(ValueError):
            ctrl.set_mode('ACTIF_AUTORISE', authorized_by_operator=False)
        with self.assertRaises(ValueError):
            ctrl.set_mode('HYBRIDE', authorized_by_operator='false')
        snap2 = ctrl.set_mode('HYBRIDE', authorized_by_operator=True)
        self.assertEqual(snap2['mode'], 'HYBRIDE')
        self.assertTrue(snap2['active_discovery_authorized'])
        snap3 = ctrl.set_mode('PASSIF')
        self.assertFalse(snap3['active_discovery_authorized'])

    def test_matrices_cover_requested_categories(self):
        self.assertGreaterEqual(len(eo.DEVICE_OBSERVABILITY_MATRIX), 18)
        self.assertGreaterEqual(len(eo.NON_CONVENTIONAL_TECH_MATRIX), 4)
        self.assertTrue(all(not t['b200mini_compatible'] for t in eo.NON_CONVENTIONAL_TECH_MATRIX))

    def test_active_passive_correlation_refuses_coincidence(self):
        res_coinc = eo.correlate_active_passive([-70, -70, -69], [-60, -60, -61], solicitation_ack=False)
        self.assertEqual(res_coinc['status'], 'COINCIDENCE_UNCONFIRMED')
        self.assertFalse(res_coinc['confirmed'])
        res_ok = eo.correlate_active_passive([-70, -70, -69], [-60, -60, -61], solicitation_ack=True, latency_s=0.12)
        self.assertEqual(res_ok['status'], 'CONFIRMED_RESPONSE')
        self.assertTrue(res_ok['confirmed'])
        res_pass = eo.correlate_active_passive([-70, -70], [-60, -60], mode='PASSIF')
        self.assertEqual(res_pass['status'], 'PASSIVE_MODE_NO_CORRELATION')

    def test_unintended_em_and_nljd_sim(self):
        rng = np.random.default_rng(42)
        iq = (rng.normal(0, 0.01, 16384) + 1j * rng.normal(0, 0.01, 16384)).astype(np.complex64)
        t = np.arange(16384) / 1e6
        iq += (0.05 * np.exp(1j * 2 * np.pi * 100e3 * t)).astype(np.complex64)
        em = eo.analyze_unintended_emissions(iq, 1e6, 500e6)
        self.assertEqual(em['status'], 'EVALUATED')
        self.assertGreater(em['narrow_spur_bins'], 0)
        self.assertEqual(em['device_attribution'], 'UNKNOWN')
        nljd_sc = eo.simulate_nljd_harmonic_response(semiconductor_present=True)
        nljd_co = eo.simulate_nljd_harmonic_response(semiconductor_present=False)
        self.assertEqual(nljd_sc['mode'], 'SIMULATION')
        self.assertFalse(nljd_sc['physical_sensor_available'])
        self.assertGreater(nljd_sc['ratio_2f_minus_3f_db'], nljd_co['ratio_2f_minus_3f_db'])


if __name__ == '__main__':
    unittest.main()
