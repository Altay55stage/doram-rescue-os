"""ARM64 preparation is verified without claiming Pi hardware was exercised."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'deploy/rpi' / (name + '.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module

pi = load('pi_tools')
service = load('install_service')


class PiDelivery(unittest.TestCase):
    def test_power_flags_distinguish_current_and_historical(self):
        flags = pi.throttle_flags('throttled=0x50000')['flags']
        self.assertTrue(flags['undervoltage_occurred'])
        self.assertTrue(flags['throttled_occurred'])
        self.assertFalse(flags['undervoltage_now'])
        self.assertFalse(flags['throttled_now'])
        self.assertIsNone(pi.throttle_flags(None)['flags'])
        self.assertEqual(pi.throttle_flags('garbage')['status'], 'UNKNOWN')

    def test_non_target_diagnostics_never_claim_pi_validation(self):
        with patch.object(pi.platform, 'system', return_value='Darwin'), \
             patch.object(pi.platform, 'machine', return_value='arm64'), \
             patch.object(pi, 'command', side_effect=AssertionError('No Linux probe on Mac')):
            record = pi.diagnose(ROOT)
        self.assertFalse(record['host_matches_target'])
        self.assertFalse(record['physical_pi_validated'])
        self.assertIsNone(record['temperature_c'])
        self.assertEqual(record['rf_continuity'], 'NOT_MEASURED')

    def test_temperature_validity(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'temp'
            path.write_text('58000'); self.assertEqual(pi.temperature(path), 58)
            path.write_text('nan'); self.assertIsNone(pi.temperature(path))
            path.write_text('900000'); self.assertIsNone(pi.temperature(path))
            path.unlink(); self.assertIsNone(pi.temperature(path))

    def test_gnss_config_is_explicit_local_read_only(self):
        cfg = pi.gnss_config('/dev/serial/by-id/usb-lab_GNSS-01')
        self.assertEqual(cfg['host'], '127.0.0.1')
        self.assertTrue(cfg['read_only_client'])
        self.assertFalse(cfg['cellular_internet_is_position'])
        for bad in ('/dev/ttyUSB0; echo hi', '/tmp/gps', '/dev/serial/by-id/../secret', '192.168.1.1'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pi.gnss_config(bad)

    def test_snapshot_is_additive_hash_verified_and_excludes_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'; dest = Path(folder) / 'backup'
            capture = root / 'data/rescue_os/replay/proof/iq.npy'
            capture.parent.mkdir(parents=True); capture.write_bytes(b'LAB_IQ_PROOF')
            secret = root / 'data/lan-token.json'; secret.write_text('not-for-snapshot')
            cache = root / 'data/pluto'; cache.mkdir(); (cache / 'live.npy').write_text('rolling')
            keep = dest / 'keep'; dest.mkdir(); keep.write_text('existing')
            result = pi.snapshot(dest, root, max_bytes=1024)
            manifest = json.loads((Path(result['destination']) / 'manifest.json').read_text())
            self.assertEqual(manifest['status'], 'COMPLETE')
            self.assertEqual(manifest['files'][0]['sha256'], pi.sha256(capture))
            self.assertEqual(keep.read_text(), 'existing')
            self.assertTrue(capture.exists())
            self.assertFalse((Path(result['destination']) / 'data/lan-token.json').exists())
            self.assertFalse((Path(result['destination']) / 'data/pluto').exists())
            second = pi.snapshot(dest, root, max_bytes=1024)
            self.assertNotEqual(second['destination'], result['destination'])

    def test_snapshot_rejects_recursive_destination_size_and_symlinks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'; dest = Path(folder) / 'backup'
            source = root / 'data/rescue_os/proof'; source.parent.mkdir(parents=True); source.write_bytes(b'12345')
            with self.assertRaises(ValueError): pi.snapshot(root / 'backup', root)
            with self.assertRaises(ValueError): pi.snapshot(dest, root, max_bytes=2)
            self.assertFalse(dest.exists())
            (source.parent / 'link').symlink_to(source)
            with self.assertRaises(ValueError): pi.snapshot(dest, root)

    def test_snapshot_preserves_physical_trials_antennas_and_excludes_tls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            files = ('data/physical_experiments/physical_test/session.json',
                     'data/antenna_selection.json', 'data/antenna_measurements.json', 'data/antennas.json')
            for name in (*files, 'data/mobile_tls/192.168.1.1/key.pem'):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture')
            result = pi.snapshot(Path(folder) / 'backup', root, max_bytes=1024)
            destination = Path(result['destination'])
            for name in files:
                self.assertEqual((destination / name).read_text(), 'fixture')
            self.assertFalse((destination / 'data/mobile_tls').exists())

    def test_service_uses_cli_auto_receiver_and_no_privileges(self):
        unit = service.unit(ROOT, sys.executable)
        self.assertIn('packages/shared/cli.py', unit)
        self.assertIn('start --no-browser --receiver auto', unit)
        self.assertIn('NoNewPrivileges=true', unit)
        self.assertIn('UMask=0077', unit)
        self.assertIn('KillMode=control-group', unit)
        self.assertNotIn('User=root', unit)
        self.assertNotIn('/home/pi/', unit)
        self.assertEqual(service.quote('a%b "c"'), '"a%%b \\"c\\""')
        with self.assertRaises(ValueError): service.quote('bad\nExecStart=oops')

    def test_shell_syntax_and_safe_cli_defaults(self):
        subprocess.run(['sh', '-n', str(ROOT / 'deploy/rpi/preflight.sh')], check=True)
        result = subprocess.run([sys.executable, str(ROOT / 'deploy/rpi/install_service.py')],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('[Service]', result.stdout)
        self.assertNotIn('Installed user unit', result.stdout)
        cfg = (ROOT / 'deploy/rpi/gpsd.example').read_text()
        self.assertIn('GPSD_OPTIONS="-n"', cfg)
        self.assertNotIn('GPSD_OPTIONS="-G', cfg)


if __name__ == '__main__':
    unittest.main()
