"""Process-boundary laboratory tests; synthetic subprocesses, no RF device."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'services/experiment-engine'))
from gnuradio_jobs import GNUradioJobs


class Observer:
    def __init__(self, stuck=False):
        self.running = True
        self.stuck = stuck
        self.stops = []

    def stop(self, wait=True):
        self.stops.append(wait)
        if not self.stuck:
            self.running = False

    def snapshot(self):
        return {'running': self.running}


class FakeCommandJobs(GNUradioJobs):
    script = ''

    def _command(self, action, folder):
        if self.script:
            return [sys.executable, '-c', self.script]
        receipt = folder/('preparation.json' if action == 'prepare' else 'capture/validation.json')
        payload = ({'status':'READY', 'hardware_opened':False} if action == 'prepare' else
                   {'status':'RECORDED', 'settings_preserved':True, 'rf_policy':'PRESERVE_RF_NO_SETTERS'})
        return [sys.executable, '-c', 'import pathlib,json; p=pathlib.Path('+repr(str(receipt))+');p.parent.mkdir(parents=True,exist_ok=True);p.write_text('+repr(json.dumps(payload))+')']


class GNUradioJobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.observer = Observer()

    def wait(self, manager):
        manager.thread.join(timeout=4)
        self.assertFalse(manager.thread.is_alive())
        return manager.snapshot()

    def test_prepare_is_async_offline_and_persists_without_stopping_receiver(self):
        manager = FakeCommandJobs(self.root, self.observer)
        manager.action('prepare')
        result = self.wait(manager)
        self.assertEqual(result['status'], 'READY')
        self.assertEqual(result['mode'], 'OFFLINE_PREPARATION')
        self.assertEqual(self.observer.stops, [])
        self.assertFalse(result['evidence']['hardware_opened'])
        self.assertEqual(GNUradioJobs(self.root, self.observer).snapshot()['id'], result['id'])

    def test_real_job_stops_before_capture_and_requires_preservation_receipt(self):
        manager = FakeCommandJobs(self.root, self.observer)
        manager.action('run')
        result = self.wait(manager)
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['mode'], 'REAL')
        self.assertEqual(self.observer.stops, [False])
        self.assertFalse(result['observer_resumed'])
        self.assertEqual(result['retries'], 0)
        self.assertTrue((self.root/result['validation_path']).is_file())

    def test_concurrent_rejected_cancel_terminates_process_group(self):
        manager = FakeCommandJobs(self.root, self.observer)
        # A long child and descendant are both in the manager-owned group.
        manager.script = 'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"]);time.sleep(30)'
        manager.action('prepare')
        with self.assertRaises(BlockingIOError):
            manager.action('run')
        deadline = time.monotonic()+2
        while manager.process is None and time.monotonic()<deadline:
            time.sleep(.01)
        process = manager.process
        self.assertIsNotNone(process)
        manager.action('cancel')
        result = self.wait(manager)
        self.assertEqual(result['status'], 'CANCELLED')
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.observer.stops, [])

    def test_timeout_does_not_retry_or_claim_completed(self):
        manager = FakeCommandJobs(self.root, self.observer, timeout_s=.15)
        manager.script = 'import time;time.sleep(30)'
        manager.action('run')
        result = self.wait(manager)
        self.assertEqual(result['status'], 'FAILED')
        self.assertIn('Délai', result['error'])
        self.assertEqual(result['retries'], 0)
        self.assertEqual(len(list(manager.base.glob('job_*'))), 1)

    def test_cannot_launch_when_observer_will_not_stop(self):
        manager = FakeCommandJobs(self.root, Observer(stuck=True), timeout_s=.15)
        manager.action('run')
        result = self.wait(manager)
        self.assertEqual(result['status'], 'FAILED')
        self.assertNotIn('command', result)
        self.assertIsNone(manager.process)

    def test_nonzero_and_missing_evidence_are_failures(self):
        for script in ('raise SystemExit(2)', 'pass'):
            manager = FakeCommandJobs(self.root, self.observer)
            manager.script = script
            manager.action('run')
            self.assertEqual(self.wait(manager)['status'], 'FAILED')

    def test_real_command_has_no_reconfiguration_option_and_preparation_is_not_executed_graph(self):
        manager = GNUradioJobs(self.root, self.observer)
        command = manager._command('run', manager.base/'fixture')
        self.assertTrue(command[1].endswith('validate_recording.py'))
        self.assertEqual(command[2], '--output')
        self.assertEqual(len(command), 4)
        self.assertNotIn('set_samplerate', ' '.join(manager._command('prepare', manager.base/'fixture')))
        with self.assertRaises(ValueError):
            manager.action('anything')

    def test_restart_marks_unfinished_receipt_failed_without_launch(self):
        folder = self.root/'data/gnuradio_jobs/job_fixture'
        folder.mkdir(parents=True)
        (folder/'job.json').write_text(json.dumps({'id':'job_fixture','status':'RUNNING'}))
        result = GNUradioJobs(self.root, self.observer).snapshot()
        self.assertEqual(result['status'], 'FAILED')
        self.assertIn('redémarré', result['error'])
        self.assertEqual(self.observer.stops, [])


if __name__ == '__main__':
    unittest.main()
