import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for component in ('report-engine', 'experiment-engine', 'edge-agent'):
    sys.path.insert(0, str(ROOT / 'services' / component))
from experiment_engine import record_experiment, sha256_file
from report_engine import generate_report
from edge_agent import validate_endpoint


class ExperimentReportsTests(unittest.TestCase):
    def record(self):
        return {'id': 'test', 'created_utc': '2026-11-05T00:00:00+00:00',
                'mode': 'SIMULATED', 'samples': 16,
                'config': {'sample_rate_sps': 16, 'duration_s': 1, 'antenna_port': 'RX2'},
                'analysis': {'frequency_hz': [100e6, 100000100, 100000200],
                             'power_db': [-80, -50, -70], 'noise_db': -80}}

    def test_hashes_and_repeatable_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            raw = folder / 'capture.iq.complex64'
            raw.write_bytes(bytes(range(128)))
            result = record_experiment(folder, self.record())
            self.assertEqual(result['raw_sha256'][raw.name], sha256_file(raw))
            first = (folder / 'manifest.json').read_bytes()
            record_experiment(folder, self.record())
            self.assertEqual(first, (folder / 'manifest.json').read_bytes())
            self.assertEqual(raw.read_bytes(), bytes(range(128)))

    def test_partial_capture_not_complete(self):
        with tempfile.TemporaryDirectory() as temporary:
            record = self.record()
            record['samples'] = 4
            self.assertEqual(record_experiment(Path(temporary), record)['status'], 'INCOMPLETE')
            record['stopped'] = True
            self.assertEqual(record_experiment(Path(temporary), record)['status'], 'STOPPED')

    def test_outside_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder = root / 'run'
            folder.mkdir()
            (root / 'outside.bin').write_bytes(b'private')
            (folder / 'capture.bin').symlink_to(root / 'outside.bin')
            with self.assertRaises(ValueError):
                record_experiment(folder, self.record())

    def test_report_escapes_input_and_real_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            record = self.record()
            record['id'] = '<script>alert(1)</script>'
            with patch('report_engine.shutil.which', return_value=None), patch('report_engine._matplotlib_pdf', return_value=False):
                files = generate_report(record, folder)
            self.assertEqual({file.name for file in files}, {'report.md', 'report.html', 'spectrum.svg'})
            page = (folder / 'report.html').read_text()
            self.assertNotIn('<script>', page)
            self.assertIn('&lt;script&gt;', page)
            self.assertIn('SIMULATED', page)
            self.assertIn('PDF non généré', page)
            self.assertFalse((folder / 'report.pdf').exists())
            self.assertIn('100.00000 MHz', (folder / 'spectrum.svg').read_text())

    def test_unknown_data_does_not_create_chart(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch('report_engine.shutil.which', return_value=None), patch('report_engine._matplotlib_pdf', return_value=False):
                files = generate_report({'id': 'empty'}, Path(temporary))
            self.assertEqual({file.name for file in files}, {'report.md', 'report.html'})
            self.assertIn('UNKNOWN', (Path(temporary) / 'report.md').read_text())

    def test_matplotlib_pdf_contains_text_pages_and_recorded_chart(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            with patch('report_engine.shutil.which', return_value=None):
                files = generate_report(self.record(), folder)
            self.assertIn(folder / 'report.pdf', files)
            payload = (folder / 'report.pdf').read_bytes()
            self.assertTrue(payload.startswith(b'%PDF-'))
            self.assertTrue(payload.rstrip().endswith(b'%%EOF'))
            counts = [int(value) for value in re.findall(rb'/Count (\d+)', payload)]
            self.assertTrue(any(value >= 2 for value in counts), 'scientific text and spectrum pages required')
            self.assertIn('Matplotlib PDF', (folder / 'report.html').read_text())
            self.assertNotIn('PDF non généré', (folder / 'report.md').read_text())

    def test_nonfinite_record_rejected_without_partial_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            record = self.record()
            record['quality'] = {'noise': float('nan')}
            with self.assertRaises(ValueError):
                record_experiment(Path(temporary), record)
            self.assertFalse((Path(temporary) / 'record.json').exists())

    def test_edge_loopback_only(self):
        self.assertEqual(validate_endpoint('http://127.0.0.1:8765/'), 'http://127.0.0.1:8765')
        for endpoint in ('http://example.com', 'https://127.0.0.1', 'http://user:secret@127.0.0.1', 'http://192.168.1.4'):
            with self.assertRaises(ValueError):
                validate_endpoint(endpoint)


if __name__ == '__main__':
    unittest.main()
