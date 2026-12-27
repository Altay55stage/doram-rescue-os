"""One operator-triggered SDR job at a time, persisted separately from live history."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

import numpy as np

from pluto_observer import summarize, utc


class ControlledPluto:
    def __init__(self, root, radio_lock):
        self.root = Path(root)
        self.base = self.root / 'data/pluto'
        self.radio_lock = radio_lock
        self.guard = threading.RLock()
        self.cancel = threading.Event()
        self.thread = None
        self.usb_checked = 0.0
        self.usb = {}
        self.uri = os.environ.get('DORAM_PLUTO_IIO_URI') or 'usb:'
        self.interface = os.environ.get('DORAM_PLUTO_IIO_INTERFACE')

    @staticmethod
    def _read_json(path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def _usb_inventory(self, *, refresh=False):
        if not refresh and time.monotonic() - self.usb_checked < 5:
            return self.usb
        command = ['/usr/sbin/ioreg', '-p', 'IOUSB', '-w0'] if sys.platform == 'darwin' else ['lsusb']
        registry_ids = []
        try:
            output = subprocess.check_output(command, text=True, timeout=1)
            rows = [line for line in output.splitlines() if 'plutosdr' in line.lower() or '0456:b673' in line.lower()]
            registry_ids = [match[1] for line in rows if (match := re.search(r'\bid (0x[0-9a-f]+)', line, re.I))]
            status = 'PRESENT' if rows else 'ABSENT'
        except (OSError, subprocess.SubprocessError):
            status = 'UNKNOWN'
        self.usb = {'status': status, 'checked_utc': utc(), 'registry_ids': registry_ids}
        self.usb_checked = time.monotonic()
        return self.usb

    def snapshot(self):
        with self.guard:
            folders = sorted(self.base.glob('controlled-*'), key=lambda p: p.stat().st_mtime, reverse=True)
            result = None
            if folders:
                folder = folders[0]
                result = self._read_json(folder / 'capture.json')
                try:
                    stages = [json.loads(line) for line in (folder / 'stages.jsonl').read_text().splitlines()]
                except (OSError, ValueError):
                    stages = []
                prefix = str(folder.relative_to(self.root))
                result = {**(result or {}), 'stages': stages,
                          'journal_path': prefix + '/stages.jsonl' if stages else None,
                          'receipt_path': prefix + '/capture.json' if result else None}
            latest = next((analysis for folder in folders
                           if (analysis := self._read_json(folder / 'analysis.json'))), None)
            usb = self._usb_inventory()
            previous_usb = (result or {}).get('usb_after') or {}
            return {'running': self.running, 'usb': usb, 'last_operation': result, 'latest': latest,
                    'configured_uri': self.uri, 'configured_interface': self.interface,
                    'capture_ready': (usb['status'] == 'PRESENT' and result is not None
                                      and result.get('configured_uri', 'usb:') == self.uri
                                      and result.get('status') == 'COMPLETE'
                                      and (not self.uri.startswith('ip:') or result.get('operation') == 'DIAGNOSTIC')
                                      and previous_usb.get('status') == 'PRESENT'
                                      and (not previous_usb.get('registry_ids') or
                                           previous_usb['registry_ids'] == usb['registry_ids'])
                                      and (not self.interface or
                                           (result.get('network_after') or {}).get('interface') == self.interface))}

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def start(self, capture):
        with self.guard:
            if self.running:
                raise BlockingIOError('Une opération Pluto est déjà en cours')
            if capture and not self.snapshot()['capture_ready']:
                raise BlockingIOError('Vérifier la liaison IIO configurée avec le diagnostic avant toute acquisition')
            self.base.mkdir(parents=True, exist_ok=True)
            if not self.radio_lock.acquire(blocking=False):
                raise BlockingIOError('Un autre composant utilise le récepteur')
            handle = None
            try:
                handle = (self.base / 'acquisition.lock').open('a+b')
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                folder = self.base / ('controlled-' + uuid.uuid4().hex)
                folder.mkdir()
                self.cancel.clear()
                self.thread = threading.Thread(target=self._work, args=(folder, capture, handle),
                                               name='doram-pluto-controlled', daemon=True)
                self.thread.start()
            except BaseException:
                if handle is not None:
                    handle.close()
                self.radio_lock.release()
                raise
            return self.snapshot()

    def stop(self, wait=False):
        with self.guard:
            if self.running:
                self.cancel.set()
            thread = self.thread
        if wait and thread:
            thread.join(timeout=10)

    @staticmethod
    def _write(path, value):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2))
        temporary.replace(path)

    def _work(self, folder, capture, handle):
        command = [sys.executable, str(self.root / 'experiments/gnuradio/pluto_controlled_rx.py'),
                   '--output', str(folder), '--uri', self.uri]
        if self.interface:
            command.extend(('--interface', self.interface))
        if capture:
            command.append('--capture')
        receipt = folder / 'capture.json'
        watch_link = capture and self.uri.startswith('ip:')
        usb_before = self.usb
        try:
            with (folder / 'process.log').open('w') as log:
                with subprocess.Popen(command, stdout=log, stderr=log) as process:
                    now = time.monotonic()
                    deadline, next_link_check = now + 10, now + .25
                    while process.poll() is None:
                        reason = 'Opération annulée' if self.cancel.wait(.1) else None
                        now = time.monotonic()
                        if reason is None and now >= deadline:
                            reason = 'Délai IIO dépassé'
                        if reason is None and watch_link and now >= next_link_check:
                            next_link_check = now + .25
                            try:
                                if self.interface:
                                    socket.if_nametoindex(self.interface)
                            except OSError:
                                reason = 'Interface réseau IIO disparue pendant la capture'
                            current_usb = self._usb_inventory(refresh=True)
                            if (current_usb['status'] != 'PRESENT' or
                                    (usb_before.get('registry_ids') and
                                     usb_before['registry_ids'] != current_usb['registry_ids'])):
                                reason = 'Pluto absente ou réénumérée pendant la capture'
                        if reason:
                            try:
                                process.send_signal(signal.SIGINT)
                            except ProcessLookupError:
                                pass
                            try:
                                process.wait(timeout=3)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait()
                            raise RuntimeError(reason)
            record = self._read_json(receipt)
            if record is None:
                raise RuntimeError(f'Aucun reçu IIO, code processus {process.returncode}')
            if process.returncode == 0 and capture and record['status'] == 'COMPLETE':
                iq = folder / 'iq.npy'
                analysis = summarize(np.load(iq, allow_pickle=False), record)
                prefix = str(folder.relative_to(self.root))
                analysis.update(capture_path=prefix + '/capture.json', iq_path=prefix + '/iq.npy',
                                analysis_path=prefix + '/analysis.json', iq_sha256=record['iq_sha256'],
                                transport=record['transport'], uri=record['uri'])
                self._write(folder / 'analysis.json', analysis)
        except Exception as error:
            record = self._read_json(receipt) or {}
            record.update(status='CANCELLED' if self.cancel.is_set() else 'FAILED',
                          operation='CAPTURE' if capture else 'DIAGNOSTIC',
                          configured_uri=self.uri, transport='IP' if self.uri.startswith('ip:') else 'USB',
                          usb_after=self._usb_inventory(refresh=True), error=str(error), ended_utc=utc())
            self._write(receipt, record)
        finally:
            handle.close()
            self.radio_lock.release()
