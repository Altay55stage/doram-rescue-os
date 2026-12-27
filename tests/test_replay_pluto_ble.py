"""A replay cannot silently promote simulated or mismatched records to REAL."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('replay_pluto_ble', ROOT/'experiments/replay_pluto_ble.py')
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


class ReplayProvenance(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.metadata = Path(self.temporary.name)/'analysis.json'
        self.analysis = {'sample_count':65536, 'captured_utc':'2026-12-09T00:00:00+00:00', 'iq_sha256':'a'*64,
                         'settings':{'frequency_hz':2400000000, 'sample_rate_sps':30720000,
                                     'rf_bandwidth_hz':18000000, 'gain_mode':'manual', 'gain_db':20}}
        self.record = {'mode':'real_rx', 'sample_count':65536,
                       'started_utc':self.analysis['captured_utc'], 'settings_check':{'stable':True},
                       'device_readback':{**self.analysis['settings'], 'gain':'20.000000 dB'}, 'iq_sha256':'a'*64}

    def verify(self):
        self.metadata.with_name('capture.json').write_text(json.dumps(self.record))
        return replay.source_provenance(self.metadata, self.analysis)

    def test_matching_original_record_has_digest(self):
        self.assertEqual(len(self.verify()),64)

    def test_simulated_or_unstable_record_is_rejected(self):
        for update in ({'mode':'SIMULATED'}, {'settings_check':{'stable':False}}):
            original = self.record.copy()
            self.record.update(update)
            with self.assertRaises(ValueError):
                self.verify()
            self.record = original

    def test_analysis_cannot_change_sample_count_time_or_rate(self):
        for key, value in (('sample_count',65537), ('captured_utc','2026-12-09T00:01:00+00:00')):
            original = self.analysis.copy()
            self.analysis[key] = value
            with self.assertRaises(ValueError):
                self.verify()
            self.analysis = original
        self.record['device_readback']['sample_rate_sps']=4000000
        with self.assertRaises(ValueError):
            self.verify()

    def test_original_iq_digest_and_gain_must_match_analysis(self):
        self.record['iq_sha256']='b'*64
        with self.assertRaises(ValueError):
            self.verify()
        self.record['iq_sha256']='a'*64
        self.record['device_readback']['gain']='30 dB'
        with self.assertRaises(ValueError):
            self.verify()


if __name__ == '__main__':
    unittest.main()
