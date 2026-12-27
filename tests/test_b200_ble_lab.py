import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'experiments'))
import validate_b200_ble_lab as lab


MARKER = '7504aef3-8709-4cca-8d94-9f4b51d09750'


def stamp(sec):
    return f'2026-01-02T03:04:{sec:02}+00:00'


class B200BleLabTest(unittest.TestCase):
    def setUp(self):
        scope = tempfile.TemporaryDirectory()
        self.addCleanup(scope.cleanup)
        self.root = Path(scope.name)
        self.manifest = {'authorized_lab_beacon': True, 'lab_service_uuid': MARKER,
                         'phases': [{'start_utc': stamp(5), 'end_utc': stamp(10), 'state': 'ON'},
                                    {'start_utc': stamp(11), 'end_utc': stamp(20), 'state': 'OFF'}],
                         'capture_receipts': []}

    def capture(self, name, begin, end, rate=lab.RATE, center=lab.ADV_HZ[0], gain=25):
        folder = self.root / 'data/b200mini' / name
        folder.mkdir(parents=True)
        iq = np.full(1024, begin * .01, dtype='<c8')
        np.save(folder / 'iq.npy', iq)
        value = {'mode': 'REAL', 'backend': 'UHD', 'product': 'B200mini',
                 'receive_only': True, 'status': 'COMPLETE', 'sample_count': iq.size,
                 'iq_sha256': hashlib.sha256((folder / 'iq.npy').read_bytes()).hexdigest(),
                 'started_utc': stamp(begin), 'captured_utc': stamp(begin), 'ended_utc': stamp(end),
                 'settings': {'frequency_hz': center, 'sample_rate_sps': rate, 'rf_bandwidth_hz': rate,
                              'gain_db': gain, 'gain_mode': 'manual', 'antenna_port': 'RX2'}}
        path = folder / 'capture.json'
        self.manifest['capture_receipts'].append(str(path.relative_to(self.root)))
        path.write_text(json.dumps(value))
        return folder

    @patch.object(lab.ble_decoder, 'doctor', return_value={'status': 'READY_OFFLINE_RX'})
    @patch.object(lab.ble_decoder, 'decode_file')
    def test_incompatible_rate_does_not_decode_or_create_false_negatives(self, decode, _):
        self.capture('under_rate', 6, 8, rate=1_000_000)
        result = lab.evaluate(self.manifest, self.root)
        decode.assert_not_called()
        self.assertEqual('INDETERMINATE', result['status'])
        self.assertEqual('INCOMPATIBLE_SAMPLE_RATE', result['windows'][0]['status'])
        self.assertIsNone(result['windows'][0]['lab_marker_crc_valid_advertisements'])
        self.assertEqual([], result['readback_groups'])

    @patch.object(lab.ble_decoder, 'doctor', return_value={'status': 'READY_OFFLINE_RX'})
    def test_native_reference_is_independent_and_requires_same_scope(self, _):
        self.capture('under_rate', 6, 8, rate=1_000_000)
        native = {'source': 'CoreBluetooth', 'mode': 'REAL', 'status': 'OBSERVED',
                  'scope': 'DEDICATED_LAB_SERVICE_AND_PERIPHERAL', 'stopped': False,
                  'lab_service_sha256': hashlib.sha256(MARKER.encode('ascii')).hexdigest(),
                  'started_utc': stamp(6), 'ended_utc': stamp(8), 'last_seen_utc': stamp(7)}
        self.manifest['native_reference_results'] = [native]
        result = lab.evaluate(self.manifest, self.root)
        self.assertTrue(result['native_reference'][0]['observed_in_interval'])
        self.assertEqual('ON', result['native_reference'][0]['phase'])
        self.assertIsNone(result['windows'][0]['lab_marker_crc_valid_advertisements'])
        native['lab_service_sha256'] = 'another scope'
        with self.assertRaises(ValueError):
            lab.evaluate(self.manifest, self.root)

    @patch.object(lab.ble_decoder, 'doctor', return_value={'status': 'READY_OFFLINE_RX'})
    @patch.object(lab.ble_decoder, 'decode_file')
    def test_compare_unique_hashes_matched_marker_and_same_readback_only(self, decode, _):
        self.capture('on', 6, 8)
        self.capture('off', 13, 14)
        self.capture('different_gain', 17, 18, gain=28)
        self.capture('boundary', 9, 12)
        damaged = self.capture('damaged', 5, 6)
        (damaged / 'iq.npy').write_bytes(b'changed I/Q')
        base = {'advertising_packets': 5, 'elapsed_s': 1.0, 'decoder': 'checked dec',
                'source_commit': 'pin', 'input_sha256': 'raw', 'crc_validation': 'flags_and_crc'}
        decode.side_effect = [{**base, 'lab_marker': {'matches_by_frequency_hz': {lab.ADV_HZ[0]: count}}}
                              for count in (1, 0, 0)]
        result = lab.evaluate(self.manifest, self.root)
        self.assertEqual(3, decode.call_count)
        self.assertEqual(MARKER, decode.call_args.kwargs['lab_service_uuid'])
        self.assertEqual('REPLAY', result['mode'])
        self.assertEqual('WINDOW_COMPARISON_AVAILABLE', result['status'])
        self.assertEqual({'tp': 1, 'tn': 1, 'fp': 0, 'fn': 0}, result['readback_groups'][0]['window_confusion'])
        self.assertIsNone(result['readback_groups'][1]['window_confusion'])
        self.assertEqual('OUTSIDE_DECLARED_LAB_PHASE', result['windows'][3]['status'])
        self.assertEqual('UNUSABLE_WINDOW', result['windows'][4]['status'])
        self.assertIsNone(result['packet_recall'])


if __name__ == '__main__':
    unittest.main()
