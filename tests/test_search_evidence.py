"""Geographic reception evidence cannot become transmitter/person locations."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('search_evidence', ROOT/'services/localization-engine/search_evidence.py')
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.
        self.evidence = module.SearchEvidence(clock=lambda: self.now)

    def pose(self, **changes):
        return {'mode': 'REAL', 'provenance': 'BROWSER_STATION_GEOLOCATION',
                'latitude_deg': 48., 'longitude_deg': 2., 'accuracy_m': 15,
                'timestamp_s': self.now} | changes

    def ble(self, run='run', when=None, power=-80, mode='REAL'):
        return {'mode': mode, 'source': 'USRP_RX2', 'captures': [{
            'mode': mode, 'antenna_port': 'RX2', 'run_id': run,
            'source_created_utc': module._utc(self.now if when is None else when),
            'decoded_crc_packets': 8, 'sources': [{'id': 'temporary', 'packet_count': 5,
                'relative_power_db_median': power}]}]}

    def monitor(self, stamp=None):
        return {'mode': 'REAL', 'channels': [{'mode': 'REAL', 'status': 'MEASURED_RF_ENERGY',
            'frequency_hz': 2412e6, 'source_created_utc': module._utc(self.now if stamp is None else stamp),
            'weak_signals': {'candidates': [{}, {}, {}]}, 'narrowband_candidates': [{}, {}]}]}

    def test_requires_current_real_receiver_and_finite_coordinates(self):
        for key, value in (('mode', 'SIMULATED'), ('provenance', 'IP_LOCATION'),
                           ('latitude_deg', float('nan')), ('longitude_deg', 181),
                           ('accuracy_m', -1), ('timestamp_s', self.now+6),
                           ('timestamp_s', self.now-121), ('fixed_station', True)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.evidence.set_receiver(self.pose(**{key: value}))
        receiver = self.evidence.set_receiver(self.pose())
        self.assertEqual(receiver['status'], 'CURRENT')
        self.now += 121
        self.assertEqual(self.evidence.snapshot()['receiver']['status'], 'STALE')

    def test_fixed_station_is_declared_not_gps_and_persists(self):
        receiver = self.evidence.set_receiver(self.pose(provenance='OPERATOR_DECLARED', fixed_station=True))
        self.assertEqual(receiver['semantics'], 'FIXED_STATION_DECLARED_NOT_GPS')
        self.now += 3600
        self.assertEqual(self.evidence.snapshot()['receiver']['status'], 'CURRENT')
        self.evidence.ingest(ble=self.ble())
        self.assertEqual(len(self.evidence.snapshot()['zones']), 1)

    def test_pluto_coverage_uses_actual_graph_bracket_and_matching_rf_readbacks(self):
        self.evidence.set_receiver(self.pose())
        self.now += 1
        capture = {
            'mode': 'REAL', 'operation': 'CAPTURE', 'status': 'COMPLETE',
            'receive_only': True, 'backend': 'GNU_RADIO_IIO', 'sample_count': 65536,
            'iq_sha256': 'a' * 64, 'rx_started_utc': module._utc(self.now - .25),
            'rx_ended_utc': module._utc(self.now),
            'settings': {'frequency_hz': 2412e6, 'sample_rate_sps': 1e6, 'rf_bandwidth_hz': 1e6},
            'quality': {'clipping_detected': False, 'parameter_stability': 'MATCHED_ENDPOINTS',
                        'delivery': {'delivered_count_matches': True}},
        }
        self.assertFalse(self.evidence.ingest_coverage(capture | {'mode': 'REPLAY'}))
        self.assertFalse(self.evidence.ingest_coverage(capture | {'rx_started_utc': None}))
        bad = self.evidence.ingest_coverage(capture | {'iq_sha256': 'b' * 64,
                  'quality': capture['quality'] | {'parameter_stability': 'UNKNOWN'}})
        self.assertFalse(bad['band_eligible'])
        record = self.evidence.ingest_coverage(capture)
        self.assertTrue(record['band_eligible'])
        self.assertEqual(record['receiver']['provenance'], 'BROWSER_STATION_GEOLOCATION')
        self.assertIsNone(record['antenna_port'])
        self.assertFalse(record['quality']['continuity_verified'])

    def test_no_backfill_or_source_position_from_reception(self):
        before = self.now
        self.evidence.ingest(ble=self.ble())
        self.now += 1
        self.evidence.set_receiver(self.pose())
        self.evidence.ingest(ble=self.ble('late-report', when=before))
        snapshot = self.evidence.snapshot()
        self.assertEqual(snapshot['zones'], [])
        self.assertEqual(snapshot['summary']['ble_packets'], 16)
        self.assertEqual(snapshot['summary']['unlocated_ble_packets'], 16)
        self.assertFalse(snapshot['source_position_known'])
        self.assertIsNone(snapshot['human_probability'])
        self.assertEqual(snapshot['summary']['human_presence'], 'UNKNOWN')

    def test_group_union_weak_packets_preserved_and_poll_deduplicated(self):
        self.evidence.set_receiver(self.pose())
        for _ in range(3):
            self.evidence.ingest(ble=self.ble(), monitor=self.monitor())
        self.evidence.ingest(ble=self.ble('second'))
        snapshot = self.evidence.snapshot()
        self.assertEqual(snapshot['summary']['ble_packets'], 16)
        self.assertEqual(snapshot['summary']['weak_ble_packets'], 10)
        self.assertEqual(snapshot['summary']['ble_groups'], 1)
        self.assertEqual(snapshot['summary']['rf_candidates'], 3)
        zone = snapshot['zones'][0]
        self.assertEqual(zone['kind'], 'RECEPTION_LOCATION_NOT_EMITTER')
        self.assertFalse(zone['source_position_known'])
        self.assertEqual(zone['position_accuracy_m'], 15)
        self.assertEqual(zone['protocols'], ['BLE_VALIDATED', 'RF_ENERGY_UNCLASSIFIED'])
        self.assertNotIn('WIFI_VALIDATED', zone['protocols'])
        self.assertEqual(snapshot['weak_level_threshold']['units'], 'DECODER_RELATIVE_DB_NOT_DBM')

    def test_pose_history_uses_acquisition_time_and_never_new_coordinate(self):
        self.evidence.set_receiver(self.pose())
        first = self.now+1
        self.now += 2
        self.evidence.set_receiver(self.pose(latitude_deg=49.))
        self.evidence.ingest(ble=self.ble(when=first))
        self.assertEqual(self.evidence.snapshot()['zones'][0]['latitude_deg'], 48.)
        self.now += 1
        self.evidence.ingest(ble=self.ble('new-pose'))
        self.assertEqual(len(self.evidence.snapshot()['zones']), 2)

    def test_stale_fix_cannot_georeference_new_signal_or_simulation(self):
        self.evidence.set_receiver(self.pose())
        self.now += 121
        self.evidence.ingest(ble=self.ble())
        self.evidence.ingest(ble=self.ble('sim', mode='SIMULATED'))
        snapshot = self.evidence.snapshot()
        self.assertEqual(snapshot['zones'], [])
        self.assertEqual(snapshot['summary']['ble_packets'], 8)
        self.assertEqual(snapshot['summary']['unlocated_ble_packets'], 8)

    def test_window_events_and_dedup_are_bounded_and_ai_is_not_human(self):
        self.evidence.set_receiver(self.pose(provenance='OPERATOR_DECLARED', fixed_station=True))
        for i in range(1100):
            self.evidence.ingest(ble=self.ble(str(i)))
        self.evidence.ingest(ai={'mode': 'REAL', 'scope': 'RF_EVENT_REGION', 'regions': [{}, {}], 'model': 'test'})
        snapshot = self.evidence.snapshot()
        self.assertEqual(snapshot['summary']['retained_observations'], module.MAX_EVENTS)
        self.assertLessEqual(len(self.evidence._keys), module.MAX_KEYS)
        self.assertLessEqual(len(self.evidence._seen), module.MAX_KEYS)
        self.assertLessEqual(len(snapshot['events']), 30)
        self.assertEqual(snapshot['ai']['regions'], 2)
        self.assertIsNone(snapshot['ai']['human_probability'])
        self.now += 301
        self.assertEqual(self.evidence.snapshot()['zones'], [])
        self.assertEqual(self.evidence.snapshot()['summary']['ble_packets'], 0)

    def test_zero_results_and_invalid_timestamps_do_not_erase_evidence(self):
        self.evidence.set_receiver(self.pose())
        self.evidence.ingest(ble=self.ble())
        invalid = self.ble('bad')
        invalid['captures'][0]['source_created_utc'] = 'not-a-date'
        self.evidence.ingest(ble=invalid)
        self.evidence.ingest(ble={'mode': 'REAL', 'source': 'USRP_RX2', 'captures': []})
        self.assertEqual(self.evidence.snapshot()['summary']['ble_packets'], 8)


if __name__ == '__main__':
    unittest.main()
