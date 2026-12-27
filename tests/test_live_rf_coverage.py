"""Verify RF coverage is evidence from completed, quality-checked sample windows."""
import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('search_evidence', ROOT/'services/localization-engine/search_evidence.py')
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.
        self.evidence = module.SearchEvidence(clock=lambda: self.now)

    def pose(self, latitude=47.):
        self.evidence.set_receiver({'mode': 'REAL', 'provenance': 'OPERATOR_DECLARED',
            'latitude_deg': latitude, 'longitude_deg': 6., 'accuracy_m': 10.,
            'timestamp_s': self.now, 'fixed_station': True})

    def capture(self, **changes):
        return {'mode': 'REAL', 'operation': 'CAPTURE', 'status': 'COMPLETE', 'backend': 'UHD',
            'serial': '0000000', 'receive_only': True, 'captured_utc': module._utc(self.now-1),
            'ended_utc': module._utc(self.now), 'iq_sha256': 'a'*64, 'sample_count': 65536,
            'settings': {'frequency_hz': 2426e6, 'sample_rate_sps': 1e6,
                         'rf_bandwidth_hz': 56e6, 'antenna_port': 'RX2'},
            'quality': {'clipping_detected': False, 'uhd_metadata_errors': 0,
                        'continuity_verified': False}} | changes

    def snapshot(self):
        return self.evidence.snapshot()['rf_coverage']

    def test_completed_iq_sets_band_and_duration_but_never_spatial_area(self):
        self.pose()
        self.now += 2
        proof = self.evidence.ingest_coverage(self.capture(), antenna_profile='LPDA')
        self.assertEqual(proof['receiver']['latitude_deg'], 47.)
        proof['receiver']['latitude_deg'] = 1.
        self.assertFalse(self.evidence.ingest_coverage(self.capture()))
        snapshot = self.snapshot()
        self.assertEqual(snapshot['sampled_duration_s'], .065536)
        self.assertEqual(snapshot['capture_windows'], 1)
        self.assertEqual(snapshot['georeferenced_windows'], 1)
        window, = snapshot['windows']
        self.assertEqual(window['receiver']['latitude_deg'], 47.)
        self.assertEqual(window['antenna_profile'], 'LPDA')
        self.assertEqual(window['band_eligible'], True)
        self.assertEqual(window['frequency_min_hz'], 2426e6-440e3)
        self.assertEqual(window['frequency_max_hz'], 2426e6+440e3)
        self.assertEqual(snapshot['unobserved_frequency_intervals_hz'],
                         [[2400e6, window['frequency_min_hz']], [window['frequency_max_hz'], 2483.5e6]])
        self.assertIsNone(snapshot['coverage_area_m2'])
        self.assertIsNone(snapshot['radius_m'])
        self.assertEqual(snapshot['human_presence'], 'UNKNOWN')
        self.assertFalse(snapshot['continuous'])

    def test_quality_failures_stay_visible_but_do_not_remove_gaps(self):
        self.pose()
        self.now += 3
        for quality in (
            {'clipping_detected': True, 'uhd_metadata_errors': 0},
            {'clipping_detected': False, 'uhd_metadata_errors': 1},
            {},
        ):
            self.now += 1
            self.assertTrue(self.evidence.ingest_coverage(self.capture(quality=quality)))
        snapshot = self.snapshot()
        self.assertEqual(snapshot['capture_windows'], 3)
        self.assertEqual(snapshot['usable_windows'], 0)
        self.assertEqual(snapshot['unobserved_frequency_intervals_hz'], [[2400e6, 2483.5e6]])

    def test_metadata_only_window_counts_without_an_archived_iq_hash(self):
        capture = self.capture(iq_retained=False, iq_sha256=None, iq_samples_sha256='b' * 64)
        row = self.evidence.ingest_coverage(capture)
        self.assertIsNone(row['iq_sha256'])
        self.assertFalse(row['iq_retained'])
        self.assertEqual(row['iq_samples_sha256'], 'b' * 64)
        self.assertFalse(self.evidence.ingest_coverage(capture))
        self.assertFalse(self.evidence.ingest_coverage({**capture, 'iq_sha256': 'a' * 64}))
        self.assertEqual(self.snapshot()['sampled_duration_s'], .065536)
        self.assertEqual(self.snapshot()['usable_windows'], 1)

    def test_idle_time_between_discrete_receipts_is_a_lower_bound(self):
        self.assertTrue(self.evidence.ingest_coverage(self.capture()))
        self.now += 3
        self.assertTrue(self.evidence.ingest_coverage(self.capture()))
        snapshot = self.snapshot()
        self.assertEqual(snapshot['between_receipts_gap_count'], 1)
        self.assertEqual(snapshot['between_receipts_gap_s'], 2)

    def test_coverage_refuses_later_fix_replay_and_wrong_receipts(self):
        self.pose()
        self.now += .5
        self.pose(latitude=48.)
        self.assertTrue(self.evidence.ingest_coverage(self.capture()))
        self.assertIsNone(self.snapshot()['windows'][0]['receiver'])
        for changes in ({'mode': 'REPLAY'}, {'status': 'FAILED'}, {'operation': 'DIAGNOSE'},
                        {'receive_only': False}, {'iq_sha256': 'fake'}, {'ended_utc': None}):
            self.assertFalse(self.evidence.ingest_coverage(self.capture(**changes)))
        self.now += module.WINDOW_S + 1
        self.assertEqual(self.snapshot()['windows'], [])


if __name__ == '__main__':
    unittest.main()
