"""Native cached metadata is descriptive, private and never promoted to RF truth."""
import json
from pathlib import Path
import sys
import unittest
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/protocol-sensors'))
from protocol_sensors import _sanitize_result, wifi_frequency_hz
from protocol_history import ProtocolHistory


class ProtocolMetadataTests(unittest.TestCase):
    def fixture(self):
        return {'mode': 'REAL', 'devices': [{'id': '0' * 20, 'kind': 'WIFI_ACCESS_POINT',
                'channel': 44, 'channel_band': '5GHZ', 'frequency_hz': 5_220_000_000,
                'announced_width_hz': 80_000_000, 'rssi_dbm': -62,
                'last_seen_utc': '2026-12-09T10:00:00Z', 'freshness': 'LIVE_OBSERVATION',
                'bssid': 'private', 'ssid': 'private'}],
                'sensors': {'wifi': {'status': 'OBSERVED'}, 'ble': {'status': 'UNAVAILABLE'}}}

    def test_native_cache_metadata_never_becomes_fresh_rf_measurement(self):
        result = _sanitize_result(self.fixture())['devices'][0]
        self.assertEqual(result['channel'], 44)
        self.assertEqual(result['frequency_hz'], 5_220_000_000)
        self.assertEqual(result['announced_width_hz'], 80_000_000)
        self.assertEqual(result['bandwidth_scope'], 'OS_REPORTED_NOT_SDR_MEASURED')
        self.assertEqual(result['freshness'], 'UNKNOWN_CACHED_OBSERVATION')
        self.assertIsNone(result['last_seen_utc'])
        self.assertIsNone(result['distance_m'])
        self.assertNotIn('ssid', result)
        self.assertNotIn('bssid', result)

    def test_channel_mapping_and_unknowns(self):
        for channel, band, expected in [(1, '2GHZ', 2_412_000_000), (14, '2GHZ', 2_484_000_000),
                                        (44, '5GHZ', 5_220_000_000), (1, '6GHZ', 5_955_000_000),
                                        (2, '6GHZ', 5_935_000_000), (None, 'UNKNOWN', None),
                                        (True, '2GHZ', None), (200, '2GHZ', None)]:
            self.assertEqual(wifi_frequency_hz(channel, band), expected)
        data = self.fixture()
        for key in ('channel', 'channel_band', 'frequency_hz', 'announced_width_hz'):
            data['devices'][0].pop(key)
        row = _sanitize_result(data)['devices'][0]
        self.assertIsNone(row['frequency_hz'])
        self.assertIsNone(row['announced_width_hz'])

    def test_reject_inconsistent_or_invalid_metadata(self):
        for field, value in [('frequency_hz', 2_402_000_000), ('channel', True),
                             ('channel', -1), ('channel_band', 'private'),
                             ('announced_width_hz', float('nan')), ('announced_width_hz', 57_000_000)]:
            data = self.fixture()
            data['devices'][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                _sanitize_result(data)

    def test_persistent_history_rechecks_privacy_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            history = ProtocolHistory(directory)
            receipt = history.append(self.fixture())
            self.assertEqual(history.append(self.fixture())['id'], receipt['id'])
            loaded = ProtocolHistory(directory).snapshot()
            self.assertEqual(len(loaded['records']), 1)
            self.assertIsNone(loaded['records'][0]['devices'][0]['last_seen_utc'])
            self.assertNotIn('private', json.dumps(loaded))
            Path(receipt['path']).write_text('{}')
            invalid = history.snapshot()
            self.assertEqual(invalid['records'], [])
            self.assertEqual(invalid['invalid_records'], 1)


if __name__ == '__main__':
    unittest.main()
