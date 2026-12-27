"""CPU replay adapter for a bounded real NVIDIA E3RT 5G SRS capture.

No Pluto access or Wi-Fi/BLE input. NVIDIA components are imported lazily.
This adapter does not reproduce NVIDIA's complete detector/tracker benchmark.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import struct
import time
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'data/research/nvidia-aerial-isac/replay'
REVISION = '5f575b892cad598732cf8ef2d75ed31fa6eded8b'
SDK_COMMIT = 'c8c4f2ceadddccd744165030de7ed379a9ad0db8'
NEURAL_SHA256 = 'ada7014720d718f8a917bad3099cbcfd072a497d84c9a71979af9a54f89d9d4b'
TRACE_SIZE = 10609415192
BASE_URL = f'https://huggingface.co/datasets/nvidia/aerial-isac-srs-iq/resolve/{REVISION}/data/aerial-isac-srs-iq-001/srs_iq.trace'
MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024
RECORD_SIZE = 320062
SDK_FILE_SHA256 = {'pipeline/e3_trace.py': '8f09db8960246fc35d5beed863cebd445eb23fda5b0890f47b6882612518c38f', 'sensing/srs_pilot.py': '3090533aac72cf3c8b07f1511a919c10e6b32232d3269e37628b3eb6347353b7', 'sensing/corrections.py': 'b0ebc9dbb8e47b4fae5547feda25dcf650a78c13bbd19ebd8124fa36db2c376c', 'sensing/rangedoppler.py': '971a8a74de333d0f8cef951e5547baf5da967b1695cc69db21d7640eba6ac577', 'sensing/peak.py': '91966422ca6f699f9a37e913582f72e59e6d83448eb4caf643a8b40b8e60c775', 'sensing/delay.py': '30156bf6a60598be7e2efe4a4a189d2630032832d3f7faf9c2c3e720e2fd20ae'}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_range(url, start, end, opener=urllib.request.urlopen):
    """Reject ignored/incorrect HTTP ranges before reading their bodies."""
    size = end - start + 1
    if start < 0 or size <= 0 or size > MAX_DOWNLOAD_BYTES:
        raise ValueError('Invalid or oversized download range')
    request = urllib.request.Request(url, headers={'Range': f'bytes={start}-{end}'})
    with opener(request, timeout=60) as response:
        content_range = response.headers.get('Content-Range', '')
        match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', content_range)
        if response.status != 206 or not match or tuple(map(int, match.groups())) != (start, end, TRACE_SIZE):
            raise ValueError('Server did not honor the exact bounded trace range')
        data = response.read(size + 1)
        if len(data) != size:
            raise ValueError('Truncated or oversized range response')
    return data, content_range


def validate_trace_bytes(data):
    """Require E3RT v1.2, complete records, and run001's documented RX grid."""
    if len(data) < 24 or struct.unpack_from('<IIII', data) != (0x54523345, 0x010200, 0x010100, 0):
        raise ValueError('Only NVIDIA E3RT v1.2 SRS traces are accepted')
    offset, count = 16, 0
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError('Truncated record header')
        tag, reserved, length = struct.unpack_from('<HHI', data, offset)
        end = offset + 8 + length
        if tag != 2 or reserved != 0 or length != RECORD_SIZE - 8 or end > len(data):
            raise ValueError('Unexpected or incomplete SRS record')
        fields = struct.unpack_from('<QQHHHHHBBHH', data, offset + 8)
        if fields[6] != 4 or fields[8] != 1 or fields[9] != 1 or fields[10] != 273:
            raise ValueError('Adapter expects the documented run001 SRS grid')
        offset, count = end, count + 1
    return count


def download_excerpt(output=OUTPUT):
    """Fetch 1MiB + 196 records (~61MiB), never the complete ten-GB trace."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if (output / 'segment.trace').exists() and (output / 'manifest.json').exists():
        manifest = json.loads((output / 'manifest.json').read_text())
        data = (output / 'segment.trace').read_bytes()
        if sha256(data) != manifest['trace_sha256']:
            raise ValueError('Cached trace integrity check failed')
        validate_trace_bytes(data)
        return manifest
    prefix, prefix_range = read_range(BASE_URL + '?doram_prefix=1', 0, 1048575)
    first_tag, _, first_length = struct.unpack_from('<HHI', prefix, 16)
    if first_tag != 2 or first_length + 8 != RECORD_SIZE:
        raise ValueError('Trace layout changed; refuse guessed offsets')
    start = 16 + 3480 * RECORD_SIZE
    end = start + 196 * RECORD_SIZE - 1
    segment, content_range = read_range(BASE_URL + f'?doram_range={start}', start, end)
    data = prefix[:16] + segment
    count = validate_trace_bytes(data)
    (output / 'prefix.bin').write_bytes(prefix)
    (output / 'segment.trace').write_bytes(data)
    manifest = make_manifest(prefix, segment, start, end, content_range, prefix_range)
    manifest['record_count'] = count
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


def make_manifest(prefix, segment, start, end, content_range, prefix_range):
    return {
        'dataset_url': 'https://huggingface.co/datasets/nvidia/aerial-isac-srs-iq',
        'dataset_revision': REVISION, 'dataset_license': 'CC-BY-4.0',
        'run_id': 'aerial-isac-srs-iq-001', 'remote_trace_size_bytes': TRACE_SIZE,
        'source_url': BASE_URL, 'byte_start': start, 'byte_end': end,
        'content_range': content_range, 'prefix_content_range': prefix_range,
        'downloaded_bytes': len(prefix) + len(segment),
        'first_original_tai_ns': struct.unpack_from('<Q', prefix, 32)[0],
        'prefix_sha256': sha256(prefix), 'source_segment_sha256': sha256(segment),
        'trace_sha256': sha256(prefix[:16] + segment), 'whole_trace_hash_verified': False,
        'extraction': 'Original 16-byte header plus 196 original complete contiguous records; no IQ values altered',
    }


def associate_tracks(frames, max_range_jump_m=3.0, max_rate_jump_mps=2.0):
    """Causal one-to-one peak association independent of ground truth."""
    tracks, active, next_id = {}, {}, 1
    for frame_index, frame in enumerate(frames):
        used = set()
        for detection in frame['detections']:
            options = []
            for identity, (last_index, previous) in active.items():
                if identity in used or frame_index - last_index > 2:
                    continue
                dr = abs(previous['range_m'] - detection['range_m'])
                dv = abs(previous['range_rate_mps'] - detection['range_rate_mps'])
                if dr <= max_range_jump_m and dv <= max_rate_jump_mps:
                    options.append((dr / max_range_jump_m + dv / max_rate_jump_mps, identity))
            identity = min(options)[1] if options else next_id
            if not options:
                next_id += 1
                tracks[identity] = {'id': identity, 'points': []}
            point = {'time_s': frame['time_s'], **{k: detection[k] for k in ('range_m', 'range_rate_mps')}}
            tracks[identity]['points'].append(point)
            detection['track_id'] = identity
            active[identity] = (frame_index, detection)
            used.add(identity)
    return list(tracks.values())



def physical_truth(row, tx, rx):
    """Use a declared physical rate convention instead of guessing legacy units."""
    keys = ('x_m', 'y_m', 'z_m', 'vx_mps', 'vy_mps', 'vz_mps')
    if not all(isinstance(row.get(k), (int, float)) and math.isfinite(row[k]) for k in keys):
        return None
    position = np.array([row[k] for k in keys[:3]])
    velocity = np.array([row[k] for k in keys[3:]])
    delta_tx, delta_rx = position - tx, position - rx
    if min(np.linalg.norm(delta_tx), np.linalg.norm(delta_rx)) <= 1e-9:
        return None
    rate = float(np.dot(delta_tx / np.linalg.norm(delta_tx) + delta_rx / np.linalg.norm(delta_rx), velocity))
    return {'target': row['target'], 'time_s': row['time_s'], 'range_m': row['range_m'],
            'range_rate_mps': rate, 'published_velocity_mps': row['velocity_mps'],
            'range_rate_source': 'Geometry: v dot (unit(position-TX) + unit(position-RX)); positive receding'}


def evaluate(frames, range_gate_m=6.0, rate_gate_mps=2.0):
    """Gated one-to-one evaluation; misses/unmatched peaks remain visible."""
    errors, missed, unmatched, truth_count = [], 0, 0, 0
    for frame in frames:
        pairs = []
        truth, detections = frame['ground_truth'], frame['detections']
        truth_count += len(truth)
        for i, t in enumerate(truth):
            for j, d in enumerate(detections):
                dr = d['range_m'] - t['range_m']
                dv = d['range_rate_mps'] - t['range_rate_mps']
                if abs(dr) <= range_gate_m and abs(dv) <= rate_gate_mps:
                    pairs.append((abs(dr) / range_gate_m + abs(dv) / rate_gate_mps, i, j, dr, dv))
        used_t, used_d = set(), set()
        for _, i, j, dr, dv in sorted(pairs):
            if i not in used_t and j not in used_d:
                used_t.add(i)
                used_d.add(j)
                errors.append({'time_s': frame['time_s'], 'target': truth[i]['target'],
                               'track_id': detections[j]['track_id'], 'range_error_m': dr,
                               'range_rate_error_mps': dv})
        missed += len(truth) - len(used_t)
        unmatched += len(detections) - len(used_d)
    return {
        'association': 'Greedy gated evaluation, not identity proof; labels never enter detection/tracking',
        'range_gate_m': range_gate_m, 'range_rate_gate_mps': rate_gate_mps,
        'evaluation_status': 'EXPLORATORY_NOT_VALIDATED',
        'unique_ground_truth_samples': len({(t['target'], t.get('time_s')) for f in frames for t in f['ground_truth']}),
        'truth_samples': truth_count, 'matched_samples': len(errors),
        'missed_truth_samples': missed, 'unmatched_detections': unmatched,
        'matched_range_rmse_m': math.sqrt(np.mean([e['range_error_m'] ** 2 for e in errors])) if errors else None,
        'matched_range_rate_rmse_mps': math.sqrt(np.mean([e['range_rate_error_mps'] ** 2 for e in errors])) if errors else None,
        'errors': errors,
    }


def detect_window(window, ranges, rates, rkeep, vkeep, clutter_rank):
    from aerial_isac.sensing.rangedoppler import gram_clutter_suppression

    power = np.zeros((256, 8192), np.float64)
    for antenna in range(window.shape[1]):
        clean = window[:, antenna]
        if clutter_rank:
            clean, _ = gram_clutter_suppression(clean, clutter_rank)
        tapered = clean * np.hanning(40)[:, None] * np.hanning(clean.shape[-1])[None, :]
        # SRS comb starts at DC: no frequency fftshift before IFFT.
        delay = np.fft.ifft(tapered, n=8192, axis=1)
        rd = np.fft.fftshift(np.fft.fft(delay, n=256, axis=0), axes=0)
        power += np.abs(rd) ** 2 / window.shape[1]
    power = power[np.ix_(vkeep, rkeep)]
    return detect_peaks(power, ranges[rkeep], rates[vkeep])


def detect_peaks(power, ranges, rates, guard=(12, 10), training=(8, 8)):
    from aerial_isac.sensing.peak import ca_cfar, local_maximum_mask

    detected, _ = ca_cfar(power, guard_cells=guard, training_cells=training, threshold_factor=10.0)
    peaks = detected & local_maximum_mask(power, size=guard)
    peaks[np.abs(rates) < .4, :] = False
    indices = sorted(np.argwhere(peaks).tolist(), key=lambda ij: float(power[tuple(ij)]), reverse=True)[:12]
    db = 10 * np.log10(np.maximum(power, 1e-30))
    return db, [{'range_m': float(ranges[j]), 'range_rate_mps': float(rates[i]),
                 'power_db': float(db[i, j])} for i, j in indices]


def track_stability(frames):
    runs = []
    previous = {}
    switches = 0
    for frame_index, frame in enumerate(frames):
        for detection in frame['detections']:
            track = detection['track_id']
            last_frame, length = previous.get(track, (-2, 0))
            length = length + 1 if last_frame == frame_index - 1 else 1
            previous[track] = (frame_index, length)
            runs.append(length)
    associations = evaluate(frames)['errors']
    last_match = {}
    for pair in associations:
        target = pair['target']
        if target in last_match and last_match[target] != pair['track_id']:
            switches += 1
        last_match[target] = pair['track_id']
    return {'longest_consecutive_track_frames': max(runs, default=0),
            'matched_track_changes_across_observed_pairs': switches}


def write_json(path, payload):
    temporary = path.with_suffix(f'.{os.getpid()}.{time.time_ns()}.tmp')
    temporary.write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def attach_common_pair_errors(methods):
    matches = {name: {(e['time_s'], e['target']): e for e in result['metrics']['errors']}
               for name, result in methods.items()}
    keys = sorted(set.intersection(*(set(lookup) for lookup in matches.values())))
    for name, result in methods.items():
        result['common_pair_errors'] = {
            'count': len(keys),
            'range_rmse_m': math.sqrt(sum(matches[name][key]['range_error_m'] ** 2 for key in keys) / len(keys))
            if keys else None,
            'range_rate_rmse_mps': math.sqrt(sum(matches[name][key]['range_rate_error_mps'] ** 2 for key in keys) / len(keys))
            if keys else None,
        }

    return keys


def compare_methods(output, windows, skipped, manifest, sdk_hashes, neural=None):
    import tracemalloc

    methods = {}
    for name, rank in (('raw', 0), ('gram_rank_1', 1), ('gram_rank_2', 2)):
        started_wall = time.perf_counter()
        started_cpu = time.process_time()
        frames = []
        for frame, *inputs in windows:
            _, detections = detect_window(*inputs, rank)
            frames.append({**frame, 'detections': detections})
        tracks = associate_tracks(frames)
        wall_s = time.perf_counter() - started_wall
        cpu_s = time.process_time() - started_cpu
        metrics = evaluate(frames)

        # A separate pass prevents memory tracing from skewing the timing.
        # Shared IQ reads/corrections and retained output frames are excluded.
        if windows:
            tracemalloc.start()
            try:
                for _, *inputs in windows:
                    detect_window(*inputs, rank)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        else:
            peak = None
        methods[name] = {'clutter_rank': rank, 'metrics': metrics,
                         'tracks': tracks, 'stability': track_stability(frames),
                         'runtime_s': wall_s, 'cpu_s': cpu_s, 'peak_traced_bytes': peak,
                         'frames': [{'time_s': frame['time_s'], 'detections': frame['detections']}
                                    for frame in frames]}

    keys = attach_common_pair_errors(methods)

    report = {
        'schema_version': 1, 'status': 'COMPLETED' if windows else 'INCONCLUSIVE',
        'mode': 'REPLAY', 'input_kind': 'NVIDIA_5G_SRS_TRACE',
        'dataset_revision': manifest['dataset_revision'], 'trace_sha256': manifest['trace_sha256'],
        'sdk_commit': SDK_COMMIT, 'sdk_file_sha256': sdk_hashes,
        'adapter_sha256': sha256(Path(__file__).read_bytes()), 'platform': platform.platform(),
        'windows': len(windows), 'skipped_gapped_windows': skipped,
        'reference_method': 'gram_rank_2', 'methods': methods,
        'ground_truth_by_frame': [{'time_s': frame['time_s'], 'labels': frame['ground_truth']} for frame, *_ in windows],
        'common_pairs': [{'time_s': timestamp, 'target': target} for timestamp, target in keys],
        'neural_mti': {
            'status': 'INCOMPATIBLE_WITH_COMPARISON_CHAIN',
            'model_version': '0.1.0',
            'chain_required': {'fft_delay': 4096, 'fft_doppler': 128, 'clutter_rank': 1, 'slow_time_window': 'blackman'},
            'chain_tested': {'fft_delay': 8192, 'fft_doppler': 256, 'clutter_ranks': [0, 1, 2]},
            'reason': 'Official checkpoint requires its trained path/range-rate bin spacing and seven-channel SVD/raw history; changing FFT dimensions would change the common baseline geometry.',
        },
        'protocol': {
            'fixed': 'Same corrected/registered SRS CPIs, Hann windows, FFT grid, antennas, crops, CA-CFAR, Doppler exclusion, gates and ground truth for each method.',
            'timing': 'One untraced pass, method-specific detector plus association; excludes shared IQ, correction, and evaluation.',
            'memory': 'Separate detector pass; peak bytes traced by Python/NumPy. Excludes corrected input, retained frame list, shared preprocessing, and non-traced native allocations. Not RSS.',
            'stability': 'Longest consecutive frame run with one track ID; track changes counted between successive matched pairs for each labelled target.',
            'limits': 'One short excerpt, eight overlapping CPIs and reused annotations. Unmatched peaks are not established false positives. Common-pair errors apply only to pairs matched by all methods.',
        },
    }
    if neural is not None:
        paired = compare_neural_mti(windows, *neural)
        write_json(output / 'neural-comparison.json', {
            'schema_version': 1, 'input_kind': 'NVIDIA_5G_SRS_TRACE',
            'trace_sha256': report['trace_sha256'], 'dataset_revision': report['dataset_revision'],
            'sdk_commit': SDK_COMMIT, 'adapter_sha256': report['adapter_sha256'],
            **paired,
        })
    write_json(output / 'comparison.json', report)
    return report


def run(output=OUTPUT, download=False, compare=False, neural_checkpoint=None):
    from aerial_isac.pipeline.e3_trace import SrsTrace
    from aerial_isac.sensing.corrections import Corrections, correct_phase, correct_timing_advance
    from aerial_isac.sensing.rangedoppler import compute_srs_rd_axes
    from aerial_isac.sensing.delay import centre_delay_axis, centred_range_bins, first_arrival_range

    import importlib
    sdk_hashes = {}
    for relative, expected in SDK_FILE_SHA256.items():
        module = importlib.import_module('aerial_isac.' + relative[:-3].replace('/', '.'))
        actual = sha256(Path(module.__file__).read_bytes())
        if actual != expected:
            raise ValueError(f'SDK source mismatch: {relative}; install the documented pinned revision')
        sdk_hashes[relative] = actual
    started = time.monotonic()
    output = Path(output)
    if download:
        download_excerpt(output)
    manifest = json.loads((output / 'manifest.json').read_text())
    data = (output / 'segment.trace').read_bytes()
    if sha256(data) != manifest['trace_sha256']:
        raise ValueError('Trace hash differs from download receipt')
    count = validate_trace_bytes(data)
    metadata = json.loads((output.parent / 'metadata.json').read_text())
    network = json.loads((output.parent / 'network.json').read_text())
    labels = [json.loads(line) for line in (output.parent / 'targets.jsonl').read_text().splitlines() if line.strip()]
    labels = [row for row in labels if row.get('range_m') is not None and row.get('velocity_mps') is not None]
    frequency = network['links'][0]['carrier_frequency_ghz'] * 1e9
    scs = network['nr']['subcarrier_spacing_hz']
    fs = network['nr']['slot_rate_hz']
    tx, rx = [np.array(node['pose']['position']) for node in network['nodes'][:2]]
    baseline = float(np.linalg.norm(tx - rx))
    offset = baseline + metadata['range_convention']['range_offset_m']
    frames, skipped = [], 0
    comparison_windows = []
    with SrsTrace(output / 'segment.trace') as trace:
        streams = trace.ues()
        if len(streams) != 1:
            raise ValueError('Choose a single documented SRS stream explicitly')
        ue = streams[0]
        h, records = trace.read_csi(ue)
        timestamp_ns = trace.timestamp_ns[records]
        times = (timestamp_ns - manifest['first_original_tai_ns']) * 1e-9
        axes = compute_srs_rd_axes(8192, 256, scs, ue.comb_size, fs, 299792458 / frequency,
                                  range_mode='bistatic', velocity_mode='range_rate',
                                  num_tones=h.shape[-1], num_slots=40,
                                  range_window='hann', slow_time_window='hann')
        raw_ranges = centred_range_bins(axes['range_bins'])
        rates = np.asarray(axes['velocity_bins'])
        vkeep = np.abs(rates) <= 8
        corrections = Corrections()
        for start in range(0, h.shape[1] - 39, 20):
            ts = timestamp_ns[start:start + 40]
            if not np.all(np.diff(ts) == round(1e9 / fs)):
                skipped += 1
                continue  # Refuse to FFT across missing slots.
            window = h[:, start:start + 40].transpose(1, 0, 2).copy()
            window = correct_timing_advance(window, ue.measurements.toa_us[start:start + 40], scs * ue.comb_size, corrections)
            window = centre_delay_axis(correct_phase(window, corrections))
            los_m = first_arrival_range(window.transpose(1, 0, 2), scs * ue.comb_size,
                                        window_m=(-100, 40), n_fft=16384, margin_db=6.0)
            # Official measured-CPI convention: path minus measured direct path
            # is excess over the TX-RX baseline. The dataset subtracts 4m more.
            ranges = raw_ranges - los_m - metadata['range_convention']['range_offset_m']
            rkeep = (ranges >= 0) & (ranges <= 40)
            midpoint = float(np.mean(times[start:start + 40]))
            gt = []
            for target in sorted({row['target'] for row in labels}):
                row = min((row for row in labels if row['target'] == target), key=lambda row: abs(row['time_s'] - midpoint))
                if abs(row['time_s'] - midpoint) <= .075:
                    truth = physical_truth(row, tx, rx)
                    if truth is not None:
                        gt.append(truth)
            frame = {'time_s': midpoint, 'direct_path_range_m': los_m, 'range_m': ranges[rkeep].tolist(),
                     'range_rate_mps': rates[vkeep].tolist(), 'ground_truth': gt}
            if compare:
                comparison_windows.append((frame, window, ranges, rates, rkeep, vkeep))
                continue
            db, detections = detect_window(window, ranges, rates, rkeep, vkeep, 2)
            frames.append({**frame, 'power_db': np.round(db, 3).tolist(), 'detections': detections})
        if compare:
            neural = (neural_checkpoint, frequency, scs * ue.comb_size, fs) if neural_checkpoint else None
            return compare_methods(output, comparison_windows, skipped, manifest, sdk_hashes, neural=neural)
        tracks = associate_tracks(frames)
    report = {
        'schema_version': 1, 'status': 'COMPLETED' if frames else 'INCONCLUSIVE', 'mode': 'REPLAY',
        'input_kind': 'NVIDIA_5G_SRS_TRACE', 'implementation': 'DORaM CPU adapter using official NVIDIA SDK components; not the complete NVIDIA benchmark',
        'provenance': {**manifest, 'sdk_commit': SDK_COMMIT, 'sdk_license': 'Apache-2.0', 'sdk_file_sha256': sdk_hashes, 'sdk_source_verified': True, 'record_count': count,
                       'time_start_s': float(times[0]), 'time_end_s': float(times[-1]), 'platform': platform.platform(), 'cuda_used': False,
                       'adapter_sha256': sha256(Path(__file__).read_bytes()),
                       'metadata_sha256': {name: sha256((output.parent / name).read_bytes()) for name in ('metadata.json', 'network.json', 'targets.jsonl')}},
        'parameters': {'window_records': 40, 'stride_records': 20, 'fft_delay': 8192, 'fft_doppler': 256,
                       'clutter': 'SDK gram rank 2', 'range_window': 'hann', 'slow_time_window': 'hann',
                       'corrections': corrections.to_dict(), 'cfar_threshold_factor': 10.0, 'cfar_guard_cells': [12, 10], 'cfar_training_cells': [8, 8], 'velocity_exclusion_mps': .4,
                       'baseline_m': baseline, 'range_offset_m': offset - baseline,
                       'range_convention': 'centered c*tau - measured direct-path c*tau - range_offset_m (= Rtx+Rrx-baseline-offset)'
                       , 'direct_path_registration': 'SDK first_arrival_range per CPI; 6dB margin, [-100,40]m search; conditional on visible direct path', 'velocity_convention': 'd(Rtx+Rrx)/dt = -fD*lambda',
                       'true_range_resolution_m': float(axes['range_resolution']), 'range_bin_spacing_m': float(axes['range_bin_spacing']),
                       'true_range_rate_resolution_mps': float(axes['velocity_resolution']), 'skipped_gapped_windows': skipped},
        'frames': frames, 'tracks': tracks, 'metrics': evaluate(frames), 'runtime_s': time.monotonic() - started,
        'limitations': ['0.49-second excerpt only; no full-run benchmark or confidence interval from this single trial. Overlapping CPIs and reused nearest annotations are not independent trials.',
                        'Range/range-rate peaks and causal track hypotheses are not identified people or geographic coordinates.',
                        'Conditional matched errors exclude misses; missed labels and unmatched peaks are reported separately.',
                        'Range registration assumes the SDK static first-arrival estimate represents the direct TX-RX path; no independent calibration here.',
                        'Published legacy velocity_mps is retained separately; physical comparison uses the derivative of surveyed bistatic path from labelled position/velocity vectors. Label noise and convention differences limit this check.',
                        'No neural model, AoA, cellular network, or PlutoSDR radar capability is validated by this replay.',
                        'NeuralMTI was inspected but is not executed; pretrained simulation domain does not validate our hardware.',
                        'Public 5G SRS testbed data cannot be substituted with ordinary Wi-Fi/BLE IQ.']}
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / 'report.json', report)
    return report


def load_neural_mti(checkpoint, overrides=None):
    from aerial_isac.pipeline.neural_mti.stage import NeuralMtiStage

    checkpoint = Path(checkpoint)
    if checkpoint.stat().st_size != 5433589 or sha256(checkpoint.read_bytes()) != NEURAL_SHA256:
        raise ValueError('Checkpoint differs from the official NVIDIA NeuralMTI v0.1.0 file')
    return NeuralMtiStage(checkpoint, device='cpu', dsp_overrides=overrides)


def compare_neural_mti(windows, checkpoint, carrier_hz, tone_spacing_hz, slot_rate_hz):
    """Compare NeuralMTI with its own classical input on the trained FFT/taper grid."""
    import resource
    import sys
    import torch
    from aerial_isac.sensing.rangedoppler import gram_clutter_suppression

    stage = load_neural_mti(checkpoint, {
        'carrier_freq_hz': carrier_hz, 'slot_rate_hz': slot_rate_hz, 'window_stride': 20,
    })
    n_delay, n_doppler = 4096, 128
    stage.check_geometry(fft_size_delay=n_delay, fft_size_doppler=n_doppler, window_size=40,
                         slow_time_window='blackman', range_window='hann', svd_num_clutter=1)
    path_bin = 299792458 / (tone_spacing_hz * n_delay)
    rate_bin = slot_rate_hz * 299792458 / (carrier_hz * n_doppler)
    stage.check_axes(path_bin_m=path_bin, rate_bin_mps=rate_bin)
    signed_paths = np.arange(-n_delay // 2, n_delay // 2) * path_bin
    registered_paths = np.arange(stage.cfg.n_range) * path_bin
    # Stage rows are Doppler-anchored. Report path rate with positive receding.
    rates = -np.fft.fftshift(np.fft.fftfreq(n_doppler, 1 / slot_rate_hz)) * 299792458 / carrier_hz
    vkeep = np.abs(rates) <= 8
    rkeep = registered_paths <= 40
    classical, learned = [], []
    shared_s, model_s = 0.0, 0.0
    detection_s = [0.0, 0.0]
    previous_time = None
    for frame, window, original_ranges, *_ in windows:
        started = time.perf_counter()
        offset = -original_ranges[len(original_ranges) // 2]
        taper = np.blackman(window.shape[0])[:, None] * np.hanning(window.shape[-1])[None, :]
        maps = []
        for suppress in (False, True):
            magnitude = np.zeros((n_doppler, n_delay))
            for antenna in range(window.shape[1]):
                csi = window[:, antenna]
                if suppress:
                    csi, _ = gram_clutter_suppression(csi, 1)
                delay = np.fft.ifft(csi * taper, n=n_delay, axis=1)
                # The shared CSI correction has already centred the delay axis.
                rd = np.fft.fftshift(np.fft.fft(delay, n=n_doppler, axis=0), axes=0)
                magnitude += np.abs(rd) / window.shape[1]
            maps.append(np.array([np.interp(registered_paths + offset, signed_paths, row) for row in magnitude]))
        shared_s += time.perf_counter() - started
        now = frame['time_s']
        if previous_time is not None and now - previous_time > 30 / slot_rate_hz:
            stage.reset('run_001')
        previous_time = now
        started = time.perf_counter()
        filtered = stage('run_001', maps[1], maps[0], now)
        model_s += time.perf_counter() - started
        for index, (frames, magnitude) in enumerate(((classical, maps[1]), (learned, filtered))):
            started = time.perf_counter()
            # FFT axes have twice the bin spacing of the classical replay.
            # Halve the CFAR/maxima cell spans to preserve their physical size.
            _, detections = detect_peaks(magnitude[np.ix_(vkeep, rkeep)] ** 2,
                                         registered_paths[rkeep], rates[vkeep], guard=(6, 5), training=(4, 4))
            frames.append({'time_s': now, 'ground_truth': frame['ground_truth'], 'detections': detections})
            detection_s[index] += time.perf_counter() - started
    methods = {}
    for index, (name, frames) in enumerate((('gram_rank_1', classical), ('gram_rank_1_neural_mti', learned))):
        started = time.perf_counter()
        tracks = associate_tracks(frames)
        measured_s = detection_s[index] + time.perf_counter() - started
        methods[name] = {'tracks': tracks, 'metrics': evaluate(frames),
                         'stability': track_stability(frames),
                         'detector_and_association_wall_s': measured_s}
    attach_common_pair_errors(methods)
    return {
        'status': 'COMPLETED' if windows else 'INCONCLUSIVE', 'mode': 'REPLAY', 'windows': len(windows),
        'checkpoint_sha256': NEURAL_SHA256, 'device': 'cpu',
        'common_grid': '128 × 4096, Blackman slow time, Hann delay; mean antenna magnitude; measured direct-path registration before cropped common range cells',
        'methods': methods, 'shared_map_wall_s': shared_s, 'neural_inference_wall_s': model_s,
        'cfar_guard_cells': [6, 5], 'cfar_training_cells': [4, 4], 'cfar_threshold_factor': 10.0,
        'torch_version': torch.__version__, 'platform': platform.platform(),
        'whole_process_max_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss *
        (1 if sys.platform == 'darwin' else 1024) if sys.platform in ('darwin', 'linux') else None,
        'memory': 'Whole-process RSS high-water mark including imports, shared preprocessing and classical comparison; not isolated to one method.',
        'limits': 'Only compare the two methods within this pair. Different grid and antenna aggregation from the earlier replay. Exploratory application of simulation-trained weights on one measured excerpt.',
    }


def check_neural_mti(checkpoint, output=OUTPUT):
    import torch

    model = load_neural_mti(checkpoint)
    smoke = np.ones((model.cfg.fft_size_doppler, model.cfg.n_range), dtype=np.float32)
    started = time.perf_counter()
    filtered = model('synthetic_software_smoke', smoke, smoke, 0.0)
    wall_s = time.perf_counter() - started
    if filtered.shape != smoke.shape or not np.isfinite(filtered).all():
        raise ValueError('NeuralMTI CPU software check returned invalid output')

    output = Path(output)
    network = json.loads((output.parent / 'network.json').read_text())
    slot_rate_hz = network['nr']['slot_rate_hz']
    tone_spacing_hz = network['nr']['subcarrier_spacing_hz'] * 2  # Run 001 uses comb 2.
    carrier_hz = network['links'][0]['carrier_frequency_ghz'] * 1e9
    checks = {}
    for name, n_doppler, n_delay, taper, rank in (
            ('existing_reference', 256, 8192, 'hann', 2),
            ('trained_fft_sizes_only', 128, 4096, 'hann', 1),
            ('trained_fft_sizes_and_taper', 128, 4096, 'blackman', 1),
    ):
        try:
            model.check_geometry(fft_size_delay=n_delay, fft_size_doppler=n_doppler, window_size=40,
                                 slow_time_window=taper, range_window='hann', svd_num_clutter=rank)
            model.check_axes(path_bin_m=299792458 / (tone_spacing_hz * n_delay),
                             rate_bin_mps=slot_rate_hz * 299792458 / (carrier_hz * n_doppler))
        except ValueError as exc:
            checks[name] = {'status': 'INCOMPATIBLE', 'reason': str(exc)}
        else:
            checks[name] = {'status': 'GEOMETRY_AND_AXES_ACCEPTED'}
    report = {
        'schema_version': 1, 'status': 'CPU_SOFTWARE_CHECK_PASSED', 'mode': 'SIMULATED',
        'checkpoint_sha256': NEURAL_SHA256, 'model_revision': '3248210bc4dde13cba13bec634aef2b9e63f19bf',
        'model_license': 'OpenMDW-1.1', 'device': 'cpu', 'platform': platform.platform(),
        'torch_version': torch.__version__, 'architecture': platform.machine(),
        'synthetic_input': 'Constant unit-amplitude raw and SVD maps; software check only',
        'output_shape': list(filtered.shape), 'runtime_s': wall_s,
        'channels': model.channels, 'temporal_history': model.temporal_span,
        'capture_compatibility_checks': checks, 'rf_metrics': None,
    }
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / 'neural-mti-cpu-check.json', report)
    return report


def load_report(output=OUTPUT):
    path = Path(output) / 'report.json'
    if not path.exists():
        return {'status': 'NOT_RUN', 'mode': 'REPLAY', 'frames': [], 'limitations': ['Run the bounded NVIDIA SRS replay first.']}
    return json.loads(path.read_text())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='Download the bounded ~61MiB real SRS excerpt')
    parser.add_argument('--neural-checkpoint', type=Path, help='Verified v0.1.0 weights: CPU software check alone or paired SRS replay with --compare')
    parser.add_argument('--compare', action='store_true', help='Compare classical clutter methods on the local excerpt; preserve report.json')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args()
    if args.neural_checkpoint and not args.compare:
        if args.download:
            parser.error('--neural-checkpoint cannot be used with --download')
        receipt = check_neural_mti(args.neural_checkpoint, args.output)
        print(json.dumps(receipt, indent=2))
    else:
        receipt = run(args.output, download=args.download, compare=args.compare, neural_checkpoint=args.neural_checkpoint)
        if args.compare:
            paths = {'report': str(args.output / 'comparison.json')}
            if args.neural_checkpoint:
                paths['neural_report'] = str(args.output / 'neural-comparison.json')
            print(json.dumps({'status': receipt['status'], **paths}, indent=2))
        else:
            print(json.dumps({'status': receipt['status'], 'frames': len(receipt['frames']), 'metrics': receipt['metrics'], 'report': str(args.output / 'report.json')}, indent=2))
