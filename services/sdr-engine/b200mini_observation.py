"""Opt-in sequential RX2 windows. The UHD worker retains hardware ownership."""

import json
import os
import shutil
from datetime import datetime
import threading
import time

from b200mini_backend import (
    ADAPTIVE_OBSERVATION_BATCH, BASELINE_IQ_EVERY_ENV, OBSERVATION_BATCH,
    OBSERVATION_CHANNELS as CHANNELS, baseline_iq_every,
)
from runtime import utc, write_json

MINIMUM_FREE_BYTES = 3 * 1024**3
ARCHIVE_LIMIT = 14_000
ARCHIVE_LIMIT_ENV = 'DORAM_B200MINI_ARCHIVE_LIMIT'
MAX_ARCHIVE_LIMIT = 50_000



class B200miniObservation:
    def __init__(self, root, controller, on_capture, *, archive_limit=None, usb_poll_s=1):
        self.base = root / 'data/b200mini'
        self.preference = self.base / 'observation-settings.json'
        try:
            self.enabled = json.loads(self.preference.read_text()).get('enabled') is True
        except (OSError, ValueError, AttributeError):
            self.enabled = False
        self.controller_factory = controller
        self.on_capture = on_capture
        self.usb_poll_s = usb_poll_s
        if archive_limit is None:
            try:
                archive_limit = int(os.environ.get(ARCHIVE_LIMIT_ENV, ARCHIVE_LIMIT))
            except ValueError as exc:
                raise ValueError(f'{ARCHIVE_LIMIT_ENV} doit être un entier.') from exc
            if not 1 <= archive_limit <= MAX_ARCHIVE_LIMIT:
                raise ValueError(f'{ARCHIVE_LIMIT_ENV} doit être compris entre 1 et {MAX_ARCHIVE_LIMIT}.')
        self.archive_limit = archive_limit
        self.guard = threading.RLock()
        self.cancel = threading.Event()
        self.thread = None
        self.owns_worker = False
        self.started_monotonic = None
        self.session = self._initial_state()

    def _initial_state(self):
        return {'status': 'PAUSED' if self.enabled else 'DISABLED', 'error': None,
                'window_count': 0, 'latest_window': None, 'analysis': None,
                'duty_cycle': None, 'session_started_utc': None,
                'sampled_duration_s': 0, 'channel_windows': {}, 'channel_sampled_s': {},
                'rate_windows_s': None, 'channel_coverage': {}, 'elapsed_s': None, 'latest_batch': None,
                'adaptive': False, 'profile_windows': {}, 'profile_errors': [], 'discontinuities': 0,
                'clipped_windows': 0, 'profile_changes_s': 0.0, 'sampled_by_profile_s': {},
                'fast_bursts_discarded': 0, 'fast_recoveries': 0,
                'retain_baseline_every': 1, 'raw_iq_windows': 0, 'metadata_only_windows': 0,
                'raw_iq_file_bytes': 0}

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def snapshot(self):
        with self.guard:
            state = self.session.copy()
            if self.running and self.started_monotonic is not None and state['window_count']:
                elapsed = time.monotonic() - self.started_monotonic
                state.update(elapsed_s=elapsed, rate_windows_s=state['window_count'] / elapsed,
                             duty_cycle=min(1., state['sampled_duration_s'] / elapsed),
                             channel_coverage={ch: min(1., seconds / elapsed)
                                               for ch, seconds in state['channel_sampled_s'].items()})
            return {**state, 'enabled': self.enabled, 'running': self.running,
                    'channels': [{'channel': index, 'frequency_hz': hz} for index, hz in CHANNELS],
                    'batch_window_limit': ADAPTIVE_OBSERVATION_BATCH if state['adaptive'] else OBSERVATION_BATCH,
                    'archive_limit': self.archive_limit,
                    'minimum_free_bytes': MINIMUM_FREE_BYTES, 'mode': 'REAL', 'sampling': 'PERSISTENT_UHD_SEQUENTIAL_WINDOWS', 'continuous': False}

    def set_enabled(self, enabled):
        with self.guard:
            self.base.mkdir(parents=True, exist_ok=True)
            write_json(self.preference, {'enabled': enabled})
            self.enabled = enabled
        if enabled:
            self.start()
        else:
            self.stop(wait=True)

    def start(self, *, adaptive=False):
        with self.guard:
            if (not self.enabled and not adaptive) or self.running:
                return
            self.cancel.clear()
            self.session = self._initial_state()
            self.started_monotonic = time.monotonic()
            interval = baseline_iq_every(os.environ.get(BASELINE_IQ_EVERY_ENV, '1')) if adaptive else 1
            self.session.update(status='DIAGNOSING', session_started_utc=utc(), adaptive=adaptive,
                                retain_baseline_every=interval)
            self.thread = threading.Thread(target=self._run, name='doram-b200mini-observation', daemon=True)
            self.thread.start()

    def stop(self, wait=False):
        with self.guard:
            self.cancel.set()
            thread = self.thread
            if self.owns_worker:
                self.controller_factory().stop()
            self.session['status'] = 'PAUSED' if self.enabled else 'DISABLED'
        if wait and thread:
            thread.join(timeout=17)

    def _operate(self, controller, action, settings=None, *, on_window=None, disabled_profiles=(), batch_number=0):
        with self.guard:
            if self.cancel.is_set():
                return None
            previous = (controller.snapshot().get('last_operation') or {}).get('receipt_path')
            if on_window is None:
                controller.start(action, settings)
            elif self.session['adaptive']:
                interval = self.session['retain_baseline_every']
                retention = {} if interval == 1 else {'retain_baseline_every': interval, 'batch_number': batch_number}
                controller.start(action, settings, on_window=on_window, adaptive=True,
                                 disabled_profiles=disabled_profiles, **retention)
            else:
                controller.start(action, settings, on_window=on_window)
            self.owns_worker = True
        try:
            while controller.running:
                if self.cancel.wait(.05):
                    controller.stop(wait=True)
                    break
            if self.cancel.is_set():
                return None
            state = controller.snapshot()
            receipt = state.get('last_operation') or {}
            if (not state.get('connected') or receipt.get('status') != 'COMPLETE'
                    or receipt.get('operation') != action.upper() or receipt.get('receipt_path') == previous):
                raise RuntimeError(receipt.get('error') or 'Opération UHD non confirmée')
            return state
        finally:
            with self.guard:
                self.owns_worker = False

    @staticmethod
    def _usb(controller):
        usb = controller.snapshot().get('usb', {})
        return usb.get('status', 'UNKNOWN'), usb.get('instance')

    def _status(self, status, error=None):
        with self.guard:
            if not self.cancel.is_set():
                self.session.update(status=status, error=error)

    def _run(self):
        started = self.started_monotonic
        try:
            controller = self.controller_factory()
            while not self.cancel.is_set():
                attached = self._usb(controller)
                if attached[0] not in ('PRESENT', 'BOOTSTRAP'):
                    message = ('Inventaire USB indisponible' if attached[0] == 'UNKNOWN'
                               else 'B200mini absent du bus USB')
                    self._status('WAITING_FOR_USB', message)
                    self.cancel.wait(self.usb_poll_s)
                    continue
                try:
                    self._status('DIAGNOSING')
                    state = self._operate(controller, 'diagnose')
                    if state is None:
                        return
                except (OSError, RuntimeError):
                    if self._usb(controller) != attached:
                        continue
                    raise
                attached = self._usb(controller)
                self._status('MONITORING')
                self._capture_windows(controller, attached, started)
        except Exception as error:
            self._status('ERROR', str(error))

    def _capture_windows(self, controller, attached, started):
        previous = self.session['latest_window']
        batch_number = 0
        retry_after = {}
        consecutive_failures = {}
        healthy_profiles = set()
        failed_profiles = set()

        def register(proof):
            nonlocal previous
            retained = proof.get('iq_retained', True)
            digest = proof.get('iq_sha256' if retained else 'iq_samples_sha256')
            if not digest:
                raise RuntimeError('Preuve I/Q absente')
            duration = proof['nominal_duration_s']
            channel = proof['channel']
            timestamp = datetime.fromisoformat(proof['captured_utc']).timestamp()
            hardware_time = proof.get('device_first_sample_s')
            spacing = gap = None
            basis = None
            if previous:
                spacing = timestamp - previous['captured_timestamp']
                basis = 'HOST_TIMESTAMPS_NOMINAL'
                if (proof['batch_id'] == previous['batch_id'] and hardware_time is not None
                        and previous['device_first_sample_s'] is not None):
                    spacing = hardware_time - previous['device_first_sample_s']
                    basis = 'UHD_FIRST_SAMPLE_TIMESTAMPS'
                gap = max(0, spacing - previous['nominal_duration_s'])
            window = {'channel': channel, 'frequency_hz': proof['settings']['frequency_hz'],
                      'captured_utc': proof['captured_utc'], 'captured_timestamp': timestamp,
                      'device_first_sample_s': hardware_time, 'batch_id': proof['batch_id'],
                      'nominal_duration_s': duration, 'window_spacing_s': spacing, 'gap_s': gap,
                      'gap_basis': basis, 'iq_sha256': proof.get('iq_sha256'), 'capture_path': proof['capture_path'],
                      'iq_retained': retained, 'iq_samples_sha256': proof.get('iq_samples_sha256'),
                      'timings_s': proof['timings_s'], 'mode': 'REAL',
                      'discarded_fast_burst': proof.get('discarded_fast_burst')}
            handoff = time.monotonic()
            host_delay = datetime.fromisoformat(utc()).timestamp() - datetime.fromisoformat(
                proof['ended_utc']).timestamp()
            analysis = self.on_capture(proof)
            window['timings_s'] = {**window['timings_s'], 'handoff_estimate_s': max(0, host_delay),
                                   'api_ingest_s': time.monotonic() - handoff}
            write_json((self.base.parent.parent / proof['capture_path']).with_name('observation.json'),
                       {**window, 'analysis': analysis})
            with self.guard:
                total = self.session['sampled_duration_s'] + duration
                elapsed = time.monotonic() - started
                counts = self.session['channel_windows']
                by_channel = dict(self.session['channel_sampled_s'])
                key = str(channel)
                by_channel[key] = by_channel.get(key, 0) + duration
                count = self.session['window_count'] + 1
                profile = proof['settings'].get('profile', 'BASELINE')
                healthy_profiles.add(profile)
                profile_counts = dict(self.session['profile_windows'])
                profile_counts[profile] = profile_counts.get(profile, 0) + 1
                profile_seconds = dict(self.session['sampled_by_profile_s'])
                profile_seconds[profile] = profile_seconds.get(profile, 0) + duration
                errors = self.session['profile_errors']
                if proof.get('fallback'):
                    failure = dict(proof['fallback'])
                    name = failure['profile']
                    prior = consecutive_failures.get(name, 0)
                    consecutive_failures[name] = prior + 1
                    failed_profiles.add(name)
                    retry_after[name] = batch_number + 2 ** min(prior + 1, 3)
                    failure['retry_after_batch'] = retry_after[name]
                    errors = [*errors, failure]
                self.session.update(latest_window=window, analysis=analysis, sampled_duration_s=total,
                                    raw_iq_windows=self.session['raw_iq_windows'] + int(retained),
                                    metadata_only_windows=self.session['metadata_only_windows'] + int(not retained),
                                    raw_iq_file_bytes=self.session['raw_iq_file_bytes'] + proof.get('iq_file_bytes', 0),
                                    window_count=count, channel_windows={**counts, key: counts.get(key, 0) + 1},
                                    profile_windows=profile_counts, sampled_by_profile_s=profile_seconds,
                                    profile_errors=errors,
                                    discontinuities=self.session['discontinuities'] + int(bool(gap and gap > .001)),
                                    clipped_windows=self.session['clipped_windows'] + int(
                                        (proof.get('quality') or {}).get('clipping_detected') is True),
                                    fast_bursts_discarded=self.session['fast_bursts_discarded'] + int(
                                        bool(proof.get('discarded_fast_burst'))),
                                    fast_recoveries=self.session['fast_recoveries'] + int(
                                        bool(proof.get('discarded_fast_burst')) and profile != 'BASELINE'),
                                    profile_changes_s=self.session['profile_changes_s'] + proof['timings_s'].get('profile_change_s', 0),
                                    duty_cycle=min(1, total / elapsed), elapsed_s=elapsed,
                                    rate_windows_s=count / elapsed, channel_sampled_s=by_channel,
                                    channel_coverage={ch: min(1, seconds / elapsed) for ch, seconds in by_channel.items()})
            previous = window

        while not self.cancel.is_set() and self._usb(controller) == attached:
            remaining = self.archive_limit - sum(1 for _ in self.base.glob('controlled-*'))
            if remaining <= 0:
                raise RuntimeError(f'Limite de {self.archive_limit:,} dossiers atteinte. '
                                   f'Vérifier le quota {ARCHIVE_LIMIT_ENV} avant de reprendre.')
            self.base.mkdir(parents=True, exist_ok=True)
            limit = ADAPTIVE_OBSERVATION_BATCH if self.session['adaptive'] else OBSERVATION_BATCH
            window_count = min(limit, remaining)
            # The current 262144 complex64 samples occupy 2 MiB per window.
            # Reserve another 2 MiB per window for the derived artifacts.
            if shutil.disk_usage(self.base).free < MINIMUM_FREE_BYTES + window_count * 4 * 1024**2:
                raise RuntimeError('Espace libre insuffisant pour le prochain lot UHD.')
            try:
                healthy_profiles.clear()
                failed_profiles.clear()
                disabled = {name for name, next_batch in retry_after.items() if batch_number < next_batch}
                state = self._operate(controller, 'observe', window_count, on_window=register,
                                      disabled_profiles=disabled, batch_number=batch_number)
            except (OSError, RuntimeError):
                if self._usb(controller) != attached:
                    return
                raise
            if state is None:
                return
            with self.guard:
                self.session['latest_batch'] = state['last_operation']
            for name in healthy_profiles - failed_profiles:
                consecutive_failures.pop(name, None)
                retry_after.pop(name, None)
            batch_number += 1
