"""Evaluate shared RF-event decisions on independently generated annotated I/Q.

Run with the existing isolated MPS runtime. The script opens no device and
never sends data on a network. All reference events are numerical.
"""
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from platform import machine, python_version, system
from statistics import median
from time import perf_counter
import json
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/sdr-engine'), str(ROOT / 'services/signal-processing')]
from pretrained_rf import MODEL_SHA256, SAMPLES
from rf_mps_model import CONFIDENCE, MPSRegionModel, RATE, regions_for_boxes
from spectral_events import analyze_temporal

CENTER = 2_450_000_000
SEED = 2960127
FRAME_HZ = RATE / 512
METHODS = ('DSP', 'AI', 'DSP_AND_AI')
FAMILIES = ('narrow_tone', 'chirp', 'filtered_qpsk', 'multicarrier')
SNR_DB = (-9, -3, 5, 15)
NEGATIVES = ('noise', 'impulses', 'dc', 'clipping')
RECT_FIELDS = ('start_s', 'end_s', 'low_hz', 'high_hz')


def make_rect(start, end, lower, upper):
    return dict(zip(RECT_FIELDS, (start, end, lower, upper)))


def synthesize(family, count, width, rng):
    phase = rng.uniform(-np.pi, np.pi)
    x = np.arange(count) / RATE
    if family == 'narrow_tone':
        wave = np.exp(1j * np.full(count, phase))
    elif family == 'chirp':
        wave = np.exp(1j * (phase + np.pi * width * x * (x / x[-1] - 1)))
    elif family == 'filtered_qpsk':
        symbols = rng.integers(0, 4, size=count)
        values = np.exp(0.5j * np.pi * symbols)
        frequencies = np.abs(np.fft.fftfreq(count, 1/RATE))
        mask = np.clip((width * .5 - frequencies) / (width * .10), 0, 1)
        wave = np.fft.ifft(np.fft.fft(values) * mask)
    else:
        tones = np.linspace(-width*.45, width*.45, 25)
        wave = sum(np.exp(1j*(2*np.pi*frequency*x + rng.uniform(-np.pi, np.pi)))
                   for frequency in tones)
    # A short raised-cosine edge limits gating splatter around the declared band.
    edge = (1 - np.cos(np.pi * np.arange(512)/512)) / 2
    wave[:512] *= edge
    wave[-512:] *= edge[::-1]
    return wave / np.sqrt(np.mean(np.abs(wave)**2))


def make_tile(family, snr, index, rng):
    noise_sigma = .002
    noise_power = 2 * noise_sigma**2
    tile = (noise_sigma * (rng.normal(size=SAMPLES) + 1j*rng.normal(size=SAMPLES))).astype('<c8')
    truth = []
    time_samples = np.arange(SAMPLES)
    if family == 'dc':
        tile += .08
    elif family == 'impulses':
        tile[rng.choice(SAMPLES, size=6, replace=False)] += .8 + .5j
    elif family == 'clipping':
        tile[:4096] = 1+1j
    elif family in FAMILIES:
        event_count = 2 if index % 4 == 3 else 1
        for event in range(event_count):
            width = (FRAME_HZ if family == 'narrow_tone' else float(rng.uniform(.36e6, 1.65e6)))
            count = int(rng.integers(27_000, 104_000))
            start = int(rng.integers(6144, SAMPLES - count - 6144))
            offset = float(rng.uniform(1.0e6, 2.85e6)) * (-1 if event else 1)
            if event_count == 1 and index % 2:
                offset = -offset
            modulation = synthesize(family, count, width, rng)
            mixing = np.exp(2j*np.pi*offset*time_samples[start:start + count]/RATE)
            tile[start:start + count] += np.sqrt(noise_power*10**(snr/10)) * modulation * mixing
            mid = CENTER+offset
            truth.append(make_rect(start/RATE, (start+count)/RATE, mid-width/2, mid+width/2))
    return tile, truth


def agreement(candidate, target):
    a0, a1, f0, f1 = (candidate[field] for field in RECT_FIELDS)
    b0, b1, g0, g1 = (target[field] for field in RECT_FIELDS)
    duration = max(a1-a0, b1-b0)
    width = min(f1-f0, g1-g0)
    time = max(0., min(a1, b1)-max(a0, b0))
    frequency = max(0., min(f1, g1)-max(f0, g0))
    if duration <= 0 or width <= 0:
        return 0.
    distance = abs((f1+f0-g1-g0)/2)
    if time/duration < .25 or frequency/width < .25 or distance > max(100_000, (g1-g0)/2):
        return 0.
    return (time/duration)*(frequency/width)


def pair(candidates, targets):
    scores = [(agreement(match, truth), ci, ti)
              for ci, match in enumerate(candidates) for ti, truth in enumerate(targets)]
    used_candidates, used_targets = set(), set()
    for score, ci, ti in sorted(scores, reverse=True):
        if score > 0 and ci not in used_candidates and ti not in used_targets:
            used_candidates.add(ci)
            used_targets.add(ti)
            yield ci, ti


def exclusive_match(candidates, truth):
    matched = list(pair(candidates, truth))
    return {'tp': len(matched), 'fp': len(candidates)-len(matched),
            'fn': len(truth)-len(matched)}


def fuse(dsp, ai):
    # Corroboration rule fixed before evaluation. Emit each corroborated DSP
    # rectangle at most once using independent AI candidates, without score tuning.
    return [dsp[di] for di, _ in pair(dsp, ai)]


def score(rows, name):
    items = [row['methods'][name] for row in rows]
    tp, fp, fn = (sum(item[key] for item in items) for key in ('tp', 'fp', 'fn'))
    negative_rows = [item for row, item in zip(rows, items) if not row['truth']]
    positives = [item for row, item in zip(rows, items) if row['truth']]
    return {'tp': tp, 'fp': fp, 'fn': fn,
            'precision': tp/(tp+fp) if tp+fp else None,
            'recall': tp/(tp+fn) if tp+fn else None,
            'f1': (2*tp)/(2*tp+fn+fp) if 2*tp+fn+fp else None,
            'latency_median_ms': median(item['latency_ms'] for item in items),
            'latency_p95_ms': float(np.percentile([item['latency_ms'] for item in items], 95)),
            'negative_tiles_with_prediction': sum(item['fp'] > 0 for item in negative_rows),
            'negative_tile_count': len(negative_rows),
            'undetected_positive_tiles': sum(item['tp'] == 0 for item in positives),
            'abstained_tiles': sum(item['status'] != 'EVALUATED' for item in items)}


def paired_intervals(rows):
    counts = np.asarray([[tuple(row['methods'][name][key] for key in ('tp', 'fp', 'fn'))
                          for name in METHODS] for row in rows])
    random = np.random.default_rng(SEED+1)
    indices = random.integers(0, len(rows), size=(2000, len(rows)))
    tp, fp, fn = counts[indices].sum(axis=1).transpose(2, 0, 1)
    denominator = 2*tp + fp + fn
    f1 = np.divide(2*tp, denominator, where=denominator>0, out=np.zeros_like(tp, dtype=float))
    return {f'{name}_MINUS_DSP': [float(v) for v in np.percentile(f1[:, i] - f1[:, 0], (2.5, 97.5))]
            for i, name in enumerate(METHODS) if name != 'DSP'}


def evaluate():
    started = perf_counter()
    model = MPSRegionModel(ROOT)
    model_startup_ms = 1000*(perf_counter()-started)
    rng = np.random.default_rng(SEED)
    configs = [(family, snr, index) for family in FAMILIES for snr in SNR_DB for index in range(4)]
    configs += [(family, None, index) for family in NEGATIVES for index in range(4)]
    rng.shuffle(configs)
    results = []
    for family, snr, index in configs:
        iq, truth = make_tile(family, snr, index, rng)
        raw = iq.tobytes()
        started = perf_counter()
        temporal = analyze_temporal(iq, RATE, CENTER, RATE, max_time_rows=1, max_frequency_bins=1)
        clipped = temporal['quality']['clipping_detected']
        dsp = [make_rect(event['start_s'], event['end_s'], event['center_hz']-event['width_hz']/2,
                         event['center_hz']+event['width_hz']/2) for event in temporal['events']] if not clipped else []
        dsp_ms = 1000*(perf_counter()-started)
        started = perf_counter()
        boxes = model.predict(model.preprocess(raw))
        regions = regions_for_boxes(boxes, CENTER)
        ai = [make_rect(region['time_start_s'], region['time_end_s'],
                        region['frequency_low_hz'], region['frequency_high_hz']) for region in regions]
        ai_ms = 1000*(perf_counter()-started)
        started = perf_counter()
        hybrid = fuse(dsp, ai)
        hybrid_ms = 1000*(perf_counter()-started) + ai_ms + dsp_ms
        predictions = (dsp, ai, hybrid)
        statuses = ('ABSTAINED_CLIPPING' if clipped else 'EVALUATED', 'EVALUATED',
                    'ABSTAINED_CLIPPING' if clipped else 'EVALUATED')
        row = {'family': family, 'snr_db': snr, 'repeat': index, 'truth': truth,
               'iq_sha256': sha256(raw).hexdigest(),
               'methods': {name: {**exclusive_match(candidate, truth), 'latency_ms': latency,
                                  'status': status, 'predictions': candidate}
                           for name, candidate, latency, status in zip(
                               METHODS, predictions, (dsp_ms, ai_ms, hybrid_ms), statuses)}}
        results.append(row)
    summary = {method: score(results, method) for method in METHODS}
    return {'mode': 'SIMULATED', 'scope': 'RF_EVENT_REGION', 'field_validated': False, 'protocol': 'UNKNOWN',
            'model': {**model.runtime, 'sha256': MODEL_SHA256, 'startup_ms': model_startup_ms,
                      'threshold': CONFIDENCE, 'training_domain': 'external synthetic TorchSig generator'},
            'hardware': {'role': 'COMPUTE_ONLY', 'scope': 'local persistent MPS'},
            'environment': {'os': system(), 'architecture': machine(), 'python': python_version(),
                            'numpy': np.__version__},
            'run_utc': datetime.now(timezone.utc).isoformat(), 'seed': SEED,
            'sample_rate_sps': RATE, 'sample_count': SAMPLES, 'center_hz': CENTER,
            'ground_truth': 'Declared waveform gate and nominal band from the independent local generator, not TorchSig data.',
            'calibration': 'No fitted threshold, no calibration tiles, no candidate selection on the holdout.',
            'matching': 'One-to-one greedy descending overlap, at least 25% of longer time and narrower band; 100 kHz or half target width center allowance.',
            'descriptive_paired_bootstrap_95_f1_delta': paired_intervals(results),
            'limits': [
                'Simulation excludes physical receiver response and field/frequency bias. Generalization to physical RF is unknown.',
                'TorchSig weights are single-class RF-event detection. Physical BLE and paired-Wi-Fi captures use incompatible native rates.',
                'The archived 10 MS/s receiver tiles have no independent time-frequency truth.',
                'SNR is injected complex signal power divided by integrated noise power; nominal gates and bands are not occupied-bandwidth references.',
                'An impulse, DC offset or rail clipping alone is a negative for target emissions. Some candidates can still reflect genuine artifact energy.',
                'F1 is event-level; duplicate boxes are false positives. Confidence scores are not calibrated. No protocol labels.',
                'Latency spans in-process DSP and warm MPS pre/post-processing; hybrid executes sequentially. Live SDR latency is separate.',
                'The tile bootstrap is conditional on this scenario mix and does not generalize to field conditions.',
            ],
            'aggregate': summary,
            'by_family': {family: {method: score([r for r in results if r['family'] == family], method)
                                   for method in METHODS} for family in FAMILIES + NEGATIVES},
            'by_snr_db': {str(snr): {method: score([r for r in results if r['snr_db'] == snr], method)
                                    for method in METHODS} for snr in SNR_DB},
            'tiles': results}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    result = evaluate()
    with args.output.open('x') as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps({key: {'f1': value['f1'], 'median_ms': value['latency_median_ms']}
                      for key, value in result['aggregate'].items()}))


if __name__ == '__main__':
    main()
