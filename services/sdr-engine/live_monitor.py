"""Persistent, receive-only band monitor with bounded in-memory measurements.

One tuner follows channels sequentially; retunes and explicit recordings cause
gaps. Injected capture functions retain the archival-engine test adapter.
"""
from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from sdr_engine import capture_stream

CHANNELS = (
    (2412e6, 'Wi-Fi band · channel 1 center'),
    (2437e6, 'Wi-Fi band · channel 6 center'),
    (2462e6, 'Wi-Fi band · channel 11 center'),
    (2402e6, 'BLE advertising band · channel 37 center'),
    (2426e6, 'BLE advertising band · channel 38 center'),
    (2480e6, 'BLE advertising band · channel 39 center'),
)
SLICE_CONFIG = {'mode': 'REAL', 'sample_rate_sps': 1e6, 'gain_db': 20.,
                'bandwidth_hz': 1e6, 'duration_s': .25, 'antenna_port': 'RX2'}
MAX_PLOT_BINS = 256
MAX_CANDIDATES = 5


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def _summarize(record, center, label):
    """Only measured quantities are promoted from a successful real capture."""
    if record.get('mode') != 'REAL':
        raise ValueError('Live monitor refuses non-REAL capture results')
    if record.get('status') not in ('COMPLETE', 'STOPPED'):
        raise ValueError('Live monitor received an unsuccessful acquisition')
    quality = record.get('quality') or {}
    analysis = record.get('analysis') or {}
    actual = record.get('actual_hardware') or record.get('config') or {}
    rate = _finite(actual.get('sample_rate_sps')) or SLICE_CONFIG['sample_rate_sps']
    center = _finite(actual.get('frequency_hz')) or center
    noise = _finite(analysis.get('noise_db'))
    rms = _finite(quality.get('rms'))
    spectrum = []
    for x, y in zip(analysis.get('frequency_hz', []), analysis.get('power_db', [])):
        x, y = _finite(x), _finite(y)
        if x is not None and y is not None:
            spectrum.append((x, y))
    eligible = [(x, y) for x, y in spectrum if 20e3 < abs(x-center) < .44*rate]
    candidates = []
    for x, y in sorted(eligible, key=lambda row: row[1], reverse=True):
        if noise is None or y-noise < 10:
            continue
        # Consolidate adjacent FFT bins to avoid listing one peak repeatedly.
        if any(abs(x-row['frequency_hz']) < max(rate/1024*3, 3000) for row in candidates):
            continue
        candidates.append({'frequency_hz': x, 'power_relative_db': y,
                           'above_estimated_noise_db': y-noise,
                           'interpretation': 'SPECTRAL_CANDIDATE_ONLY'})
        if len(candidates) >= MAX_CANDIDATES:
            break
    # Bucket max preserves narrow peaks while bounding each preview to 256 bins.
    preview = []
    step = max(1, math.ceil(len(spectrum)/MAX_PLOT_BINS))
    for offset in range(0, len(spectrum), step):
        preview.append(max(spectrum[offset:offset+step], key=lambda row: row[1]))
    numeric_quality = {}
    for key in ('overflow_events', 'timeouts', 'out_of_sequence_events',
                'estimated_missing_samples', 'near_fullscale_fraction', 'zero_fraction'):
        numeric_quality[key] = _finite(quality.get(key))
    return {
        'mode': 'REAL', 'status': 'MEASURED_RF_ENERGY', 'label': label,
        'frequency_hz': center, 'sample_rate_sps': rate,
        'bandwidth_hz': _finite(actual.get('bandwidth_hz')),
        'gain_db': _finite(actual.get('gain_db')),
        'antenna_port': actual.get('antenna_port', 'UNKNOWN'),
        'source_created_utc': record.get('created_utc'),
        'source_ended_utc': record.get('ended_utc'), 'updated_utc': _utc(),
        'samples': record.get('samples', 0),
        'power_dbfs_rms': 20*math.log10(rms) if rms is not None and rms > 0 else None,
        'noise_spectral_relative_db': noise,
        'frequency_axis_hz': [x for x, _ in preview],
        'power_spectral_relative_db': [y for _, y in preview],
        'narrowband_candidates': candidates,
        'weak_signals': analysis.get('weak_signals') if isinstance(analysis.get('weak_signals'), dict) else None,
        'bins_above_noise_plus_10db': sum(y-noise >= 10 for _, y in eligible) if noise is not None else None,
        'eligible_bins': len(eligible),
        'occupancy_fraction': None, 'occupancy_status': 'UNKNOWN_UNCALIBRATED_THRESHOLD',
        'quality': numeric_quality, 'lo_locked': quality.get('lo_locked'),
        'attribution': 'NOT_ESTABLISHED', 'distance_m': None,
        'unit_note': 'RMS dBFS relative to normalized samples; not calibrated RF dBm',
        'protocol_note': 'Center frequency labels do not identify a protocol, phone or person',
        'coverage_note': 'Sequential narrowband snapshots; intermittent signals may be missed',
    }


class LiveMonitor:
    """One receive-only background worker coordinated with explicit capture jobs.

    ``radio_lock`` must be shared with every other UHD acquisition owner. No
    snapshot contains raw samples, device identifiers or an inferred device count.
    ``on_update`` receives a copied bounded snapshot; callbacks must not acquire
    the radio lock in persistent mode.
    """
    def __init__(self, root: Path, on_update=None, radio_lock=None, capture_func=None,
                 interval_s=.5, retry_initial_s=2., retry_max_s=30.,
                 radio_requested=None, receiver_factory=None, sample_processor=None):
        if not 0 <= interval_s <= 30:
            raise ValueError('interval_s must be between 0 and 30')
        if not .01 <= retry_initial_s <= retry_max_s <= 30:
            raise ValueError('retry delay must be positive and bounded by 30 s')
        self.root = Path(root).resolve()
        self.on_update = on_update
        self.radio_lock = radio_lock if radio_lock is not None else threading.Lock()
        self.radio_requested = radio_requested if radio_requested is not None else threading.Event()
        self.receiver_factory = receiver_factory
        self.sample_processor = sample_processor
        self._persistent = capture_func is None
        self.capture = capture_func if capture_func is not None else capture_stream
        self.interval_s = interval_s
        self.retry_initial_s, self.retry_max_s = retry_initial_s, retry_max_s
        self._stop = threading.Event()
        self._state_lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._thread = None
        self._channels = {}
        self._state = {
            'mode': 'REAL', 'status': 'STOPPED', 'running': False,
            'started_utc': None, 'updated_utc': _utc(), 'last_success_utc': None,
            'last_error': None, 'error_count': 0, 'completed_slices': 0,
            'channels': [], 'rf_transmission_enabled': False,
            'persistent_iq_recording': False, 'scratch_max_nominal_bytes': 2_000_000,
            'coverage': ('Persistent UHD session; sequential 1 s narrowband dwells with measured retune gaps' if self._persistent else 'Injected sequential capture adapter'),
            'persistent_hardware_session': self._persistent,
            'device_identification': 'NOT_PERFORMED', 'distance_m': None,
            'attribution': 'NOT_ESTABLISHED',
        }

    def snapshot(self):
        with self._state_lock:
            return copy.deepcopy(self._state)

    def _publish(self, notify=True, **changes):
        with self._state_lock:
            self._state.update(changes, updated_utc=_utc())
            self._state['channels'] = [self._channels[key] for key, _ in CHANNELS if key in self._channels]
            snapshot = copy.deepcopy(self._state)
        data = self.root / 'data'
        data.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = data / 'live_status.json'
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             prefix='.live-status-', suffix='.tmp',
                                             dir=data, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(snapshot, stream, ensure_ascii=False, allow_nan=False)
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        if notify and self.on_update:
            try:
                self.on_update(snapshot)
            except Exception:
                # Display consumers cannot kill acquisition or cause a synthetic fallback.
                pass

    def start(self):
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._publish(status='STARTING', running=True, started_utc=_utc(), last_error=None)
            self._thread = threading.Thread(target=self._run, name='doram-passive-live', daemon=True)
            self._thread.start()
            return True

    def stop(self, wait=True):
        self._stop.set()
        thread = self._thread
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=15)
        alive = thread is not None and thread.is_alive()
        self._publish(status='STOPPING' if alive else 'STOPPED', running=alive)
        return not alive

    def _run(self):
        if self._persistent:
            return self._run_persistent()
        return self._run_legacy()

    def _run_legacy(self):
        scratch = self.root / 'data' / 'live-buffer'
        scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
        channel_index = 0
        failures = 0
        try:
            while not self._stop.is_set():
                if not self.radio_lock.acquire(timeout=.2):
                    self._publish(status='PAUSED_FOR_RECORDING', running=True)
                    self._stop.wait(.2)
                    continue
                center, label = CHANNELS[channel_index]
                record = None
                error = None
                try:
                    if self._stop.is_set():
                        break
                    self._publish(notify=False, status='RECEIVING', running=True, receiving_frequency_hz=center)
                    with tempfile.TemporaryDirectory(prefix='slice-', dir=scratch) as temporary:
                        record = self.capture(dict(SLICE_CONFIG, frequency_hz=center),
                                              Path(temporary), self._stop)
                        summary = _summarize(record, center, label)
                    # The scratch context only removes this newly created slice,
                    # never an archive or files from another monitor/session.
                except Exception as exc:
                    error = str(exc)[:1000] or type(exc).__name__
                finally:
                    self.radio_lock.release()
                if self._stop.is_set():
                    break
                if error:
                    failures += 1
                    self._publish(status='ERROR_RETRYING', running=True, last_error=error,
                                  error_count=self.snapshot()['error_count']+1,
                                  retry_in_s=min(self.retry_max_s, self.retry_initial_s*2**min(failures-1, 10)))
                    self._stop.wait(min(self.retry_max_s, self.retry_initial_s*2**min(failures-1, 10)))
                    continue
                failures = 0
                with self._state_lock:
                    self._channels[center] = summary
                    completed = self._state['completed_slices'] + 1
                self._publish(status='MONITORING', running=True, last_error=None,
                              retry_in_s=None, last_success_utc=summary['updated_utc'],
                              completed_slices=completed)
                channel_index = (channel_index+1) % len(CHANNELS)
                self._stop.wait(self.interval_s)
        except Exception as exc:
            # Disk/permissions failures also stay visible without fabricating RF evidence.
            with self._state_lock:
                self._state.update(last_error=str(exc)[:1000], status='ERROR', running=False)
        finally:
            try:
                self._publish(status='STOPPED' if self._stop.is_set() else 'ERROR', running=False,
                              receiving_frequency_hz=None)
            except OSError:
                with self._state_lock:
                    self._state.update(running=False, status='STOPPED' if self._stop.is_set() else 'ERROR')

    def _run_persistent(self):
        from isolated_capture import IsolatedContinuousReceiver
        factory = self.receiver_factory or IsolatedContinuousReceiver
        receiver = None
        owned = False
        failures = 0
        index = 0
        def release():
            nonlocal receiver, owned
            try:
                if receiver is not None:
                    receiver.close()
            finally:
                receiver = None
                if owned:
                    self.radio_lock.release()
                    owned = False
        try:
            while not self._stop.is_set():
                if self.radio_requested.is_set():
                    release()
                    self._publish(status='PAUSED_FOR_RECORDING', running=True)
                    self._stop.wait(.05)
                    continue
                if not owned:
                    if not self.radio_lock.acquire(timeout=.1):
                        self._publish(status='PAUSED_FOR_RECORDING', running=True)
                        continue
                    owned = True
                    # A recording request can arrive while acquire is waiting.
                    if self.radio_requested.is_set():
                        release()
                        continue
                    receiver = factory(sample_processor=self.sample_processor)
                center, label = CHANNELS[index]
                try:
                    self._publish(notify=False, status='RECEIVING', running=True,
                                  receiving_frequency_hz=center)
                    config = dict(SLICE_CONFIG, frequency_hz=center, duration_s=1., gain_db=35.)
                    record = receiver.receive(config, self._stop, self.radio_requested)
                    if self._stop.is_set() or self.radio_requested.is_set():
                        continue
                    summary = _summarize(record, center, label)
                    summary['continuous_rx'] = record.get('continuous_rx', {})
                    summary['weak_signals'] = record.get('analysis', {}).get('weak_signals')
                    with self._state_lock:
                        self._channels[center] = summary
                        completed = self._state['completed_slices']+1
                    failures = 0
                    self._publish(status='MONITORING', running=True, last_error=None,
                                  retry_in_s=None, last_success_utc=summary['updated_utc'],
                                  completed_slices=completed)
                    index = (index+1) % len(CHANNELS)
                except Exception as exc:
                    release()
                    if self._stop.is_set() or self.radio_requested.is_set():
                        # A bounded worker termination on pause/yield is expected,
                        # and never constitutes fabricated acquisition evidence.
                        if not self._stop.is_set():
                            self._publish(status='PAUSED_FOR_RECORDING', running=True)
                        continue
                    failures += 1
                    delay = min(self.retry_max_s, self.retry_initial_s*2**min(failures-1, 10))
                    self._publish(status='ERROR_RETRYING', running=True,
                                  last_error=str(exc)[:1000],
                                  error_count=self.snapshot()['error_count']+1, retry_in_s=delay)
                    self._stop.wait(delay)
        except Exception as exc:
            with self._state_lock:
                self._state.update(last_error=str(exc)[:1000], status='ERROR', running=False)
        finally:
            release()
            try:
                self._publish(status='STOPPED' if self._stop.is_set() else 'ERROR',
                              running=False, receiving_frequency_hz=None)
            except OSError:
                with self._state_lock:
                    self._state.update(status='STOPPED' if self._stop.is_set() else 'ERROR', running=False)
