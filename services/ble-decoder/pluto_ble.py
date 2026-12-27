"""Bounded, receive-only BLE decoding of existing Pluto snapshots.

Frequency translation and resampling create a temporary decoder input; original
I/Q is never modified. The existing pinned decoder independently checks BLE CRC.
Importing this module or reading worker state never starts a decoder process.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import io
import math
import os
from pathlib import Path
import stat
import tempfile
import threading
import time

import numpy as np
from scipy.signal import resample_poly

import ble_decoder

MAX_BYTES = 4_000_000 * 8 + 8192
TARGET_RATE = 4_000_000
TARGET_CENTER = 2_402_000_000
DISCARD = 32768


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _finite(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(label + ' must be finite numeric')
    return float(value)


def _capture_fd(latest, root):
    """Pin a generation before observer retention can unlink its pathname."""
    if not isinstance(latest, dict):
        raise ValueError('Pluto capture metadata required')
    supplied = latest.get('iq_path')
    if not isinstance(supplied, str):
        raise ValueError('Original Pluto I/Q path required')
    base = (Path(root) / 'data/pluto').resolve()
    original = Path(root) / supplied
    if original.is_symlink():
        raise ValueError('Pluto I/Q file must not be a symlink')
    path = original.resolve()
    if not path.is_relative_to(base) or path.name != 'iq.npy':
        raise ValueError('I/Q path must be inside data/pluto and named iq.npy')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or not 8192 <= info.st_size <= MAX_BYTES:
            raise ValueError('Bounded regular original I/Q file required')
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _load(latest, descriptor):
    expected = latest.get('iq_sha256')
    if (not isinstance(expected, str) or len(expected) != 64
            or any(c not in '0123456789abcdef' for c in expected)):
        raise ValueError('Original I/Q SHA256 required')
    with os.fdopen(os.dup(descriptor), 'rb') as stream:
        stream.seek(0)
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('Original I/Q SHA256 mismatch or input budget exceeded')
    values = np.load(io.BytesIO(raw), allow_pickle=False)
    if (not isinstance(values, np.ndarray) or values.ndim != 1
            or values.dtype.kind != 'c' or values.dtype.itemsize != 8
            or not 65536 <= values.size <= 4_000_000
            or not np.isfinite(values).all() or not np.any(values)):
        raise ValueError('Finite nonzero complex64 I/Q capture required')
    if latest.get('sample_count') != values.size:
        raise ValueError('Original sample count mismatch')
    if not isinstance(latest.get('capture_id'), str) or not latest['capture_id'].startswith('capture-'):
        raise ValueError('Original Pluto capture ID required')
    try:
        stamp = datetime.fromisoformat(latest['captured_utc'])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('Timezone-aware capture timestamp required') from error
    if stamp.tzinfo is None:
        raise ValueError('Timezone-aware capture timestamp required')
    settings = latest.get('settings') or {}
    rate = _finite(settings.get('sample_rate_sps'), 'sample rate')
    center = _finite(settings.get('frequency_hz'), 'center frequency')
    bandwidth = _finite(settings.get('rf_bandwidth_hz'), 'analog bandwidth')
    _finite(settings.get('gain_db'), 'manual gain')
    if (settings.get('gain_mode') != 'manual'
            or latest.get('quality', {}).get('clipping_detected') is not False):
        raise ValueError('Unclipped capture with fixed manual gain required')
    if not 1_000_000 <= rate <= 100_000_000 or bandwidth <= 0 or not rate.is_integer():
        raise ValueError('Bounded integer device-reported sampling rate required')
    usable = min(.44 * rate, .45 * bandwidth)
    if abs(TARGET_CENTER - center) + 1_000_000 > usable:
        raise ValueError('2402 MHz BLE channel is not entirely in the usable input band')
    ratio = Fraction(TARGET_RATE, int(rate))
    if max(ratio.numerator, ratio.denominator) > 8192:
        raise ValueError('Resampling ratio exceeds bounded polyphase filter budget')
    return values, rate, center, ratio


def transform_iq(values, rate, center):
    """Mix the 2402 MHz channel to DC and exactly resample to 4 MS/s."""
    ratio = Fraction(TARGET_RATE, int(rate))
    offset = TARGET_CENTER - center
    stable = values[DISCARD:]
    shifted = np.empty_like(stable)
    # Bounded mixing scratch rather than several full complex128 temporaries.
    for start in range(0, stable.size, 262144):
        end = min(start + 262144, stable.size)
        phase = np.arange(start, end, dtype=np.float64) * (-2j * np.pi * offset / rate)
        shifted[start:end] = stable[start:end] * np.exp(phase)
    result = resample_poly(shifted, ratio.numerator, ratio.denominator)
    return np.asarray(result, dtype='<c8')


def _decode_open(latest, descriptor, decode_fn):
    values, rate, center, ratio = _load(latest, descriptor)
    derived = transform_iq(values, rate, center)
    if not np.isfinite(derived).all() or derived.size < 1024:
        raise ValueError('Derived decoder input is invalid or too short')
    with tempfile.TemporaryDirectory(prefix='doram-pluto-ble-') as folder:
        path = Path(folder) / 'derived.cf32'
        derived.tofile(path)
        result = decode_fn(path, TARGET_RATE, TARGET_CENTER, 'REAL', timeout_s=30)
    if not isinstance(result, dict):
        raise ValueError('Offline decoder returned malformed metadata')
    result = copy.deepcopy(result)
    limits = [line for line in result.get('limits', []) if 'USRP' not in line]
    limits[:0] = [
        'Derived only from this Pluto I/Q capture; no system Bluetooth substitution.',
        'Frequency-shifted and polyphase-resampled offline input; no new RF acquisition.',
        'Legacy BLE advertising only; connection or pairing state is not determined.',
        'Address groups are not a physical-device or people count.',
        'Intermittent reception and unknown USB continuity can miss advertisements.',
    ]
    result.update(mode='REAL', source='PLUTO_IQ_DERIVED_OFFLINE',
        source_capture_id=latest['capture_id'], source_capture_utc=latest['captured_utc'],
        source_iq_sha256=latest['iq_sha256'], original_sample_rate_sps=rate,
        original_frequency_hz=center, input_is_derived=True, raw_iq_modified=False,
        transform={'frequency_shift_hz': center - TARGET_CENTER,
                   'output_center_hz': TARGET_CENTER, 'output_sample_rate_sps': TARGET_RATE,
                   'resample_up': ratio.numerator, 'resample_down': ratio.denominator,
                   'discarded_initial_samples': DISCARD},
        sdr_transmit_enabled=False, native_bluetooth_used=False,
        distance_m=None, human_probability=None, device_type='UNKNOWN',
        bluetooth_connection_state='UNKNOWN', limits=limits)
    return result


def decode_capture(latest, root, decode_fn=None):
    """Synchronous trusted-capture adapter, intended for workers or offline tests."""
    descriptor = _capture_fd(latest, root)
    try:
        return _decode_open(latest, descriptor, decode_fn or ble_decoder.decode_file)
    finally:
        os.close(descriptor)


class PlutoBLE:
    """At most one optional offline decoder; no queue and no work on GET."""
    def __init__(self, root, min_interval_s=5, freshness_s=60, decode_fn=None,
                 doctor_fn=None, clock=time.monotonic):
        if not 5 <= min_interval_s <= 120 or not 5 <= freshness_s <= 300:
            raise ValueError('Bounded decoder interval/freshness required')
        self.root = Path(root)
        self.interval = min_interval_s
        self.freshness = freshness_s
        self.decode_fn = decode_fn or ble_decoder.decode_file
        self.doctor_fn = doctor_fn or ble_decoder.doctor
        self.clock = clock
        self.lock = threading.RLock()
        self.thread = None
        self.stopped = False
        self.last_attempt = None
        self._state = {'mode': 'REAL', 'source': 'PLUTO_IQ_DERIVED_OFFLINE',
                       'status': 'NOT_STARTED', 'busy': False, 'available': None,
                       'last_error': None, 'last_result': None, 'completed_decodes': 0,
                       'sdr_transmit_enabled': False}

    def schedule(self, latest):
        with self.lock:
            now = self.clock()
            if (self.stopped or self._state['busy']
                    or self.last_attempt is not None and now - self.last_attempt < self.interval):
                return False
            self.last_attempt = now
            try:
                capture = copy.deepcopy(latest)
                stamp = datetime.fromisoformat(capture['captured_utc'])
                age = (datetime.now(timezone.utc) - stamp).total_seconds()
                if not -5 <= age <= self.freshness:
                    raise ValueError('Fresh source capture required for live worker')
                descriptor = _capture_fd(capture, self.root)
            except Exception as error:
                self._state.update(status='ERROR', last_error=str(error)[:1000])
                return False
            self._state.update(status='DECODING', busy=True, last_error=None)
            self.thread = threading.Thread(target=self._work, args=(capture, descriptor),
                                           name='doram-pluto-ble', daemon=True)
            try:
                self.thread.start()
            except Exception:
                os.close(descriptor)
                self._state.update(status='ERROR', busy=False, last_error='Could not start offline worker')
                return False
            return True

    def _work(self, capture, descriptor):
        try:
            dependency = self.doctor_fn()
            if not dependency.get('available'):
                with self.lock:
                    if not self.stopped:
                        self._state.update(status='UNAVAILABLE', available=False,
                            last_error=dependency.get('error') or 'Pinned offline BLE decoder unavailable')
                return
            with self.lock:
                if not self.stopped:
                    self._state['available'] = True
            result = _decode_open(capture, descriptor, self.decode_fn)
            with self.lock:
                if not self.stopped:
                    self._state.update(status='READY', available=True, last_error=None,
                        last_result=result, completed_decodes=self._state['completed_decodes'] + 1)
        except Exception as error:
            with self.lock:
                if not self.stopped:
                    self._state.update(status='ERROR', last_error=str(error)[:1000])
        finally:
            os.close(descriptor)
            with self.lock:
                self._state['busy'] = False

    def snapshot(self):
        with self.lock:
            state = copy.deepcopy(self._state)
        last = state['last_result']
        age = None
        if last:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(last['source_capture_utc'])).total_seconds()
        fresh = (state['status'] == 'READY' and not state['busy']
                 and age is not None and -5 <= age <= self.freshness)
        if state['status'] == 'READY' and not fresh:
            state['status'] = 'STALE'
        state.update(stale=not fresh, age_s=age, result=copy.deepcopy(last) if fresh else None)
        return state

    def stop(self, wait=False):
        with self.lock:
            self.stopped = True
            self._state.update(status='STOPPED')
            thread = self.thread
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=35)
