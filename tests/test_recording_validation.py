"""Generated-flowgraph experiment orchestration with injected runtime, no RF."""
from pathlib import Path
import importlib.util
import json
import ast
import fcntl
from functools import partial
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('recording_validator_under_test', ROOT/'experiments/gnuradio/validate_recording.py')
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


class RecordingValidation(unittest.TestCase):
    def setUp(self):
        self.lock_folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.lock_folder.cleanup)
        self.lock_path = Path(self.lock_folder.name) / 'acquisition.lock'
        self.validate_recording = partial(validator.validate_recording, lock_path=self.lock_path)

    def settings(self):
        return {'sample_rate_sps': '30720000', 'rf_bandwidth_hz': '18000000',
                'frequency_hz': '2400000000', 'gain_mode': 'manual', 'gain': '20 dB'}

    def runtime(self, read=None, uri='usb:fixture'):
        read = read or Mock(return_value=self.settings())
        app = Mock()
        callbacks = []
        app.exec_.side_effect = lambda: callbacks.pop()()
        Qt = SimpleNamespace(QApplication=Mock(), QTimer=SimpleNamespace(singleShot=lambda delay, callback: callbacks.append(callback)))
        Qt.QApplication.instance.return_value = app
        return (read, SimpleNamespace(get_pluto_uri=lambda: uri), Qt)

    def assert_saved(self, folder, status):
        saved = json.loads((folder/'validation.json').read_text())
        self.assertEqual(saved['status'], status)
        self.assertIn('wall_time_s', saved)
        self.assertEqual(saved['gui_visual_validation'], 'NOT_DEMONSTRATED')
        return saved

    def test_import_discovery_and_readback_failure_always_saved(self):
        cases = [lambda: (_ for _ in ()).throw(ImportError('GNU Radio unavailable')),
                 lambda: self.runtime(uri=''),
                 lambda: self.runtime(read=Mock(side_effect=RuntimeError('IIO unavailable')))]
        with tempfile.TemporaryDirectory() as temporary:
            for i, loader in enumerate(cases):
                folder=Path(temporary)/str(i)
                result=self.validate_recording(folder, runtime_loader=loader)
                saved=self.assert_saved(folder, 'FAILED')
                self.assertFalse(result['restored'])
                self.assertIn('restoration_not_attempted', saved)
                self.assertIn('error', saved)
                self.assertIn('traceback', saved)

    def test_constructor_failure_releases_traceback_and_attempts_restore_even_if_read_fails(self):
        read=Mock(side_effect=[self.settings(), RuntimeError('post read failed'), self.settings()])
        restore=Mock()
        factory=Mock(side_effect=RuntimeError('Unable to set BB rate'))
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)/'constructor'
            result=self.validate_recording(folder, runtime_loader=lambda:self.runtime(read=read),
                                                graph_compiler=lambda *args:factory, restore=restore, allow_reconfigure=True)
            saved=self.assert_saved(folder, 'FAILED')
            self.assertEqual(saved['stage'], 'CONSTRUCTING_FLOWGRAPH')
            self.assertIn('post read failed', saved['applied_readback_error'])
            restore.assert_called_once_with('usb:fixture', self.settings())
            self.assertTrue(result['restored'])
            self.assertIsInstance(saved['traceback'], str)

    def graph(self, folder, *, spectrum=999424, waterfall=998976, values=None):
        path=folder/'fixture.cf32'
        values = np.ones(1_000_000, np.complex64)*.01 if values is None else values
        values.tofile(path)
        graph=Mock()
        graph.record_samples=1_000_000
        graph.output_path=str(path)
        graph.spectrum.nitems_read.return_value=spectrum
        graph.waterfall.nitems_read.return_value=waterfall
        graph.iq_file.nitems_read.return_value=1_000_000
        graph.grab.return_value.save.return_value=True
        return graph

    def test_fft_tail_is_not_rf_loss_or_visual_validation(self):
        restore=Mock()
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)/'tail'
            holder=[]
            def compile_graph(folder,root):
                graph=self.graph(folder);holder.append(graph)
                return lambda:graph
            result=self.validate_recording(folder, runtime_loader=self.runtime,
                                                graph_compiler=compile_graph, restore=restore)
            saved=self.assert_saved(folder, 'RECORDED')
            self.assertFalse(result['restored'])
            self.assertTrue(result['settings_preserved'])
            restore.assert_not_called()
            self.assertEqual(saved['gui_display']['waterfall_time_per_fft_s'], 2048 / 30_720_000)
            self.assertEqual(saved['gui_tail_samples'], {'spectrum':576,'waterfall':1024})
            self.assertEqual(saved['sample_count'],1_000_000)
            holder[0].disconnect_all.assert_called_once()
            self.assertTrue(saved['screenshot_saved'])

    def test_bad_output_and_cleanup_failure_still_write_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)/'invalid'
            def compile_graph(folder,root):
                values=np.ones(1_000_000,np.complex64)*.01;values[1]=np.nan+0j
                graph=self.graph(folder,values=values)
                graph.close.side_effect=RuntimeError('close failed')
                return lambda:graph
            result=self.validate_recording(folder, runtime_loader=self.runtime,
                                                graph_compiler=compile_graph, restore=Mock())
            saved=self.assert_saved(folder, 'FAILED')
            self.assertFalse(saved['finite'])
            self.assertIsNone(saved['peak_component'])
            self.assertIn('cleanup_errors',saved)
            self.assertFalse(result['restored'])
            self.assertTrue(result['settings_preserved'])

    def generated_source(self):
        return """class pluto_rx_recording:
    def __init__(self):
        self.samp_rate = samp_rate = 4000000
        self.center_hz = center_hz = 2437000000
        self.rx_gain_db = rx_gain_db = 30
        self.iio_uri = iio_uri = ''
        self.pluto_rx = iio.fmcomms2_source_fc32(iio_uri, [True, True], 32768)
        self.pluto_rx.set_frequency(center_hz)
        self.pluto_rx.set_samplerate(samp_rate)
        self.pluto_rx.set_gain(0, rx_gain_db)
        self.pluto_rx.set_filter_params('Auto', '', 0, 0)
        self.waterfall = qtgui.waterfall_sink_c(2048, window.WIN_BLACKMAN_hARRIS,
            center_hz, samp_rate, 'Partial 4 MHz waterfall', 1, None)
    def set_samp_rate(self, samp_rate):
        self.samp_rate = samp_rate
        self.pluto_rx.set_samplerate(samp_rate)
"""

    def test_preserved_projection_removes_rf_writes_and_uses_actual_axes(self):
        original=self.generated_source()
        projected, receipt=validator.preserve_generated_source(original, self.settings(), 'usb:fixture')
        tree=ast.parse(projected)
        calls=[node for node in ast.walk(tree) if isinstance(node, ast.Call)]
        self.assertFalse(any(isinstance(call.func,ast.Attribute) and
            isinstance(call.func.value,ast.Attribute) and call.func.value.attr=='pluto_rx' for call in calls))
        self.assertIn('samp_rate = 30720000',projected)
        self.assertIn('center_hz = 2400000000',projected)
        self.assertIn("iio_uri = 'usb:fixture'",projected)
        self.assertIn('Preserved RF profile waterfall',projected)
        self.assertEqual(len(receipt['removed_rx_calls']),5)
        self.assertEqual(receipt['policy'],'PRESERVE_RF_NO_SETTERS')
        self.assertNotEqual(receipt['original_sha256'],receipt['projected_sha256'])
        self.assertIn('set_samplerate',original)  # Original retained, unchanged.

    def test_projection_unknown_schemas_fail_closed(self):
        for source in [self.generated_source().replace('[True, True]', '[True, False]'),
                       self.generated_source().replace('self.pluto_rx.set_gain(0, rx_gain_db)',
                                                       'print(self.pluto_rx.get_gain(0))'),
                       self.generated_source().replace('self.samp_rate = samp_rate = 4000000','self.samp_rate = 4000000')]:
            with self.assertRaises(ValueError):
                validator.preserve_generated_source(source,self.settings(),'usb:fixture')

    def test_preserve_mode_rejects_changed_readback_without_restoration_write(self):
        read=Mock(side_effect=[self.settings(), {**self.settings(),'sample_rate_sps':'4000000'}])
        restore=Mock()
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)/'changed'
            result=self.validate_recording(folder, runtime_loader=lambda:self.runtime(read=read),
                graph_compiler=lambda folder, root:lambda:self.graph(folder), restore=restore)
            self.assertEqual(result['status'],'FAILED')
            self.assertFalse(result['settings_preserved'])
            restore.assert_not_called()
            self.assertEqual(read.call_count,2)

    def test_busy_process_lock_refuses_before_import_or_device_discovery(self):
        loader=Mock(side_effect=AssertionError('Must not load RF runtime'))
        with self.lock_path.open('a+b') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with tempfile.TemporaryDirectory() as temporary:
                folder=Path(temporary)/'busy'
                result=self.validate_recording(folder, runtime_loader=loader)
                self.assertEqual(result['status'],'FAILED')
                self.assertEqual(result['stage'],'ACQUIRING_LOCK')
                self.assertIsNone(result['before'])
                loader.assert_not_called()
                self.assert_saved(folder,'FAILED')
        # Failure releases only its own descriptor and permits a later run.
        with self.lock_path.open('a+b') as free:
            fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_process_lock_stays_held_until_final_readback(self):
        def read(uri):
            with self.lock_path.open('a+b') as challenger:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(challenger, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.settings()
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)/'held'
            result=self.validate_recording(folder,runtime_loader=lambda:self.runtime(read=read),
                graph_compiler=lambda folder, root:lambda:self.graph(folder))
            self.assertEqual(result['status'],'RECORDED')
        with self.lock_path.open('a+b') as free:
            fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_existing_evidence_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)
            evidence=folder/'validation.json';evidence.write_text('historical evidence')
            with self.assertRaises(FileExistsError):
                self.validate_recording(folder,runtime_loader=self.runtime)
            self.assertEqual(evidence.read_text(),'historical evidence')


if __name__ == '__main__':
    unittest.main()
