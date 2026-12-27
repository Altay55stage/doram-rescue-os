"""Pure orchestration and fake ADC tests. These are not physical RF evidence."""
from pathlib import Path
import importlib.util
import json
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'experiments/gnuradio'))
import pluto_cross_validation as cross
import pluto_pyadi_probe as pyadi


def settings():
    return {'sample_rate_sps': '30720000', 'rf_bandwidth_hz': '18000000',
            'frequency_hz': '2400000000', 'gain_mode': 'manual', 'gain': '20 dB'}


class CrossValidation(unittest.TestCase):
    def run_it(self, folder, runner, **kwargs):
        return cross.run_cross_validation(folder, samples=65536, runner=runner,
                    request=kwargs.pop('request', Mock(return_value={'running': False})),
                    dependency_probe=kwargs.pop('dependency_probe', lambda: {'test_fixture': True}),
                    reference_profile=kwargs.pop('reference_profile', settings()),
                    lock_path=folder.parent/'acquisition.lock', **kwargs)

    def runner(self, command, **kwargs):
        output = Path(command[command.index('--output')+1]);output.mkdir()
        np.save(output/'iq.npy',np.ones(65536,np.complex64),allow_pickle=False)
        (output/'capture.json').write_text(json.dumps({'mode':'real_rx', 'uri':'usb:fixture',
                    'settings_preserved':True,'sample_count':65536,
                    'settings_check':{'stable':True},'device_readback':settings(),
                    'device_readback_after':settings()}))
        return SimpleNamespace(returncode=0,stdout='fixture',stderr='')

    def test_sequential_preserved_no_setters_and_no_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)/'cross';runner=Mock(side_effect=self.runner)
            result=self.run_it(folder,runner)
            self.assertEqual(result['status'],'COMPLETED_APPLICATION_LEVEL')
            self.assertEqual([x['backend'] for x in result['steps']],['GNU_RADIO','PYADI_IIO'])
            self.assertTrue(result['between_backends']['stable'])
            self.assertEqual(result['reference_profile']['expected'],settings())
            self.assertTrue(all(step['reference_profile_check']['stable'] for step in result['steps']))
            self.assertFalse(result['observer_resumed'])
            self.assertEqual(result['retries'],0)
            for call in runner.call_args_list:
                command=call.args[0]
                self.assertNotIn('--configure',command)
                self.assertNotIn('--manual-gain',command)
            self.assertIn('--uri',runner.call_args_list[1].args[0])

    def test_first_failure_prevents_second(self):
        with tempfile.TemporaryDirectory() as temporary:
            runner=Mock(return_value=SimpleNamespace(returncode=2,stdout='',stderr='No Pluto found'))
            result=self.run_it(Path(temporary)/'cross',runner)
            self.assertEqual(result['status'],'FAILED')
            self.assertEqual(runner.call_count,1)
            self.assertEqual(result['steps'][0]['status'],'FAILED')

    def test_timeout_prevents_second_and_saves_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            runner=Mock(side_effect=subprocess.TimeoutExpired('fixture',30,output=b'partial',stderr=b'IIO timeout'))
            folder=Path(temporary)/'cross';result=self.run_it(folder,runner)
            self.assertEqual(result['status'],'FAILED')
            self.assertEqual(result['steps'][0]['status'],'TIMEOUT')
            self.assertEqual(runner.call_count,1)
            self.assertIn('IIO timeout',(folder/'gnu_radio.log').read_text())

    def test_missing_dependency_stops_before_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            runner=Mock()
            result=self.run_it(Path(temporary)/'cross',runner,
                    dependency_probe=Mock(side_effect=ImportError('missing pyadi')))
            runner.assert_not_called()
            self.assertEqual(result['status'],'FAILED')
            self.assertIn('missing pyadi',result['error'])

    def test_unstopped_observer_stops_before_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            runner=Mock()
            result=self.run_it(Path(temporary)/'cross',runner,request=Mock(return_value={'running':True}))
            runner.assert_not_called()
            self.assertEqual(result['status'],'FAILED')

    def test_settings_drift_prevents_second(self):
        def drift(command,**kwargs):
            completed=self.runner(command,**kwargs)
            path=Path(command[command.index('--output')+1])/'capture.json'
            item=json.loads(path.read_text());item['settings_check']['stable']=False
            path.write_text(json.dumps(item));return completed
        with tempfile.TemporaryDirectory() as temporary:
            runner=Mock(side_effect=drift)
            result=self.run_it(Path(temporary)/'cross',runner)
            self.assertEqual(result['status'],'FAILED')
            self.assertEqual(runner.call_count,1)

    def test_stable_but_wrong_reference_profile_prevents_second(self):
        reference=settings();reference['sample_rate_sps']='4000000'
        with tempfile.TemporaryDirectory() as temporary:
            runner=Mock(side_effect=self.runner)
            result=self.run_it(Path(temporary)/'cross',runner,reference_profile=reference)
            self.assertEqual(result['status'],'FAILED')
            self.assertEqual(runner.call_count,1)
            step=result['steps'][0]
            self.assertEqual(step['validation'],'REFERENCE_PROFILE_MISMATCH')
            self.assertFalse(step['reference_profile_check']['stable'])
            self.assertEqual(step['reference_profile_check']['changes']['sample_rate_sps'],
                             {'before':'4000000','after':'30720000'})

    def test_reference_artifact_is_hashed_and_requires_real_stable_success(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'reference.json'
            reference={'mode':'REAL','status':'COMPLETED','device_readback':settings(),
                       'device_readback_after':settings(),'settings_check':{'stable':True},
                       'delivery_quality':{'delivered_count_matches':True}}
            path.write_text(json.dumps(reference))
            result=cross.reference_evidence(path)
            self.assertEqual(result['capture_sha256'],hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(result['source'],'COMPLETED_REAL_APPLICATION_CAPTURE')
            reference['mode']='SIMULATED';path.write_text(json.dumps(reference))
            with self.assertRaises(ValueError):
                cross.reference_evidence(path)

    def test_missing_reference_fails_before_radio_or_stop_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            runner=Mock();request=Mock()
            result=self.run_it(Path(temporary)/'cross',runner,request=request,
                               reference_profile=None, reference_capture=Path(temporary)/'missing.json')
            self.assertEqual(result['status'],'FAILED')
            runner.assert_not_called();request.assert_not_called()

    def test_exclusive_lock_refuses_second_owner(self):
        import fcntl
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary)
            with (parent/'acquisition.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                runner=Mock();result=self.run_it(parent/'cross',runner)
            runner.assert_not_called()
            self.assertEqual(result['status'],'FAILED')

    def test_existing_evidence_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(FileExistsError):
                self.run_it(Path(temporary),Mock())

    def test_reject_remote_observer(self):
        for address in ('https://127.0.0.1:8765','http://example.org','http://127.0.0.1:8765/other'):
            with self.assertRaises(ValueError):
                cross.observer_request(address,'/api/pluto')


class PyadiProbe(unittest.TestCase):
    def test_raw_capture_preserves_settings_and_closes_buffer_before_context(self):
        fmt=SimpleNamespace(bits=12,length=16,shift=0,is_signed=True,is_be=False)
        radio=Mock();radio._rxadc.find_channel.return_value.data_format=fmt
        radio.rx.return_value=np.ones(65536,np.complex64)*20
        adi=SimpleNamespace(Pluto=Mock(return_value=radio));read=Mock(return_value=settings())
        with tempfile.TemporaryDirectory() as temporary, patch.object(pyadi,'dependency_evidence',return_value={'test_fixture':True}):
            result=pyadi.capture('usb:fixture',65536,Path(temporary)/'capture',loader=lambda:(adi,None),readback=read)
            self.assertTrue(result['settings_check']['stable'])
            self.assertEqual(result['normalization_divisor'],2048)
            self.assertEqual(result['sample_count'],65536)
            self.assertEqual(radio.mock_calls[-2].__str__(),'call.rx_destroy_buffer()')
            self.assertEqual(radio.mock_calls[-1].__str__(),'call.close()')
            self.assertEqual(read.call_count,2)
            self.assertEqual(radio.rx_buffer_size,65536)
            self.assertFalse(result['delivery_quality']['continuity_verified'])
            self.assertNotIn('sample_rate',radio.__dict__)
            self.assertNotIn('rx_lo',radio.__dict__)

    def test_capture_failure_still_destroys_buffer_then_context(self):
        radio=Mock();radio._rxadc.find_channel.return_value.data_format=SimpleNamespace(bits=12,length=16,shift=0,is_signed=True,is_be=False)
        radio.rx.side_effect=RuntimeError('buffer failed')
        adi=SimpleNamespace(Pluto=Mock(return_value=radio))
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(RuntimeError,'buffer failed'):
                pyadi.capture('usb:fixture',65536,Path(temporary)/'capture',loader=lambda:(adi,None),readback=lambda uri:settings())
        radio.rx_destroy_buffer.assert_called_once();radio.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
