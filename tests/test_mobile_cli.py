"""CLI gateway lifecycle tests: mock background services, open no RF or LAN socket."""
import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packages/shared'))
sys.path.insert(0,str(ROOT/'apps/api'))
import server
import secure_mobile
spec=importlib.util.spec_from_file_location('doram_mobile_cli_fixture',ROOT/'packages/shared/cli.py')
cli=importlib.util.module_from_spec(spec);spec.loader.exec_module(cli)


class Output(io.StringIO):
    def __init__(self,tty):super().__init__();self.tty=tty
    def isatty(self):return self.tty


class MobileCLI(unittest.TestCase):
    def test_auto_receiver_prefers_supported_b200mini_usb_identity(self):
        for usb_status, expected in [('PRESENT', 'b200mini'), ('BOOTSTRAP', 'b200mini'),
                                     ('ABSENT', 'pluto'), ('UNKNOWN', 'pluto')]:
            with self.subTest(usb_status=usb_status), mock.patch.object(sys, 'path', sys.path.copy()), \
                 mock.patch('controlled_b200mini.b200mini_usb_identity', return_value={'status':usb_status}), \
                 mock.patch.object(cli, 'usb_inventory', return_value={'usrp':True, 'pluto':True}):
                self.assertEqual(cli.auto_receiver(), expected)

    def run_start(self, args=(), *, tty=False, fail=None):
        output=Output(tty)
        managed=mock.MagicMock()
        gateway=SimpleNamespace(url='https://192.168.1.25:8766',pairing_code='SECRET-NOT-FOR-LOGS',
            certificate_fingerprint='f'*64,certificate_path=Path('/private/cert.pem'),stop=mock.Mock())
        with tempfile.TemporaryDirectory() as temporary, \
             mock.patch.object(cli,'PID_FILE',Path(temporary)/'server.json'), \
             mock.patch.object(cli.os,'umask'), \
             mock.patch.object(cli.signal,'signal'), \
             mock.patch.object(server,'LocalServer',return_value=managed), \
             mock.patch.object(server,'start_background_services') as radio_start, \
             mock.patch.object(server,'receiver_positioning') as positioning, \
             mock.patch.object(server,'stop_background_services') as radio_stop, \
             mock.patch.object(server,'POOL') as pool, \
             mock.patch.object(server,'JOBS',{}), \
             mock.patch.object(server,'log'), \
             mock.patch.object(secure_mobile,'start_mobile',return_value=gateway,side_effect=fail) as mobile_start, \
             mock.patch.object(sys,'argv',['doram','start','--receiver','pluto','--port','8765','--no-browser',*args]), \
             mock.patch.dict(cli.os.environ,{'DORAM_MOBILE_IP':''}), \
             contextlib.redirect_stdout(output):
            try:
                value=cli.main()
                error=None
            except RuntimeError as caught:
                error=caught;value=None
            self.assertFalse((Path(temporary)/'server.json').exists())
            radio_start.assert_not_called()
            positioning.return_value.start.assert_called_once_with()
            radio_stop.assert_called_once_with()
            managed.server_close.assert_called_once()
            pool.shutdown.assert_called_once_with(wait=True,cancel_futures=True)
        return SimpleNamespace(value=value,error=error,output=output.getvalue(),mobile=mobile_start,gateway=gateway,server=managed)

    def test_mobile_disabled_by_default(self):
        result=self.run_start()
        self.assertEqual(result.value,0)
        result.mobile.assert_not_called();result.gateway.stop.assert_not_called()
        result.server.serve_forever.assert_called_once()
        self.assertNotIn('SECRET',result.output)

    def test_interactive_mobile_pairing_and_shutdown(self):
        result=self.run_start(('--mobile-ip','192.168.1.25','--mobile-port','9443'),tty=True)
        self.assertEqual(result.value,0)
        result.mobile.assert_called_once_with(cli.ROOT,'192.168.1.25',port=9443,upstream_port=8765)
        self.assertIn('SECRET-NOT-FOR-LOGS',result.output)
        self.assertIn('https://192.168.1.25:8766',result.output)
        result.gateway.stop.assert_called_once()

    def test_noninteractive_output_never_contains_pairing_code(self):
        result=self.run_start(('--mobile-ip','192.168.1.25'))
        self.assertEqual(result.value,0)
        self.assertNotIn('SECRET-NOT-FOR-LOGS',result.output)
        self.assertIn('Code non affiché',result.output)
        result.gateway.stop.assert_called_once()

    def test_mobile_start_failure_cleans_backend_and_pid(self):
        result=self.run_start(('--mobile-ip','192.168.1.25'),fail=RuntimeError('TLS unavailable'))
        self.assertIsInstance(result.error,RuntimeError)
        result.server.serve_forever.assert_not_called()
        result.gateway.stop.assert_not_called()


if __name__=='__main__':unittest.main()
