"""Pure evidence tests; no radio imports or physical claims."""
from pathlib import Path
import sys
import unittest
import tempfile
import queue
from unittest.mock import patch
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/sdr-engine'))
from acquisition_quality import compare_readbacks, delivery_quality, StreamingArchive


class AcquisitionQuality(unittest.TestCase):
    def settings(self):
        return {'sample_rate_sps': '30720000', 'frequency_hz': '2400000000',
                'rf_bandwidth_hz': '18000000', 'gain_mode': 'manual', 'gain': '20 dB'}

    def test_exact_delivery_is_not_rf_continuity(self):
        quality = delivery_quality(65536, 65536)
        self.assertTrue(quality['delivered_count_matches'])
        self.assertIsNone(quality['overflow_events'])
        self.assertIsNone(quality['missing_counter_items'])
        self.assertEqual(quality['sample_counter_status'], 'UNAVAILABLE')
        self.assertFalse(quality['continuity_verified'])
        self.assertFalse(delivery_quality(5, 4)['delivered_count_matches'])

    def test_observed_counters_detect_gap_reset_and_contiguous_scope(self):
        good = delivery_quality(4, 4, overflow_events=0, sample_counters=[20, 21, 22, 23])
        self.assertTrue(good['continuity_verified'])
        self.assertEqual(good['continuity_scope'], 'SUPPLIED_COUNTER_SPAN_ONLY')
        gap = delivery_quality(4, 4, overflow_events=0, sample_counters=[20, 21, 24, 25])
        self.assertFalse(gap['continuity_verified'])
        self.assertEqual(gap['missing_counter_items'], 2)
        reset = delivery_quality(4, 4, sample_counters=[20, 21, 0, 1])
        self.assertEqual(reset['sample_counter_status'], 'INVALID_OR_RESET')
        self.assertIsNone(reset['missing_counter_items'])
        unknown = delivery_quality(4, 4, sample_counters=[0, 1, 2, 3])
        self.assertFalse(unknown['continuity_verified'])
        overflow = delivery_quality(4, 4, overflow_events=1, sample_counters=[0, 1, 2, 3])
        self.assertFalse(overflow['continuity_verified'])

    def test_readback_drift_refuses_manual_gain_but_records_agc(self):
        before = self.settings()
        self.assertTrue(compare_readbacks(before, {**before, 'gain': '20.000000 dB'})['stable'])
        for field, value in (('gain', '21 dB'), ('frequency_hz', '2437000000'),
                             ('sample_rate_sps', '4000000'), ('rf_bandwidth_hz', '4000000'),
                             ('gain_mode', 'slow_attack')):
            with self.subTest(field=field):
                result = compare_readbacks(before, {**before, field: value})
                self.assertFalse(result['stable'])
                self.assertIn(field, result['critical_changes'])
        agc = {**before, 'gain_mode': 'slow_attack'}
        result = compare_readbacks(agc, {**agc, 'gain': '25 dB'})
        self.assertTrue(result['stable'])
        self.assertFalse(result['manual_gain_unchanged'])
        self.assertIn('gain', result['changes'])
        self.assertFalse(result['continuous_parameter_monitoring'])

    def test_bad_evidence_is_not_silently_counted_as_zero(self):
        for kwargs in ({'overflow_events': True}, {'overflow_events': -1},
                       {'sample_counters': [0]}, {'sample_counters': [0, float('nan')]},
                       {'sample_counters': [0, 1], 'counter_stride': 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                delivery_quality(5, 5, **kwargs)
        before = self.settings()
        for after in ({}, {**before, 'gain': 'nan'}, {**before, 'frequency_hz': True}):
            with self.assertRaises(ValueError):
                compare_readbacks(before, after)


class StreamingArchiveTests(unittest.TestCase):
    def test_ring_files_hashes_and_sample_accounting(self):
        import hashlib
        import json
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)/'new-stream'
            archive = StreamingArchive(folder, chunk_samples=2048)
            for i in range(5):
                archive.feed(np.full(2048, complex(.01*i, .02), np.complex64))
                archive.queue.join()
            archive.feed(np.ones(9, np.complex64)*.1)
            stats = archive.close()
            self.assertEqual(stats['received_application_samples'], 5*2048+9)
            self.assertEqual(stats['trailing_unarchived_samples'], 9)
            self.assertEqual(stats['dropped_analysis_chunks'], 0)
            self.assertEqual(stats['archived_chunks_written'], 5)
            self.assertEqual(len(stats['retained_iq_files']), 3)
            self.assertEqual(len(list(folder.glob('*.npy'))), 3)
            for file in stats['retained_iq_files']:
                path = Path(file)
                metadata = json.loads(path.with_suffix('.json').read_text())
                self.assertEqual(metadata['iq_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
                self.assertEqual(metadata['sample_start_kind'], 'APPLICATION_OFFSET_NOT_RF_COUNTER')
            self.assertIsNone(stats['overflow_events'])
            self.assertFalse(stats['continuity_verified'])
            with self.assertRaises(ValueError):
                archive.feed(np.ones(2, np.complex64))
            with self.assertRaises(FileExistsError):
                StreamingArchive(folder)

    def test_queue_pressure_is_reported_as_analysis_drop_not_rf_loss(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = StreamingArchive(Path(temporary)/'new', chunk_samples=2048)
            with patch.object(archive.queue, 'put_nowait', side_effect=queue.Full):
                archive.feed(np.ones(2048, np.complex64))
            stats = archive.close()
            self.assertEqual(stats['dropped_analysis_chunks'], 1)
            self.assertEqual(stats['queued_analysis_chunks'], 0)
            self.assertEqual(stats['received_application_samples'], 2048)
            self.assertTrue(stats['clipping_detected'])
            self.assertIsNone(stats['overflow_events'])
            self.assertFalse(stats['continuity_verified'])

    def test_nonfinite_samples_and_disk_failure_remain_visible(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = StreamingArchive(Path(temporary)/'new', chunk_samples=2048)
            values = np.ones(2048, np.complex64)*.01
            values[10] = np.nan+0j
            with patch('numpy.save', side_effect=OSError('disk unavailable')):
                archive.feed(values)
                archive.queue.join()
            stats = archive.close()
            self.assertEqual(stats['nonfinite_samples'], 1)
            self.assertEqual(stats['archive_error'], 'disk unavailable')
            self.assertEqual(stats['archived_chunks_written'], 0)


if __name__ == '__main__':
    unittest.main()
