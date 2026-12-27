"""Live handoff tests use an isolated deterministic worker, with no RF or MPS."""

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import tempfile
import textwrap
import time
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/signal-processing'))
from live_torchsig_consumer import LiveTorchSigConsumer, SAMPLES, checked_capture, read_tile
from pretrained_rf import MODEL_SHA256


class LiveTorchSigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.archive = self.root / 'data/b200mini/controlled-aa/iq.npy'
        self.archive.parent.mkdir(parents=True)
        np.save(self.archive, np.ones(SAMPLES, dtype=np.complex64), allow_pickle=False)
        self.proof = {'mode': 'REAL', 'operation': 'CAPTURE', 'backend': 'UHD', 'status': 'COMPLETE',
                      'receive_only': True, 'sample_count': SAMPLES,
                      'settings': {'frequency_hz': 5_220_000_000, 'sample_rate_sps': 10_000_000,
                                   'antenna_port': 'RX2'},
                      'quality': {'continuity_verified': True, 'clipping_detected': False,
                                  'uhd_metadata_errors': 0},
                      'iq_path': str(self.archive.relative_to(self.root)),
                      'iq_sha256': hashlib.sha256(self.archive.read_bytes()).hexdigest(),
                      'captured_utc': datetime.now(timezone.utc).isoformat(),
                      'connection_id': 'test-connection'}

    def test_requires_real_eligible_current_rx2_and_exact_sample_rate(self):
        self.assertIsNotNone(checked_capture(self.proof))
        changes = (
            {'mode': 'REPLAY'},
            {'mode': 'SIMULATED'},
            {'receive_only': False},
            {'settings': {**self.proof['settings'], 'sample_rate_sps': 4e6}},
            {'settings': {**self.proof['settings'], 'antenna_port': 'TX/RX'}},
            {'quality': {**self.proof['quality'], 'continuity_verified': False}},
            {'quality': {**self.proof['quality'], 'clipping_detected': True}},
            {'captured_utc': (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()},
            {'captured_utc': datetime.now().isoformat()},
            {'iq_path': 'data/b200mini/../old/iq.npy'},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(checked_capture(self.proof | change))

    def test_does_not_consume_tampered_archive_or_symlink(self):
        receipt = checked_capture(self.proof)
        self.assertEqual(len(read_tile(self.root, receipt)), SAMPLES * 8)
        with self.archive.open('r+b') as out:
            out.seek(-1, 2)
            out.write(b'\xff')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            read_tile(self.root, receipt)
        renamed = self.archive.with_name('before.npy')
        self.archive.rename(renamed)
        self.archive.symlink_to(renamed)
        with self.assertRaisesRegex(ValueError, 'path or size invalid'):
            read_tile(self.root, receipt)

    def test_missing_optional_runtime_does_not_publish_inference(self):
        consumer = LiveTorchSigConsumer(self.root)
        self.addCleanup(consumer.stop)
        self.assertTrue(consumer.submit(self.proof))
        deadline = time.monotonic() + 2
        while consumer.snapshot()['status'] == 'STARTING' and time.monotonic() < deadline:
            time.sleep(.025)
        state = consumer.snapshot()
        self.assertEqual(state['status'], 'MODEL_UNAVAILABLE')
        self.assertIsNone(state['latest'])
        self.assertEqual(state['completed'], 0)

    def test_bound_worker_result_and_lifecycle(self):
        runtime = self.root / '.venv-ai/bin/python'
        runtime.parent.mkdir(parents=True)
        runtime.symlink_to(Path(sys.executable).resolve())
        worker = self.root / 'services/signal-processing/live_torchsig_worker.py'
        worker.parent.mkdir(parents=True)
        worker.write_text(textwrap.dedent(rf'''
            import hashlib, json, socket, sys, time
            with socket.socket(fileno=int(sys.argv[1])) as wire, wire.makefile('rb') as request:
                time.sleep(.2)
                wire.sendall((json.dumps({{'device': 'mps', 'model_sha256': '{MODEL_SHA256}'}})+'\n').encode())
                while header := request.readline():
                    raw = request.read({SAMPLES * 8})
                    reply = {{'status': 'ANALYZED_RESEARCH_ONLY', 'raw_iq_sha256': hashlib.sha256(raw).hexdigest(),
                              'model_region_count': 0, 'regions': [], 'predict_ms': 4.5}}
                    wire.sendall((json.dumps(reply)+'\n').encode())
        '''))
        consumer = LiveTorchSigConsumer(self.root)
        self.addCleanup(consumer.stop)
        self.assertTrue(consumer.submit(self.proof))
        self.assertFalse(consumer.submit(self.proof))
        newer = self.proof | {'captured_utc': datetime.now(timezone.utc).isoformat()}
        self.assertTrue(consumer.submit(newer))
        deadline = time.monotonic() + 4
        while consumer.snapshot()['latest'] is None and time.monotonic() < deadline:
            time.sleep(.025)
        state = consumer.snapshot()
        self.assertEqual(state['status'], 'LIVE', state)
        self.assertEqual(state['superseded'], 1)
        self.assertEqual(state['completed'], 1)
        self.assertEqual(state['predict_ms']['median'], 4.5)
        self.assertEqual(state['latest']['iq_sha256'], self.proof['iq_sha256'])
        self.assertEqual(state['latest']['captured_utc'], newer['captured_utc'])
        self.assertFalse(state['latest']['field_validated'])
        self.assertFalse(consumer.submit(newer | {'mode': 'REPLAY'}))
        consumer.stop()
        self.assertIsNone(consumer.snapshot()['latest'])
        self.assertEqual(consumer.snapshot()['status'], 'STOPPED')
        self.assertFalse(consumer.submit(self.proof))
        self.assertTrue(consumer.start())
        self.assertEqual(consumer.snapshot()['completed'], 0)
