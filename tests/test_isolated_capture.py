import multiprocessing
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services' / 'sdr-engine'))
from isolated_capture import _wait, _terminate, capture_stream_isolated, IsolatedContinuousReceiver


def stalled_worker(connection):
    time.sleep(30)


def result_worker(connection):
    connection.send(('frame', {'samples': 7}))
    connection.send(('result', {'mode': 'REAL', 'samples': 9}))
    connection.close()


class IsolatedCaptureTests(unittest.TestCase):
    def run_worker(self, target):
        context = multiprocessing.get_context('spawn')
        parent, child = context.Pipe()
        process = context.Process(target=target, args=(child,))
        process.start()
        child.close()
        self.addCleanup(parent.close)
        self.addCleanup(_terminate, process)
        return context, process, parent

    def test_driver_stall_times_out_and_worker_is_reaped(self):
        context, process, connection = self.run_worker(stalled_worker)
        began = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, 'bounded'):
            _wait(process, connection, context.Event(), {'duration_s': .01},
                  threading.Event(), margin=.1)
        self.assertFalse(process.is_alive())
        self.assertLess(time.monotonic() - began, 4)

    def test_stop_reaps_even_nonresponsive_native_worker(self):
        context, process, connection = self.run_worker(stalled_worker)
        stop = threading.Event()
        stop.set()
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            _wait(process, connection, context.Event(), {'duration_s': 30}, stop)
        self.assertFalse(process.is_alive())

    def test_child_results_and_progress_reach_parent(self):
        context, process, connection = self.run_worker(result_worker)
        frames = []
        record = _wait(process, connection, context.Event(), {'duration_s': 1},
                       threading.Event(), on_frame=frames.append)
        self.assertEqual(record, {'mode': 'REAL', 'samples': 9})
        self.assertEqual(frames, [{'samples': 7}])

    def test_next_dwell_clears_cancel_and_yield_after_a_completed_reply(self):
        receiver = IsolatedContinuousReceiver.__new__(IsolatedContinuousReceiver)
        receiver._connection = Mock()
        receiver._process = Mock()
        receiver._cancel, receiver._yielding = threading.Event(), threading.Event()
        receiver._cancel.set()
        receiver._yielding.set()
        receiver._timeout_margin_s = 20
        def reply(*args, **kwargs):
            self.assertFalse(receiver._cancel.is_set())
            self.assertFalse(receiver._yielding.is_set())
            return {'status': 'COMPLETE'}
        with patch('isolated_capture._wait', side_effect=reply):
            self.assertEqual(receiver.receive({'duration_s': 1}, threading.Event()),
                             {'status': 'COMPLETE'})
        receiver._connection.send.assert_called_once_with(('receive', {'duration_s': 1}))

    def test_simulation_stays_deterministic_without_a_child(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch('multiprocessing.get_context', side_effect=AssertionError('no child')):
                result = capture_stream_isolated({'mode': 'SIMULATED', 'duration_s': .05},
                    Path(temporary), threading.Event())
        self.assertEqual(result['mode'], 'SIMULATED')
        self.assertEqual(result['status'], 'COMPLETE')


if __name__ == '__main__':
    unittest.main()
