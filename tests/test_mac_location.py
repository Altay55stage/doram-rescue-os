import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/positioning'))
import mac_location


class MacLocationTests(unittest.TestCase):
    def native(self,**changes):
        return dict(dict(mode='REAL',source='MACOS_CORELOCATION',status='FIX',latitude_deg=48.0,
                         longitude_deg=2.0,horizontal_accuracy_m=30,timestamp_s=1000),**changes)

    def process(self,output=None):
        process=Mock()
        process.returncode=0
        process.poll.return_value=0
        process.communicate.return_value=(json.dumps(output or self.native()).encode(),b'')
        return process

    def test_sanitizer_whitelists_position_without_identifiers(self):
        value=mac_location.sanitize(self.native(ssid='private',bssid='private',ip='private'))
        self.assertNotIn('ssid',value);self.assertNotIn('bssid',value);self.assertNotIn('ip',value)
        self.assertEqual(value['source'],'MACOS_CORELOCATION')
        self.assertIn('not a calibrated one-sigma',value['accuracy_semantics'])
        for change in ({'latitude_deg':float('nan')},{'horizontal_accuracy_m':-1},{'longitude_deg':True},
                       {'mode':'SIMULATED'},{'altitude_m':float('inf')},{'timestamp_s':None}):
            with self.subTest(change=change),self.assertRaises(ValueError):mac_location.sanitize(self.native(**change))

    def test_non_macos_and_cancelled_do_not_launch(self):
        with patch('mac_location.platform.system',return_value='Linux'),patch('mac_location.subprocess.Popen') as launch:
            self.assertEqual(mac_location.get_location()['status'],'UNAVAILABLE')
            launch.assert_not_called()
        stopped=threading.Event();stopped.set()
        with patch('mac_location.build_helper') as build:
            self.assertEqual(mac_location.get_location(stop_event=stopped)['status'],'STOPPED')
            build.assert_not_called()
        for timeout in (True,0,float('nan'),31):
            with self.assertRaises(ValueError):mac_location.get_location(timeout)

    def test_fix_uses_native_executable_and_rejects_stale_fix(self):
        process=self.process()
        with patch('mac_location.build_helper',return_value={'status':'READY','executable':'/safe/helper'}),patch('mac_location.subprocess.Popen',return_value=process) as launch,patch('mac_location.time.time',return_value=1002):
            value=mac_location.get_location(3)
            self.assertEqual(value['status'],'FIX')
            self.assertEqual(launch.call_args.args[0],['/safe/helper','3.0'])
        with patch('mac_location.build_helper',return_value={'status':'READY','executable':'/safe/helper'}),patch('mac_location.subprocess.Popen',return_value=self.process()),patch('mac_location.time.time',return_value=2000):
            self.assertEqual(mac_location.get_location()['status'],'TIMEOUT')

    def test_native_permission_and_malformed_output_are_honest(self):
        for output,expected in ((dict(mode='REAL',source='MACOS_CORELOCATION',status='PERMISSION_REQUIRED',reason='private detail'),'PERMISSION_REQUIRED'),
                                (self.native(horizontal_accuracy_m=-1),'UNAVAILABLE')):
            with patch('mac_location.build_helper',return_value={'status':'READY','executable':'/safe/helper'}),patch('mac_location.subprocess.Popen',return_value=self.process(output)):
                value=mac_location.get_location()
                self.assertEqual(value['status'],expected)
                self.assertNotIn('private detail',json.dumps(value))

    def test_deadline_and_cancellation_kill_helper(self):
        process=self.process();process.poll.return_value=None
        process.communicate.side_effect=[subprocess.TimeoutExpired('helper',.1),(b'',b'')]
        with patch('mac_location.build_helper',return_value={'status':'READY','executable':'/safe/helper'}),patch('mac_location.subprocess.Popen',return_value=process),patch('mac_location.time.monotonic',side_effect=[0,20]):
            self.assertEqual(mac_location.get_location(1)['status'],'TIMEOUT')
            process.kill.assert_called_once()
        stop=threading.Event();process=self.process();process.poll.return_value=None
        def communicate(timeout=None):
            if timeout is not None:
                stop.set();raise subprocess.TimeoutExpired('helper',.1)
            return b'',b''
        process.communicate.side_effect=communicate
        with patch('mac_location.build_helper',return_value={'status':'READY','executable':'/safe/helper'}),patch('mac_location.subprocess.Popen',return_value=process):
            self.assertEqual(mac_location.get_location(1,stop)['status'],'STOPPED')
            process.kill.assert_called_once()


if __name__=='__main__':unittest.main()
