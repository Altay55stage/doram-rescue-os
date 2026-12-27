import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    import uhd  # noqa: F401
except ImportError as error:
    raise unittest.SkipTest('UHD Python is required for the transport runner') from error

from experiments import b200_transport_acceptance as runner


class B200TransportAcceptance(unittest.TestCase):
    def test_overflow_falls_back_and_first_complete_profile_wins(self):
        overflow = {'first_error': 'Overflow', 'complete': False, 'rate_sps': 20_000_000}
        complete = {'first_error': None, 'complete': True, 'rate_sps': 16_000_000}
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            output = Path(directory)
            with patch.object(runner, 'profile', side_effect=[overflow, complete]) as profile:
                runner.run(None, [(20_000_000, 'sc8', 60), (16_000_000, 'sc8', 60),
                                  (10_000_000, 'sc16', 60)], output, {}, True)
            proof = json.loads((output / 'transport.json').read_text())
        self.assertEqual(profile.call_count, 2)
        self.assertEqual(proof['selected'], complete)
        self.assertEqual(proof['records'], [overflow, complete])

    def test_transport_timeout_stops_without_another_attempt(self):
        timeout = {'first_error': 'UHD timeout', 'complete': False}
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            output = Path(directory)
            with patch.object(runner, 'profile', return_value=timeout) as profile:
                runner.run(None, [(20_000_000, 'sc8', 60), (16_000_000, 'sc8', 60)], output, {}, True)
            proof = json.loads((output / 'transport.json').read_text())
        profile.assert_called_once()
        self.assertIsNone(proof['selected'])
        self.assertEqual(proof['records'], [timeout])
