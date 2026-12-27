"""Pure acquisition evidence checks; item delivery does not prove RF continuity."""
from __future__ import annotations

import math


SETTINGS = ('sample_rate_sps', 'frequency_hz', 'rf_bandwidth_hz', 'gain_mode', 'gain')


def _numeric(value):
    if isinstance(value, bool):
        raise ValueError('Numeric readback required')
    try:
        number = float(str(value).split()[0])
    except (ValueError, TypeError, IndexError):
        raise ValueError('Invalid numeric readback') from None
    if not math.isfinite(number):
        raise ValueError('Finite numeric readback required')
    return number


def compare_readbacks(before, after):
    """Endpoint comparisons only; AGC gain changes are recorded, not stable-gain proof."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise ValueError('Two readbacks required')
    differences = {}
    for key in SETTINGS:
        if key not in before or key not in after:
            raise ValueError('Missing readback: ' + key)
        left, right = before[key], after[key]
        if key == 'gain_mode':
            same = str(left) == str(right)
        else:
            same = math.isclose(_numeric(left), _numeric(right), rel_tol=0, abs_tol=.01)
        if not same:
            differences[key] = {'before': left, 'after': right}
    manual = str(before['gain_mode']) == str(after['gain_mode']) == 'manual'
    critical = [key for key in differences if key != 'gain' or manual]
    return {'status': 'DRIFT' if critical else 'MATCHED_ENDPOINTS',
            'stable': not critical, 'changes': differences, 'critical_changes': critical,
            'manual_gain_unchanged': manual and 'gain' not in differences,
            'method': 'DEVICE_READBACK_BEFORE_AND_AFTER',
            'continuous_parameter_monitoring': False}


def delivery_quality(requested_samples, delivered_samples, *, overflow_events=None,
                     sample_counters=None, counter_stride=1):
    """Optional actual hardware counters establish only the supplied counter span.

    A GNU Radio stream offset or buffer number is not an RF sample counter and
    must not be passed here. Absence of counters/overflow instrumentation remains
    UNKNOWN, even when every requested item arrived at the application sink.
    """
    for value in (requested_samples, delivered_samples):
        if type(value) is not int or value < 0:
            raise ValueError('Nonnegative integer sample counts required')
    if overflow_events is not None and (type(overflow_events) is not int or overflow_events < 0):
        raise ValueError('Invalid measured overflow count')
    missing = None
    counter_status = 'UNAVAILABLE'
    if sample_counters is not None:
        if type(counter_stride) is not int or counter_stride < 1:
            raise ValueError('Positive counter stride required')
        counters = list(sample_counters)
        if not 2 <= len(counters) <= 1_000_000 or any(type(value) is not int or value < 0 for value in counters):
            raise ValueError('At least two bounded actual counters required')
        differences = [right-left for left, right in zip(counters, counters[1:])]
        if any(value <= 0 or value % counter_stride for value in differences):
            counter_status = 'INVALID_OR_RESET'
        else:
            missing = sum(value // counter_stride - 1 for value in differences)
            counter_status = 'GAPS_DETECTED' if missing else 'CONTIGUOUS_COUNTER_SPAN'
    exact = requested_samples == delivered_samples
    continuous = (requested_samples > 0 and exact and counter_status == 'CONTIGUOUS_COUNTER_SPAN' and overflow_events == 0)
    return {'requested_samples': requested_samples, 'delivered_samples': delivered_samples,
            'delivered_count_matches': exact,
            'overflow_events': overflow_events,
            'overflow_observation': 'UNAVAILABLE' if overflow_events is None else 'MEASURED',
            'sample_counter_status': counter_status, 'missing_counter_items': missing,
            'continuity_verified': continuous,
            'continuity_scope': 'SUPPLIED_COUNTER_SPAN_ONLY' if continuous else 'NOT_VERIFIED',
            'note': 'Complete application delivery alone does not exclude losses before the sink.'}


class StreamingArchive:
    """Nonblocking analysis queue; retains only three files created by this run.

    Queue misses describe application analysis drops, never radio overflows.
    Caller supplies a NEW empty folder and owns source lifecycle/timeouts.
    """
    def __init__(self, folder, chunk_samples=65536):
        from pathlib import Path
        import queue
        import threading
        from collections import deque
        if type(chunk_samples) is not int or not 2048 <= chunk_samples <= 1_048_576:
            raise ValueError('Bounded chunk size required')
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=False)
        self.chunk_samples = chunk_samples
        self.queue = queue.Queue(maxsize=3)
        self.files = deque()
        self.pending = []
        self.pending_size = 0
        self.received = 0
        self.queued = 0
        self.dropped = 0
        self.archived = 0
        self.nonfinite = 0
        self.rails = 0
        self.peak = 0.0
        self.power_sum = 0.0
        self.error = None
        self.closed = False
        self._thread = threading.Thread(target=self._worker, name='doram-stream-archive', daemon=True)
        self._thread.start()

    def feed(self, values):
        import numpy as np
        import queue
        if self.closed:
            raise ValueError('Stream archive closed')
        values = np.asarray(values)
        if values.ndim != 1 or not np.iscomplexobj(values):
            raise ValueError('Complex one-dimensional samples required')
        finite = np.isfinite(values)
        self.nonfinite += int((~finite).sum())
        self.received += int(values.size)
        if finite.all():
            self.rails += int(((np.abs(values.real) >= .999) | (np.abs(values.imag) >= .999)).sum())
            if values.size:
                self.peak = max(self.peak, float(max(np.abs(values.real).max(), np.abs(values.imag).max())))
                self.power_sum += float(np.sum(np.abs(values) ** 2, dtype=np.float64))
        offset = 0
        while offset < values.size:
            count = min(self.chunk_samples - self.pending_size, values.size-offset)
            self.pending.append(np.array(values[offset:offset+count], dtype=np.complex64, copy=True))
            self.pending_size += count
            offset += count
            if self.pending_size == self.chunk_samples:
                chunk = np.concatenate(self.pending)
                self.pending, self.pending_size = [], 0
                try:
                    self.queue.put_nowait((self.received-values.size+offset-self.chunk_samples, chunk))
                    self.queued += 1
                except queue.Full:
                    self.dropped += 1

    def _worker(self):
        import hashlib
        import json
        import numpy as np
        while True:
            item = self.queue.get()
            try:
                if item is None:
                    return
                start, values = item
                path = self.folder / ('chunk_%012d.npy' % start)
                np.save(path, values, allow_pickle=False)
                record = {'stream_sample_start': start, 'sample_count': int(values.size),
                          'iq_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                          'mode': 'REAL', 'sample_start_kind': 'APPLICATION_OFFSET_NOT_RF_COUNTER'}
                path.with_suffix('.json').write_text(json.dumps(record, indent=2))
                self.files.append(path)
                self.archived += 1
                while len(self.files) > 3:
                    old = self.files.popleft()
                    old.unlink()
                    old.with_suffix('.json').unlink()
            except Exception as error:
                self.error = str(error)
            finally:
                self.queue.task_done()

    def close(self):
        if not self.closed:
            self.closed = True
            import queue
            try:
                self.queue.put(None, timeout=5)
            except queue.Full:
                self.error = 'Archive queue did not drain in 5 seconds'
                return self.snapshot()
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                self.error = 'Archive worker did not stop in 10 seconds'
        return self.snapshot()

    def snapshot(self):
        import math
        denominator = self.received or 1
        return {'received_application_samples': self.received,
                'chunk_samples': self.chunk_samples, 'queued_analysis_chunks': self.queued,
                'dropped_analysis_chunks': self.dropped,
                'trailing_unarchived_samples': self.pending_size,
                'archived_chunks_written': self.archived,
                'retained_iq_files': [str(path) for path in self.files],
                'archive_error': self.error, 'nonfinite_samples': self.nonfinite,
                'near_scale_limit_fraction': self.rails / denominator,
                'clipping_detected': self.rails / denominator > .001,
                'peak_component_absolute': self.peak,
                'mean_power_relative_db': 10*math.log10(max(self.power_sum/denominator, 1e-30)),
                'overflow_events': None, 'continuity_verified': False,
                'sample_counter_status': 'UNAVAILABLE',
                'storage_policy': 'THREE_RECENT_ANALYSIS_CHUNKS_ONLY',
                'note': 'One persistent graph; application offsets do not prove RF continuity. Queue drops are not USB/RF overflow counts.'}
