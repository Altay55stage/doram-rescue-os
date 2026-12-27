"""CPU-only numerical/provenance checks; no model download or RF hardware."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pretrained_rf',ROOT/'services/signal-processing/pretrained_rf.py')
rf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rf)


class PretrainedRFTests(unittest.TestCase):
    def test_spectrogram_orientation_scale_and_no_mutation(self):
        n = np.arange(rf.SAMPLES)
        # A positive +0.25 cycles/sample tone in time frames100..200.
        iq = np.zeros(rf.SAMPLES,dtype=np.complex64)
        iq[100*512:200*512] = np.exp(2j*np.pi*.25*n[100*512:200*512])
        before = iq.copy()
        image = rf.spectrogram_image(iq)
        self.assertEqual(image.shape,(512,512,3))
        self.assertEqual(image.dtype,np.uint8)
        # Black-hot peak falls in high-frequency row127, inside active times.
        self.assertEqual(int(np.argmin(image[:,150,0])),127)
        self.assertLess(int(image[127,150,0]),int(image[127,0,0]))
        np.testing.assert_array_equal(iq,before)
        np.testing.assert_array_equal(rf.spectrogram_image(iq*.25),image)
        self.assertTrue(np.all(image[:,:,0]==image[:,:,1]))

    def test_malformed_and_empty_iq(self):
        for x in (np.zeros(rf.SAMPLES,dtype=complex),np.ones(1024,dtype=complex),np.ones(rf.SAMPLES),np.full(rf.SAMPLES,np.nan+1j)):
            with self.assertRaises(ValueError):rf.spectrogram_image(x)

    def test_box_edges_not_geographic_position(self):
        row=rf.box_coordinates([0,0,512,512],2.412e9,1e6)
        self.assertEqual(row['time_start_s'],0)
        self.assertEqual(row['time_end_s'],.262144)
        self.assertEqual(row['frequency_low_hz'],2.4115e9)
        self.assertEqual(row['frequency_high_hz'],2.4125e9)
        self.assertNotIn('latitude',row)
        for box in ([0,0,513,512],[1,0,0,1],[0,0,float('nan'),2]):
            with self.assertRaises(ValueError):rf.box_coordinates(box,2.412e9,1e6)

    def test_path_provenance_and_block_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve();(root/'data').mkdir()
            path=root/'data/test.complex64'
            with path.open('wb') as stream:stream.truncate(rf.SAMPLES*8)
            self.assertEqual(rf.checked_input(root,path,'REAL',2.4e9,1e6),path)
            for mode in ('ESTIMATED','',None):
                with self.assertRaises(ValueError):rf.checked_input(root,path,mode,2.4e9,1e6)
            for rate in (True,0,float('inf')):
                with self.assertRaises(ValueError):rf.checked_input(root,path,'REAL',2.4e9,rate)
            link=root/'data/link.bin';link.symlink_to(path)
            with self.assertRaises(ValueError):rf.checked_input(root,link,'REAL',2.4e9,1e6)
            outside=root/'outside.bin';outside.write_bytes(b'')
            with self.assertRaises(ValueError):rf.checked_input(root,outside,'REAL',2.4e9,1e6)
            path.write_bytes(b'12345678')
            with self.assertRaises(ValueError):rf.checked_input(root,path,'REAL',2.4e9,1e6)

    def test_subprocess_scope_and_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve();(root/'data').mkdir()
            path=root/'data/test.bin'
            with path.open('wb') as stream:stream.truncate(rf.SAMPLES*8)
            service=rf.PretrainedRF(root)
            report={'mode':'REAL','human_probability':None,'regions':[]}
            result=mock.Mock(returncode=0,stdout=json.dumps(report),stderr='')
            with mock.patch.object(service,'status',return_value={'available':True}),mock.patch.object(rf.subprocess,'run',return_value=result) as run:
                self.assertEqual(service.analyze(path,'REAL',2.4e9,1e6),report)
                self.assertEqual(run.call_args.kwargs['timeout'],90)
                self.assertNotIn('shell',run.call_args.kwargs)
                result.stdout=json.dumps({'mode':'SIMULATED','human_probability':None})
                with self.assertRaises(ValueError):service.analyze(path,'REAL',2.4e9,1e6)
            self.assertFalse(service.status()['available'])


if __name__=='__main__':unittest.main()
