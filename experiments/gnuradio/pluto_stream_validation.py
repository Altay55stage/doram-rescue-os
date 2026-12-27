"""Bounded single-source streaming validation; external process timeout required.

Only three recent analysis chunks are retained. This is not a full raw recording.
No device/person identification; actual RF/USB loss counters are unavailable.
"""
import argparse
import gc
import fcntl
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'services/sdr-engine'))
from acquisition_quality import StreamingArchive, compare_readbacks, delivery_quality


def make_archive_sink(archive):
    from gnuradio import gr

    class ArchiveSink(gr.sync_block):
        def __init__(self):
            gr.sync_block.__init__(self, name='Bounded nonblocking analysis',
                                   in_sig=[np.complex64], out_sig=None)

        def work(self, inputs, outputs):
            archive.feed(inputs[0])
            return len(inputs[0])

    return ArchiveSink()


def _acquire_stream(args):
    from gnuradio import blocks, gr, iio
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from pluto_rx_probe import read_settings
    uri = args.uri or iio.get_pluto_uri()
    if not uri:
        raise RuntimeError('No Pluto discovered')
    before = read_settings(uri)
    requested = int(float(before['sample_rate_sps']) * args.seconds)
    archive = graph = source = head = sink = None
    try:
        archive = StreamingArchive(args.output / 'chunks')
        graph = gr.top_block('DORaM persistent receive-only streaming validation')
        source = iio.fmcomms2_source_fc32(uri, [True, True], 32768)
        head = blocks.head(gr.sizeof_gr_complex, requested)
        sink = make_archive_sink(archive)
        graph.connect(source, head, sink)
        started_utc = datetime.now(timezone.utc).isoformat()
        started = time.monotonic()
        graph.start()
        graph.wait()
        elapsed = time.monotonic() - started
    finally:
        cleanup_errors = []
        if graph is not None:
            for method in ('stop', 'wait', 'disconnect_all'):
                try:
                    getattr(graph, method)()
                except Exception as error:
                    cleanup_errors.append(method + ': ' + str(error))
        if archive is not None:
            try:
                stats = archive.close()
            except Exception as error:
                cleanup_errors.append('archive: ' + str(error))
        sink = head = source = graph = None
        gc.collect()
        if cleanup_errors:
            raise RuntimeError('Stream cleanup failed: ' + '; '.join(cleanup_errors))
    after = read_settings(uri)
    settings = compare_readbacks(before, after)
    delivery = delivery_quality(requested, stats['received_application_samples'])
    result = {'mode': 'REAL', 'started_utc': started_utc, 'ended_utc': datetime.now(timezone.utc).isoformat(),
              'profile': args.profile, 'device_readback': before, 'device_readback_after': after,
              'settings_check': settings, 'delivery_quality': delivery, 'stream': stats,
              'wall_s': elapsed, 'nominal_duration_s': requested/float(before['sample_rate_sps']),
              'application_delivery_rate_sps': stats['received_application_samples']/elapsed,
              'persistent_source_instances': 1,
              'status': 'COMPLETED' if settings['stable'] and delivery['delivered_count_matches'] and not stats['archive_error'] and not stats['nonfinite_samples'] else 'REJECTED',
              'limitations': ['A sample count at a sink does not measure losses in the radio or USB.',
                              'No hardware sample counter or overflow instrumentation available.',
                              'Only three recent chunks retained; analysis queue misses counted separately.',
                              'No target source was identified; no human or device localization.']}
    return result


def run_stream(args, *, lock_path=None, runner=None):
    """Hold the same nonblocking process lock as the observer and cross-check.

    Errors, including a busy receiver, are retained without opening hardware or
    retrying. An external process deadline remains required for native hangs.
    """
    args.output = Path(args.output).resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    target = args.output / 'stream-validation.json'
    result = {'mode': 'REAL', 'status': 'STARTING', 'stage': 'ACQUIRING_LOCK',
              'created_utc': datetime.now(timezone.utc).isoformat(),
              'rf_policy': 'PRESERVE_RF_NO_SETTERS'}
    def save():
        temporary = args.output / 'stream-validation.json.tmp'
        temporary.write_text(json.dumps(result, indent=2, allow_nan=False))
        temporary.replace(target)
    save()
    process_lock = None
    try:
        lock_path = Path(lock_path or Path(__file__).resolve().parents[2] / 'data/pluto/acquisition.lock')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        process_lock = lock_path.open('a+b')
        fcntl.flock(process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result['acquisition_lock'] = str(lock_path)
        result['stage'] = 'ACQUIRING_STREAM'
        save()
        result.update((runner or _acquire_stream)(args))
    except Exception as error:
        result.update(status='FAILED', error=str(error))
    finally:
        if process_lock is not None:
            process_lock.close()
        result['completed_utc'] = datetime.now(timezone.utc).isoformat()
        save()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uri', default='')
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--profile', choices=('preserve',), default='preserve')
    parser.add_argument('--output', type=Path, required=True, help='NEW folder; existing paths refused')
    args = parser.parse_args()
    if not 0.1 <= args.seconds <= 30:
        parser.error('seconds must be between 0.1 and 30')
    result = run_stream(args)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result['status'] == 'COMPLETED' else 2


if __name__ == '__main__':
    raise SystemExit(main())
