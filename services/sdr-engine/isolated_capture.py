"""Spawned UHD owners: native driver stalls cannot hold the API process GIL.

IPC transports bounded acquisition summaries, never an inferred position. The
parent owns the shared radio lock until the child has exited (including kill).
"""
import multiprocessing
import time
from pathlib import Path


def _terminate(process):
    if process.is_alive():
        process.terminate()
        process.join(.5)
    if process.is_alive():
        process.kill()
        process.join(2)
    if process.is_alive():
        raise RuntimeError('Native radio worker could not be reaped; radio remains owned')


def _capture_worker(connection, config, folder, cancel):
    try:
        from sdr_engine import capture_stream
        record = capture_stream(config, Path(folder), cancel,
                                on_frame=lambda frame: connection.send(('frame', frame)))
        connection.send(('result', record))
    except BaseException as error:
        connection.send(('error', str(error)[:2000]))
    finally:
        connection.close()


def _weak_processor():
    from weak_signals import WeakSignalDetector
    detectors = {}
    previous = None
    def process(samples, center_hz, sample_rate_sps, gain_db):
        nonlocal previous
        key = round(center_hz)
        if key not in detectors:
            if len(detectors) >= 6:
                del detectors[next(iter(detectors))]
            detectors[key] = WeakSignalDetector(mode='REAL')
        detector = detectors[key]
        if previous != key:
            detector.mark_discontinuity()
        previous = key
        return detector.process(samples, center_hz, sample_rate_sps, gain_db)
    return process


def _receiver_worker(connection, cancel, yielding, use_weak):
    receiver = None
    try:
        from continuous_rx import ContinuousReceiver
        receiver = ContinuousReceiver(sample_processor=_weak_processor() if use_weak else None)
        while True:
            command, config = connection.recv()
            if command == 'close':
                break
            record = receiver.receive(config, cancel, yielding)
            connection.send(('result', record))
    except EOFError:
        pass
    except BaseException as error:
        connection.send(('error', str(error)[:2000]))
    finally:
        if receiver is not None:
            receiver.close()
        connection.close()


class IsolatedContinuousReceiver:
    """Persistent child UHD session, bounded startup/dwell and cancellation.

    ``sample_processor`` enables the application's built-in weak-signal detector
    inside the worker; arbitrary callbacks are deliberately not sent to a child.
    Injected receiver factories in LiveMonitor retain their original test seam.
    """
    def __init__(self, sample_processor=None, timeout_margin_s=20.):
        context = multiprocessing.get_context('spawn')
        self._connection, child = context.Pipe()
        self._cancel = context.Event()
        self._yielding = context.Event()
        self._process = context.Process(target=_receiver_worker,
            args=(child, self._cancel, self._yielding, sample_processor is not None), daemon=True)
        self._timeout_margin_s = timeout_margin_s
        self._process.start()
        child.close()

    def receive(self, config, stop_event, yield_event=None):
        self._cancel.clear()
        self._yielding.clear()
        self._connection.send(('receive', config))
        return _wait(self._process, self._connection, self._cancel, config,
                     stop_event, yield_event, self._yielding, margin=self._timeout_margin_s)

    def close(self):
        self._cancel.set()
        if self._process.is_alive():
            try:
                self._connection.send(('close', None))
            except (BrokenPipeError, OSError):
                pass
            self._process.join(.3)
        _terminate(self._process)
        self._connection.close()


def _wait(process, connection, cancel, config, stop_event, yield_event=None,
          yielding=None, on_frame=None, margin=20.):
    deadline = time.monotonic() + float(config['duration_s']) + margin
    cancelled_at = None
    while True:
        if stop_event.is_set() or (yield_event is not None and yield_event.is_set()):
            cancel.set()
            if yielding is not None:
                yielding.set()
            if cancelled_at is None:
                cancelled_at = time.monotonic()
            if time.monotonic() - cancelled_at > 1.:
                _terminate(process)
                raise RuntimeError('Native radio acquisition cancelled; worker terminated')
        if time.monotonic() >= deadline:
            _terminate(process)
            raise TimeoutError('Native radio worker exceeded bounded startup/acquisition deadline')
        if connection.poll(.05):
            try:
                kind, payload = connection.recv()
            except EOFError as error:
                raise RuntimeError('Native radio worker exited without a result') from error
            if kind == 'result':
                return payload
            if kind == 'error':
                raise RuntimeError(payload)
            if kind == 'frame' and on_frame is not None:
                on_frame(payload)
        elif not process.is_alive():
            raise RuntimeError('Native radio worker exited without a result')


def capture_stream_isolated(config, folder, stop_event, on_frame=None):
    """Keep deterministic simulation local; isolate every REAL UHD recording."""
    from sdr_engine import capture_stream, validate_config
    config = validate_config(config)
    if config['mode'] != 'REAL':
        return capture_stream(config, folder, stop_event, on_frame=on_frame)
    context = multiprocessing.get_context('spawn')
    connection, child = context.Pipe()
    cancel = context.Event()
    process = context.Process(target=_capture_worker,
        args=(child, config, str(folder), cancel), daemon=True)
    process.start()
    child.close()
    try:
        return _wait(process, connection, cancel, config, stop_event, on_frame=on_frame)
    finally:
        cancel.set()
        process.join(.3)
        _terminate(process)
        connection.close()
