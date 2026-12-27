"""Bounded B200mini RX-only experiment with matched 10 MS/s TorchSig and DSP tiles.

Optional --status publishes version 1 JSON snapshots using atomic replacement.
Status is STARTING, LIVE, COMPLETE, DEGRADED, or FAILED. Only LIVE includes
latest, a receive-only research tile with its hash, timestamp, latencies,
up to 16 model regions, and counts from the two paired DSP detectors.
"""

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
from pathlib import Path
import queue
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/sdr-engine'), str(ROOT / 'services/signal-processing')]

from b200mini_backend import HARDWARE_LOCK, SERIAL, detect, rx_stream, utc
from live_rf_analysis import analyze_b200_window
from pretrained_rf import LIMITS, MODEL_NAME, MODEL_SHA256, NFFT, SAMPLES
from rf_mps_model import CONFIDENCE, RATE, MPSRegionModel, regions_for_boxes

HEADER = struct.Struct('<IddQ')
TILE_BYTES = SAMPLES * np.dtype(np.complex64).itemsize


def timestamp(epoch_ns):
    return datetime.fromtimestamp(epoch_ns / 1e9, timezone.utc).isoformat()


def model_worker(fd, output):
    model = MPSRegionModel(ROOT)
    with socket.socket(fileno=fd) as samples, samples.makefile('rb') as wire, output.open('x') as out:
        samples.sendall((json.dumps(model.runtime) + '\n').encode())
        rf_settings = json.loads(wire.readline(16384))
        while header := wire.read(HEADER.size):
            seq, captured, device_start, epoch_ns = HEADER.unpack(header)
            raw = wire.read(TILE_BYTES)
            if len(raw) != TILE_BYTES:
                raise EOFError('Short IQ tile from receiver')
            started = time.monotonic()
            iq = np.frombuffer(raw, dtype=np.complex64)
            captured_utc = timestamp(epoch_ns)
            checksum = hashlib.sha256(raw).hexdigest()
            if not np.isfinite(iq).all() or not np.any(iq):
                out.write(json.dumps({'tile': seq, 'captured_utc': captured_utc,
                                      'status': 'NO_USABLE_SIGNAL', 'iq_sha256': checksum}) + '\n')
                continue
            image = model.preprocess(raw)
            preprocessed = time.monotonic()
            boxes = model.predict(image)
            predicted = time.monotonic()
            regions = regions_for_boxes(boxes, rf_settings['frequency_hz'])
            model_finished = time.monotonic()
            dsp = analyze_b200_window(iq, rf_settings, captured_utc=captured_utc, iq_sha256=checksum)
            finished = time.monotonic()
            out.write(json.dumps({
                'tile': seq, 'status': 'ANALYZED_RESEARCH_ONLY', 'captured_utc': captured_utc,
                'device_first_sample_s': device_start, 'iq_sha256': checksum,
                'model_regions': regions, 'dsp_status': dsp['status'],
                'dsp_detectors': dsp['detectors'], 'queue_and_ipc_ms': (started - captured) * 1000,
                'preprocess_ms': (preprocessed - started) * 1000,
                'mps_predict_ms': (predicted - preprocessed) * 1000,
                'model_latency_ms': (model_finished - captured) * 1000,
                'paired_latency_ms': (finished - captured) * 1000,
                'dsp_ms': (finished - model_finished) * 1000,
            }, allow_nan=False) + '\n')
            out.flush()


def forwarding(wire, tiles, errors):
    try:
        while (item := tiles.get()) is not None:
            header, iq = item
            wire.sendall(HEADER.pack(*header))
            wire.sendall(iq)
        wire.shutdown(socket.SHUT_WR)
    except (OSError, ValueError) as error:
        errors.append(str(error))


def capture(stream, uhd, duration, stride, tiles, stats):
    metadata = uhd.types.RXMetadata()
    error_codes = uhd.types.RXMetadataErrorCode
    buffer = np.empty((1, SAMPLES), dtype=np.complex64)
    filled = 0
    start_device = None
    next_device = None
    command = uhd.types.StreamCMD(uhd.types.StreamMode.start_cont)
    command.stream_now = True
    stream.issue_stream_cmd(command)
    started = time.monotonic()
    try:
        while (remaining := duration - (time.monotonic() - started)) > 0:
            count = stream.recv(buffer[:, filled:], metadata, min(.25, remaining))
            finished = time.monotonic()
            if metadata.error_code == error_codes.timeout and finished - started >= duration:
                break
            if metadata.error_code in (error_codes.overflow, error_codes.timeout):
                key = 'overflows' if metadata.error_code == error_codes.overflow else 'timeouts'
                stats[key] += 1
                stats['discarded_partial_samples'] += filled + count
                stats['total_delivered_samples'] += count
                filled = 0
                next_device = None
                continue
            if metadata.error_code != error_codes.none:
                raise RuntimeError(f'UHD RX: {metadata.strerror()}')
            if not 0 < count <= SAMPLES - filled:
                raise RuntimeError(f'Invalid UHD sample count {count}')
            stats['total_delivered_samples'] += count
            if not metadata.has_time_spec:
                stats['untimestamped_reads'] += 1
                stats['discarded_partial_samples'] += filled + count
                filled = 0
                next_device = None
                continue
            current = metadata.time_spec.get_real_secs()
            if next_device is not None and abs(current - next_device) > 2 / RATE:
                stats['timestamp_discontinuities'] += 1
                stats['discarded_partial_samples'] += filled
                if filled:
                    buffer[:, :count] = buffer[:, filled:filled + count].copy()
                    filled = 0
            if filled == 0:
                start_device = current
            next_device = current + count / RATE
            filled += count
            if filled != SAMPLES:
                continue
            seq = stats['windows_captured']
            stats['windows_captured'] += 1
            stats['wall_duration_s'] = finished - started
            filled = 0
            if seq % stride:
                stats['windows_skipped_stride'] += 1
                continue
            if tiles.full():
                stats['windows_dropped_queue'] += 1
                continue
            tiles.put_nowait(((seq, finished, start_device, time.time_ns()), buffer[0].copy()))
            stats['windows_submitted'] += 1
            stats['queue_high_water'] = max(stats['queue_high_water'], tiles.qsize())
    finally:
        stats['discarded_partial_samples'] += filled
        stats['wall_duration_s'] = time.monotonic() - started
        stream.issue_stream_cmd(uhd.types.StreamCMD(uhd.types.StreamMode.stop_cont))


def receiver(wire, args, report, tiles, stats):
    import uhd
    from b200_reference_rx import configure

    HARDWARE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with HARDWARE_LOCK.open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report['hardware'] = detect(uhd, usb_bootstrap=True)
        device = uhd.usrp.MultiUSRP(f'type=b200,serial={SERIAL}')
        try:
            device.set_rx_antenna('RX2', 0)
            device.set_rx_gain(25, 0)
            rf_settings = configure(device, args.center_hz, RATE)
            if not math.isfinite(rf_settings['rf_bandwidth_hz']) or rf_settings['rf_bandwidth_hz'] <= 0:
                raise RuntimeError(f'Invalid RF bandwidth readback: {rf_settings}')
            report['settings_readback'] = rf_settings
            wire.sendall((json.dumps(rf_settings) + '\n').encode())
            stream = rx_stream(device, uhd)
            try:
                report['rx_started_utc'] = utc()
                capture(stream, uhd, args.duration, args.stride, tiles, stats)
            finally:
                del stream
        finally:
            del device


def run_pipeline(args, report, stats, rows):
    runtime = ROOT / '.venv-ai/bin/python'
    tiles = queue.Queue(maxsize=args.queue_size)
    errors = []
    wire, peer = socket.socketpair()
    with wire, peer, (args.output / 'worker.log').open('x') as log:
        child = subprocess.Popen([str(runtime), str(Path(__file__).resolve()), '--worker', str(peer.fileno()), str(rows)],
                                 pass_fds=(peer.fileno(),), cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        peer.close()
        worker = None
        try:
            wire.settimeout(30)
            with wire.makefile('rb') as response:
                ready = response.readline(4096)
            if not ready:
                raise RuntimeError('MPS worker exited during startup. See worker.log')
            report['ai_runtime'] = json.loads(ready)
            wire.settimeout(5)
            worker = threading.Thread(target=forwarding, args=(wire, tiles, errors), daemon=True)
            worker.start()
            receiver(wire, args, report, tiles, stats)
            tiles.put(None, timeout=6)
            worker.join(timeout=8)
            if worker.is_alive() or errors:
                raise RuntimeError(f'IQ forwarding failed: {errors or "drain timed out"}')
            if child.wait(timeout=8):
                raise RuntimeError('MPS worker returned an error. See worker.log')
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            if worker is not None and worker.is_alive():
                wire.shutdown(socket.SHUT_RDWR)
                try:
                    tiles.put_nowait(None)
                except queue.Full:
                    pass
                worker.join(timeout=1)


def summarize(rows, rx):
    analyzed = [r for r in rows if r['status'] == 'ANALYZED_RESEARCH_ONLY']
    stats = {'inferences_completed': len(analyzed), 'unusable_windows': len(rows) - len(analyzed)}
    for key in ('queue_and_ipc_ms', 'preprocess_ms', 'mps_predict_ms', 'model_latency_ms', 'dsp_ms', 'paired_latency_ms'):
        values = [r[key] for r in analyzed]
        stats[f'p50_{key}'] = float(np.percentile(values, 50)) if values else None
        stats[f'p95_{key}'] = float(np.percentile(values, 95)) if values else None
    stats['model_regions'] = sum(len(r['model_regions']) for r in analyzed)
    stats['windows_with_model_regions'] = sum(bool(r['model_regions']) for r in analyzed)
    stats['windows_with_spectral_regions'] = sum(bool(r['dsp_detectors']['spectral_energy']['regions']) for r in analyzed)
    stats['windows_with_power_episodes'] = sum(bool(r['dsp_detectors']['power_anomaly']['episodes']) for r in analyzed)
    stats['windows_with_both_model_and_dsp_candidates'] = sum(bool(r['model_regions']) and r['dsp_status'] == 'ENERGY_CANDIDATE' for r in analyzed)
    stats['not_completed_windows'] = rx['windows_submitted'] - len(rows)
    stats['sampled_iq_seconds'] = len(analyzed) * SAMPLES / RATE
    return stats


def publish_status(path, report, state, results=()):
    settings = report.get('settings_readback', {})
    snapshot = {
        'schema_version': 1, 'status': state, 'updated_utc': utc(), 'started_utc': report['started_utc'],
        'mode': report['mode'], 'scope': report['scope'], 'receive_only': True, 'field_validated': False,
        'model': MODEL_NAME, 'model_sha256': MODEL_SHA256, 'model_score_threshold': CONFIDENCE,
        'center_hz': settings.get('frequency_hz', report['center_requested_hz']),
        'sample_rate_sps': settings.get('sample_rate_sps', RATE), 'tile_samples': SAMPLES,
        'submit_stride': report['submit_stride'], 'queue_capacity_tiles': report['queue_capacity_tiles'],
        'human_probability': None, 'rx_stats': report['rx_stats'].copy(),
        'ai_dsp_stats': report.get('ai_dsp_stats'), 'ai_runtime': report.get('ai_runtime'),
    }
    if report.get('error'):
        snapshot['error'] = report['error']
    if state == 'LIVE':
        analyzed = [row for row in results if row['status'] == 'ANALYZED_RESEARCH_ONLY']
        last = analyzed[-1]
        snapshot['ai_dsp_stats'] = summarize(results, snapshot['rx_stats'])
        snapshot['latest'] = {key: last[key] for key in (
            'tile', 'captured_utc', 'device_first_sample_s', 'iq_sha256', 'dsp_status', 'queue_and_ipc_ms',
            'preprocess_ms', 'mps_predict_ms', 'model_latency_ms', 'dsp_ms', 'paired_latency_ms')}
        detectors = last['dsp_detectors']
        snapshot['latest'].update(model_regions=last['model_regions'][:16], model_region_count=len(last['model_regions']),
                                  dsp_candidate_counts={'spectral_energy': len(detectors['spectral_energy']['regions']),
                                                        'power_anomaly': len(detectors['power_anomaly']['episodes'])})
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix=f'.{path.name}.', delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(snapshot, handle, allow_nan=False)
            handle.write('\n')
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def monitor_status(path, rows, report, done, errors):
    results = []
    offset = 0
    while not done.wait(.1):
        if not rows.is_file():
            continue
        try:
            with rows.open('rb') as handle:
                handle.seek(offset)
                chunk = handle.read()
            lines, complete, _ = chunk.rpartition(b'\n')
            if not complete:
                continue
            offset += len(lines) + 1
            results.extend(json.loads(line) for line in lines.splitlines())
            if any(row['status'] == 'ANALYZED_RESEARCH_ONLY' for row in results):
                publish_status(path, report, 'LIVE', results)
        except (OSError, ValueError) as error:
            errors.append(str(error))
            return


def alarm_handler(*_):
    raise TimeoutError('Live runner wall-clock deadline exceeded')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New directory for report.json, tiles.jsonl, and worker.log')
    parser.add_argument('--center-hz', type=int, default=5_220_000_000)
    parser.add_argument('--duration', type=float, default=12, help='UHD streaming wall time in seconds, up to 300')
    parser.add_argument('--stride', type=int, default=5, help='Submit every Nth timestamp-contiguous IQ tile')
    parser.add_argument('--queue-size', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--status', type=Path, help='Atomically replace a versioned JSON live-status file')
    args = parser.parse_args()
    if not 50_000_000 <= args.center_hz <= 6_000_000_000 or not 1 <= args.duration <= 300 or not 1 <= args.stride <= 100:
        parser.error('Expected 50 MHz–6 GHz, 1–300 seconds, and a tile stride of 1–100')
    args.output = args.output.resolve()
    args.output.mkdir()
    if args.status is not None:
        args.status = args.status.resolve()
        if args.status in {args.output / name for name in ('report.json', 'tiles.jsonl', 'worker.log')}:
            parser.error('--status must be separate from the experiment evidence files')
    rows = args.output / 'tiles.jsonl'
    stats = dict.fromkeys(('windows_captured', 'windows_submitted', 'windows_skipped_stride', 'windows_dropped_queue',
                           'queue_high_water', 'total_delivered_samples', 'discarded_partial_samples', 'overflows',
                           'timeouts', 'untimestamped_reads', 'timestamp_discontinuities', 'wall_duration_s'), 0)
    report = {'started_utc': utc(), 'mode': 'REAL', 'status': 'FAILED', 'receive_only': True,
              'scope': 'AMBIENT_RF_REGION_RESEARCH', 'field_validated': False, 'training_mode': 'SIMULATED',
              'model': MODEL_NAME, 'model_sha256': MODEL_SHA256, 'model_score_threshold': CONFIDENCE,
              'model_fft_size': NFFT, 'tile_samples': SAMPLES, 'sample_rate_sps': RATE,
              'center_requested_hz': args.center_hz, 'wire_format': 'sc16', 'host_format': 'fc32',
              'duration_requested_s': args.duration, 'submit_stride': args.stride, 'queue_capacity_tiles': args.queue_size,
              'queue_drop_policy': 'DROP_NEWEST', 'rx_stats': stats, 'capture_continuity_verified': False,
              'source_identity': None, 'human_probability': None, 'precision': None, 'recall': None,
              'latency_basis': 'Host monotonic time from completed tile recv to output computation; tile acquisition and report writes excluded.',
              'limits': [*LIMITS, 'Ambient RF has no packet-level ground truth. Counts and scores describe candidate regions.',
                         'Only selected windows enter DSP and the model. Raw I/Q is discarded after processing.']}
    signal.signal(signal.SIGALRM, alarm_handler)
    signal.setitimer(signal.ITIMER_REAL, args.duration + 55)
    status_done = threading.Event()
    status_worker = None
    status_errors = []
    try:
        if args.status is not None:
            args.status.parent.mkdir(parents=True, exist_ok=True)
            publish_status(args.status, report, 'STARTING')
            status_worker = threading.Thread(target=monitor_status, daemon=True,
                                             args=(args.status, rows, report, status_done, status_errors))
            status_worker.start()
        run_pipeline(args, report, stats, rows)
    except (Exception, KeyboardInterrupt) as error:
        report['error'] = f'{type(error).__name__}: {error}'
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        status_done.set()
        if status_worker is not None:
            status_worker.join()
        report['finished_utc'] = utc()
        try:
            results = [json.loads(line) for line in rows.read_text().splitlines()] if rows.exists() else []
            report['ai_dsp_stats'] = summarize(results, stats)
            report['tiles_file'] = rows.name if rows.exists() else None
            report['capture_continuity_verified'] = stats['windows_captured'] > 0 and not any(
                stats[key] for key in ('overflows', 'timeouts', 'untimestamped_reads', 'timestamp_discontinuities'))
            if 'error' not in report:
                metrics = report['ai_dsp_stats']
                if not metrics['inferences_completed']:
                    report['error'] = 'No usable timestamp-verified tile was analyzed'
                else:
                    degraded = (not report['capture_continuity_verified'] or stats['windows_dropped_queue']
                                or metrics['not_completed_windows'] or metrics['unusable_windows'])
                    report['status'] = 'DEGRADED' if degraded else 'COMPLETE'
        finally:
            if args.status is not None:
                try:
                    publish_status(args.status, report, report['status'])
                except (OSError, ValueError) as error:
                    status_errors.append(str(error))
                report['status_publication_errors'] = status_errors
            report_text = json.dumps(report, indent=2, allow_nan=False) + '\n'
            (args.output / 'report.json').write_text(report_text)
            print(report_text, end='')
    return int(report['status'] != 'COMPLETE' or bool(status_errors))


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--worker':
        model_worker(int(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit(main())
