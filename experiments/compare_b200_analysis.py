"""Compare three detectors on identical, deterministic synthetic B200mini-like I/Q."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from time import perf_counter

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/sdr-engine'), str(ROOT / 'services/signal-processing')]
from live_rf_analysis import analyze_b200_window
from pretrained_rf import PretrainedRF, SAMPLES

RATE = 10_000_000
CENTER = 2_402_000_000
SEED = 20261224
SETTINGS = {'sample_rate_sps': RATE, 'frequency_hz': CENTER, 'rf_bandwidth_hz': 56_000_000,
            'antenna_port': 'RX2'}
CASES = (
    ('noise_only', ()),
    ('noise_with_single_sample_interference', ()),
    ('strong_intermittent_tone', ((32_768, 65_536), (131_072, 163_840))),
    ('weak_tone', ((98_304, 131_072),)),
    ('persistent_tone', ((0, SAMPLES),)),
)


def build_case(name, intervals, rng):
    iq = (.003 * (rng.normal(size=SAMPLES) + 1j * rng.normal(size=SAMPLES))).astype('<c8')
    if name == 'noise_with_single_sample_interference':
        iq[98_304] += .8 + .5j
    amplitude = .004 if name == 'weak_tone' else .04
    for start, end in intervals:
        iq[start:end] += amplitude * np.exp(2j * np.pi * .12 * np.arange(end - start))
    return iq


def compare_windows(windows, truth):
    overlaps = []
    for candidate, estimate in enumerate(windows):
        for expected, label in enumerate(truth):
            overlap = min(estimate[1], label[1]) - max(estimate[0], label[0])
            if overlap >= (4096 - 1e-6) / RATE:
                overlaps.append((overlap, candidate, expected))
    paired_detections = set()
    paired_truth = set()
    for _, candidate, expected in sorted(overlaps, reverse=True):
        if candidate not in paired_detections and expected not in paired_truth:
            paired_detections.add(candidate)
            paired_truth.add(expected)
    has_truth_overlap = {candidate for _, candidate, _ in overlaps}
    return {'detections': windows, 'matched_truth_episodes': len(paired_truth),
            'missed_truth_episodes': len(truth) - len(paired_truth),
            'extra_overlapping_detections': len(has_truth_overlap - paired_detections),
            'unmatched_detections': len(windows) - len(has_truth_overlap)}


def evaluate(output):
    engine = PretrainedRF(ROOT)
    report = {
        'mode': 'SIMULATED', 'scope': 'SOFTWARE_DETECTOR_COMPARISON_ON_KNOWN_TONE_TIMES',
        'run_at_utc': datetime.now(timezone.utc).isoformat(), 'seed': SEED,
        'settings': SETTINGS, 'sample_count': SAMPLES, 'model': engine.status(),
        'signal_offset_hz': .12 * RATE,
        'comparison_target': 'Detection of tone episodes in time; impulse-only case lacks a target tone',
        'positive_match': 'One-to-one greedy pairing, longest temporal overlap first, at least two 2048-sample frames',
        'cases': [], 'field_validated': False, 'calibrated_confidence': None,
        'limitations': ['Five synthetic fixtures are illustrative, not RF validation or precision estimates.',
                        '10 MS/s and 262144 samples match the model reference dimensions; these tones remain synthetic.',
                        'A model region on the impulse-only fixture can be genuine activity and is unmatched to the target tone.',
                        'The power anomaly detector uses its first eight frames as baseline, including any persistent activity.'],
    }
    if output.exists():
        raise FileExistsError(output)
    if not report['model']['available']:
        raise RuntimeError('Pinned local TorchSig weights and CPU runtime are required')
    rng = np.random.default_rng(SEED)
    with tempfile.TemporaryDirectory(prefix='doram-rf-benchmark-', dir=ROOT / 'data') as workdir:
        for name, intervals in CASES:
            iq = build_case(name, intervals, rng)
            raw = Path(workdir) / (name + '.complex64')
            raw.write_bytes(iq.tobytes())
            checksum = sha256(raw.read_bytes()).hexdigest()
            started = perf_counter()
            cpu = analyze_b200_window(iq, SETTINGS, captured_utc=report['run_at_utc'],
                                      iq_sha256=checksum, mode='SIMULATED')
            dsp_runtime_s = perf_counter() - started
            started = perf_counter()
            model = engine.analyze(raw, 'SIMULATED', CENTER, RATE)
            model_wall_s = perf_counter() - started
            truth = [[start / RATE, end / RATE] for start, end in intervals]
            time_ranges = {
                'spectral_energy': [(event['start_s'], event['end_s'])
                                    for event in cpu['detectors']['spectral_energy']['regions']],
                'power_anomaly': [(event['start_s'], event['end_s'])
                                  for event in cpu['detectors']['power_anomaly']['episodes']],
                'torchsig': [(event['time_start_s'], event['time_end_s']) for event in model['regions']],
            }
            report['cases'].append({'name': name, 'truth_s': truth, 'input_iq_sha256': checksum,
                                    'methods': {name: compare_windows(windows, truth) for name, windows in time_ranges.items()},
                                    'shared_dsp_pipeline_wall_s': dsp_runtime_s,
                                    'model_worker_wall_s': model_wall_s, 'model_runtime_s': model['runtime_s']})
    report['aggregates'] = {}
    for detector in ('spectral_energy', 'power_anomaly', 'torchsig'):
        cases = report['cases']
        results = [case['methods'][detector] for case in cases]
        report['aggregates'][detector] = {
            'tp': sum(row['matched_truth_episodes'] for row in results),
            'fn': sum(row['missed_truth_episodes'] for row in results),
            'fp_without_truth_overlap': sum(row['unmatched_detections'] for row in results),
            'duplicate_detections': sum(row['extra_overlapping_detections'] for row in results),
            'negative_windows_with_detection': sum(bool(case['methods'][detector]['detections'])
                                                   for case in cases if not case['truth_s']),
            'median_processing_wall_s': median(case['model_worker_wall_s' if detector == 'torchsig'
                                                     else 'shared_dsp_pipeline_wall_s'] for case in cases),
        }
    report['wall_time_scope'] = 'Batch processing wall time including startup for TorchSig, shared two-method pipeline for DSP; not on-air detection latency.'
    with output.open('x') as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    result = evaluate(parser.parse_args().output)
    for row in result['cases']:
        print(row['name'], {name: (value['matched_truth_episodes'], value['unmatched_detections'],
                                  value['extra_overlapping_detections'])
                            for name, value in row['methods'].items()})
