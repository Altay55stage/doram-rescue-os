"""Process exclusivity for standalone streaming, without radio contexts."""
import fcntl
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('stream_lock_under_test',ROOT/'experiments/gnuradio/pluto_stream_validation.py')
stream=importlib.util.module_from_spec(spec)
spec.loader.exec_module(stream)


class StreamLock(unittest.TestCase):
    def test_busy_lock_does_not_discover_or_acquire(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);lock_path=base/'acquisition.lock'
            runner=Mock(side_effect=AssertionError('RF must not be accessed'))
            with lock_path.open('a+b') as held:
                fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
                result=stream.run_stream(SimpleNamespace(output=base/'busy'),lock_path=lock_path,runner=runner)
            self.assertEqual(result['status'],'FAILED')
            self.assertEqual(result['stage'],'ACQUIRING_LOCK')
            runner.assert_not_called()
            saved=json.loads((base/'busy/stream-validation.json').read_text())
            self.assertEqual(saved['status'],'FAILED')

    def test_lock_held_for_runner_and_released_after_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);lock_path=base/'acquisition.lock'
            def runner(args):
                with lock_path.open('a+b') as challenger:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(challenger,fcntl.LOCK_EX|fcntl.LOCK_NB)
                raise RuntimeError('fixture capture failed')
            result=stream.run_stream(SimpleNamespace(output=base/'failed'),lock_path=lock_path,runner=runner)
            self.assertEqual(result['status'],'FAILED')
            self.assertEqual(result['error'],'fixture capture failed')
            with lock_path.open('a+b') as free:
                fcntl.flock(free,fcntl.LOCK_EX|fcntl.LOCK_NB)

    def test_existing_evidence_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            base=Path(temporary);folder=base/'existing';folder.mkdir()
            evidence=folder/'stream-validation.json';evidence.write_text('historical')
            runner=Mock()
            with self.assertRaises(FileExistsError):
                stream.run_stream(SimpleNamespace(output=folder),lock_path=base/'lock',runner=runner)
            self.assertEqual(evidence.read_text(),'historical')
            runner.assert_not_called()
