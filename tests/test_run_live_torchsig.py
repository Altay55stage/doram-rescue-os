"""Deterministic tests for the receive-only runner without UHD or PyTorch."""

import json
from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from experiments import run_live_torchsig as runner


class ReceiveTest(unittest.TestCase):
    def test_gap_resets_partial_tile_and_overflow_and_backpressure_are_counted(self):
        codes = SimpleNamespace(none=0, timeout=1, overflow=2)
        modes = SimpleNamespace(start_cont=0, stop_cont=1)
        uhd = SimpleNamespace(types=SimpleNamespace(
            RXMetadata=SimpleNamespace, RXMetadataErrorCode=codes, StreamMode=modes,
            StreamCMD=lambda mode: SimpleNamespace(mode=mode),
        ))
        reads = iter([
            (codes.none, 3, 0, 1),
            (codes.none, 4, 100 / runner.RATE, 2),
            (codes.none, 4, 104 / runner.RATE, 3),
            (codes.overflow, 0, None, 0),
            (codes.none, 8, 200 / runner.RATE, 4),
            (codes.timeout, 0, None, 0),
        ])
        commands = []

        def recv(buffer, metadata, timeout):
            code, count, device_time, value = next(reads)
            metadata.error_code = code
            metadata.has_time_spec = device_time is not None
            metadata.time_spec = SimpleNamespace(get_real_secs=lambda: device_time)
            buffer[:, :count] = value
            return count

        stream = SimpleNamespace(issue_stream_cmd=lambda cmd: commands.append(cmd.mode), recv=recv)
        tiles = queue.Queue(1)
        stats = dict.fromkeys(('windows_captured', 'windows_submitted', 'windows_skipped_stride',
                               'windows_dropped_queue', 'queue_high_water', 'total_delivered_samples',
                               'discarded_partial_samples', 'overflows', 'timeouts', 'untimestamped_reads',
                               'timestamp_discontinuities', 'wall_duration_s'), 0)
        fake_times = iter([0] * 12 + [1, 1])
        with patch.object(runner, 'SAMPLES', 8), patch.object(runner.time, 'monotonic', side_effect=fake_times):
            runner.capture(stream, uhd, 1, 1, tiles, stats)

        header, iq = tiles.get_nowait()
        np.testing.assert_array_equal(iq, [2] * 4 + [3] * 4)
        self.assertEqual(header[2], 100 / runner.RATE)
        self.assertEqual(commands, [modes.start_cont, modes.stop_cont])
        self.assertEqual(stats['windows_captured'], 2)
        self.assertEqual(stats['windows_submitted'], 1)
        self.assertEqual(stats['windows_dropped_queue'], 1)
        self.assertEqual(stats['timestamp_discontinuities'], 1)
        self.assertEqual(stats['overflows'], 1)
        self.assertEqual(stats['discarded_partial_samples'], 3)
        self.assertEqual(stats['total_delivered_samples'], 19)


class StatusTest(unittest.TestCase):
    def test_completed_snapshot_clears_active_tile(self):
        report = {'started_utc': runner.utc(), 'mode': 'REAL', 'scope': 'AMBIENT_RF_REGION_RESEARCH',
                  'center_requested_hz': 5_220_000_000, 'submit_stride': 5, 'queue_capacity_tiles': 4,
                  'rx_stats': {'windows_submitted': 1}}
        row = dict.fromkeys(('queue_and_ipc_ms', 'preprocess_ms', 'mps_predict_ms', 'model_latency_ms',
                            'dsp_ms', 'paired_latency_ms'), 1.0)
        row.update(tile=5, status='ANALYZED_RESEARCH_ONLY', captured_utc=runner.utc(),
                   device_first_sample_s=1, iq_sha256='0' * 64, dsp_status='NO_CANDIDATE_IN_WINDOW',
                   model_regions=[{}] * 20, dsp_detectors={'spectral_energy': {'regions': []},
                                                         'power_anomaly': {'episodes': []}})
        with tempfile.TemporaryDirectory() as output:
            path = Path(output) / 'status.json'
            runner.publish_status(path, report, 'STARTING')
            self.assertNotIn('latest', json.loads(path.read_text()))
            runner.publish_status(path, report, 'LIVE', [row])
            live = json.loads(path.read_text())
            self.assertEqual(live['sample_rate_sps'], 10_000_000)
            self.assertEqual(live['latest']['model_region_count'], 20)
            self.assertEqual(len(live['latest']['model_regions']), 16)
            runner.publish_status(path, report, 'COMPLETE')
            completed = json.loads(path.read_text())
            self.assertEqual(completed['status'], 'COMPLETE')
            self.assertNotIn('latest', completed)
            self.assertEqual(list(path.parent.iterdir()), [path])


if __name__ == '__main__':
    unittest.main()
