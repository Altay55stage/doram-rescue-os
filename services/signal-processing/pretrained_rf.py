"""Pinned TorchSig RF-region model, isolated from the UHD Python environment.

This is an unvalidated RF event-region detector, not a person/device detector.
Heavy dependencies run only in an explicit bounded subprocess.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import subprocess
import threading

import numpy as np

SAMPLES = 262144
NFFT = 512
MODEL_NAME = 'yolo11n_wideband_v1.0.0.pt'
MODEL_SIZE = 5464026
MODEL_SHA256 = '30d0b0d5055d806fa01bec1d5d7ca0719ad7bee3ae23662a8ec666bdf7e79194'
MODEL_URL = 'https://github.com/TorchDSP/torchsig-models/releases/download/v1.0.0/' + MODEL_NAME
SOURCE_COMMIT = '0757eb6857ea80ba441126190b3e2d1c0eda8bab'
LIMITS = [
    'Single class RF_EVENT_REGION: no Wi-Fi, Bluetooth, phone or person identification.',
    'Pretrained on synthetic clean wideband signals; real receiver performance is unvalidated.',
    'Confidence is an uncalibrated model score, not a probability of a person.',
    'Reference training configuration uses 10 MS/s; other rates, noise, gain and receiver responses create domain shift.',
    'A time/frequency box is not a geographic location or distance.',
]


def spectrogram_image(samples):
    """Official TorchSig black-hot representation, no padding or interpolation.

    Returns a 512x512x3 uint8 image. Rows run high to low frequency; columns
    run forward in time. The periodic Blackman window matches torch's default.
    """
    x = np.asarray(samples)
    if x.shape != (SAMPLES,) or x.dtype.kind != 'c' or not np.isfinite(x).all():
        raise ValueError('Exactly 262144 finite complex IQ samples required')
    scale = max(float(np.max(np.abs(x.real))), float(np.max(np.abs(x.imag))))
    if scale == 0:
        raise ValueError('No usable signal: all IQ samples are zero')
    # Min/max rendering is invariant to uniform scaling. Scale first to avoid
    # overflow for finite high-amplitude inputs; original samples are unchanged.
    x = x.astype(np.complex128, copy=True)/scale
    frames = x.reshape(NFFT, NFFT)
    window = np.blackman(NFFT+1)[:-1]
    power = np.abs(np.fft.fftshift(np.fft.fft(frames*window, axis=1), axes=1).T)**2
    return power_image(power)


def power_image(power):
    """Render shifted linear FFT power with TorchSig's zero-only epsilon."""
    power = np.array(power, copy=True)
    if power.shape != (NFFT, NFFT) or not np.isfinite(power).all() or power.min() < 0 or power.max() <= 0:
        raise ValueError('Nonzero finite 512x512 linear spectrogram power required')
    epsilon = float(power.max())*1e-10
    power[power == 0] = max(epsilon, np.finfo(power.dtype).tiny)
    db = (10*np.log10(power))[::-1, :]
    lo, hi = float(db.min()), float(db.max())
    grey = np.zeros_like(db, dtype=np.uint8) if hi == lo else np.clip((db-lo)*(255/(hi-lo)), 0, 255).astype(np.uint8)
    return np.repeat((255-grey)[:, :, None], 3, axis=2)


def box_coordinates(box, center_hz, sample_rate_sps):
    """Map continuous pixel edges to tile time/frequency edges, not estimates."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError('Four box coordinates required')
    if not all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 512 for v in box):
        raise ValueError('Finite box edges in [0,512] required')
    x1, y1, x2, y2 = box
    if x2 < x1 or y2 < y1:
        raise ValueError('Ordered box edges required')
    return {'time_start_s': x1*NFFT/sample_rate_sps,
            'time_end_s': x2*NFFT/sample_rate_sps,
            'frequency_low_hz': center_hz+(.5-y2/NFFT)*sample_rate_sps,
            'frequency_high_hz': center_hz+(.5-y1/NFFT)*sample_rate_sps,
            'coordinate_semantics': 'Nominal spectrogram pixel-edge bin mapping; FFT-bin centres differ by up to one bin. Not calibrated bandwidth or geographic position.'}


def checked_input(root, path, mode, center_hz, sample_rate_sps):
    root = Path(root).resolve()
    supplied = Path(path)
    if not supplied.is_absolute():
        supplied = root/supplied
    # Reject symlinks on every existing component, not merely the leaf.
    for component in (supplied, *supplied.parents):
        if component.resolve() == root:
            break
        if component.is_symlink():
            raise ValueError('Symlink IQ paths refused')
    path = supplied.resolve()
    allowed = ('data', 'donnees_originales', 'application/observatory_runs',
               'application/results_v04', 'application/results_v05')
    if not any(path.is_relative_to(root/base) for base in allowed):
        raise ValueError('IQ path outside project data folders')
    if not path.is_file() or path.suffix not in ('.complex64', '.bin'):
        raise ValueError('Saved complex64 IQ file required')
    size = path.stat().st_size
    if size < SAMPLES*8 or size > 2*1024**3 or size % 8:
        raise ValueError('IQ file must contain at least 262144 complex64 samples and at most 2 GiB, aligned to 8 bytes')
    if mode not in ('REAL', 'SIMULATED', 'UNKNOWN'):
        raise ValueError('Explicit input provenance required')
    for value, low, high in ((center_hz, 50e6, 6e9), (sample_rate_sps, 200000, 56e6)):
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError('Finite supported frequency and sample rate required')
    return path


class PretrainedRF:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.runtime = self.root/'.venv-ai/bin/python'
        self.model = self.root/'models/torchsig'/MODEL_NAME
        self.manifest = self.root/'models/torchsig/manifest.json'
        self._lock = threading.Lock()

    def status(self):
        valid = False
        if self.model.is_file() and not self.model.is_symlink() and self.model.stat().st_size == MODEL_SIZE:
            valid = hashlib.sha256(self.model.read_bytes()).hexdigest() == MODEL_SHA256
        installed = False
        try:
            manifest = json.loads(self.manifest.read_text())
            installed = manifest.get('runtime_verified') is True and manifest.get('model_sha256') == MODEL_SHA256
        except (OSError, ValueError):
            pass
        available = valid and installed and self.runtime.is_file()
        return {'available': available, 'status': 'READY_RESEARCH_ONLY' if available else 'NOT_INSTALLED',
                'model': 'TorchSig pretrained YOLO11n wideband v1.0.0', 'model_sha256': MODEL_SHA256,
                'source_url': MODEL_URL, 'source_commit': SOURCE_COMMIT,
                'runtime': 'isolated .venv-ai, CPU subprocess', 'input_samples': SAMPLES,
                'training_mode': 'SIMULATED', 'training_domain': 'synthetic clean wideband',
                'scope': 'RF_EVENT_REGION', 'field_validated': False,
                'human_probability': None, 'model_integrity_verified': valid,
                'source_license': 'MIT', 'checkpoint_and_framework_license': 'AGPL-3.0',
                'limits': list(LIMITS)}

    def analyze(self, path, mode, center_hz, sample_rate_sps):
        path = checked_input(self.root, path, mode, center_hz, sample_rate_sps)
        if not self._lock.acquire(blocking=False):
            raise BlockingIOError('One RF AI analysis is already running')
        try:
            if not self.status()['available']:
                raise ValueError('Pinned RF model/runtime unavailable; run scripts/setup_rf_ai.py')
            request = {'path': str(path), 'mode': mode, 'center_hz': center_hz,
                       'sample_rate_sps': sample_rate_sps}
            worker = self.root/'services/signal-processing/rf_pretrained_worker.py'
            result = subprocess.run([str(self.runtime), str(worker)], input=json.dumps(request),
                                    capture_output=True, text=True, timeout=90, cwd=self.root)
            if len(result.stdout) > 1024*1024 or len(result.stderr) > 1024*1024:
                raise ValueError('RF worker output exceeded bound')
            # Ultralytics may print a one-time settings notice to stdout. The
            # worker redirects library output; its last line is the JSON result.
            if result.returncode:
                raise ValueError('RF inference failed: '+result.stderr[-1000:])
            value = json.loads(result.stdout)
            if not isinstance(value, dict) or value.get('mode') != mode or value.get('human_probability') is not None:
                raise ValueError('Invalid RF worker result provenance')
            return value
        except subprocess.TimeoutExpired:
            raise ValueError('RF inference exceeded 90 seconds') from None
        finally:
            self._lock.release()
