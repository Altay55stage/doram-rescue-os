"""One real-path control flow with a fake IIO transport. No hardware activity."""
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'experiments/gnuradio'), str(ROOT / 'services/sdr-engine')]
from controlled_pluto import ControlledPluto
from pluto_controlled_rx import NETWORK_DEVICES, SAMPLES, run


class ControlledCapture(unittest.TestCase):
    def make_binding(self):
        fields = {'frequency': '2400000000', 'sampling_frequency': '30720000',
                  'rf_bandwidth': '18000000', 'gain_control_mode': 'slow_attack',
                  'hardwaregain': '71 dB'}
        rf = SimpleNamespace(attrs={key: SimpleNamespace(value=value) for key, value in fields.items()})
        fmt = SimpleNamespace(bits=12, length=16, shift=0, is_be=False, is_signed=True)
        iq = SimpleNamespace(data_format=fmt, read=lambda _: np.full(SAMPLES, 100, np.int16).tobytes())
        phy = SimpleNamespace(find_channel=lambda *args: rf)
        adc = SimpleNamespace(sample_size=4, find_channel=lambda *args: iq, set_kernel_buffers_count=Mock())
        ctx = SimpleNamespace(devices=[SimpleNamespace(name=name) for name in sorted(NETWORK_DEVICES)],
                              find_device=lambda name: phy if name == 'ad9361-phy' else adc,
                              set_timeout=Mock())

        class Buffer:
            _buffer = object()

            def __len__(self):
                return SAMPLES * 4

        return SimpleNamespace(
            version=(0, 26, ''), scan_contexts=Mock(return_value={'usb:test': 'fixture'}), Context=Mock(return_value=ctx),
            Buffer=Mock(return_value=Buffer()), _buffer_refill=Mock(return_value=SAMPLES * 4),
        )

    def receipt(self, binding, capture, *, inventory=None, **options):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            if inventory is None:
                inventory = lambda: {'status': 'PRESENT', 'registry_ids': ['0x123']}
            status = run(folder, capture, loader=lambda: binding, inventory=inventory, **options)
            data = json.loads((folder / 'capture.json').read_text())
            stages = [json.loads(line)['stage'] for line in (folder / 'stages.jsonl').read_text().splitlines()]
            return status, data, stages, (folder / 'iq.npy').is_file()

    def test_diagnostic_reads_without_buffer(self):
        iio = self.make_binding()
        status, data, stages, iq = self.receipt(iio, False)
        self.assertEqual(status, 0)
        self.assertEqual(data['device_readback']['sample_rate_sps'], '30720000')
        self.assertFalse(iq)
        iio.Buffer.assert_not_called()
        self.assertIn('IIO_RELEASED', stages)

    def test_capture_uses_one_context_one_refill_and_saves_before_postread(self):
        iio = self.make_binding()
        status, data, stages, iq = self.receipt(iio, True)
        self.assertEqual(status, 0)
        self.assertEqual(data['sample_count'], SAMPLES)
        self.assertEqual(data['transferred_bytes'], SAMPLES * 4)
        self.assertEqual(len(data['iq_sha256']), 64)
        self.assertTrue(iq)
        self.assertLess(stages.index('IQ_SAVED'), stages.index('RF_AFTER'))
        iio.Context.assert_called_once_with('usb:test')
        iio.Buffer.assert_called_once()
        iio._buffer_refill.assert_called_once()

    def test_io_error_stops_before_buffer(self):
        iio = self.make_binding()
        iio.Context.side_effect = OSError(5, 'Input/output error')
        status, data, stages, iq = self.receipt(iio, True)
        self.assertEqual(status, 1)
        self.assertEqual(data['status'], 'FAILED')
        self.assertEqual(stages[2:4], ['IIO_DISCOVERED', 'ERROR'])
        self.assertFalse(iq)
        iio.Buffer.assert_not_called()

    def test_partial_transfer_stops_and_does_not_retry(self):
        iio = self.make_binding()
        iio._buffer_refill.return_value = SAMPLES * 2
        status, data, _, iq = self.receipt(iio, True)
        self.assertEqual(status, 1)
        self.assertIn('Transfert partiel', data['error'])
        self.assertFalse(iq)
        iio._buffer_refill.assert_called_once()

    def test_explicit_network_transport_never_discovers_usb(self):
        iio = self.make_binding()
        route = Mock(return_value={'address': '192.168.2.1', 'interface': 'en12'})
        status, data, stages, iq = self.receipt(iio, True, uri='ip:192.168.2.1', interface='en12', route=route)
        self.assertEqual(status, 0)
        self.assertEqual(data['transport'], 'IP')
        self.assertEqual(set(data['device_names']), NETWORK_DEVICES)
        self.assertEqual(data['network_before'], data['network_after'])
        self.assertIn('BUFFER_REFILLED', stages)
        self.assertTrue(iq)
        iio.Context.assert_called_once_with('ip:192.168.2.1')
        iio._buffer_refill.assert_called_once()
        iio.scan_contexts.assert_not_called()

    def test_network_failure_does_not_fall_back_to_usb(self):
        iio = self.make_binding()
        iio.Context.side_effect = TimeoutError(60, 'Operation timed out')
        route = Mock(return_value={'address': '192.168.2.1', 'interface': 'en12'})
        status, data, _, iq = self.receipt(iio, True, uri='ip:192.168.2.1', interface='en12', route=route)
        self.assertEqual(status, 1)
        self.assertEqual(data['error_type'], 'TimeoutError')
        self.assertEqual(data['usb_after']['status'], 'PRESENT')
        self.assertFalse(iq)
        iio.Context.assert_called_once_with('ip:192.168.2.1')
        iio.Buffer.assert_not_called()
        iio.scan_contexts.assert_not_called()

    def test_usb_loss_before_network_buffer_aborts(self):
        iio = self.make_binding()
        inventory = Mock(side_effect=[{'status': 'PRESENT'}, {'status': 'ABSENT'}, {'status': 'ABSENT'}])
        route = Mock(return_value={'address': '192.168.2.1', 'interface': 'en12'})
        status, data, _, _ = self.receipt(iio, True, uri='ip:192.168.2.1', inventory=inventory, route=route)
        self.assertEqual(status, 1)
        self.assertEqual(data['usb_after']['status'], 'ABSENT')
        iio.Buffer.assert_not_called()

    def test_network_requires_matching_diagnostic_before_each_capture(self):
        uri = 'ip:192.168.2.1'
        with tempfile.TemporaryDirectory() as root, patch.dict(
                'os.environ', {'DORAM_PLUTO_IIO_URI': uri, 'DORAM_PLUTO_IIO_INTERFACE': 'en12'}):
            controller = ControlledPluto(root, threading.Lock())
            usb = {'status': 'PRESENT', 'registry_ids': ['0x123']}
            controller._usb_inventory = Mock(return_value=usb)
            folder = controller.base / 'controlled-fixture'
            folder.mkdir(parents=True)
            record = {'status': 'COMPLETE', 'usb_after': usb, 'network_after': {'interface': 'en12'}}
            for operation, configured_uri, ready in (
                    ('DIAGNOSTIC', 'usb:', False), ('CAPTURE', uri, False), ('DIAGNOSTIC', uri, True)):
                controller._write(folder / 'capture.json', {**record, 'operation': operation,
                                                           'configured_uri': configured_uri})
                self.assertEqual(controller.snapshot()['capture_ready'], ready)
                if not ready:
                    with self.assertRaises(BlockingIOError):
                        controller.start(capture=True)
