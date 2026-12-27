"""Explicit CPU RF inference worker; no radio or network operations."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time

from pretrained_rf import (SAMPLES, NFFT, MODEL_NAME, MODEL_SIZE, MODEL_SHA256, LIMITS,
                           checked_input, power_image, box_coordinates)


def main():
    root = Path(__file__).resolve().parents[2]
    request = json.loads(sys.stdin.read(16384))
    path = checked_input(root, request['path'], request['mode'], request['center_hz'], request['sample_rate_sps'])
    model_path = root/'models/torchsig'/MODEL_NAME
    if model_path.is_symlink() or model_path.stat().st_size != MODEL_SIZE or hashlib.sha256(model_path.read_bytes()).hexdigest() != MODEL_SHA256:
        raise ValueError('Model checksum mismatch')
    import numpy as np
    samples = np.fromfile(path, dtype=np.complex64, count=SAMPLES)
    report = {'mode': request['mode'], 'training_mode': 'SIMULATED', 'field_validated': False,
              'human_probability': None, 'human_presence': 'UNKNOWN', 'device_type': 'UNKNOWN',
              'scope': 'RF_EVENT_REGION', 'model': MODEL_NAME, 'model_sha256': MODEL_SHA256,
              'sample_offset': 0, 'samples_analyzed': SAMPLES, 'fft_size': NFFT,
              'duration_analyzed_s': SAMPLES/request['sample_rate_sps'],
              'center_hz': request['center_hz'], 'sample_rate_sps': request['sample_rate_sps'],
              'score_semantics': 'UNCALIBRATED_MODEL_SCORE_NOT_HUMAN_PROBABILITY',
              'threshold': .25, 'regions': [], 'limits': list(LIMITS)}
    if not np.isfinite(samples).all():
        raise ValueError('Nonfinite IQ samples refused')
    if not np.any(samples):
        report.update(status='NO_USABLE_SIGNAL', runtime_s=0.)
        return report
    os.environ['YOLO_CONFIG_DIR'] = str(root/'data/ai-runtime')
    os.environ['YOLO_AUTOINSTALL'] = 'false'
    os.environ['YOLO_OFFLINE'] = 'true'
    started = time.monotonic()
    # The fixed model is local and checksum verified. Never accept arbitrary
    # pickle checkpoints or trigger automatic model downloads.
    with redirect_stdout(sys.stderr):
        import torch
        from ultralytics import YOLO, settings
        settings.update({'sync': False})
        # Same float32 periodic Blackman/STFT power as the official TorchSig
        # torchaudio transform, without installing its training dependencies.
        tensor = torch.from_numpy(samples)
        spectrum = torch.stft(tensor, n_fft=NFFT, hop_length=NFFT,
                              win_length=NFFT, window=torch.blackman_window(NFFT),
                              center=False, onesided=False, return_complex=True)
        power = torch.fft.fftshift(spectrum, dim=0).abs().square().numpy()
        image = power_image(power)
        model = YOLO(str(model_path))
        results = model.predict(source=image, imgsz=NFFT, device='cpu',
                                verbose=False, save=False, conf=.25, max_det=100)
    for row in results[0].boxes:
        box = row.xyxy[0].cpu().tolist()
        box = [max(0., min(512., float(v))) for v in box]
        report['regions'].append({'label': 'RF_EVENT_REGION', 'score': float(row.conf[0]),
                                  'box_xyxy': box, **box_coordinates(box, request['center_hz'], request['sample_rate_sps'])})
    report.update(status='ANALYZED_RESEARCH_ONLY', runtime_s=time.monotonic()-started)
    return report


if __name__ == '__main__':
    try:
        print(json.dumps(main(), allow_nan=False))
    except Exception as error:
        print(str(error)[:2000], file=sys.stderr)
        raise SystemExit(1)
