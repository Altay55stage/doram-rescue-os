"""Guard bounded downloads, SRS provenance, and non-oracle replay metrics."""
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('nvidia_isac_replay', ROOT / 'experiments/nvidia_isac_replay.py')
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


class Response:
    def __init__(self, status=206, content_range='bytes 0-3/10609415192', body=b'E3RT'):
        self.status = status
        self.headers = {'Content-Range': content_range}
        self.body = body
        self.read_called = False
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, n):
        self.read_called = True
        return self.body[:n]


class NvidiaReplayTests(unittest.TestCase):
    def test_exact_bounded_range(self):
        response = Response()
        data, _ = replay.read_range('https://example.invalid/trace', 0, 3, lambda *a, **k: response)
        self.assertEqual(data, b'E3RT')

    def test_ignored_range_rejected_before_body_read(self):
        for response in (Response(status=200), Response(content_range='bytes 4-7/10609415192')):
            with self.assertRaises(ValueError):
                replay.read_range('https://example.invalid/trace', 0, 3, lambda *a, **k: response)
            self.assertFalse(response.read_called)

    def test_oversized_download_never_opens_connection(self):
        with patch.object(replay.urllib.request, 'urlopen', side_effect=AssertionError('network')):
            with self.assertRaises(ValueError):
                replay.read_range('https://example.invalid/trace', 0, replay.MAX_DOWNLOAD_BYTES)

    def test_bad_lengths_rejected(self):
        for body in (b'E3', b'E3RTx'):
            with self.assertRaises(ValueError):
                replay.read_range('https://example.invalid/trace', 0, 3, lambda *a, **k: Response(body=body))

    def test_wifi_array_cannot_become_srs_replay(self):
        for data in (b'\x93NUMPY' + b'0' * 64, b'\xd4\xc3\xb2\xa1' + b'0' * 64):
            with self.assertRaisesRegex(ValueError, 'Only NVIDIA'):
                replay.validate_trace_bytes(data)

    def test_real_excerpt_integrity_and_truncation(self):
        path = replay.OUTPUT / 'segment.trace'
        if not path.exists():
            self.skipTest('Optional real excerpt not downloaded')
        data = path.read_bytes()
        self.assertEqual(replay.validate_trace_bytes(data), 196)
        manifest = json.loads((replay.OUTPUT / 'manifest.json').read_text())
        self.assertEqual(replay.sha256(data), manifest['trace_sha256'])
        self.assertLess(manifest['downloaded_bytes'], 64 * 1024 * 1024)
        self.assertFalse(manifest['whole_trace_hash_verified'])
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            replay.validate_trace_bytes(data[:-1])

    def test_tracks_use_no_truth(self):
        frames = [dict(time_s=t, detections=[dict(range_m=10 + t, range_rate_mps=1)],
                       ground_truth=[dict(target='wrong', range_m=1000, range_rate_mps=100)]) for t in (0, .1, .2)]
        tracks = replay.associate_tracks(frames)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(len(tracks[0]['points']), 3)
        metrics = replay.evaluate(frames)
        self.assertEqual(metrics['matched_samples'], 0)
        self.assertEqual(metrics['missed_truth_samples'], 3)
        self.assertEqual(metrics['unmatched_detections'], 3)
        self.assertIsNone(metrics['matched_range_rmse_m'])

    def test_one_detection_cannot_match_two_truths(self):
        frames = [dict(time_s=0, detections=[dict(range_m=10, range_rate_mps=1, track_id=1)],
                       ground_truth=[dict(target=name, range_m=10, range_rate_mps=1) for name in ('a', 'b')])]
        metrics = replay.evaluate(frames)
        self.assertEqual(metrics['matched_samples'], 1)
        self.assertEqual(metrics['missed_truth_samples'], 1)
        self.assertEqual(metrics['matched_range_rmse_m'], 0)

    def test_geometric_rate_has_declared_sign_and_no_legacy_guess(self):
        import numpy as np
        row = dict(target='lab', time_s=1, range_m=10, velocity_mps=-999,
                   x_m=20, y_m=0, z_m=0, vx_mps=2, vy_mps=0, vz_mps=0)
        truth = replay.physical_truth(row, np.array([0, 0, 0]), np.array([10, 0, 0]))
        self.assertEqual(truth['range_rate_mps'], 4)
        self.assertEqual(truth['published_velocity_mps'], -999)
        row['x_m'] = None
        self.assertIsNone(replay.physical_truth(row, np.zeros(3), np.ones(3)))

    def test_sdk_signed_delay_registration_and_doppler_units(self):
        try:
            from aerial_isac.sensing.delay import centre_delay_axis, centred_range_bins, first_arrival_range
            from aerial_isac.sensing.rangedoppler import compute_srs_rd_axes, mti_filter
        except ImportError:
            self.skipTest('Optional NVIDIA SDK unavailable')
        import numpy as np
        c, df, carrier, fs = 299792458., 60000., 3.62499e9, 400.
        tones, slots = np.arange(1632), np.arange(40)
        los_m, excess_m, fd = -6., 18., -24.
        direct = np.exp(-2j * np.pi * tones * df * los_m / c)
        moving = np.exp(-2j * np.pi * tones * df * (los_m + excess_m) / c)
        h = (100 * direct[None, :] + np.exp(2j * np.pi * fd * slots / fs)[:, None] * moving[None, :]).astype(np.complex64)
        centered = centre_delay_axis(h)
        los = first_arrival_range(centered[None, :, :], df, window_m=(-100, 40), n_fft=16384, margin_db=6)
        self.assertAlmostEqual(los, los_m, delta=.2)
        clean = mti_filter(centered, order=1)
        spectrum = np.abs(np.fft.fftshift(np.fft.fft(np.fft.ifft(clean, n=8192, axis=1), n=256, axis=0), axes=0))
        i, j = np.unravel_index(spectrum.argmax(), spectrum.shape)
        axes = compute_srs_rd_axes(8192, 256, 30000, 2, fs, c / carrier,
                                   range_mode='bistatic', velocity_mode='range_rate')
        observed_range = centred_range_bins(axes['range_bins'])[j] - los - 4
        self.assertAlmostEqual(observed_range, excess_m - 4, delta=.7)
        self.assertAlmostEqual(axes['velocity_bins'][i], -fd * c / carrier, delta=.08)

    def test_comparison_uses_common_pairs_and_preserves_original_report(self):
        frames = [
            ({'time_s': t, 'ground_truth': [{'target': 'lab', 'range_m': 10, 'range_rate_mps': 1}]}, t)
            for t in (0, 0.05)
        ]

        def detect(time_s, rank):
            if time_s and rank == 0:
                return None, []
            return None, [{'range_m': 10 + rank, 'range_rate_mps': 1, 'power_db': 0}]

        with tempfile.TemporaryDirectory() as path:
            output = Path(path)
            original = output / 'report.json'
            original.write_text('prior report')
            neural_report = output / 'neural-comparison.json'
            neural_report.write_text('prior neural report')
            with patch.object(replay, 'detect_window', side_effect=detect):
                report = replay.compare_methods(output, frames, 0, {
                    'dataset_revision': 'rev', 'trace_sha256': 'hash',
                }, {})
            self.assertEqual(original.read_text(), 'prior report')
            self.assertEqual(neural_report.read_text(), 'prior neural report')
            self.assertEqual(json.loads((output / 'comparison.json').read_text()), report)
            self.assertEqual(report['common_pairs'], [{'time_s': 0, 'target': 'lab'}])
            self.assertEqual(report['methods']['raw']['metrics']['missed_truth_samples'], 1)
            self.assertEqual(report['methods']['gram_rank_2']['common_pair_errors']['range_rmse_m'], 2)
            self.assertEqual(report['methods']['gram_rank_2']['stability']['longest_consecutive_track_frames'], 2)

    def test_missing_report_is_explicit(self):
        with tempfile.TemporaryDirectory() as path:
            self.assertEqual(replay.load_report(path)['status'], 'NOT_RUN')

    def test_tampered_cache_is_rejected(self):
        with tempfile.TemporaryDirectory() as path:
            p = Path(path)
            (p / 'segment.trace').write_bytes(b'changed')
            (p / 'manifest.json').write_text(json.dumps({'trace_sha256': 'wrong'}))
            with self.assertRaisesRegex(ValueError, 'integrity'):
                replay.download_excerpt(p)


if __name__ == '__main__':
    unittest.main()
