"""Bounded offline BLE metadata from USRP I/Q; never initializes or transmits RF.

The optional Blue Dragon executable is a pinned, separately built GPL-2.0-or-later
dependency. Only CRC-validated legacy advertising metadata crosses this boundary.
Temporary decoder output may contain identifiers, so it is never returned or kept.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import statistics
import struct
import subprocess
import tempfile
import time
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / '.local/src/blue-dragon'
BINARY = SOURCE / 'target/release/blue-dragon'
LOCKFILE = SOURCE / 'Cargo.lock'
RECEIPT = ROOT / '.local/receipts/ble-build.json'
PIN = 'f2e5a88fa609e4ef08253a272f141a556857c923'
MAX_INPUT = 256 * 1024 * 1024
MAX_PCAP = 32 * 1024 * 1024
MAX_LOG = 8 * 1024 * 1024
MAX_RECORDS = 200_000
MAX_SOURCES = 2048
SALT = secrets.token_bytes(32)
PDU_NAMES = {0: 'ADV_IND', 2: 'ADV_NONCONN_IND', 4: 'SCAN_RSP', 6: 'ADV_SCAN_IND'}
LAB_ADV_TYPES = frozenset((0, 2, 6))
LIMITS = [
    'USRP I/Q only; no system Bluetooth observation is substituted.',
    'Only legacy advertising PDUs with an advertiser address are grouped.',
    'Pseudonyms group an observed address during this process, not verified physical devices.',
    'Address rotation and spoofing prevent treating groups as a phone or people census.',
    'Decoder signal levels are uncalibrated and may be AGC-transformed; not RF dBm or distance.',
    'CRC validation checks packet consistency, not source identity or authenticity.',
    'Zero decoded packets does not prove that no device or signal is present.',
    'Sample gaps and sequential tuning can miss packets; no complete coverage claim.',
]


def doctor():
    available, binary_hash, reason = False, None, None
    try:
        if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
            raise ValueError('Offline decoder executable is missing or not executable')
        if not RECEIPT.is_file() or RECEIPT.stat().st_size > 64 * 1024:
            raise ValueError('Bounded offline build receipt is required')
        receipt = json.loads(RECEIPT.read_text())
        if not isinstance(receipt, dict) or receipt.get('source_commit') != PIN:
            raise ValueError('Build receipt source commit does not match the expected pin')
        if receipt.get('features') != []:
            raise ValueError('Offline-only build with no hardware features is required')
        binary_hash = _sha256(BINARY)
        if receipt.get('binary_sha256') != binary_hash:
            raise ValueError('Executable SHA256 differs from the local build receipt')
        if not LOCKFILE.is_file() or receipt.get('lock_sha256') != _sha256(LOCKFILE):
            raise ValueError('Cargo lockfile SHA256 differs from the local build receipt')
        available = True
    except (OSError, ValueError, UnicodeError) as exc:
        reason = str(exc)
    return {'available': available, 'status': 'READY_OFFLINE_RX' if available else 'UNAVAILABLE',
            'decoder': 'alphafox02/blue-dragon', 'source_url': 'https://github.com/alphafox02/blue-dragon',
            'source_commit': PIN if available else None, 'expected_source_commit': PIN,
            'license': 'GPL-2.0-or-later', 'offline_only': available,
            'receipt_verified': available, 'receipt': str(RECEIPT),
            'binary_sha256': binary_hash, 'error': reason,
            'verification_note': 'Matches local build receipt and lockfile; not a signed publisher attestation',
            'binary': str(BINARY), 'required_sample_rate_sps': 4_000_000,
            'input_format': 'little-endian complex64', 'antenna_path': 'USRP RX2 capture metadata required',
            'sdr_transmit_enabled': False, 'native_bluetooth_used': False,
            'distance_m': None, 'human_probability': None, 'limits': list(LIMITS)}


def crc24(data):
    """BLE advertising CRC-24, reflected polynomial and reflected 0x555555 init."""
    crc = 0xAAAAAA
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xDA6000 if crc & 1 else 0)
    return crc & 0xFFFFFF


def _read_exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError('Truncated decoder PCAP')
    return data


def _lab_service_in_ad(data, service_uuid):
    target = UUID(service_uuid)
    if target.version != 4:
        raise ValueError('A dedicated version-4 laboratory service UUID is required')
    target = target.bytes[::-1]
    while data:
        length = data[0]
        if not length:
            break
        if length >= len(data):
            return False
        ad_type, value = data[1], data[2:length + 1]
        if ad_type in (6, 7) and len(value) % 16 == 0:
            if any(value[at:at + 16] == target for at in range(0, len(value), 16)):
                return True
        data = data[length + 1:]
    return False


def parse_pcap(path, salt=None, *, lab_service_uuid=None, lab_packet_observer=None):
    """Parse only Blue Dragon's little-endian PPI PCAP, discard private content.

    Includes an independent CRC-24 check; decoder flags alone are insufficient.
    PCAP timestamps are not promoted to capture UTC or position observations.
    A laboratory observer receives only a validated marker's frequency, the
    decoder timestamp in microseconds, and serialized LE1M length with preamble.
    """
    path = Path(path)
    if path.stat().st_size > MAX_PCAP:
        raise ValueError('Decoder PCAP exceeded 32 MiB')
    salt = SALT if salt is None else salt
    sources, validated, advertisements, ignored, rejected = {}, 0, 0, 0, 0
    matched_lab_frequencies = Counter()
    with path.open('rb') as stream:
        header = _read_exact(stream, 24)
        magic, major, minor, _, _, snaplen, link = struct.unpack('<IHHIIII', header)
        if magic != 0xA1B2C3D4 or (major, minor) != (2, 4) or link != 192 or not 1 <= snaplen <= 65535:
            raise ValueError('Unsupported decoder PCAP header')
        record_count = 0
        while True:
            record = stream.read(16)
            if not record:
                break
            if len(record) != 16:
                raise ValueError('Truncated decoder PCAP record')
            record_count += 1
            if record_count > MAX_RECORDS:
                raise ValueError('Decoder PCAP record budget exceeded')
            seconds, microseconds, captured, original = struct.unpack('<IIII', record)
            if captured != original or captured < 8 or captured > snaplen or microseconds >= 1_000_000:
                raise ValueError('Invalid decoder PCAP record size or timestamp')
            packet = _read_exact(stream, captured)
            version, _, ppi_len, inner_link = struct.unpack('<BBHI', packet[:8])
            if version != 0 or ppi_len < 8 or ppi_len > len(packet):
                raise ValueError('Invalid PPI header')
            if inner_link != 256:
                ignored += 1
                continue
            content = packet[ppi_len:]
            if len(content) < 10 + 4 + 2 + 3:
                rejected += 1
                continue
            channel, power, _, _, _, flags = struct.unpack('<BbbBIH', content[:10])
            frame = content[10:]
            # Accept only dewhitened packets with both CRC flags and no AA offenses.
            if flags & 0x0C01 != 0x0C01 or content[3] != 0 or channel > 39:
                rejected += 1
                continue
            aa = struct.unpack('<I', frame[:4])[0]
            if aa != 0x8E89BED6:
                ignored += 1
                continue
            pdu_type = frame[4] & 0x0F
            # Legacy header reserves the high two bits of its length byte.
            length = frame[5] & 0x3F
            if frame[5] & 0xC0 or len(frame) != length + 9:
                rejected += 1
                continue
            if crc24(frame[4:-3]) != int.from_bytes(frame[-3:], 'little'):
                rejected += 1
                continue
            validated += 1
            if pdu_type not in PDU_NAMES or not 6 <= length <= 37 or channel not in (0, 12, 39):
                ignored += 1
                continue
            if (lab_service_uuid is not None and pdu_type in LAB_ADV_TYPES
                    and _lab_service_in_ad(frame[12:-3], lab_service_uuid)):
                frequency_hz = (2402 + 2 * channel) * 1_000_000
                matched_lab_frequencies[frequency_hz] += 1
                if lab_packet_observer is not None:
                    # For offline I/Q, this decoder timestamp is relative to the file.
                    lab_packet_observer(frequency_hz, seconds * 1_000_000 + microseconds, len(frame) + 1)
            address = frame[6:12]
            tx_add = bytes([(frame[4] >> 6) & 1])
            ident = hmac.new(salt, tx_add + address, hashlib.sha256).hexdigest()[:20]
            if ident not in sources:
                if len(sources) >= MAX_SOURCES:
                    raise ValueError('Decoder source-group budget exceeded')
                sources[ident] = {'id': ident, 'packet_count': 0, '_powers': [],
                                  '_frequencies': set(), '_types': Counter()}
            row = sources[ident]
            row['packet_count'] += 1
            row['_frequencies'].add((2402 + 2 * channel) * 1_000_000)
            row['_types'][PDU_NAMES[pdu_type]] += 1
            if flags & 2:
                row['_powers'].append(power)
            advertisements += 1
    output = []
    for row in sources.values():
        powers = row.pop('_powers')
        row['frequencies_hz'] = sorted(row.pop('_frequencies'))
        row['packet_types'] = dict(row.pop('_types'))
        row['relative_power_db_range'] = [min(powers), max(powers)] if powers else None
        row['relative_power_db_median'] = statistics.median(powers) if powers else None
        output.append(row)
    return {'decoded_crc_packets': validated, 'advertising_packets': advertisements,
            'sources': sorted(output, key=lambda r: (-r['packet_count'], r['id'])),
            'source_group_count': len(output), 'ignored_records': ignored,
            'rejected_records': rejected,
            'status': 'BLE_ADVERTISING_OBSERVED' if advertisements else 'NO_VALIDATED_ADVERTISING',
            'grouping_scope': 'EPHEMERAL_PROCESS_PSEUDONYMS_OF_ADVERTISED_ADDRESSES',
            'crc_validation': 'DECODER_FLAGS_AND_INDEPENDENT_ADVERTISING_CRC24',
            'lab_marker': ({'method': 'CRC_VALID_LEGACY_ADVERTISEMENT_SERVICE_UUID',
                            'matches_by_frequency_hz': dict(matched_lab_frequencies)}
                           if lab_service_uuid is not None else None),
            'relative_power_units': 'DECODER_RELATIVE_DB_UNCALIBRATED_POSSIBLY_AGC_TRANSFORMED',
            'payload_saved': False, 'identifiers_saved': False,
            'distance_m': None, 'human_probability': None, 'device_type': 'UNKNOWN',
            'limits': list(LIMITS)}


def _sha256(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def decode_file(path, sample_rate_sps, frequency_hz, mode, timeout_s=45, *, lab_service_uuid=None, lab_packet_observer=None):
    """Decode a bounded existing I/Q capture without acquiring or changing raw data."""
    for name, value in (('sample_rate_sps', sample_rate_sps), ('frequency_hz', frequency_hz), ('timeout_s', timeout_s)):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(name + ' must be finite numeric')
    if sample_rate_sps != 4_000_000:
        raise ValueError('Initial decoder integration requires an actual 4 MS/s capture')
    if lab_service_uuid is not None and UUID(lab_service_uuid).version != 4:
        raise ValueError('A dedicated version-4 laboratory service UUID is required')
    center_mhz = round(frequency_hz / 1_000_000)
    # UHD may report e.g. 2403000000.0000005 Hz after synthesizer tuning.
    # Accept only sub-millihertz representation noise, preserving the actual value.
    if not 2400 <= center_mhz <= 2482 or abs(frequency_hz - center_mhz * 1_000_000) > .001:
        raise ValueError('Integer-MHz center in 2400..2482 MHz required')
    if not 1 <= timeout_s <= 120 or mode not in ('REAL', 'SIMULATED', 'UNKNOWN'):
        raise ValueError('Explicit provenance and timeout 1..120 s required')
    supplied = Path(path)
    if supplied.is_symlink():
        raise ValueError('Input must be a regular capture, not a symlink')
    source = supplied.resolve()
    if not source.is_file() or source.stat().st_size % 8 or not 8192 <= source.stat().st_size <= MAX_INPUT:
        raise ValueError('Complete complex64 capture between 8 KiB and 256 MiB required')
    if not doctor()['available']:
        raise RuntimeError('Pinned Blue Dragon offline executable is unavailable')
    source_hash = _sha256(source)
    before = source.stat()
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='doram-ble-') as directory:
        output, log = Path(directory) / 'packets.pcap', Path(directory) / 'decoder.log'
        command = [str(BINARY), '-f', str(source), '--format', 'cf32', '--sample-rate', '4000000',
                   '-c', str(center_mhz), '-C', '4', '--check-crc', '--no-gpu',
                   '--squelch=-60', '-w', str(output), '--stats']
        with log.open('wb') as sink:
            try:
                process = subprocess.Popen(command, stdout=sink, stderr=sink, stdin=subprocess.DEVNULL)
            except OSError as exc:
                raise RuntimeError('Offline BLE decoder could not start') from exc
            try:
                while process.poll() is None:
                    if time.monotonic() - began > timeout_s:
                        raise RuntimeError('Offline BLE decoder timed out; worker stopped')
                    if log.stat().st_size > MAX_LOG or output.exists() and output.stat().st_size > MAX_PCAP:
                        raise RuntimeError('Offline BLE decoder output budget exceeded')
                    time.sleep(.05)
                if process.returncode or not output.is_file():
                    raise RuntimeError('Offline BLE decoder failed; private diagnostic output discarded')
                if log.stat().st_size > MAX_LOG:
                    raise RuntimeError('Offline BLE decoder diagnostic budget exceeded')
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
        result = parse_pcap(output, lab_service_uuid=lab_service_uuid, lab_packet_observer=lab_packet_observer)
    after = source.stat()
    if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
        raise RuntimeError('Raw capture changed during decoding; result rejected')
    result.update(mode=mode, source='USRP_IQ_OFFLINE', input_sha256=source_hash,
                  input_samples=before.st_size // 8, sample_rate_sps=sample_rate_sps,
                  frequency_hz=frequency_hz, elapsed_s=time.monotonic() - began,
                  decoder='alphafox02/blue-dragon', source_commit=PIN,
                  license='GPL-2.0-or-later', sdr_transmit_enabled=False,
                  native_bluetooth_used=False, raw_iq_modified=False)
    return result
