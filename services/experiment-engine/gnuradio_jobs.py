"""Bounded GNU Radio jobs exposed by the laboratory, without RF setters.

Preparation only compiles/imports. A physical run uses the existing preserved-
profile validator in its own process group; native IIO cannot block the API.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import quote
import uuid


def _utc():
    return datetime.now(timezone.utc).isoformat()


class GNUradioJobs:
    def __init__(self, root, observer, python_executable=None, *, timeout_s=55):
        if not 0 < timeout_s <= 60:
            raise ValueError('GNU Radio timeout must be at most 60 seconds')
        self.root = Path(root).resolve()
        self.base = self.root / 'data/gnuradio_jobs'
        self.base.mkdir(parents=True, exist_ok=True)
        self.observer = observer
        self.python = str(python_executable or sys.executable)
        self.timeout_s = timeout_s
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.thread = None
        self.process = None
        self.record = {'status': 'IDLE', 'rf_policy': 'PRESERVE_RF_NO_SETTERS'}
        records = sorted(self.base.glob('job_*/job.json'), key=lambda p:p.stat().st_mtime, reverse=True)
        if records:
            try:
                self.record = json.loads(records[0].read_text())
                if self.record['status'] in ('PREPARING', 'RUNNING'):
                    self.record.update(status='FAILED', error='Serveur redémarré pendant le travail ; résultat non confirmé.', ended_utc=_utc())
                    self._save()
            except (OSError, ValueError, KeyError):
                self.record = {'status': 'IDLE', 'rf_policy': 'PRESERVE_RF_NO_SETTERS'}

    def _save(self):
        folder = self.base / self.record['id']
        path = folder / 'job.json'
        temporary = folder / 'job.json.tmp'
        temporary.write_text(json.dumps(self.record, indent=2, ensure_ascii=False, allow_nan=False))
        temporary.replace(path)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.record)

    def action(self, action):
        if action not in ('prepare', 'run', 'cancel'):
            raise ValueError('Action GNU Radio : prepare, run ou cancel')
        with self.lock:
            if action == 'cancel':
                if self.thread is None or not self.thread.is_alive():
                    return self.snapshot()
                self.cancelled.set()
                self.record['cancellation_requested'] = True
                self._save()
                return self.snapshot()
            if self.thread is not None and self.thread.is_alive():
                raise BlockingIOError('Un travail GNU Radio est déjà en cours')
            ident = 'job_' + uuid.uuid4().hex
            folder = self.base / ident
            folder.mkdir(exist_ok=False)
            relative = str(folder.relative_to(self.root))
            self.record = {'id': ident, 'action': action,
                'mode': 'OFFLINE_PREPARATION' if action == 'prepare' else 'REAL',
                'status': 'PREPARING' if action == 'prepare' else 'RUNNING',
                'created_utc': _utc(), 'rf_policy': 'PRESERVE_RF_NO_SETTERS',
                'observer_resumed': False, 'retries': 0,
                'log_url': '/api/download?path=' + quote(relative + '/job.log'),
                'receipt_url': '/api/download?path=' + quote(relative + '/job.json'),
                'limitations': ['Préparation hors matériel ≠ preuve RF.',
                    'Une réception ne démontre ni présence humaine ni absence de pertes RF.',
                    'Affichage Qt sauvegardé : validation visuelle indépendante nécessaire.']}
            (folder/'job.log').touch()
            self.cancelled.clear()
            self._save()
            self.thread = threading.Thread(target=self._work, args=(action, folder),
                                           name='doram-gnuradio-job', daemon=True)
            self.thread.start()
            return self.snapshot()

    def _command(self, action, folder):
        if action == 'run':
            return [self.python, str(self.root/'experiments/gnuradio/validate_recording.py'),
                    '--output', str(folder/'capture')]
        # Compiling does not execute the generated module or construct a source.
        # Importing runtime packages proves availability only, never reception.
        code = """import json,pathlib,subprocess,sys
from gnuradio import gr,iio,qtgui
from PyQt5 import Qt
folder=pathlib.Path(sys.argv[1])
source=pathlib.Path(sys.argv[2])
compiled=subprocess.run([str(pathlib.Path(sys.prefix)/'bin/grcc'),'-o',str(folder),str(source)],check=True)
result={'mode':'OFFLINE_PREPARATION','status':'READY','gnuradio_version':gr.version(),'source':str(source),'hardware_opened':False,'generated_module_executed':False,'warning':'Generated original contains configuring setters; do not execute directly. Browser run uses preserved-profile validator.'}
(folder/'preparation.json').write_text(json.dumps(result,indent=2))
"""
        return [self.python, '-c', code, str(folder), str(self.root/'experiments/gnuradio/pluto_rx_recording.grc')]

    @staticmethod
    def _terminate(process):
        # A child can outlive an exited group leader. Always address the owned
        # process group, including when Popen.poll() already reports an exit.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)

    def _work(self, action, folder):
        started = time.monotonic()
        process = None
        try:
            if action == 'run':
                self.observer.stop(wait=False)
                # Stop is deliberately outside API handling and bounded by the
                # same deadline as the child, before the validator takes flock.
                while self.observer.snapshot().get('running') is not False:
                    self._check_wait(started)
                    time.sleep(.1)
            self._check_wait(started)
            command = self._command(action, folder)
            with self.lock:
                self.record['command'] = command
                self._save()
            with (folder/'job.log').open('w') as log:
                process = subprocess.Popen(command, cwd=self.root, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=True)
                with self.lock:
                    self.process = process
                while process.poll() is None:
                    self._check_wait(started)
                    time.sleep(.05)
            self._check_wait(started)
            with self.lock:
                self.record['exit_code'] = process.returncode
            if process.returncode != 0:
                raise RuntimeError('GNU Radio a échoué ; consulter le journal et les paramètres relus.')
            receipt = folder/('preparation.json' if action == 'prepare' else 'capture/validation.json')
            evidence = json.loads(receipt.read_text())
            if action == 'run' and (evidence.get('status') != 'RECORDED' or evidence.get('settings_preserved') is not True
                                    or evidence.get('rf_policy') != 'PRESERVE_RF_NO_SETTERS'):
                raise RuntimeError('Réception ou conservation du profil non confirmée.')
            if action == 'prepare' and (evidence.get('status') != 'READY' or evidence.get('hardware_opened') is not False):
                raise RuntimeError('Préparation GNU Radio non confirmée.')
            with self.lock:
                self.record.update(status='READY' if action == 'prepare' else 'COMPLETED',
                    validation_path=str(receipt.relative_to(self.root)), evidence=evidence)
        except InterruptedError:
            with self.lock:
                self.record.update(status='CANCELLED', error='Travail annulé ; aucune réussite RF revendiquée.')
        except Exception as error:
            with self.lock:
                self.record.update(status='FAILED', error=str(error))
        finally:
            if process is not None:
                try:
                    self._terminate(process)
                except Exception as error:
                    with self.lock:
                        self.record.update(status='FAILED', cleanup_error=str(error))
            with self.lock:
                self.process = None
                self.record.update(ended_utc=_utc(), wall_time_s=time.monotonic()-started)
                if (folder/'capture/validation.json').is_file():
                    self.record['validation_path'] = str((folder/'capture/validation.json').relative_to(self.root))
                self._save()

    def _check_wait(self, started):
        if self.cancelled.is_set():
            raise InterruptedError('Cancelled')
        if time.monotonic() - started >= self.timeout_s:
            raise TimeoutError('Délai GNU Radio dépassé ; processus et descendants arrêtés, sans nouvelle tentative.')
