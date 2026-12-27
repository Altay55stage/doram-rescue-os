"""Isolated inference-only local process for LiveTorchSigConsumer."""

import hashlib
import json
from pathlib import Path
import resource
import socket
import sys
import time

from live_torchsig_consumer import TILE_BYTES, read_message
from pretrained_rf import MODEL_SHA256
from rf_mps_model import MPSRegionModel, regions_for_boxes


def run(fd):
    with socket.socket(fileno=fd) as wire, wire.makefile('rb') as requests:
        def reply(data):
            wire.sendall((json.dumps(data, allow_nan=False) + '\n').encode())
        try:
            model = MPSRegionModel(Path(__file__).resolve().parents[2])
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            reply({'error': str(error)})
            return 1
        reply({**model.runtime, 'model_sha256': MODEL_SHA256})
        while requests.peek(1):
            request = read_message(requests)
            raw = requests.read(TILE_BYTES)
            checksum = hashlib.sha256(raw).hexdigest()
            if len(raw) != TILE_BYTES or checksum != request['raw_iq_sha256']:
                raise ValueError('Received malformed IQ tile')
            started = time.monotonic()
            image = model.preprocess(raw)
            prepared = time.monotonic()
            boxes = model.predict(image)
            predicted = time.monotonic()
            regions = regions_for_boxes(boxes, request['center_hz'])
            usage = resource.getrusage(resource.RUSAGE_SELF)
            reply({'status': 'ANALYZED_RESEARCH_ONLY', 'raw_iq_sha256': checksum,
                   'model_region_count': len(regions), 'regions': regions[:16],
                   'preprocess_ms': 1000 * (prepared - started),
                   'predict_ms': 1000 * (predicted - prepared),
                   'worker_cpu_total_s': usage.ru_utime + usage.ru_stime,
                   'worker_peak_rss_bytes': usage.ru_maxrss * (1 if sys.platform == 'darwin' else 1024)})
    return 0


if __name__ == '__main__':
    sys.exit(run(int(sys.argv[1])))
