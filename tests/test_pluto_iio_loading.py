"""IIO loader and discovery tests without access to radio hardware."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'experiments' / 'gnuradio'))
import pluto_pyadi_probe as probe


class IioLoaderTests(unittest.TestCase):
    def test_normal_iio_import_precedes_adi_and_needs_no_preload(self):
        iio, adi = object(), object()
        with patch.object(probe, 'import_module', side_effect=[iio, adi]) as import_module, \
             patch.object(probe.ctypes, 'CDLL') as cdll:
            self.assertEqual(probe.load_pyadi(), (adi, iio))
        self.assertEqual(import_module.call_args_list, [call('iio'), call('adi')])
        cdll.assert_not_called()

    def test_macos_import_retries_with_global_native_handle(self):
        with tempfile.TemporaryDirectory() as temporary:
            prefix = Path(temporary)
            library = prefix / 'lib/libiio.0.26.dylib'
            library.parent.mkdir()
            library.touch()
            (library.parent / 'libiio.0.dylib').symlink_to(library.name)
            binding = object()
            calls = Mock()
            calls.import_module.side_effect = [
                AttributeError('dlsym(RTLD_DEFAULT, iio_get_backends_count): symbol not found'),
                binding,
            ]
            with patch.object(probe, '_preloaded_libiio', None), \
                 patch.object(probe.sys, 'platform', 'darwin'), \
                 patch.object(probe.sys, 'prefix', str(prefix)), \
                 patch.object(probe, 'import_module', calls.import_module), \
                 patch.object(probe.ctypes, 'CDLL', calls.cdll):
                self.assertIs(probe.load_iio(), binding)
                self.assertIs(probe._preloaded_libiio, calls.cdll.return_value)
            self.assertEqual(calls.mock_calls, [
                call.import_module('iio'),
                call.cdll(str(library.resolve()), mode=probe.ctypes.RTLD_GLOBAL),
                call.import_module('iio'),
            ])

    def test_unrelated_binding_errors_are_not_retried(self):
        with patch.object(probe.sys, 'platform', 'darwin'), \
             patch.object(probe, 'import_module', side_effect=AttributeError('unrelated symbol')) as import_module, \
             patch.object(probe.ctypes, 'CDLL') as cdll:
            with self.assertRaisesRegex(probe.IioLibraryError, 'unrelated symbol'):
                probe.load_iio()
        import_module.assert_called_once_with('iio')
        cdll.assert_not_called()

    def test_missing_native_library_reports_library_failure(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(probe.sys, 'platform', 'darwin'), \
             patch.object(probe.sys, 'prefix', temporary), \
             patch.object(probe, 'import_module', side_effect=AttributeError(
                 'dlsym(RTLD_DEFAULT, iio_get_backends_count): symbol not found')):
            with self.assertRaisesRegex(probe.IioLibraryError, 'no libiio 0.x dylib'):
                probe.load_iio()


class IioContextTests(unittest.TestCase):
    def setUp(self):
        self.iio = SimpleNamespace(
            version=(0, 26, 'test'),
            scan_contexts=Mock(return_value={'ip:pluto.local': 'network', 'usb:7.8.9': 'fixture'}),
            Context=Mock(return_value=SimpleNamespace(devices=[1, 2, 3, 4])),
        )
        self.loader = self.enterContext(patch.object(probe, 'load_iio', return_value=self.iio))

    def test_discovers_current_usb_uri_and_opens_once(self):
        result = probe.check_context()
        self.assertEqual(result['library']['status'], 'LOADED')
        self.assertEqual(result['discovery']['uris'], ['usb:7.8.9'])
        self.assertEqual(result['context'], {'status': 'OPENED', 'uri': 'usb:7.8.9', 'device_count': 4})
        self.iio.scan_contexts.assert_called_once_with()
        self.iio.Context.assert_called_once_with('usb:7.8.9')

    def test_missing_or_ambiguous_usb_does_not_open_context(self):
        for discovered, discovery_status, context_status in (
            ({'ip:pluto.local': 'fixture'}, 'NO_USB_CONTEXT', 'NOT_RUN'),
            ({'usb:1.2.3': 'fixture', 'usb:4.5.6': 'other'}, 'USB_FOUND', 'USB_SELECTION_REQUIRED'),
        ):
            with self.subTest(discovery_status=discovery_status):
                self.iio.scan_contexts.return_value = discovered
                result = probe.check_context()
                self.assertEqual(result['discovery']['status'], discovery_status)
                self.assertEqual(result['context']['status'], context_status)
        self.iio.Context.assert_not_called()

    def test_discovery_failure_is_distinct_from_library_error(self):
        self.iio.scan_contexts.side_effect = OSError(5, 'scan failed')
        result = probe.check_context()
        self.assertEqual(result['library']['status'], 'LOADED')
        self.assertEqual(result['discovery']['status'], 'DISCOVERY_ERROR')
        self.assertEqual(result['discovery']['errno'], 5)
        self.iio.Context.assert_not_called()
        self.loader.side_effect = probe.IioLibraryError('missing symbol')
        self.iio.scan_contexts.reset_mock()
        result = probe.check_context()
        self.assertEqual(result['library']['status'], 'LIBRARY_ERROR')
        self.assertEqual(result['discovery']['status'], 'NOT_RUN')
        self.iio.scan_contexts.assert_not_called()

    def test_disconnect_after_discovery_keeps_library_success(self):
        self.iio.Context.side_effect = OSError(19, 'device disconnected')
        result = probe.check_context()
        self.assertEqual(result['library']['status'], 'LOADED')
        self.assertEqual(result['discovery']['status'], 'USB_FOUND')
        self.assertEqual(result['context']['status'], 'USB_OPEN_ERROR')
        self.assertEqual(result['context']['errno'], 19)
        self.iio.Context.assert_called_once_with('usb:7.8.9')

    def test_explicit_uri_does_not_bind_to_previous_discovery(self):
        result = probe.check_context('usb:5.6.7')
        self.assertEqual(result['context']['uri'], 'usb:5.6.7')
        self.iio.Context.assert_called_once_with('usb:5.6.7')

    def test_context_cli_never_runs_capture(self):
        with patch.object(sys, 'argv', ['probe', '--check-context']), \
             patch.object(probe, 'capture') as capture, patch('builtins.print'):
            self.assertEqual(probe.main(), 0)
        capture.assert_not_called()
