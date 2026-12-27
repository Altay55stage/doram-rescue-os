"""Serialized UHD worker for explicitly requested Rescue OS operations."""
from __future__ import annotations

from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

from b200mini_backend import ADAPTIVE_OBSERVATION_BATCH, OBSERVATION_BATCH, RxConfig, SERIAL, USB2_RATE_LIMIT
from runtime import utc, write_json


def classify_usb(devices):
    """Match the target serial, or a single uninitialized Ettus B200mini."""
    if SERIAL == 'DORAM_UNCONFIGURED':
        return {'status': 'ABSENT'}
    startup = []
    for vendor, product, serial, name, instance in devices:
        if serial == SERIAL and (vendor, product) == (0x2500, 0x0021):
            return {'status': 'PRESENT', 'instance': instance}
        if (vendor, product) == (0x2500, 0x0021) and name.strip() == 'WestBridge':
            startup.append(instance)
    if len(startup) == 1:
        return {'status': 'BOOTSTRAP', 'instance': startup[0]}
    return {'status': 'ABSENT'}


def mac_usb_devices(nodes):
    for node in nodes:
        yield (node.get('idVendor'), node.get('idProduct'), node.get('USB Serial Number'),
               node.get('USB Product Name') or '', str(node.get('sessionID') or node.get('IORegistryEntryID') or ''))
        yield from mac_usb_devices(node.get('IORegistryEntryChildren', ()))


def b200mini_usb_identity():
    """Read the bus without opening UHD or starting reception."""
    try:
        if sys.platform == 'darwin':
            output = subprocess.check_output(['/usr/sbin/ioreg', '-a', '-p', 'IOUSB', '-l', '-w0'],
                                             timeout=.8)
            nodes = plistlib.loads(output)
            usb = classify_usb(mac_usb_devices([nodes] if isinstance(nodes, dict) else nodes))
        elif sys.platform.startswith('linux') and Path('/sys/bus/usb/devices').is_dir():
            devices = []
            for vendor_file in Path('/sys/bus/usb/devices').glob('*/idVendor'):
                folder = vendor_file.parent
                try:
                    def field(name):
                        path = folder / name
                        return path.read_text().strip() if path.exists() else ''
                    devices.append((int(field('idVendor'), 16), int(field('idProduct'), 16),
                                    field('serial'), field('product'), (field('busnum'), field('devnum'))))
                except (OSError, ValueError):
                    continue
            usb = classify_usb(devices)
        else:
            raise OSError('Inventaire USB indisponible')
    except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
        usb = {'status': 'UNKNOWN'}
    return usb


class ControlledB200mini:
    def __init__(self, root, radio_lock):
        self.root = Path(root)
        self.base = self.root / 'data/b200mini'
        self.radio_lock = radio_lock
        self.guard = threading.RLock()
        self.cancel = threading.Event()
        self.connection_epoch = uuid.uuid4().hex
        self.thread = None
        self.operation = None
        self.verified = False
        self.verified_instance = None
        self.initialized = False
        self.latest = None
        self.usb = {}
        self.usb_checked = float('-inf')
        folders = sorted(self.base.glob('controlled-*'), key=lambda path: path.stat().st_mtime, reverse=True)
        for folder in folders:
            record = self._read(folder / 'capture.json')
            if self.operation is None and record:
                self.operation = self._decorate(folder, record)
            if self.latest is None:
                self.latest = self._analysis(folder, record)
            if self.operation and self.latest:
                break

    @staticmethod
    def _read(path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def _decorate(self, folder, receipt):
        prefix = str(folder.relative_to(self.root))
        journal = f'data/b200mini/{receipt["batch_id"]}' if receipt.get('batch_id') else prefix
        uhd_log = self.root / journal / 'uhd.csv'
        return {**receipt, 'receipt_path': prefix + '/capture.json', 'journal_path': journal + '/process.log',
                'uhd_log_path': journal + '/uhd.csv' if uhd_log.is_file() else None}

    def _analysis(self, folder, receipt):
        if not receipt or receipt.get('status') != 'COMPLETE' or receipt.get('operation') != 'CAPTURE':
            return None
        data = self._read(folder / 'analysis.json')
        if not data or data.get('mode') != 'REAL' or data.get('serial') != SERIAL:
            return None
        retained = receipt.get('iq_retained', True)
        if retained:
            if (data.get('iq_sha256') != receipt.get('iq_sha256') or not (folder / 'iq.npy').is_file()
                    or ('iq_retained' in receipt and not receipt.get('iq_sha256'))):
                return None
        else:
            digest = receipt.get('iq_samples_sha256')
            derived = data.get('acquisition_analysis') or {}
            if (not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)
                    or data.get('iq_retained') is not False
                    or data.get('iq_samples_sha256') != digest
                    or derived.get('input_iq_samples_sha256') != digest
                    or derived.get('iq_retained') is not False
                    or receipt.get('iq_sha256') or data.get('iq_sha256')
                    or receipt.get('iq_file_bytes') != 0 or (folder / 'iq.npy').exists()):
                return None
        prefix = str(folder.relative_to(self.root))
        return {**data, **receipt, 'capture_path': prefix + '/capture.json', 'analysis_path': prefix + '/analysis.json',
                'iq_path': prefix + '/iq.npy' if retained else None}

    def _usb_inventory(self, *, refresh=False):
        if not refresh and time.monotonic() - self.usb_checked < 2:
            return self.usb
        self.usb = {**b200mini_usb_identity(), 'checked_utc': utc()}
        self.usb_checked = time.monotonic()
        return self.usb

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def snapshot(self):
        with self.guard:
            usb = self._usb_inventory()
            present = usb['status']
            if present != 'PRESENT' or usb.get('instance') != self.verified_instance:
                self.verified = False
                self.initialized = False
            if present == 'ABSENT':
                status = 'DISCONNECTED'
            elif present == 'BOOTSTRAP':
                status = 'BOOTSTRAP'
            elif self.operation and self.operation.get('status') == 'FAILED':
                status = 'ERROR'
            else:
                status = 'CONNECTED' if self.verified else 'UNKNOWN'
            connected = self.verified and present != 'ABSENT'
            return {'usb': usb, 'status': status, 'connected': connected, 'running': self.running,
                    'capture_ready': connected and not self.running, 'last_operation': self.operation,
                    'latest': self.latest, 'connection_id': (
                        f'{self.connection_epoch}:{self.verified_instance}' if connected else None)}

    def start(self, action, payload=None, *, on_window=None, adaptive=False, disabled_profiles=(),
              retain_baseline_every=1, batch_number=0):
        queued = time.monotonic()
        config = RxConfig(gain_db=25)
        if action == 'capture':
            requested = payload or {}
            keys = ('frequency_hz', 'sample_rate_sps', 'gain_db')
            if set(requested) != set(keys) or any(type(requested[key]) not in (int, float) for key in keys):
                raise ValueError('Fréquence, débit et gain numériques requis')
            config = replace(config, center_hz=float(requested['frequency_hz']),
                             sample_rate=float(requested['sample_rate_sps']), gain_db=float(requested['gain_db']))
            config.validate()
            if config.sample_rate > USB2_RATE_LIMIT:
                raise ValueError('Débit limité à 1 Méch/s pour le profil USB 2.0')
        elif action == 'observe':
            limit = ADAPTIVE_OBSERVATION_BATCH if adaptive else OBSERVATION_BATCH
            if type(payload) is not int or not 1 <= payload <= limit or not callable(on_window):
                raise ValueError('Observation UHD sans limite ou gestionnaire de fenêtre')
            config = replace(config, count=262_144)
        elif action != 'diagnose' or payload:
            raise ValueError('Action UHD inconnue ou paramètres de diagnostic inattendus')
        with self.guard:
            if self.running:
                raise BlockingIOError('Une opération B200mini est déjà en cours')
            if action in ('capture', 'observe') and not self.snapshot()['capture_ready']:
                raise BlockingIOError('Vérifier la connexion UHD avant la capture')
            if not self.radio_lock.acquire(blocking=False):
                raise BlockingIOError('Une opération utilise déjà un récepteur')
            handle = None
            try:
                self.base.mkdir(parents=True, exist_ok=True)
                handle = (self.base / 'acquisition.lock').open('a+b')
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                folder = self.base / (('batch-' if action == 'observe' else 'controlled-') + uuid.uuid4().hex)
                folder.mkdir()
                self.cancel.clear()
                bootstrap = action == 'diagnose' and self._usb_inventory()['status'] == 'BOOTSTRAP'
                # Cold USB 2.0 startup can spend >12 s loading the FPGA before RX exists.
                deadline_s = 45 if action in ('capture', 'observe') and not self.initialized else 12
                worker_args = (folder, action, config, handle, bootstrap, deadline_s)
                if action == 'observe':
                    deadline_s += payload
                    worker_args = (folder, action, config, handle, bootstrap, deadline_s, payload,
                                   on_window, queued, self.verified_instance, adaptive, tuple(disabled_profiles),
                                   retain_baseline_every, batch_number)
                self.thread = threading.Thread(target=self._work,
                                               args=worker_args,
                                               name='doram-b200mini-rx', daemon=True)
                self.thread.start()
            except BaseException:
                if handle is not None:
                    handle.close()
                self.radio_lock.release()
                raise
            return self.snapshot()

    def stop(self, wait=False):
        with self.guard:
            thread = self.thread
            if self.running:
                self.cancel.set()
        if wait and thread:
            thread.join(timeout=15)

    def _work(self, folder, action, config, handle, bootstrap=False, deadline_s=12,
              windows=0, on_window=None, queued=None, instance=None, adaptive=False, disabled_profiles=(),
              retain_baseline_every=1, batch_number=0):
        command = [sys.executable, str(self.root / 'b200mini_backend.py'), '--operation', action,
                   '--output', str(folder), '--freq-mhz', str(config.center_hz / 1e6),
                   '--rate', str(config.sample_rate), '--gain', str(config.gain_db)]
        if bootstrap:
            command.append('--usb-bootstrap')
        if windows:
            command.extend(('--windows', str(windows), '--samples', str(config.count)))
            if adaptive:
                command.append('--adaptive')
                if retain_baseline_every != 1:
                    command.extend(('--retain-baseline-every', str(retain_baseline_every), '--batch-number', str(batch_number)))
                for profile in disabled_profiles:
                    command.extend(('--disable-profile', profile))
        receipt = None
        index = 0

        def publish_windows():
            nonlocal index
            while index < windows and not self.cancel.is_set():
                path = self.base / f'controlled-{folder.name.removeprefix("batch-")}-{index:02d}'
                record = self._read(path / 'capture.json')
                if record is None:
                    return
                result = self._analysis(path, record)
                if result is None:
                    raise RuntimeError('Fenêtre UHD incomplète')
                result['connection_id'] = f'{self.connection_epoch}:{instance}'
                on_window(result)
                with self.guard:
                    self.latest = result
                index += 1

        try:
            with (folder / 'process.log').open('w') as log:
                env = {**os.environ, 'UHD_LOG_FILE': str(folder / 'uhd.csv'), 'UHD_LOG_FILE_LEVEL': 'info'}
                with subprocess.Popen(command, stdout=log, stderr=log, env=env,
                                      pass_fds=(handle.fileno(),)) as process:
                    deadline = time.monotonic() + deadline_s
                    # UHD can reinitialize the B200mini even with unchanged USB identity.
                    # Bound that phase independently of the remaining capture budget.
                    awaiting_first_window = bool(windows and adaptive)
                    if awaiting_first_window:
                        deadline = time.monotonic() + 90
                    next_usb_check = time.monotonic()
                    try:
                        while process.poll() is None:
                            if self.cancel.is_set() or time.monotonic() >= deadline:
                                raise RuntimeError('Opération UHD annulée' if self.cancel.is_set() else 'Délai UHD dépassé')
                            if windows and time.monotonic() >= next_usb_check:
                                with self.guard:
                                    usb = self._usb_inventory(refresh=True)
                                if usb['status'] in ('ABSENT', 'BOOTSTRAP') or (
                                        usb['status'] == 'PRESENT' and usb.get('instance') != instance):
                                    raise RuntimeError('Connexion USB du B200mini interrompue')
                                next_usb_check = time.monotonic() + 1
                            publish_windows()
                            if awaiting_first_window and index:
                                deadline = time.monotonic() + deadline_s
                                awaiting_first_window = False
                            self.cancel.wait(.025 if windows else .05)
                    finally:
                        if process.poll() is None:
                            try:
                                process.send_signal(signal.SIGINT)
                            except ProcessLookupError:
                                pass
                            try:
                                process.wait(timeout=2)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait()
            publish_windows()
            receipt = self._read(folder / 'capture.json')
            if receipt is None or (process.returncode != 0 and receipt.get('status') == 'COMPLETE'):
                raise RuntimeError(f'Le processus UHD a quitté sans résultat valide (code {process.returncode})')
            if self.cancel.is_set():
                raise RuntimeError('Opération UHD annulée')
        except Exception as error:
            receipt = {**(receipt or {}), 'mode': 'REAL', 'operation': action.upper(), 'serial': SERIAL,
                'status': 'CANCELLED' if self.cancel.is_set() else 'FAILED',
                       'error': str(error), 'ended_utc': utc()}
            write_json(folder / 'capture.json', receipt)
        finally:
            try:
                with self.guard:
                    usb = self._usb_inventory(refresh=True)
                    if receipt:
                        receipt['usb_after'] = usb
                        if queued is not None:
                            receipt['service_elapsed_s'] = time.monotonic() - queued
                            receipt['published_windows'] = index
                        if (receipt['status'] == 'CANCELLED' and usb['status'] == 'PRESENT'
                                and usb.get('instance') == self.verified_instance):
                            self.operation = self._decorate(folder, receipt)
                            write_json(folder / 'capture.json', receipt)
                            return
                        if usb['status'] != 'PRESENT' and receipt['status'] == 'COMPLETE':
                            receipt.update(status='FAILED', error='Numéro de série du B200mini non confirmé après l’opération')
                        self.verified = receipt['status'] == 'COMPLETE'
                        instance = usb.get('instance')
                        if instance != self.verified_instance:
                            self.initialized = False
                        if action in ('capture', 'observe') and self.verified:
                            self.initialized = True
                        self.verified_instance = instance if self.verified else None
                        self.operation = self._decorate(folder, receipt)
                        write_json(folder / 'capture.json', receipt)
                        result = self._analysis(folder, receipt)
                        if result is not None:
                            self.latest = {**result, 'connection_id': f'{self.connection_epoch}:{instance}'}
            finally:
                handle.close()
                self.radio_lock.release()
