"""USRP BLE wrapper boundaries and independently checked metadata-only PCAP."""
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('ble_decoder', ROOT / 'services/ble-decoder/ble_decoder.py')
ble = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ble)


def reference_crc(data):
    """Bit-oriented register, separate formulation from byte-XOR implementation."""
    register = [int(x) for x in f'{0x555555:024b}']
    for byte in data:
        for bit in range(8):
            feedback = register[0] ^ ((byte >> bit) & 1)
            register = register[1:] + [0]
            if feedback:
                for tap in (10, 9, 6, 4, 3, 1, 0):
                    register[23 - tap] ^= 1
    value = sum(bit << i for i, bit in enumerate(register))
    return value


def frame(address=b'\x01\x02\x03\x04\x05\x06', kind=0, payload=b'\x02\x01\x06', valid=True):
    pdu = bytes([kind | 0x40, len(address + payload)]) + address + payload
    checksum = ble.crc24(pdu)
    if not valid:
        checksum ^= 1
    return struct.pack('<I', 0x8E89BED6) + pdu + checksum.to_bytes(3, 'little')


def packet(data, flags=0x0C03, link=256, channel=0):
    ppi = struct.pack('<BBHI', 0, 0, 8, link)
    phdr = struct.pack('<BbbBIH', channel, -42, -90, 0, 0, flags)
    body = ppi + phdr + data
    return struct.pack('<IIII', 0, 1000, len(body), len(body)) + body


def pcap(*packets):
    return struct.pack('<IHHIIII', 0xA1B2C3D4, 2, 4, 0, 0, 512, 192) + b''.join(packets)


class BLEDecoderTests(unittest.TestCase):
    def parse(self, content, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'capture.pcap'
            path.write_bytes(content)
            return ble.parse_pcap(path, salt=b'fixed-test-salt', **kwargs)

    def test_lab_marker_requires_a_crc_valid_legacy_advertisement_and_exact_ad_field(self):
        marker = UUID('7504aef3-8709-4cca-8d94-9f4b51d09750')
        raw = marker.bytes[::-1]
        ad = bytes([17, 7]) + raw
        data = pcap(packet(frame(payload=ad)), packet(frame(payload=ad, valid=False)),
                    packet(frame(payload=ad, kind=4)), packet(frame(payload=bytes([17, 9]) + raw)),
                    packet(frame(payload=bytes([18, 7]) + raw)))
        observed = []
        result = self.parse(data, lab_service_uuid=str(marker),
                            lab_packet_observer=lambda *packet_meta: observed.append(packet_meta))
        self.assertEqual(observed, [(2_402_000_000, 1_000, len(frame(payload=ad)) + 1)])
        self.assertEqual(result['lab_marker']['matches_by_frequency_hz'], {2402_000_000: 1})
        self.assertNotIn(str(marker), str(result))
        self.assertEqual(result['advertising_packets'], 4)

    def test_advertiser_grouping_and_independent_crc(self):
        result = self.parse(pcap(packet(frame()), packet(frame(kind=4), channel=12),
                                 packet(frame(address=b'\x09' * 6), channel=39),
                                 packet(frame(valid=False)), packet(frame(), flags=3)))
        self.assertEqual(result['advertising_packets'], 3)
        self.assertEqual(result['decoded_crc_packets'], 3)
        self.assertEqual(result['source_group_count'], 2)
        self.assertEqual(result['rejected_records'], 2)
        source = result['sources'][0]
        self.assertEqual(source['packet_count'], 2)
        self.assertEqual(source['frequencies_hz'], [2402_000_000, 2426_000_000])
        self.assertEqual(source['packet_types'], {'ADV_IND': 1, 'SCAN_RSP': 1})
        self.assertEqual(source['relative_power_db_median'], -42)
        self.assertEqual(len(source['id']), 20)
        self.assertFalse(result['identifiers_saved'])
        self.assertFalse(result['payload_saved'])
        self.assertNotIn('010203040506', str(result))
        self.assertIsNone(result['human_probability'])
        self.assertIsNone(result['distance_m'])

    def test_non_advertising_and_classic_are_not_sources(self):
        result = self.parse(pcap(packet(frame(kind=3)), packet(frame(), link=255),
                                 packet(frame(), channel=2)))
        self.assertEqual(result['source_group_count'], 0)
        self.assertEqual(result['advertising_packets'], 0)
        self.assertEqual(result['ignored_records'], 3)
        self.assertEqual(result['status'], 'NO_VALIDATED_ADVERTISING')

    def test_empty_valid_file_and_malformed_files(self):
        self.assertEqual(self.parse(pcap())['advertising_packets'], 0)
        for bad in (b'', pcap()[:-1], pcap(packet(frame()))[:-1],
                    pcap() + struct.pack('<IIII', 0, 0, 9999999, 9999999)):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                self.parse(bad)

    def test_crc_matches_bit_register_reference(self):
        self.assertEqual(ble.crc24(bytes.fromhex('020c665544332211aabbccddeeff')), 0x23981C)
        self.assertEqual(ble.crc24(bytes.fromhex('020c665544332211aabbccddeeff')).to_bytes(3, 'little'), bytes.fromhex('1c9823'))
        # Test multiple lengths and nonsymmetric bytes, not only fixtures made by crc24.
        for length in (0, 1, 2, 10, 39):
            data = bytes((i * 73 + 19) % 256 for i in range(length))
            self.assertEqual(ble.crc24(data), reference_crc(data))

    def test_configuration_and_file_bounds(self):
        for rate in (1e6, 2e6, True, float('nan')):
            with self.assertRaises(ValueError):
                ble.decode_file('missing', rate, 2403e6, 'REAL')
        for frequency in (2399e6, 2403e6 + 1, float('inf')):
            with self.assertRaises(ValueError):
                ble.decode_file('missing', 4e6, frequency, 'REAL')
        for mode in ('', 'automatic'):
            with self.assertRaises(ValueError):
                ble.decode_file('missing', 4e6, 2403e6, mode)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bad.c64'
            path.write_bytes(bytes(8193))
            with self.assertRaises(ValueError):
                ble.decode_file(path, 4e6, 2403e6, 'REAL')

    def test_doctor_requires_matching_receipt_binary_and_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            binary, lock, receipt = folder / 'decoder', folder / 'Cargo.lock', folder / 'receipt.json'
            binary.write_bytes(b'fixture-only-not-a-decoder')
            binary.chmod(0o700)
            lock.write_text('fixture lock')
            good = {'source_commit': ble.PIN, 'binary_sha256': ble._sha256(binary),
                    'lock_sha256': ble._sha256(lock), 'features': []}
            with mock.patch.object(ble, 'BINARY', binary), mock.patch.object(ble, 'LOCKFILE', lock), \
                    mock.patch.object(ble, 'RECEIPT', receipt):
                self.assertFalse(ble.doctor()['available'], 'file existence alone is insufficient')
                receipt.write_text(json.dumps(good))
                status = ble.doctor()
                self.assertTrue(status['available'])
                self.assertTrue(status['offline_only'])
                self.assertTrue(status['receipt_verified'])
                for key, value in (('source_commit', 'wrong'), ('binary_sha256', '0' * 64),
                                   ('lock_sha256', '0' * 64), ('features', ['usrp'])):
                    receipt.write_text(json.dumps(good | {key: value}))
                    with self.subTest(key=key):
                        status = ble.doctor()
                        self.assertFalse(status['available'])
                        self.assertFalse(status['offline_only'])
                        self.assertIsNone(status['source_commit'])
                        self.assertEqual(status['expected_source_commit'], ble.PIN)
                        self.assertIsNotNone(status['error'])

    def test_failed_decoder_discards_private_diagnostics_and_temp_files(self):
        process = mock.Mock(returncode=1)
        process.poll.return_value = 1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'input.c64'
            path.write_bytes(bytes(8192))
            seen = []
            def launch(command, **kwargs):
                seen.append(Path(command[command.index('-w') + 1]).parent)
                kwargs['stdout'].write(b'PRIVATE ADDRESS AND PAYLOAD')
                return process
            with mock.patch.object(ble, 'doctor', return_value={'available': True}), \
                    mock.patch.object(ble.subprocess, 'Popen', side_effect=launch):
                with self.assertRaisesRegex(RuntimeError, 'private diagnostic output discarded') as error:
                    ble.decode_file(path, 4e6, 2403e6, 'REAL')
            self.assertNotIn('PRIVATE ADDRESS', str(error.exception))
            self.assertTrue(seen)
            self.assertFalse(seen[0].exists())
            self.assertEqual(path.read_bytes(), bytes(8192))

    def test_successful_wrapper_preserves_provenance_and_no_native_path(self):
        process = mock.Mock(returncode=0)
        process.poll.return_value = 0
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'input.c64'
            path.write_bytes(bytes(8192))
            def launch(command, **kwargs):
                self.assertIn('--squelch=-60', command)
                self.assertEqual(command[command.index('-c') + 1], '2403')
                self.assertNotIn('--live', command)
                self.assertNotIn('--active-scan', command)
                Path(command[command.index('-w') + 1]).write_bytes(pcap(packet(frame())))
                return process
            with mock.patch.object(ble, 'doctor', return_value={'available': True}), \
                    mock.patch.object(ble.subprocess, 'Popen', side_effect=launch):
                result = ble.decode_file(path, 4e6, 2403000000.0000005, 'SIMULATED')
            self.assertEqual(result['mode'], 'SIMULATED')
            self.assertEqual(result['frequency_hz'], 2403000000.0000005)
            self.assertFalse(result['native_bluetooth_used'])
            self.assertFalse(result['sdr_transmit_enabled'])
            self.assertEqual(result['input_samples'], 1024)
            self.assertEqual(result['input_sha256'], ble._sha256(path))
            self.assertEqual(result['advertising_packets'], 1)


if __name__ == '__main__':
    unittest.main()
