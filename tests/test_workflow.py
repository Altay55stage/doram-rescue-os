"""HTTP capture -> replay -> scientific export integration, strictly simulated."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'apps' / 'api'))
import server


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='integration_', dir=ROOT / 'data')
        cls.old_runs, cls.old_reports = server.RUNS, server.REPORTS
        server.RUNS = Path(cls.temp.name) / 'runs'
        server.REPORTS = Path(cls.temp.name) / 'reports'
        server.RUNS.mkdir()
        server.REPORTS.mkdir()
        cls.httpd = server.LocalServer(('127.0.0.1', 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()
        server.RUNS, server.REPORTS = cls.old_runs, cls.old_reports
        cls.temp.cleanup()

    def request(self, method, path, obj=None):
        c = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=20)
        c.request(method, path, json.dumps(obj) if obj is not None else None, {'Content-Type': 'application/json'})
        response = c.getresponse()
        status, body = response.status, response.read()
        c.close()
        return status, json.loads(body)

    def wait(self, ident):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status, job = self.request('GET', '/api/jobs/' + ident)
            if job['status'] not in ('queued', 'running'):
                self.assertNotEqual(job['status'], 'failed', job.get('error'))
                return job
            time.sleep(.03)
        self.fail('job deadline exceeded')

    def test_capture_replay_and_report_integrity(self):
        code, response = self.request('POST', '/api/capture', {'mode': 'SIMULATED', 'duration_s': .1})
        self.assertEqual(code, 202)
        record = self.wait(response['job_id'])['result']
        self.assertEqual(record['mode'], 'SIMULATED')
        self.assertEqual(record['samples'], 100000)
        self.assertTrue(record['raw_sha256'])
        self.assertTrue(record['analysis']['waterfall'])
        status, replay = self.request('POST', '/api/replay', {'path': record['raw_path'], 'frequency_hz': record['config']['frequency_hz'], 'sample_rate_sps': record['config']['sample_rate_sps']})
        self.assertEqual(status, 202)
        replayed = self.wait(replay['job_id'])['result']
        self.assertEqual(replayed['mode'], 'SIMULATED')
        self.assertEqual(replayed['samples'], record['samples'])
        self.assertTrue(replayed['raw_files'][0]['sha256'])
        status, report = self.request('POST', '/api/reports', {'run_id': record['id']})
        self.assertEqual(status, 200, report)
        for name in report['files']:
            self.assertTrue((ROOT / name).is_file())
        md = next(ROOT / p for p in report['files'] if p.endswith('.md'))
        self.assertIn(next(iter(record['raw_sha256'].values())), md.read_text())

    def test_real_search_summary_never_counts_devices(self):
        calls = []
        def fake_acquisition(config, job):
            # This stub tests orchestration only; no RF validation is claimed.
            calls.append(config)
            ident = 'TEST_ONLY_' + str(len(calls))
            folder = server.RUNS / ident
            folder.mkdir()
            return {'id': ident, 'mode': 'REAL', 'samples': 10, 'requested_samples': 10,
                    'status': 'COMPLETE', 'config': config, 'quality': {},
                    'analysis': {'noise_db': -95},
                    'detection': {'methods': [{'method': 'robust_5sigma', 'event_count': 2, 'events': []}]}}
        with patch.object(server, 'acquire', side_effect=fake_acquisition):
            code, response = self.request('POST', '/api/search', {})
            self.assertEqual(code, 202)
            result = self.wait(response['job_id'])['result']
        self.assertEqual(len(calls), 6)
        self.assertTrue(all(config['mode'] == 'REAL' for config in calls))
        summary = result['search_summary']
        self.assertEqual(summary['energy_candidates'], 12)
        self.assertIsNone(summary['devices'])
        self.assertIsNone(summary['persons'])
        self.assertEqual(len(summary['slices']), 6)
        (ROOT / 'data' / 'experiments' / (result['campaign_id'] + '.json')).unlink()

    def test_sequential_campaign(self):
        code, response = self.request('POST', '/api/campaign', {'mode': 'SIMULATED', 'group': 'ble', 'duration_s': .05, 'sample_rate_sps': 200000, 'experiment': {'objective': 'Controlled software validation'}})
        self.assertEqual(code, 202)
        record = self.wait(response['job_id'])['result']
        self.assertEqual(len(record['campaign_runs']), 3)
        self.assertEqual(record['mode'], 'SIMULATED')
        self.assertEqual(record['experiment']['objective'], 'Controlled software validation')
        self.assertEqual(record['detection']['mode'], 'SIMULATED')
        # Campaign manifest is a new software-test artifact, removed with this test.
        manifest = ROOT / 'data' / 'experiments' / (record['campaign_id'] + '.json')
        self.assertEqual(json.loads(manifest.read_text())['status'], 'COMPLETE')
        manifest.unlink()

    def test_stop_and_exclusive_acquisition(self):
        code, response = self.request('POST', '/api/capture', {'mode': 'SIMULATED', 'duration_s': 2})
        self.assertEqual(code, 202)
        self.assertEqual(self.request('POST', '/api/capture', {'mode': 'SIMULATED'})[0], 409)
        self.assertEqual(self.request('POST', '/api/jobs/' + response['job_id'] + '/stop', {})[0], 200)
        job = self.wait(response['job_id'])
        self.assertEqual(job['status'], 'stopped')
        self.assertEqual(job['result']['status'], 'STOPPED')
        self.assertLess(job['result']['samples'], 2000000)

    def test_replay_refuses_unknown_metadata(self):
        raw = Path(self.temp.name) / 'unknown-provenance.complex64'
        raw.write_bytes(bytes(8))
        self.assertEqual(self.request('POST', '/api/replay', {'path': str(raw.relative_to(ROOT))})[0], 400)


if __name__ == '__main__':
    unittest.main()
