"""Bounded real Pluto snapshots, isolated from HTTP and the UHD receiver.

No imported module opens hardware. Captures preserve LO, rate and filters;
spectral candidates are never promoted to devices, people or map positions.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import uuid

import numpy as np


def utc():
    return datetime.now(timezone.utc).isoformat()


def summarize(samples, record):
    """Measure power/threshold width, with explicit quality and coverage gates."""
    if record.get('mode') != 'real_rx':
        raise ValueError('Pluto observer accepts real_rx provenance only')
    values = np.asarray(samples)
    if values.ndim != 1 or not np.iscomplexobj(values) or values.size < 65536:
        raise ValueError('Expected at least 65536 complex samples')
    if not np.isfinite(values).all() or not np.any(values):
        raise ValueError('Non-finite or all-zero I/Q capture')
    if record.get('sample_count') != values.size:
        raise ValueError('Sample count does not match capture metadata')
    settings_check = record.get('settings_check')
    if settings_check is not None and settings_check.get('stable') is not True:
        raise ValueError('Device settings changed during capture; measurement rejected')
    delivery = record.get('delivery_quality')
    if delivery is not None and delivery.get('delivered_count_matches') is not True:
        raise ValueError('Incomplete application sample delivery')
    raw = record['device_readback']
    rate, center, bandwidth = (float(raw[key]) for key in
                               ('sample_rate_sps', 'frequency_hz', 'rf_bandwidth_hz'))
    if not all(math.isfinite(x) and x > 0 for x in (rate, center, bandwidth)):
        raise ValueError('Missing or invalid device configuration readback')
    gain_mode = str(raw['gain_mode'])
    try:
        gain = float(str(raw['gain']).split()[0])
        if not math.isfinite(gain):
            gain = None
    except (ValueError, IndexError):
        gain = None
    stable = values[32768:]
    nfft = 2048
    frames = stable[:stable.size // nfft * nfft].reshape(-1, nfft)
    fft = np.fft.fftshift(np.fft.fft(frames * np.hanning(nfft), axis=1), axes=1)
    linear = np.mean(np.abs(fft) ** 2, axis=0)
    frequency = center + np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    step = rate / nfft
    # Restrict estimates to an interior of the device-reported analog band.
    usable = np.abs(frequency - center) < min(rate * .44, bandwidth * .45)
    usable &= np.abs(frequency - center) > 2 * step  # LO/DC is not an emitter.
    if not np.any(usable):
        raise ValueError('Device-reported usable RF band is narrower than FFT resolution')
    floor = max(float(np.percentile(linear[usable], 20)), 1e-30)
    relative = 10 * np.log10(np.maximum(linear, 1e-30) / max(float(linear.max()), 1e-30))
    rails = float(np.mean((np.abs(stable.real) >= .999) | (np.abs(stable.imag) >= .999)))
    clipped = rails > .001
    from vendor.aerial_isac_cfar import ca_cfar, ca_cfar_threshold_factor
    # An averaged/colored spectrum is not the independent exponential-noise
    # model of the nominal Pfa formula. This is a local-contrast heuristic.
    # A two-bin guard would learn a 1 MHz emission as its own background.
    # Use a fixed physical guard half-width of 1 MHz for narrowband events.
    requested_guard = max(2, math.ceil(1e6 / step))
    guard_cells = min(requested_guard, nfft // 8 - 1)
    training_cells = max(8, guard_cells)
    factor = ca_cfar_threshold_factor(guard_cells, training_cells, 1e-3, n_integrated=1)
    local_mask, _ = ca_cfar(linear, guard_cells=guard_cells, training_cells=training_cells,
                            wrap=False, threshold_factor=factor)
    local_mask = np.asarray(local_mask, dtype=bool) & usable
    cfar_valid = usable.copy()
    margin = guard_cells + training_cells
    cfar_valid[:margin] = False
    cfar_valid[-margin:] = False
    active = (linear > floor * 10 ** (6 / 10)) & usable
    indices = np.flatnonzero(active)
    segments = np.split(indices, np.where(np.diff(indices) > 1)[0] + 1) if indices.size else []
    candidates = []
    for segment in segments:
        if not segment.size:
            continue
        peak = int(segment[np.argmax(linear[segment])])
        edge = (segment[0] == 0 or segment[-1] == len(linear)-1 or
                not usable[max(0, segment[0]-1)] or not usable[min(len(linear)-1, segment[-1]+1)])
        candidates.append({
            'center_hz': float(frequency[peak]), 'width_hz': float(segment.size * step),
            'above_floor_db': float(10 * np.log10(max(linear[peak], 1e-30) / floor)),
            'bandwidth_valid': not clipped and not edge and segment.size >= 2,
            'touches_edge': bool(edge), 'protocol': 'UNKNOWN',
            'cfar_supported': bool(np.any(local_mask[segment])) if np.any(cfar_valid[segment]) else None,
            'width_definition': 'Contiguous bins above estimated global floor + 6 dB',
        })
    candidates.sort(key=lambda row: row['above_floor_db'], reverse=True)
    # Max buckets preserve narrow peaks for the browser without unbounded data.
    preview_indices = [start + int(np.argmax(linear[start:start+4]))
                       for start in range(0, len(linear), 4)]
    captured = record.get('started_utc')
    if not isinstance(captured, str):
        raise ValueError('Capture timestamp missing')
    instant = datetime.fromisoformat(captured)
    if instant.tzinfo is None:
        raise ValueError('Capture timestamp must include timezone')
    from spectral_events import analyze_temporal
    temporal = analyze_temporal(stable, rate, center, bandwidth,
                                max_time_rows=32, max_frequency_bins=96)
    # Quantize only the browser preview; FFT measurements retain full precision.
    temporal['waterfall']['power_relative_db'] = [
        [round(value) for value in row]
        for row in temporal['waterfall']['power_relative_db']]
    temporal['regions_truncated'] = temporal['regions_truncated'] or len(temporal['events']) > 8
    temporal['events'] = temporal['events'][:8]
    temporal['retained_regions'] = len(temporal['events'])
    temporal['method']['maximum_events'] = 8
    return {
        'captured_utc': captured, 'sample_count': int(values.size),
        'nominal_duration_s': values.size / rate,
        'power_relative_db': float(10 * np.log10(max(float(np.mean(np.abs(stable) ** 2)), 1e-30))),
        'settings': {'frequency_hz': center, 'sample_rate_sps': rate,
                     'rf_bandwidth_hz': bandwidth, 'gain_mode': gain_mode, 'gain_db': gain},
        'quality': {'near_scale_limit_fraction': rails, 'clipping_detected': clipped,
                    'overflow_events': (delivery or {}).get('overflow_events'),
                    'continuity_verified': (delivery or {}).get('continuity_verified', False),
                    'delivery': copy.deepcopy(delivery),
                    'settings_check': copy.deepcopy(settings_check),
                    'parameter_stability': 'UNVERIFIED' if settings_check is None else settings_check['status']},
        'noise_floor_relative_db': float(10 * np.log10(floor / max(float(linear.max()), 1e-30))),
        'spectrum': {'frequency_hz': frequency[preview_indices].tolist(),
                     'power_relative_db': relative[preview_indices].tolist(),
                     'unit': 'RELATIVE_PEAK_NORMALIZED_DB'},
        'candidates': candidates[:12],
        'temporal': temporal,
        'detector': {'name': 'NVIDIA Aerial ISAC CA-CFAR', 'nominal_pfa': 1e-3,
                     'guard_cells': guard_cells, 'training_cells': training_cells,
                     'guard_half_width_hz': guard_cells * step,
                     'status': 'ADAPTED_WINDOW_TO_SPAN' if guard_cells != requested_guard else 'APPLIED',
                     'eligible_bins': int(cfar_valid.sum()),
                     'pfa_validated': False, 'cfar_bins': int(local_mask.sum()),
                     'interpretation': 'SPECTRAL_LOCAL_CONTRAST_ONLY'},
        'notes': ['Puissance relative, non étalonnée en dBm ; aucun RSSI de protocole.',
                  'Captures intermittentes : émissions entre captures potentiellement manquées.',
                  'Largeur par seuil +6 dB ; pas une largeur occupée à 99 %.',
                  'Réglages comparés aux bornes si disponibles ; gain variable en mode automatique.',
                  'Ni protocole, ni appareil, ni présence humaine identifiés.'],
    }


class PlutoObserver:
    def __init__(self, root, radio_lock=None, interval_s=1, timeout_s=15, capture=None,
                 on_capture=None, on_error=None, samples=3_932_160,
                 max_consecutive_errors=3):
        if not 1 <= interval_s <= 120 or not 1 <= timeout_s <= 30:
            raise ValueError('Invalid bounded observation interval/timeout')
        if type(samples) is not int or not 65536 <= samples <= 4_000_000:
            raise ValueError('Expected between 65536 and 4000000 requested samples')
        if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 10:
            raise ValueError('Expected between 1 and 10 consecutive capture errors')
        self.root = Path(root)
        self.radio_lock = radio_lock if radio_lock is not None else threading.Lock()
        self.interval_s, self.timeout_s = interval_s, timeout_s
        self.samples = samples
        self.max_consecutive_errors = max_consecutive_errors
        self.capture = capture or self._capture_process
        self.on_capture, self.on_error = on_capture, on_error
        self._stop = threading.Event()
        self._guard = threading.RLock()
        self._thread = None
        self._state = {'mode': 'REAL', 'status': 'STOPPED', 'running': False,
            'last_error': None, 'last_success_utc': None, 'latest': None,
            'sampling_mode': 'INTERMITTENT_PRESERVED_RF_CLOCKS',
            'gain_policy': {'mode': 'PRESERVE_DEVICE_READBACK', 'automatic_writes': False},
            'transmission_enabled': False, 'distance_m': None, 'human_probability': None,
            'completed_captures': 0, 'interval_s': interval_s,
            'failed_captures': 0, 'consecutive_errors': 0,
            'last_failure_utc': None, 'retry_after_s': None,
            'retry_exhausted': False, 'max_consecutive_errors': max_consecutive_errors,
            'acquisition_lock_busy': False,
            'acquisition': {'requested_samples': samples,
                'idle_between_captures_s': interval_s,
                'capture_and_analysis_wall_s': None, 'completion_interval_s': None,
                'nominal_sample_fraction_of_completion_interval': None,
                'nominal_unobserved_wall_s': None,
                'total_nominal_sample_time_s': 0.0,
                'counted_delivered_samples': 0,
                'verified_rf_coverage_fraction': None, 'continuous': False,
                'timing_note': 'Nominal sample duration is based on device clock readback; not verified RF coverage.'},
            'receiver': {'driver': 'IIO', 'model': 'PLUTO', 'antenna_port': 'RX'}}

    def snapshot(self):
        with self._guard:
            state = copy.deepcopy(self._state)
        stamp = state['last_success_utc']
        state['age_s'] = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds()) if stamp else None
        state['stale'] = (state['age_s'] is None or state['age_s'] > max(30, self.interval_s * 3)
                          or state['status'] in ('ERROR', 'STOPPED'))
        return state

    def _publish(self, **changes):
        with self._guard:
            self._state.update(changes)

    def start(self):
        with self._guard:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._state.update(status='STARTING', running=True, last_error=None,
                               consecutive_errors=0, retry_after_s=None, retry_exhausted=False,
                               acquisition_lock_busy=False)
            self._thread = threading.Thread(target=self._run, name='doram-pluto', daemon=True)
            self._thread.start()
        return True

    def stop(self, wait=True):
        self._stop.set()
        if self.on_error:
            self.on_error('Réception arrêtée pendant la mesure du point.')
        thread = self._thread
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self.timeout_s + 2)
        if thread is None or not thread.is_alive():
            self._publish(status='STOPPED', running=False)

    def _run(self):
        last_completion = None
        try:
            while not self._stop.is_set():
                if not self.radio_lock.acquire(timeout=.2):
                    continue
                process_lock = None
                try:
                    if self._stop.is_set():
                        break
                    lock_path = self.root / 'data/pluto/acquisition.lock'
                    lock_path.parent.mkdir(parents=True, exist_ok=True)
                    process_lock = lock_path.open('a+b')
                    try:
                        fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        # The standalone cross-validation owns IIO. Waiting for
                        # it is not a failed radio capture and spends no retries.
                        process_lock.close()
                        process_lock = None
                        self._publish(acquisition_lock_busy=True)
                        self._stop.wait(self.interval_s)
                        continue
                    self._publish(acquisition_lock_busy=False)
                    self._publish(status='CAPTURING')
                    started = time.monotonic()
                    latest = self.capture()
                    if not self._stop.is_set():
                        completed = time.monotonic()
                        cycle = completed - last_completion if last_completion is not None else None
                        nominal = latest.get('nominal_duration_s')
                        fraction = (nominal / cycle if isinstance(nominal, (int, float))
                                    and math.isfinite(nominal) and nominal >= 0
                                    and cycle is not None and cycle > 0 else None)
                        # This ratio measures nominal sample time / observed wall
                        # cycle, not lost samples, USB overflows, or RF coverage.
                        acquisition = {**self._state['acquisition'],
                            'capture_and_analysis_wall_s': max(0, completed - started),
                            'completion_interval_s': cycle,
                            'nominal_sample_fraction_of_completion_interval': fraction,
                            'nominal_unobserved_wall_s': max(0, cycle - nominal) if cycle is not None and isinstance(nominal, (int, float)) and math.isfinite(nominal) else None,
                            'total_nominal_sample_time_s': self._state['acquisition']['total_nominal_sample_time_s'] + (nominal if isinstance(nominal, (int, float)) and math.isfinite(nominal) else 0),
                            'counted_delivered_samples': self._state['acquisition']['counted_delivered_samples'] + latest.get('sample_count', 0)}
                        last_completion = completed
                        self._publish(latest=latest, last_success_utc=latest['captured_utc'],
                                      status='WAITING', last_error=None,
                                      consecutive_errors=0, retry_after_s=None,
                                      acquisition=acquisition,
                                      completed_captures=self._state['completed_captures'] + 1)
                        if self.on_capture:
                            self.on_capture(latest)
                except Exception as error:
                    if not self._stop.is_set():
                        failures = self._state['consecutive_errors'] + 1
                        exhausted = failures >= self.max_consecutive_errors
                        self._publish(status='ERROR', last_error=str(error)[:1500],
                                      failed_captures=self._state['failed_captures'] + 1,
                                      consecutive_errors=failures, retry_exhausted=exhausted,
                                      last_failure_utc=utc(),
                                      retry_after_s=None if exhausted else min(30, max(5, self.interval_s) * 2 ** min(failures - 1, 3)))
                        if self.on_error:
                            self.on_error(str(error))
                finally:
                    if process_lock is not None:
                        process_lock.close()
                    self.radio_lock.release()
                if self._state['retry_exhausted']:
                    break
                # Do not hammer a disconnected USB device at the faster healthy
                # observation cadence. The wait remains interruptible by stop.
                self._stop.wait(self._state['retry_after_s'] if self._state['status'] == 'ERROR'
                                else self.interval_s)
        finally:
            self._publish(status='ERROR' if self._state['retry_exhausted'] and not self._stop.is_set()
                          else 'STOPPED', running=False, acquisition_lock_busy=False)

    def _capture_process(self):
        folder = self.root / 'data' / 'pluto'
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='snapshot-', dir=folder) as temporary:
            output = Path(temporary)
            command = [sys.executable, str(self.root / 'experiments/gnuradio/pluto_rx_probe.py'),
                       '--samples', str(self.samples), '--output', str(output)]
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + self.timeout_s
            try:
                while True:
                    if self._stop.is_set():
                        raise RuntimeError('Capture annulée')
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Pluto : délai de capture dépassé ; aucune donnée nouvelle validée')
                    try:
                        _, stderr = process.communicate(timeout=.2)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if process.returncode:
                    raise RuntimeError('Pluto indisponible : ' + stderr.strip()[-1000:])
                record = json.loads((output / 'capture.json').read_text())
                samples = np.load(output / 'iq.npy', allow_pickle=False)
                latest = summarize(samples, record)
                if record.get('settings_preserved') is True:
                    latest.update(mode='REAL', operation='CAPTURE', status='COMPLETE',
                                  backend='GNU_RADIO_IIO', receive_only=True,
                                  rx_started_utc=record.get('rx_started_utc'), rx_ended_utc=record.get('rx_ended_utc'))
                ident = 'capture-' + uuid.uuid4().hex
                destination = folder / ident
                latest['capture_id'] = ident
                latest['capture_path'] = f'data/pluto/{ident}/capture.json'
                latest['iq_path'] = f'data/pluto/{ident}/iq.npy'
                with (output / 'iq.npy').open('rb') as raw:
                    latest['iq_sha256'] = hashlib.file_digest(raw, 'sha256').hexdigest()
                record['iq_sha256'] = latest['iq_sha256']
                (output / 'capture.json').write_text(json.dumps(record, ensure_ascii=False, allow_nan=False))
                (output / 'analysis.json').write_text(json.dumps(latest, ensure_ascii=False, allow_nan=False))
                (output / '.doram-owned.json').write_text('{"kind":"PLUTO_LIVE_SNAPSHOT"}')
                # Publish a complete immutable generation; the API never points
                # to a mutable raw/metadata pair from different captures.
                output.rename(destination)
                owned = []
                for path in folder.glob('capture-*'):
                    if path.is_symlink() or not path.is_dir():
                        continue
                    try:
                        marker = json.loads((path / '.doram-owned.json').read_text())
                        if marker == {'kind': 'PLUTO_LIVE_SNAPSHOT'}:
                            owned.append(path)
                    except (OSError, ValueError):
                        continue
                for old in sorted(owned, key=lambda path: path.stat().st_mtime, reverse=True)[3:]:
                    shutil.rmtree(old)
                return latest
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=3)
