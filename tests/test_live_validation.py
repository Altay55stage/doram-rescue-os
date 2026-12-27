"""Read-only validation must distinguish fresh windows from cached evidence."""
import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('live_validation',
    Path(__file__).resolve().parents[1] / 'scripts/validate_live_session.py')
validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validation)


def channel(at=101, frequency=2402e6):
    return {'mode': 'REAL', 'status': 'MEASURED_RF_ENERGY',
        'source_created_utc': validation.utc(at), 'frequency_hz': frequency,
        'samples': 1000, 'power_dbfs_rms': -55, 'antenna_port': 'RX2',
        'quality': {'overflow_events': 2}, 'lo_locked': True}


def sample(rows, at=110, protocol=None):
    return {'collected_utc': validation.utc(at),
        'snapshot': {'monitor': {'status': 'RECEIVING', 'channels': rows},
                     'protocols': protocol or {}}}


class LiveValidationTests(unittest.TestCase):
    def test_duplicates_are_not_devices_and_missing_quality_is_unknown(self):
        row = channel()
        data = [sample([row]), sample([copy.deepcopy(row)])]
        result = validation.summarize(data, 100, 120)
        self.assertEqual(result['observed_unique_windows'], 1)
        quality = result['channels'][0]['quality']
        self.assertEqual(quality['overflow_events']['known_sum'], 2)
        self.assertIsNone(quality['timeouts']['known_sum'])
        self.assertIsNone(result['distance_m'])
        self.assertIsNone(result['human_probability'])
        self.assertEqual(result['device_identification'], 'NOT_ESTABLISHED')

    def test_historical_future_simulated_and_failed_windows_cannot_pass(self):
        old, future, fake, failed, malformed = [channel(at) for at in (99, 130, 103, 104, 105)]
        fake['mode'] = 'SIMULATED'
        failed['status'] = 'FAILED'
        malformed['frequency_hz'] = float('nan')
        result = validation.summarize([sample([old, future, fake, failed, malformed])], 100, 120)
        self.assertEqual(result['observed_unique_windows'], 0)
        self.assertEqual(result['historical_windows_excluded'], 1)
        self.assertEqual(result['status'], 'NO_FRESH_REAL_RECEPTION_OBSERVED')

    def test_per_scan_ble_counts_are_not_unioned(self):
        p = {'created_utc': validation.utc(102), 'status': 'OBSERVED',
             'counts': {'ble_advertisers': 4, 'wifi_access_point_records': 2}}
        q = copy.deepcopy(p)
        q['created_utc'] = validation.utc(108)
        q['counts']['ble_advertisers'] = 3
        result = validation.summarize([sample([], protocol=p), sample([], protocol=p),
                                       sample([], protocol=q)], 100, 120)
        self.assertEqual([scan['ble_advertiser_observations']
                          for scan in result['native_protocol_scans']], [4, 3])
        self.assertEqual(result['observed_unique_windows'], 0)

    def test_request_failures_are_evidence_not_success(self):
        result = validation.summarize([{'collected_utc': validation.utc(105),
                                      'error': 'Connection refused'}], 100, 120)
        self.assertEqual(len(result['request_errors']), 1)
        self.assertEqual(result['observed_unique_windows'], 0)
        self.assertEqual(result['channels'], [])

    def test_collector_rejects_invalid_limits_before_network_access(self):
        for params in ({'port': 0}, {'seconds': float('inf')}, {'interval': 0}, {'timeout': 40}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                validation.collect(**params)


if __name__ == '__main__':
    unittest.main()
