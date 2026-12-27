"""Real receiver fixes and deployment role boundaries without OS location calls."""
import sys
from pathlib import Path
from unittest import TestCase, mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/shared'))
import runtime
from receiver_positioning import ReceiverPositioning
from search_evidence import SearchEvidence


class ReceiverPositioningTests(TestCase):
    def setUp(self):
        self.now = 1_800_000_000.
        self.collector = SearchEvidence(clock=lambda: self.now)
        self.bridge = ReceiverPositioning(self.collector.set_receiver,
            config={'source_mode': 'LOCAL_SYSTEM', 'receiver_role': 'LOCAL_SENSOR'},
            provider=mock.Mock(), clock=lambda: self.now)

    def fix(self, **changes):
        return {'mode': 'REAL', 'status': 'FIX', 'source': 'MACOS_CORELOCATION',
                'latitude_deg': 47.5, 'longitude_deg': 6.8,
                'timestamp_s': self.now, 'horizontal_accuracy_m': 12.} | changes

    def test_fresh_native_fix_is_receiver_only_and_cached_fix_not_retagged(self):
        self.bridge.manager.accept(self.fix())
        receiver = self.collector.snapshot()['receiver']
        self.assertEqual(receiver['provenance'], 'MEASURED_TELEMETRY')
        self.assertEqual(receiver['freshness_limit_s'], 5)
        self.assertEqual(len(self.bridge.snapshot()['receiver_track']), 1)
        self.now += 2
        self.bridge.manager.accept(self.fix(timestamp_s=self.now-2))
        self.assertEqual(len(self.bridge.snapshot()['receiver_track']), 1)
        self.assertEqual(self.collector.snapshot()['receiver']['timestamp_s'], self.now-2)
        self.now += 4
        self.assertEqual(self.collector.snapshot()['receiver']['status'], 'STALE')
        self.assertEqual(self.bridge.snapshot()['status'], 'STALE')

    def test_unavailable_and_coarse_native_fix_preserve_declared_fallback(self):
        self.collector.set_receiver({'mode': 'REAL', 'provenance': 'OPERATOR_DECLARED',
            'latitude_deg': 47.5, 'longitude_deg': 6.8, 'timestamp_s': self.now,
            'accuracy_m': 150, 'fixed_station': True})
        self.bridge.manager.accept({'status': 'PERMISSION_REQUIRED', 'source': 'MACOS_CORELOCATION'})
        self.bridge.manager.accept(self.fix(horizontal_accuracy_m=None))
        self.assertEqual(self.collector.snapshot()['receiver']['provenance'], 'OPERATOR_DECLARED')
        self.assertEqual(self.bridge.snapshot()['status'], 'CONTEXT_ONLY')
        self.assertEqual(self.bridge.snapshot()['receiver_track'], [])

    def test_remote_deployment_cannot_use_ground_browser_position(self):
        self.bridge.configure({'source_mode': 'LOCAL_SYSTEM', 'receiver_role': 'REMOTE_SENSOR'})
        self.assertFalse(self.bridge.snapshot()['browser_position_allowed'])
        with self.assertRaises(ValueError):
            self.bridge.configure({'source_mode': 'BROWSER_STATION', 'receiver_role': 'REMOTE_SENSOR'})
        self.bridge.configure({'source_mode': 'BROWSER_STATION', 'receiver_role': 'LOCAL_SENSOR'})
        self.assertTrue(self.bridge.accepts_browser())
        self.assertEqual(self.bridge.snapshot()['status'], 'WAITING_FOR_BROWSER')
        self.assertEqual(self.bridge._provider(None)['status'], 'SOURCE_NOT_SELECTED')
        self.bridge.provider.assert_not_called()

    def test_source_change_discards_native_request_in_flight(self):
        def provider(_):
            self.bridge.configure({'source_mode': 'EXTERNAL_TELEMETRY', 'receiver_role': 'REMOTE_SENSOR'})
            return self.fix()
        self.bridge.provider = provider
        self.assertEqual(self.bridge._provider(None)['status'], 'SOURCE_CHANGED')
        self.assertIsNone(self.collector.snapshot()['receiver'])

    def test_only_measured_track_is_bounded_and_no_planned_path_promoted(self):
        for index in range(105):
            self.bridge.record_receiver({'provenance': 'MEASURED_TELEMETRY',
                'latitude_deg': 47.5, 'longitude_deg': 6.8, 'accuracy_m': 12,
                'timestamp_s': self.now + index})
        self.assertEqual(len(self.bridge.snapshot()['receiver_track']), 100)
        self.bridge.record_receiver({'provenance': 'OPERATOR_DECLARED'})
        self.assertEqual(len(self.bridge.snapshot()['receiver_track']), 100)
        self.assertFalse(self.bridge.snapshot()['planned_path_is_position'])

    def test_measured_freshness_cannot_be_extended_over_existing_limit(self):
        position = {'mode': 'REAL', 'provenance': 'MEASURED_TELEMETRY',
            'latitude_deg': 47.5, 'longitude_deg': 6.8, 'timestamp_s': self.now,
            'accuracy_m': 10, 'freshness_limit_s': 121}
        with self.assertRaises(ValueError):
            self.collector.set_receiver(position)
        position['freshness_limit_s'] = 0
        with self.assertRaises(ValueError):
            self.collector.set_receiver(position)

    def test_remote_mac_never_promotes_mac_location_as_drone(self):
        self.bridge.configure({'source_mode': 'LOCAL_SYSTEM', 'receiver_role': 'REMOTE_SENSOR'})
        with mock.patch('receiver_positioning.platform.system', return_value='Darwin'):
            self.assertEqual(self.bridge._provider(None)['status'], 'REMOTE_PROVIDER_REQUIRED')
            self.bridge.manager.accept(self.fix())
        self.assertIsNone(self.collector.snapshot()['receiver'])
        self.bridge.provider.assert_not_called()

    def test_browser_fix_expires_at_requested_limit_and_declared_position_has_no_trail(self):
        self.bridge.configure({'source_mode': 'BROWSER_STATION', 'receiver_role': 'LOCAL_SENSOR'})
        accepted = self.collector.set_receiver({'mode': 'REAL', 'provenance': 'BROWSER_STATION_GEOLOCATION',
            'latitude_deg': 47.5, 'longitude_deg': 6.8, 'timestamp_s': self.now,
            'accuracy_m': 15, 'freshness_limit_s': 10})
        self.bridge.record_receiver(accepted)
        self.assertEqual(self.bridge.snapshot()['status'], 'FIX')
        self.now += 11
        self.assertEqual(self.bridge.snapshot()['status'], 'STALE')
        self.assertEqual(self.collector.snapshot()['receiver']['status'], 'STALE')

    def test_source_change_clears_track_and_system_fix_status(self):
        self.bridge.manager.accept(self.fix())
        self.assertEqual(len(self.bridge.snapshot()['receiver_track']), 1)
        self.bridge.configure({'source_mode': 'EXTERNAL_TELEMETRY', 'receiver_role': 'REMOTE_SENSOR'})
        self.assertEqual(self.bridge.snapshot()['receiver_track'], [])
        self.assertEqual(self.bridge.snapshot()['status'], 'WAITING_FOR_TELEMETRY')
        self.assertIsNone(self.bridge.snapshot()['fix'])

    def test_receiver_invalidation_is_temporal_barrier_not_historical_relocation(self):
        self.collector.set_receiver({'mode': 'REAL', 'provenance': 'OPERATOR_DECLARED',
            'latitude_deg': 47.5, 'longitude_deg': 6.8, 'timestamp_s': self.now,
            'accuracy_m': 150, 'fixed_station': True})
        original_time = self.now
        self.now += 1
        self.collector.clear_receiver()
        self.assertIsNone(self.collector.snapshot()['receiver'])
        self.assertIsNotNone(self.collector._pose_at(original_time))
        self.assertIsNone(self.collector._pose_at(self.now))
