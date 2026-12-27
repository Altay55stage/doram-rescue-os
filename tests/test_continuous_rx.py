"""Receive-only persistent lifecycle, bounded processing and radio arbitration."""
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'services'/'sdr-engine'))
from continuous_rx import ContinuousReceiver
from live_monitor import LiveMonitor


class Stream:
    def __init__(self):
        self.running = False
        self.commands = []
        self.samples = 0
        self.fail = False
    def issue_stream_cmd(self, command):
        self.commands.append(command.mode)
        self.running = command.mode == 'start'
    def recv(self, buffer, metadata, timeout):
        if self.fail:
            raise RuntimeError('USB disconnected')
        if not self.running:
            metadata.error_code = 'timeout'
            return 0
        n = buffer.shape[1]
        buffer[:] = .01*np.exp(2j*np.pi*.125*np.arange(n))
        metadata.error_code = 'none'
        metadata.out_of_sequence = False
        metadata.has_time_spec = True
        metadata.time_spec = types.SimpleNamespace(get_real_secs=lambda: self.samples/1e6)
        self.samples += n
        return n


class Radio:
    def __init__(self):
        self.stream = Stream()
        self.rate, self.freq, self.gain, self.bw, self.antenna = 1e6, 2412e6, 35., 1e6, 'RX2'
        self.tunes = []
    def get_rx_num_channels(self): return 1
    def get_rx_antennas(self, chan): return ['RX2']
    def set_rx_rate(self, value, chan): self.rate = value
    def set_rx_gain(self, value, chan): self.gain = value
    def set_rx_bandwidth(self, value, chan): self.bw = value
    def set_rx_antenna(self, value, chan): self.antenna = value
    def set_rx_freq(self, value, chan): self.freq = value; self.tunes.append(value)
    def get_rx_rate(self, chan): return self.rate
    def get_rx_freq(self, chan): return self.freq
    def get_rx_gain(self, chan): return self.gain
    def get_rx_bandwidth(self, chan): return self.bw
    def get_rx_antenna(self, chan): return self.antenna
    def get_rx_sensor_names(self, chan): return ['lo_locked']
    def get_rx_sensor(self, name, chan): return types.SimpleNamespace(to_bool=lambda: True)
    def get_rx_stream(self, args): return self.stream


def fake_uhd():
    radios = []
    def make(addr):
        assert addr == 'type=b200'
        radio = Radio(); radios.append(radio); return radio
    module = types.SimpleNamespace(usrp=types.SimpleNamespace(MultiUSRP=make,StreamArgs=lambda *a: types.SimpleNamespace()),
        types=types.SimpleNamespace(TuneRequest=lambda f:f, RXMetadata=lambda:types.SimpleNamespace(),
            StreamCMD=lambda mode:types.SimpleNamespace(mode=mode),StreamMode=types.SimpleNamespace(start_cont='start',stop_cont='stop'),
            RXMetadataErrorCode=types.SimpleNamespace(none='none',timeout='timeout',overflow='overflow')))
    return module, radios


CONFIG = {'mode':'REAL','duration_s':.05,'frequency_hz':2412e6,'sample_rate_sps':1e6,'gain_db':35.,'bandwidth_hz':1e6,'antenna_port':'RX2'}


class ContinuousRXTests(unittest.TestCase):
    def test_one_hardware_owner_across_tunes_and_bounded_processing(self):
        uhd, radios = fake_uhd(); seen = []
        def process(chunk, **context):
            seen.append((len(chunk),context)); return {'status':'MEASURED','count':len(chunk)}
        receiver = ContinuousReceiver(uhd,lambda:{'path':'/tmp/test-images'},process)
        first = receiver.receive(CONFIG,threading.Event())
        second = receiver.receive(dict(CONFIG,frequency_hz=2437e6),threading.Event())
        self.assertEqual(len(radios),1)
        self.assertEqual(radios[0].tunes,[2412e6,2437e6])
        self.assertEqual(first['samples'],50000)
        self.assertEqual(second['continuous_rx']['retunes'],2)
        self.assertIsNotNone(second['continuous_rx']['wall_clock_gap_before_first_block_s'])
        self.assertEqual(first['analysis']['weak_signals']['status'],'MEASURED')
        self.assertLessEqual(len(first['analysis']['block_power_dbfs']),256)
        self.assertTrue(all(n<=65536 for n,_ in seen))
        self.assertEqual(seen[0][1]['gain_db'],35.)
        receiver.close()
        self.assertIsNone(receiver.radio)
        self.assertIsNone(receiver.streamer)
        self.assertEqual(radios[0].stream.commands,['start','stop','start','stop'])

    def test_brief_candidate_is_retained_after_later_quiet_blocks(self):
        uhd, _ = fake_uhd(); calls = []
        def process(chunk, **context):
            calls.append(len(chunk))
            candidate = {'frequency_hz':context['center_hz']+125000,
                         'estimated_noise_excess_db':3., 'burst_peak_excess_db':21.}
            return {'mode':'REAL','candidates':[candidate] if len(calls)==1 else []}
        receiver = ContinuousReceiver(uhd, lambda:{'path':'/tmp/test-images'}, process)
        try:
            record = receiver.receive(dict(CONFIG,duration_s=.2),threading.Event())
            self.assertGreater(len(calls),1)
            self.assertEqual(len(record['analysis']['weak_signals']['candidates']),1)
            self.assertEqual(record['analysis']['weak_signals']['processed_blocks_this_dwell'],len(calls))
        finally: receiver.close()

    def test_overflow_is_exposed_not_silently_ignored(self):
        uhd, radios = fake_uhd()
        receiver = ContinuousReceiver(uhd,lambda:{'path':'/tmp/test-images'})
        receiver.open(CONFIG)
        original = radios[0].stream.recv
        def recv(buffer, metadata, timeout):
            n = original(buffer, metadata, timeout)
            metadata.error_code = 'overflow'
            metadata.out_of_sequence = True
            return n
        radios[0].stream.recv = recv
        try:
            record = receiver.receive(CONFIG,threading.Event())
            self.assertEqual(record['quality']['overflow_events'],1)
            self.assertEqual(record['quality']['out_of_sequence_events'],1)
            self.assertEqual(record['continuous_rx']['cumulative_overflow_events'],1)
        finally: receiver.close()

    def test_stop_command_on_receive_failure_and_explicit_close(self):
        uhd, radios = fake_uhd()
        receiver = ContinuousReceiver(uhd,lambda:{'path':'/tmp/test-images'})
        receiver.open(CONFIG); radios[0].stream.fail=True
        with self.assertRaisesRegex(RuntimeError,'USB disconnected'):
            receiver.receive(CONFIG,threading.Event())
        self.assertFalse(radios[0].stream.running)
        receiver.close();self.assertIsNone(receiver.radio)

    def test_no_simulated_fallback(self):
        uhd, radios = fake_uhd()
        receiver = ContinuousReceiver(uhd,lambda:{'path':'/tmp/test-images'})
        with self.assertRaisesRegex(ValueError,'only accepts REAL'):
            receiver.receive(dict(CONFIG,mode='SIMULATED'),threading.Event())
        self.assertEqual(radios,[])

    def test_monitor_releases_native_owner_before_recording(self):
        requested = threading.Event(); lock = threading.Lock(); captured = threading.Event(); closed = threading.Event()
        instances = []
        class Receiver:
            def __init__(self, **kwargs): instances.append(self)
            def receive(self, config, stop, yield_event):
                captured.set()
                while not stop.is_set() and not yield_event.wait(.01): pass
                return {'mode':'REAL','status':'STOPPED'}
            def close(self): closed.set()
        with tempfile.TemporaryDirectory() as temporary:
            monitor = LiveMonitor(Path(temporary),radio_lock=lock,radio_requested=requested,receiver_factory=Receiver)
            monitor.start()
            try:
                self.assertTrue(captured.wait(1))
                requested.set()
                self.assertTrue(lock.acquire(timeout=1))
                try:
                    self.assertTrue(closed.is_set())
                    self.assertEqual(len(instances),1)
                    time.sleep(.05)
                    self.assertEqual(len(instances),1)
                finally: lock.release()
            finally: self.assertTrue(monitor.stop())
            self.assertEqual(monitor.snapshot()['status'],'STOPPED')


if __name__=='__main__': unittest.main()
