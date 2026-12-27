"""Metadata boundaries and optional installed decoder integration."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
import numpy as np

SPEC=importlib.util.spec_from_file_location('wifi_decoder',Path(__file__).resolve().parents[1]/'services/wifi-decoder/wifi_decoder.py')
wifi=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(wifi)

class WifiDecoderTests(unittest.TestCase):
    def test_frame_summary_retains_no_identifiers_or_payload(self):
        result=wifi.frame_summary(bytes([0x80,0])+b'PRIVATE_ADDRESS_AND_CONTENT')
        self.assertEqual(result['advertised_role'],'ACCESS_POINT_ROLE_ADVERTISED')
        self.assertEqual(result['device_type'],'UNKNOWN')
        self.assertIsNone(result['distance_m'])
        self.assertFalse(result['payload_saved'])
        self.assertNotIn('PRIVATE',str(result))
        self.assertIsNone(wifi.frame_summary(b'\x01\x00'))
        self.assertIsNone(wifi.frame_summary(b''))

    def test_narrowband_and_nonfinite_configuration_rejected(self):
        for rate in (1e6,float('nan'),True):
            with self.assertRaises(ValueError):wifi.decode_file('missing',rate,2412e6)
        with self.assertRaises(ValueError):wifi.decode_file('missing',20e6,float('inf'))

    def test_installed_decoder_noise_does_not_claim_devices(self):
        status=wifi.doctor()
        if not status['available']:self.skipTest('optional GNU Radio modules unavailable')
        with tempfile.NamedTemporaryFile(suffix='.c64') as source:
            np.random.default_rng(42).normal(size=400000).astype('<f4').tofile(source.name)
            result=wifi.decode_file(source.name,20e6,2412e6,mode='SIMULATED')
        self.assertEqual(result['decoded_frames'],0)
        self.assertEqual(result['status'],'NO_VALIDATED_FRAMES')
        self.assertEqual(result['mode'],'SIMULATED')
        self.assertIsNone(result['distance_m'])
        self.assertFalse(result['identifiers_saved'])

if __name__=='__main__':unittest.main()
