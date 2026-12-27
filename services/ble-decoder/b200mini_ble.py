"""Summarize CRC-verified BLE advertising from compatible live B200mini I/Q."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time

import numpy as np

import ble_decoder


RATE = 4_000_000
CHANNELS = {2_402_000_000: 37, 2_426_000_000: 38, 2_480_000_000: 39}
MAX_SAMPLES = 262_144
MAX_FILE_BYTES = MAX_SAMPLES * 8 + 8192
CRC_PROOF = 'DECODER_FLAGS_AND_INDEPENDENT_ADVERTISING_CRC24'


def _age(stamp):
    return (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds()


def _admit(proof, freshness):
    if not isinstance(proof, dict):
        return None
    if any(proof.get(key) != value for key, value in {
        'mode': 'REAL', 'operation': 'CAPTURE', 'status': 'COMPLETE', 'backend': 'UHD',
    }.items()) or proof.get('receive_only') is not True:
        return None
    settings, quality = proof.get('settings'), proof.get('quality')
    if not isinstance(settings, dict) or not isinstance(quality, dict):
        return None
    if (settings.get('sample_rate_sps') != RATE or settings.get('antenna_port') != 'RX2'
            or settings.get('gain_mode') != 'manual' or quality.get('clipping_detected') is not False
            or quality.get('continuity_verified') is not True or quality.get('uhd_metadata_errors') != 0):
        return None
    center, bandwidth = settings.get('frequency_hz'), settings.get('rf_bandwidth_hz')
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (center, bandwidth)):
        return None
    frequency = round(center / 1e6) * 1_000_000
    if (frequency not in CHANNELS or abs(center - frequency) > .001
            or abs(center - frequency) + 1_000_000 > min(.44 * RATE, .45 * bandwidth)):
        return None
    stamp, digest, count = (proof.get(k) for k in ('captured_utc', 'iq_sha256', 'sample_count'))
    try:
        if not -2 <= _age(stamp) <= freshness:
            return None
    except (TypeError, ValueError):
        return None
    if (not isinstance(digest, str) or re.fullmatch('[a-f0-9]{64}', digest) is None
            or type(count) is not int or not 1024 <= count <= MAX_SAMPLES
            or not isinstance(proof.get('iq_path'), str)
            or not isinstance(proof.get('connection_id'), str) or not proof['connection_id']):
        return None
    return {key: proof[key] for key in ('iq_path', 'connection_id')} | {
        'frequency_hz': frequency, 'captured_utc': stamp, 'iq_sha256': digest, 'sample_count': count,
    }


def _read_iq(root, capture):
    base = (root / 'data/b200mini').resolve()
    supplied = root / capture['iq_path']
    if supplied.is_symlink() or supplied.parent.is_symlink():
        raise ValueError('Regular B200mini archive required')
    path = supplied.resolve()
    if path.parent.parent != base or not path.parent.name.startswith('controlled-') or path.name != 'iq.npy':
        raise ValueError('B200mini observation archive path required')
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 8192 <= info.st_size <= MAX_FILE_BYTES:
            raise ValueError('Bounded regular B200mini archive required')
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES or hashlib.sha256(raw).hexdigest() != capture['iq_sha256']:
        raise ValueError('B200mini archive checksum mismatch')
    header = io.BytesIO(raw)
    if np.lib.format.read_magic(header) != (1, 0):
        raise ValueError('Unexpected B200mini I/Q archive format')
    shape, _, dtype = np.lib.format.read_array_header_1_0(header)
    if (shape != (capture['sample_count'],) or dtype != np.dtype('<c8')
            or len(raw) - header.tell() != capture['sample_count'] * 8):
        raise ValueError('I/Q shape, format or size differs from receipt')
    payload = raw[header.tell():]
    samples = np.frombuffer(payload, dtype='<c8')
    if (not np.isfinite(samples).all() or not np.any(samples)
            or np.any((np.abs(samples.real) >= .999) | (np.abs(samples.imag) >= .999))):
        raise ValueError('Nonzero finite unclipped I/Q required')
    return payload


def _decode(root, capture, decode_fn):
    payload = _read_iq(root, capture)
    frequency = capture['frequency_hz']
    with tempfile.TemporaryDirectory(prefix='doram-b200-ble-live-') as directory:
        path = Path(directory) / 'source.cf32'
        path.write_bytes(payload)
        decoded = decode_fn(path, RATE, frequency, 'REAL', timeout_s=6)
    input_hash = hashlib.sha256(payload).hexdigest()
    if decoded.get('crc_validation') != CRC_PROOF or decoded.get('input_sha256') != input_hash:
        raise ValueError('Decoder CRC provenance or I/Q checksum mismatch')
    # Keep only verified advertising on the tuned channel. No pseudonyms,
    # payload, device identity, or connection state leave this adapter.
    packets = sum(row['packet_count'] for row in decoded['sources']
                  if row.get('frequencies_hz') == [frequency])
    return {
        'mode': 'REAL', 'source': 'B200MINI_IQ_OFFLINE', 'sdr_transmit_enabled': False,
        'status': 'BLE_ADVERTISING_OBSERVED' if packets else 'NO_VALIDATED_ADVERTISING',
        'advertising_packets': packets, 'crc_valid': packets > 0, 'crc_validation': CRC_PROOF,
        'channel': CHANNELS[frequency], 'frequency_hz': frequency, 'sample_rate_sps': RATE,
        'source_capture_utc': capture['captured_utc'], 'source_iq_sha256': capture['iq_sha256'],
        'input_sha256': input_hash, 'connection_id': capture['connection_id'],
        'decoder_elapsed_s': decoded['elapsed_s'], 'bluetooth_connection_state': 'UNKNOWN',
    }


class B200miniBLE:
    """Run at most one optional offline job. New windows never queue or block RX."""
    def __init__(self, root, *, decode_fn=None, doctor_fn=None, interval_s=1, freshness_s=15):
        if not 0 <= interval_s <= 120 or not 5 <= freshness_s <= 60:
            raise ValueError('Bounded BLE decoder timing required')
        self.root = Path(root)
        self.decode_fn = decode_fn or ble_decoder.decode_file
        self.doctor_fn = doctor_fn or ble_decoder.doctor
        self.interval = interval_s
        self.freshness = freshness_s
        self.lock = threading.Lock()
        self.thread = None
        self.stopped = False
        self.last_attempt = -math.inf
        self.last_digest = None
        self.state = {'status': 'NOT_STARTED', 'completed_decodes': 0, 'crc_packets_total': 0,
                      'failed_decodes': 0, 'busy': False, 'result': None}

    def schedule(self, proof):
        capture = _admit(proof, self.freshness)
        if capture is None:
            return False
        with self.lock:
            now = time.monotonic()
            if (self.stopped or self.state['busy'] or now - self.last_attempt < self.interval
                    or capture['iq_sha256'] == self.last_digest):
                return False
            self.last_attempt, self.last_digest = now, capture['iq_sha256']
            self.thread = threading.Thread(target=self._work, args=(capture,),
                                           name='doram-b200-ble', daemon=True)
            self.state.update(status='DECODING', busy=True)
            try:
                self.thread.start()
            except RuntimeError:
                self.thread = None
                self.state.update(status='ERROR', busy=False, failed_decodes=self.state['failed_decodes'] + 1)
                return False
        return True

    def _work(self, capture):
        updates = {}
        try:
            if not self.doctor_fn().get('available'):
                updates['status'] = 'UNAVAILABLE'
            else:
                result = _decode(self.root, capture, self.decode_fn)
                updates.update(status='READY', result=result,
                               completed_decodes=self.state['completed_decodes'] + 1,
                               crc_packets_total=self.state['crc_packets_total'] + result['advertising_packets'])
        except Exception:
            updates.update(status='ERROR', failed_decodes=self.state['failed_decodes'] + 1)
        finally:
            with self.lock:
                if not self.stopped:
                    self.state.update(updates)
                self.state['busy'] = False

    def snapshot(self):
        with self.lock:
            state = {'mode': 'REAL', **self.state}
        result = state['result']
        if result is not None and not -2 <= _age(result['source_capture_utc']) <= self.freshness:
            state['result'] = None
            if state['status'] == 'READY':
                state['status'] = 'STALE'
        elif result is not None:
            state['result'] = dict(result)
        return state

    def stop(self, wait=False):
        with self.lock:
            self.stopped = True
            self.state.update(status='STOPPED', result=None)
            thread = self.thread
        if wait and thread is not None:
            thread.join(timeout=8)
