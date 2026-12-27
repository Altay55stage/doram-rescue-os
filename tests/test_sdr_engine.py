import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'services/sdr-engine'), str(ROOT/'services/hardware-manager')]
from sdr_engine import capture_stream, validate_config
from hardware_manager import inspect_images


def fake_uhd(stream):
    radio = SimpleNamespace(
        get_rx_num_channels=lambda:1, get_rx_antennas=lambda c:['RX2'],
        set_rx_rate=lambda *a:None, set_rx_freq=lambda *a:None,
        set_rx_gain=lambda *a:None, set_rx_bandwidth=lambda *a:None,
        set_rx_antenna=lambda *a:None, get_rx_freq=lambda c:2412e6,
        get_rx_rate=lambda c:1e6, get_rx_gain=lambda c:20,
        get_rx_bandwidth=lambda c:1e6, get_rx_antenna=lambda c:'RX2',
        get_usrp_rx_info=lambda c:{'mboard_id':'MOCK'},
        get_rx_sensor_names=lambda c:[], get_rx_stream=lambda args:stream)
    return SimpleNamespace(
        usrp=SimpleNamespace(MultiUSRP=lambda s:radio, StreamArgs=lambda *a:SimpleNamespace()),
        types=SimpleNamespace(TuneRequest=lambda f:f,
            RXMetadata=lambda:SimpleNamespace(strerror=lambda:'mock RX error',has_time_spec=False),
            StreamCMD=lambda m:SimpleNamespace(mode=m),
            StreamMode=SimpleNamespace(start_cont='start',stop_cont='stop'),
            RXMetadataErrorCode=SimpleNamespace(none='none',overflow='overflow',timeout='timeout')),
        get_version_string=lambda:'mock')


class SDRTests(unittest.TestCase):
    def test_reject_invalid_settings(self):
        for c in ({'mode':'real'}, {'gain_db':float('nan')}, {'duration_s':float('inf')},
                  {'frequency_hz':True}, {'antenna_port':'TX'}, {'seed':-1}):
            with self.subTest(c=c), self.assertRaises(ValueError):
                validate_config(c)

    def test_simulation_reproducible_raw_and_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = [capture_stream({'duration_s':.05},Path(tmp)/str(i),threading.Event()) for i in range(2)]
            self.assertEqual(results[0]['sha256'],results[1]['sha256'])
            self.assertEqual(results[0]['mode'],'SIMULATED')
            self.assertEqual(results[0]['samples'],50000)
            self.assertEqual((Path(tmp)/'0/capture.iq.complex64').stat().st_size,50000*8)
            self.assertGreater(max(results[0]['analysis']['power_db']),results[0]['analysis']['noise_db']+15)
            self.assertIsNone(results[0]['quality']['estimated_missing_samples'])
            self.assertTrue((Path(tmp)/'0/manifest.json').is_file())

    def test_stop_preserves_partial_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            stop = threading.Event()
            result = capture_stream({'duration_s':1},Path(tmp),stop,lambda r:stop.set())
            self.assertEqual(result['status'],'STOPPED')
            self.assertLess(result['samples'],result['requested_samples'])
            self.assertEqual(result['samples'],65536)

    def test_preexisting_raw_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'capture.iq.complex64';path.write_bytes(b'history')
            with self.assertRaises(ValueError):capture_stream({},Path(tmp),threading.Event())
            self.assertEqual(path.read_bytes(),b'history')

    def test_images_reject_structural_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            (path/'usrp_b200_fw.hex').write_bytes(b'0'*2048)
            (path/'usrp_b200mini_fpga.bin').write_bytes(b'0'*2048)
            self.assertFalse(inspect_images(path)['structurally_valid'])

    def test_mocked_real_overflow_stop_and_actual_metadata(self):
        class Stream:
            def __init__(self):self.commands=[];self.calls=0
            def issue_stream_cmd(self,c):self.commands.append(c.mode)
            def recv(self,buffer,metadata,timeout):
                self.calls+=1
                metadata.error_code='overflow' if self.calls==1 else 'none'
                metadata.out_of_sequence=self.calls==1
                metadata.has_time_spec=True
                metadata.time_spec=SimpleNamespace(get_real_secs=lambda:0 if self.calls==1 else .07)
                buffer[:]=.1+.1j
                return buffer.shape[1]
        stream=Stream()
        class Radio:
            def get_rx_num_channels(self):return 1
            def get_rx_antennas(self,c):return ['RX2']
            def set_rx_rate(self,v,c):pass
            def set_rx_freq(self,v,c):pass
            def set_rx_gain(self,v,c):pass
            def set_rx_bandwidth(self,v,c):pass
            def set_rx_antenna(self,v,c):pass
            def get_rx_freq(self,c):return 2412e6
            def get_rx_rate(self,c):return 1e6
            def get_rx_gain(self,c):return 20
            def get_rx_bandwidth(self,c):return 1e6
            def get_rx_antenna(self,c):return 'RX2'
            def get_usrp_rx_info(self,c):return {'mboard_id':'B200mini'}
            def get_rx_sensor_names(self,c):return ['lo_locked']
            def get_rx_sensor(self,s,c):return SimpleNamespace(to_bool=lambda:True)
            def get_rx_stream(self,args):return stream
        fake=SimpleNamespace(usrp=SimpleNamespace(MultiUSRP=lambda s:Radio(),StreamArgs=lambda *a:SimpleNamespace()),
            types=SimpleNamespace(TuneRequest=lambda f:f, RXMetadata=lambda:SimpleNamespace(strerror=lambda:'overflow'),
                StreamCMD=lambda m:SimpleNamespace(mode=m),StreamMode=SimpleNamespace(start_cont='start',stop_cont='stop'),
                RXMetadataErrorCode=SimpleNamespace(none='none',overflow='overflow',timeout='timeout')),
            get_version_string=lambda:'mock')
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules,{'uhd':fake}), patch('hardware_manager.select_images',return_value={'path':tmp}):
            result=capture_stream({'mode':'REAL','duration_s':.1},Path(tmp),threading.Event())
            self.assertEqual(stream.commands,['start','stop'])
            self.assertEqual(result['samples'],100000)
            self.assertEqual(result['quality']['overflow_events'],1)
            self.assertEqual(result['quality']['out_of_sequence_events'],1)
            self.assertTrue(result['quality']['lo_locked'])
            self.assertEqual(result['mode'],'REAL')
            self.assertEqual(result['actual_hardware']['images']['compatibility'],'UHD_INITIALIZED')
            self.assertGreater(result['quality']['estimated_missing_samples'],0)
            self.assertEqual(json.loads((Path(tmp)/'record.json').read_text())['status'],'COMPLETE')

    def test_timeout_preserves_partial_raw_and_stops_hardware(self):
        class Stream:
            def __init__(self):self.commands=[];self.calls=0
            def issue_stream_cmd(self,c):self.commands.append(c.mode)
            def recv(self,buffer,metadata,timeout):
                self.calls += 1
                metadata.out_of_sequence=False
                metadata.error_code='none' if self.calls==1 else 'timeout'
                buffer[:]=.25+.1j
                return buffer.shape[1] if self.calls==1 else 0
        stream=Stream()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules,{'uhd':fake_uhd(stream)}), patch('hardware_manager.select_images',return_value={'path':tmp}):
            with self.assertRaisesRegex(RuntimeError,'Three RX timeouts'):
                capture_stream({'mode':'REAL'},Path(tmp),threading.Event())
            record=json.loads((Path(tmp)/'record.json').read_text())
            self.assertEqual(record['status'],'FAILED')
            self.assertEqual(record['quality']['timeouts'],3)
            self.assertEqual(record['samples'],65536)
            self.assertEqual((Path(tmp)/'capture.iq.complex64').stat().st_size,record['samples']*8)
            self.assertIsNone(record['quality']['estimated_missing_samples'])
            self.assertEqual(stream.commands,['start','stop'])

    def test_recv_exception_still_issues_stop(self):
        class Stream:
            def __init__(self):self.commands=[]
            def issue_stream_cmd(self,c):self.commands.append(c.mode)
            def recv(self,*args):raise RuntimeError('USB disconnected')
        stream=Stream()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules,{'uhd':fake_uhd(stream)}), patch('hardware_manager.select_images',return_value={'path':tmp}):
            with self.assertRaisesRegex(RuntimeError,'USB disconnected'):
                capture_stream({'mode':'REAL'},Path(tmp),threading.Event())
            self.assertEqual(stream.commands,['start','stop'])
            self.assertEqual(json.loads((Path(tmp)/'record.json').read_text())['status'],'FAILED')

    def test_hour_capture_allocates_chunk_then_stops_without_full_buffer(self):
        # Requesting billions of samples must not allocate a matching RAM buffer.
        class NumpyProxy:
            empty = Mock(wraps=np.empty)
            def __getattr__(self,key):return getattr(np,key)
        proxy=NumpyProxy()
        with tempfile.TemporaryDirectory() as tmp, patch('sdr_engine.shutil.disk_usage',return_value=SimpleNamespace(free=10**12)), patch('sdr_engine.np',proxy):
            stop=threading.Event()
            result=capture_stream({'duration_s':3600},Path(tmp),stop,lambda frame:stop.set())
            proxy.empty.assert_any_call((1,65536),dtype=np.complex64)
            self.assertEqual(result['requested_samples'],3600000000)
            self.assertEqual(result['samples'],65536)
            self.assertEqual(result['status'],'STOPPED')
            self.assertLessEqual(len(result['analysis']['waterfall']),256)

    def test_real_error_has_partial_record(self):
        with tempfile.TemporaryDirectory() as tmp, patch('hardware_manager.select_images',side_effect=RuntimeError('bad images')):
            with self.assertRaisesRegex(RuntimeError,'bad images'):
                capture_stream({'mode':'REAL'},Path(tmp),threading.Event())
            record=json.loads((Path(tmp)/'record.json').read_text())
            self.assertEqual(record['status'],'FAILED')
            self.assertEqual(record['mode'],'REAL')
            self.assertEqual(record['samples'],0)

if __name__=='__main__':unittest.main()
