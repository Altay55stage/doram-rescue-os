"""Focused unit tests for the Antigravity autonomous finalization modules."""
from __future__ import annotations

import math
from pathlib import Path
import sys
import tempfile
import unittest
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for sub in (
    'services/sdr-engine',
    'services/ble-decoder',
    'services/hardware-manager',
    'services/localization-engine',
    'services/signal-processing',
    'services/experiment-engine',
):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

import antenna_relative
import autonomous_validation
import bt_hopping_analyzer
import live_rf_profiles
import potential_zones
import spectral_sweep


class TestSpectralSweep(unittest.TestCase):
    def test_plan_and_stitch_cumulative(self):
        centers = spectral_sweep.plan_sweep(5_220e6, 20e6, 10e6, usable_fraction=0.75)
        self.assertEqual(len(centers), 3)
        rng = np.random.default_rng(7)
        slices = []
        for c in centers:
            n = 16384
            t = np.arange(n) / 10e6
            iq = (rng.normal(0, 0.01, n) + 1j * rng.normal(0, 0.01, n)).astype(np.complex64)
            offset = 5_222e6 - c
            if abs(offset) < 4e6:
                iq += (0.08 * np.exp(1j * 2 * math.pi * offset * t)).astype(np.complex64)
            slices.append({'iq': iq, 'center_hz': c, 'sample_rate_sps': 10e6})
        out = spectral_sweep.stitch_cumulative_spectrum(slices, 5_220e6, 20e6, mode='SIMULATED')
        self.assertEqual(out['status'], 'EVALUATED')
        self.assertFalse(out['instantaneous_bandwidth_verified'])
        self.assertGreaterEqual(out['coverage_fraction'], 0.99)
        self.assertGreater(out['active_bins'], 0)


class TestBluetoothHopping(unittest.TestCase):
    def test_state_machine_never_invents_connected(self):
        self.assertEqual(bt_hopping_analyzer.classify_bluetooth_state(rf_energy_only=True)['state'], 'RF_UNIDENTIFIED')
        self.assertEqual(bt_hopping_analyzer.classify_bluetooth_state(crc_valid_adv=True)['state'], 'BLE_ADVERTISING')
        self.assertEqual(bt_hopping_analyzer.classify_bluetooth_state(native_discovered=True)['state'], 'NATIVE_DISCOVERY')
        self.assertEqual(bt_hopping_analyzer.classify_bluetooth_state(hci_state='CONNECTED_CONFIRMED')['state'], 'CONNECTION_CONFIRMED')
        self.assertEqual(bt_hopping_analyzer.classify_bluetooth_state()['state'], 'UNKNOWN')

    def test_adv_only_does_not_validate_full_hopping(self):
        evs = [
            {'timestamp_s': 0.0, 'frequency_hz': 2402e6, 'verified': True},
            {'timestamp_s': 0.1, 'frequency_hz': 2426e6, 'verified': True},
            {'timestamp_s': 0.2, 'frequency_hz': 2480e6, 'verified': True},
        ]
        res = bt_hopping_analyzer.analyze_hopping(evs, protocol='BLE', mode='REPLAY')
        self.assertEqual(res['status'], 'ADV_CHANNELS_ONLY')
        self.assertFalse(res['full_hopping_validated'])

    def test_classic_simulated_hopping(self):
        evs = [
            {'timestamp_s': i * 0.000625, 'frequency_hz': bt_hopping_analyzer.CLASSIC_CHANNELS[(i * 5) % 79], 'verified': True}
            for i in range(30)
        ]
        res = bt_hopping_analyzer.analyze_hopping(evs, protocol='CLASSIC', mode='SIMULATED')
        self.assertTrue(res['full_hopping_validated'])
        self.assertEqual(res['total_protocol_channels'], 79)

    def test_physical_candidates_and_disjoint_frequency_events_do_not_prove_hopping(self):
        frequencies = bt_hopping_analyzer.CLASSIC_CHANNELS
        events = [{'timestamp_s': i * 0.000625, 'frequency_hz': frequencies[i], 'verified': False}
                  for i in range(30)]
        result = bt_hopping_analyzer.analyze_hopping(events, protocol='CLASSIC', observed_channels=[0, 100])
        self.assertEqual(result['status'], 'NO_VERIFIED_CHANNEL_EVENTS')
        self.assertEqual(len(result['candidate_channel_counts']), 30)
        self.assertEqual(result['observed_channels'], [])
        self.assertEqual(result['monitored_channel_coverage_fraction'], 0.0127)
        self.assertEqual(result['transitions'], 0)
        for event in events:
            event['verified'] = True
        result = bt_hopping_analyzer.analyze_hopping(events, protocol='CLASSIC', mode='REPLAY')
        self.assertEqual(result['status'], 'VERIFIED_CHANNEL_EVENTS')
        self.assertEqual(result['transitions'], 29)
        self.assertFalse(result['full_hopping_validated'])
        self.assertFalse(result['physical_hopping_validated'])
        self.assertIsNone(result['hop_rate_hz_estimate'])
        self.assertIsNone(result['monitored_channel_coverage_fraction'])


class TestAntennaRelative(unittest.TestCase):
    def test_stationary_and_ab(self):
        a = antenna_relative.characterize_stationary_series([-67, -67, -66, -68], antenna_id='A', frequency_hz=5.22e9, mode='REAL')
        self.assertEqual(a['status'], 'RELATIVE_STABILITY_MEASURED')
        self.assertIsNone(a['s11_db'])
        cmp_res = antenna_relative.compare_relative_ab([-70, -70, -69], [-62, -62, -63])
        self.assertTrue(cmp_res['statistically_distinct'])
        self.assertAlmostEqual(cmp_res['delta_b_minus_a_db'], 8.0, places=1)

    def test_conditional_link_budget(self):
        lb = antenna_relative.conditional_link_budget_range(
            frequency_hz=2.402e9, tx_eirp_dbm=0.0, rx_gain_dbi=6.0,
            cable_loss_db=1.0, rx_sensitivity_dbm=-85.0, path_loss_exponent=2.0,
        )
        self.assertEqual(lb['coverage_type'], 'THEORETICAL_CONDITIONAL_NOT_MEASURED')
        self.assertIsNone(lb['measured_coverage_m'])
        self.assertGreater(lb['estimated_range_m'], 10.0)


class TestPotentialZones(unittest.TestCase):
    def test_no_fake_zone_from_stationary(self):
        now = '2026-12-23T20:00:00+00:00'
        res = potential_zones.build_potential_zones(
            [{'id': '1', 'sensor': 'b200', 'provenance': 'REAL_LIVE', 'timestamp_utc': now, 'signal_type': 'RF'}],
            now_utc=now,
        )
        self.assertEqual(res['status'], 'INSUFFICIENT_SPATIAL_DATA')
        self.assertEqual(res['zone_count'], 0)

    def test_dedup_and_guidance(self):
        now = '2026-12-23T20:00:00+00:00'
        raw = [
            {'id': 'a', 'sensor': 'b200', 'provenance': 'SIMULATION', 'timestamp_utc': now, 'signal_type': 'BLE',
             'source_key': 'S1', 'position': {'x_m': 1, 'y_m': 1}, 'relative_power_db': -60, 'quality': 0.8},
            {'id': 'a', 'sensor': 'b200', 'provenance': 'SIMULATION', 'timestamp_utc': now, 'signal_type': 'BLE',
             'source_key': 'S1', 'position': {'x_m': 1, 'y_m': 1}, 'relative_power_db': -60, 'quality': 0.9},
        ]
        fused = potential_zones.fuse_observations(raw, now_utc=now)
        self.assertEqual(fused['observation_count'], 1)
        self.assertEqual(potential_zones.guide_zone_step([
            {'source_key': 'S1', 'power_db': -70, 'uncertainty_db': 1.5},
            {'source_key': 'S2', 'power_db': -50, 'uncertainty_db': 1.5},
        ])['action'], 'ABSTAIN')
        self.assertEqual(potential_zones.guide_zone_step([
            {'source_key': 'S1', 'power_db': -70, 'uncertainty_db': 1.5},
            {'source_key': 'S1', 'power_db': -60, 'uncertainty_db': 1.5},
        ])['action'], 'ADVANCE')
        self.assertEqual(potential_zones.guide_zone_step([
            {'source_key': 'S1', 'power_db': -60, 'uncertainty_db': 1.5},
            {'source_key': 'S1', 'power_db': -70, 'uncertainty_db': 1.5},
        ])['action'], 'RETREAT')


class TestLiveRFProfiles(unittest.TestCase):
    def test_profile_router_and_profile1(self):
        self.assertEqual(live_rf_profiles.select_profile(1e6)['profile'], 'PROFILE_1_MONITOR_1MSPS')
        self.assertEqual(live_rf_profiles.select_profile(4e6)['profile'], 'PROFILE_2_BLE_4MSPS')
        self.assertTrue(live_rf_profiles.select_profile(10e6)['torchsig_compatible'])
        rng = np.random.default_rng(1)
        n = 16384
        t = np.arange(n) / 1e6
        noise = (rng.normal(0, 0.01, n) + 1j * rng.normal(0, 0.01, n)).astype(np.complex64)
        tone = noise + (0.08 * np.exp(1j * 2 * math.pi * 120e3 * t)).astype(np.complex64)
        self.assertFalse(live_rf_profiles.detect_anomaly_profile1(noise, 1e6)['anomaly_detected'])
        self.assertTrue(live_rf_profiles.detect_anomaly_profile1(tone, 1e6)['anomaly_detected'])


class TestAutonomousValidation(unittest.TestCase):
    def test_spies_matrix_has_eight_requirements(self):
        m = autonomous_validation.spies_matrix(ROOT)
        self.assertEqual(len(m['requirements']), 8)
        self.assertEqual(m['indicators']['spies_software_readiness'], '8/8')
        self.assertEqual(m['rubric_version'], 'v1.0')
        with tempfile.TemporaryDirectory() as td:
            rep = autonomous_validation.run_autonomous_profile(ROOT, Path(td))
            self.assertTrue(Path(rep['report_path']).is_file())


if __name__ == '__main__':
    unittest.main()
