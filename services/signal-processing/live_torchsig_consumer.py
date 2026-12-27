"""A bounded MPS consumer for verified, recent B200mini receive windows."""

from collections import deque
from datetime import datetime
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import re
import socket
import subprocess
import threading
import time

import numpy as np

from pretrained_rf import MODEL_SHA256, SAMPLES
from rf_mps_model import RATE

FRESH_S = 8
TILE_BYTES = SAMPLES * np.dtype(np.complex64).itemsize


def checked_capture(proof):
    if (not isinstance(proof, dict) or proof.get('mode') != 'REAL' or proof.get('backend') != 'UHD'
            or proof.get('operation') != 'CAPTURE' or proof.get('status') != 'COMPLETE'
            or proof.get('receive_only') is not True):
        return None
    settings = proof.get('settings') or {}
    quality = proof.get('quality') or {}
    center = settings.get('frequency_hz')
    checksum = proof.get('iq_sha256')
    if (settings.get('sample_rate_sps') != RATE or settings.get('antenna_port') != 'RX2'
            or proof.get('sample_count') != SAMPLES or type(center) not in (int, float)
            or not math.isfinite(center) or not 50e6 <= center <= 6e9
            or quality.get('clipping_detected') is not False or quality.get('continuity_verified') is not True
            or type(quality.get('uhd_metadata_errors')) is not int or quality['uhd_metadata_errors'] != 0
            or not isinstance(checksum, str) or re.fullmatch('[a-f0-9]{64}', checksum) is None):
        return None
    try:
        stamp = datetime.fromisoformat(proof['captured_utc'])
        if stamp.tzinfo is None:
            return None
        captured = stamp.timestamp()
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not 0 <= time.time() - captured <= FRESH_S:
        return None
    relative = proof.get('iq_path')
    if not isinstance(relative, str) or re.fullmatch(r'data/b200mini/controlled-[0-9a-f-]+/iq\.npy', relative) is None:
        return None
    return {'path': relative, 'iq_sha256': checksum, 'center_hz': center, 'captured_epoch': captured,
            'captured_utc': proof['captured_utc'], 'connection_id': proof.get('connection_id')}


def read_tile(root, receipt):
    path = root / receipt['path']
    if path.resolve() != path or not path.is_file() or not TILE_BYTES <= path.stat().st_size <= TILE_BYTES + 1024:
        raise ValueError('Live SDR archive path or size invalid')
    with path.open('rb') as stream:
        archive = stream.read(TILE_BYTES + 1025)
    if hashlib.sha256(archive).hexdigest() != receipt['iq_sha256']:
        raise ValueError('Live SDR archive checksum mismatch')
    samples = np.load(BytesIO(archive), allow_pickle=False)
    if not isinstance(samples, np.ndarray) or samples.shape != (SAMPLES,) or samples.dtype != np.complex64 or not np.isfinite(samples).all() or not np.any(samples):
        raise ValueError('Live SDR archive has unusable samples')
    return samples.tobytes()


def read_message(wire):
    line = wire.readline(65537)
    if not line or len(line) > 65536 or not line.endswith(b'\n'):
        raise RuntimeError('No bounded response from the MPS worker')
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError('MPS worker message is not an object')
    return message


class LiveTorchSigConsumer:
    """One inference in flight and one pending tile, always retain the freshest."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.condition = threading.Condition()
        self.thread = None
        self.child = None
        self.connection = None
        self.cancel = threading.Event()
        self.start()

    def start(self):
        with self.condition:
            if self.thread is not None and self.thread.is_alive():
                return False
            self.cancel.clear()
            self.pending = self.latest = self.error = self.signature = self.runtime = None
            self.counts = dict.fromkeys(('submitted', 'completed', 'rejected', 'superseded',
                                         'expired', 'integrity_errors'), 0)
            self.latency = deque(maxlen=4096)
            self.prediction = deque(maxlen=4096)
            self.started = time.monotonic()
            self.status = 'WAITING_COMPATIBLE_WINDOW'
            return True

    def submit(self, proof):
        receipt = checked_capture(proof)
        with self.condition:
            if self.cancel.is_set() or self.status == 'MODEL_UNAVAILABLE':
                return False
            if receipt is None:
                self.counts['rejected'] += 1
                return False
            signature = receipt['iq_sha256'], receipt['captured_utc']
            if signature == self.signature:
                return False
            self.signature = signature
            self.counts['submitted'] += 1
            if self.pending is not None:
                self.counts['superseded'] += 1
            self.pending = receipt
            if self.thread is None or not self.thread.is_alive():
                self.status = 'STARTING'
                self.thread = threading.Thread(target=self._run, name='doram-mps-consumer', daemon=True)
                self.thread.start()
            self.condition.notify()
            return True

    def snapshot(self):
        with self.condition:
            latest = self.latest
            if latest and not 0 <= time.time() - latest['captured_epoch'] <= FRESH_S:
                latest = None
            elapsed = time.monotonic() - self.started
            stats = {}
            for name, values in (('end_to_end_ms', self.latency), ('predict_ms', self.prediction)):
                if values:
                    median, p95 = np.percentile(values, [50, 95])
                    stats[name] = {'median': float(median), 'p95': float(p95), 'n': len(values)}
            status = 'STALE' if self.status == 'LIVE' and latest is None else self.status
            return {'status': status, 'latest': latest, 'error': self.error, 'runtime': self.runtime,
                    'elapsed_s': elapsed, 'inferences_per_s': self.counts['completed'] / max(elapsed, .001),
                    **self.counts, **stats}

    def stop(self):
        with self.condition:
            self.cancel.set()
            self.pending = self.latest = None
            self.status = 'STOPPED'
            connection, child, thread = self.connection, self.child, self.thread
            self.condition.notify_all()
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if child is not None and child.poll() is None:
            child.terminate()
        if thread is not None:
            thread.join(timeout=3)

    def _run(self):
        worker = self.root / 'services/signal-processing/live_torchsig_worker.py'
        runtime = self.root / '.venv-ai/bin/python'
        child = None
        try:
            if not runtime.is_file():
                raise RuntimeError('Environnement .venv-ai indisponible')
            connection, peer = socket.socketpair()
            with connection, peer, connection.makefile('rb') as responses:
                child = subprocess.Popen([str(runtime), str(worker), str(peer.fileno())],
                                         cwd=self.root, pass_fds=(peer.fileno(),),
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                peer.close()
                with self.condition:
                    if self.cancel.is_set():
                        return
                    self.connection, self.child = connection, child
                connection.settimeout(30)
                ready = read_message(responses)
                if ready.get('error'):
                    raise RuntimeError(ready['error'])
                if ready.get('device') != 'mps' or ready.get('model_sha256') != MODEL_SHA256:
                    raise RuntimeError('Accélérateur MPS et modèle non confirmés')
                with self.condition:
                    if self.cancel.is_set():
                        return
                    self.runtime = ready
                    self.status = 'READY'
                connection.settimeout(5)
                self._consume(connection, responses)
        except (OSError, ValueError, RuntimeError) as error:
            with self.condition:
                if not self.cancel.is_set():
                    self.status, self.error = 'MODEL_UNAVAILABLE', str(error)
                    self.pending = self.latest = None
        finally:
            if child is not None:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            with self.condition:
                self.connection = self.child = None

    def _consume(self, connection, responses):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.pending is not None or self.cancel.is_set())
                if self.cancel.is_set():
                    return
                receipt, self.pending = self.pending, None
            if time.time() - receipt['captured_epoch'] > FRESH_S:
                with self.condition:
                    self.counts['expired'] += 1
                continue
            try:
                raw = read_tile(self.root, receipt)
            except (OSError, ValueError, EOFError):
                with self.condition:
                    self.counts['integrity_errors'] += 1
                continue
            checksum = hashlib.sha256(raw).hexdigest()
            request = {'center_hz': receipt['center_hz'], 'raw_iq_sha256': checksum}
            connection.sendall((json.dumps(request) + '\n').encode())
            connection.sendall(raw)
            result = read_message(responses)
            prediction_ms = result.get('predict_ms')
            if (result.get('raw_iq_sha256') != checksum or result.get('status') != 'ANALYZED_RESEARCH_ONLY'
                    or type(prediction_ms) not in (int, float) or not math.isfinite(prediction_ms) or prediction_ms < 0):
                raise RuntimeError('Résultat MPS non lié à la tuile reçue')
            latency = (time.time() - receipt['captured_epoch']) * 1000
            with self.condition:
                if self.cancel.is_set():
                    return
                self.counts['completed'] += 1
                self.latency.append(latency)
                self.prediction.append(prediction_ms)
                public = {key: value for key, value in receipt.items() if key != 'path'}
                self.latest = {**public, **result, 'mode': 'REAL', 'status': 'LIVE',
                               'sample_rate_sps': RATE, 'field_validated': False, 'end_to_end_ms': latency,
                               'model_sha256': MODEL_SHA256, 'scope': 'RF_EVENT_REGION',
                               'human_probability': None}
                self.status = 'LIVE'
