"""Reproducible replay/report boundaries without a radio."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/shared'))
import runtime
from rescue_workflow import RescueWorkflow


class Workflow(unittest.TestCase):
    def fixture(self, root):
        folder = root / 'data/pluto/capture-test'
        folder.mkdir(parents=True)
        rng = np.random.default_rng(16)
        samples = (.001*(rng.normal(size=65536)+1j*rng.normal(size=65536))).astype(np.complex64)
        path = folder / 'iq.npy'
        np.save(path, samples)
        return {'iq_path': str(path.relative_to(root)), 'iq_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                'sample_count': samples.size, 'captured_utc': '2026-12-08T19:00:00+00:00',
                'settings': {'frequency_hz': 2.4e9, 'sample_rate_sps': 4e6, 'rf_bandwidth_hz': 4e6},
                'quality': {'clipping_detected': False}, 'spectrum': {'frequency_hz': [], 'power_relative_db': []}}

    def test_preservation_is_hash_verified_and_original_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); latest = self.fixture(root); workflow = RescueWorkflow(root)
            path = root / latest['iq_path']; original = path.read_bytes()
            archived, values = workflow.preserve_capture(latest)
            self.assertEqual(values.size, 65536)
            self.assertEqual((root / archived['iq_path']).read_bytes(), original)
            self.assertEqual(path.read_bytes(), original)
            bad = {**latest, 'iq_sha256': 'wrong'}
            with self.assertRaises(ValueError):
                workflow.preserve_capture(bad)
            with self.assertRaises(ValueError):
                workflow.preserve_capture({**latest, 'iq_path': '/etc/hosts'})

    def test_replay_survives_original_deletion_and_refuses_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);latest=self.fixture(root);workflow=RescueWorkflow(root)
            metadata, _=workflow.preserve_capture(latest)
            (root/latest['iq_path']).unlink()
            with patch.object(workflow, '_report_demo', return_value={'mode':'REPLAY'}):
                result=workflow.demo('REPLAY')
            self.assertEqual(result['mode'],'REPLAY')
            self.assertIsNone(result['estimate'])
            self.assertEqual(result['characterization']['mode'],'REPLAY')
            self.assertEqual(result['capture']['iq_sha256'],latest['iq_sha256'])
            (root/metadata['iq_path']).write_bytes(b'changed')
            with self.assertRaises(ValueError):
                workflow.demo('REPLAY')

    def test_simulation_does_not_read_rf_and_report_requires_matching_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            workflow=RescueWorkflow(Path(temporary))
            with patch.object(workflow,'preserve_capture', side_effect=AssertionError('RF not allowed')), \
                 patch.object(workflow,'_report_demo',return_value={'mode':'SIMULATED'}):
                result=workflow.demo('SIMULATED')
            self.assertEqual(result['mode'],'SIMULATED')
            self.assertTrue(result['samples'])
            with self.assertRaises(ValueError):
                workflow.report({},'REPLAY')
            with self.assertRaises(ValueError):
                workflow.demo('REAL')
            workflow.lock.acquire()
            try:
                with self.assertRaises(BlockingIOError):
                    workflow.demo('SIMULATED')
            finally:
                workflow.lock.release()

    def test_b200mini_report_uses_its_own_archived_iq(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = self.fixture(root)
            radio = root / 'data/b200mini/controlled-fixture'
            radio.mkdir(parents=True)
            path = radio / 'iq.npy'
            path.write_bytes((root / fixture['iq_path']).read_bytes())
            proof = {**fixture, 'iq_path': str(path.relative_to(root)), 'mode': 'REAL',
                     'serial': '0000000', 'connection_id': 'old'}
            workflow = RescueWorkflow(root)
            lab = {'active_receiver': 'b200mini', 'radio': {'latest': fixture},
                   'controlled_b200mini': {'latest': proof, 'connected': True, 'connection_id': 'new'},
                   'b200mini_observation': {'status': 'PAUSED', 'running': False}}
            with patch.object(workflow, '_write_report', side_effect=lambda record: record):
                report = workflow.report(lab)
            self.assertEqual(report['hardware']['receiver'], 'USRP B200mini')
            self.assertTrue(report['hardware']['stale'])
            self.assertTrue(report['raw_files']['preserved'])
            self.assertEqual(report['raw_files']['original_path'], proof['iq_path'])
            with self.assertRaises(ValueError):
                workflow.preserve_capture({**proof, 'mode': 'SIMULATED'})

    def test_offline_real_report_does_not_claim_observations(self):
        with tempfile.TemporaryDirectory() as temporary:
            workflow=RescueWorkflow(Path(temporary))
            def save(record):
                self.assertEqual(record['status'],'UNAVAILABLE')
                self.assertFalse(record['raw_files']['preserved'])
                self.assertIsNone(record['samples'])
                return {'mode':record['mode']}
            with patch.object(workflow,'_write_report',side_effect=save):
                self.assertEqual(workflow.report({'radio':{'status':'UNAVAILABLE'}})['mode'],'REAL')


if __name__ == '__main__':
    unittest.main()
