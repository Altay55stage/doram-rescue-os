"""Shared Apple MPS runtime for the pinned RF region detector."""

import hashlib
import os

import numpy as np

from pretrained_rf import MODEL_NAME, MODEL_SHA256, MODEL_SIZE, NFFT, box_coordinates, power_image

RATE = 10_000_000
CONFIDENCE = .25


class MPSRegionModel:
    def __init__(self, root):
        os.environ.update(YOLO_CONFIG_DIR=str(root / 'data/ai-runtime'), YOLO_AUTOINSTALL='false',
                          YOLO_OFFLINE='true', PYTORCH_ENABLE_MPS_FALLBACK='0')
        import torch
        import ultralytics
        from ultralytics import YOLO, settings

        checkpoint = root / 'models/torchsig' / MODEL_NAME
        if (checkpoint.is_symlink() or checkpoint.stat().st_size != MODEL_SIZE
                or hashlib.sha256(checkpoint.read_bytes()).hexdigest() != MODEL_SHA256):
            raise ValueError('Model checksum mismatch')
        if not torch.backends.mps.is_available():
            raise RuntimeError('PyTorch MPS is unavailable')
        torch.set_num_threads(1)
        settings.update({'sync': False})
        self.torch = torch
        self.model = YOLO(str(checkpoint))
        self.window = torch.blackman_window(NFFT)
        self.predict(np.zeros((NFFT, NFFT, 3), dtype=np.uint8))
        if self.model.predictor.device.type != 'mps':
            raise RuntimeError(f'Unexpected model device {self.model.predictor.device}')
        self.runtime = {'torch_version': torch.__version__, 'ultralytics_version': ultralytics.__version__,
                        'device': 'mps'}

    def preprocess(self, raw):
        torch = self.torch
        spectrum = torch.stft(torch.from_numpy(np.frombuffer(bytearray(raw), dtype=np.complex64)),
                              n_fft=NFFT, hop_length=NFFT, win_length=NFFT, window=self.window,
                              center=False, onesided=False, return_complex=True)
        return power_image(torch.fft.fftshift(spectrum, dim=0).abs().square().numpy())

    def predict(self, image):
        result = self.model.predict(source=image, imgsz=NFFT, device='mps', verbose=False,
                                    save=False, conf=CONFIDENCE, max_det=100)[0]
        self.torch.mps.synchronize()
        return result.boxes.data.cpu().numpy()


def regions_for_boxes(boxes, center_hz):
    regions = []
    for row in boxes:
        xyxy = [float(v) for v in np.clip(row[:4], 0, NFFT)]
        regions.append({'label': 'RF_EVENT_REGION', 'score': float(row[-2]), 'box_xyxy': xyxy,
                        **box_coordinates(xyxy, center_hz, RATE)})
    return regions
