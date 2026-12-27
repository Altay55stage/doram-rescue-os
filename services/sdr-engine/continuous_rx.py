"""Persistent receive-only UHD session with bounded in-memory spectral summaries.

A single tuner observes one frequency at a time. Retunes and explicit recordings
create measured wall-clock gaps; this class never promises simultaneous coverage.
"""
from datetime import datetime, timezone
import math
import os
import time
import numpy as np
from sdr_engine import CHUNK, NFFT, _spectrum, validate_config


def utc():
    return datetime.now(timezone.utc).isoformat()


class ContinuousReceiver:
    def __init__(self, uhd_module=None, images_selector=None, sample_processor=None):
        self.sample_processor = sample_processor
        self.uhd = uhd_module
        self.images_selector = images_selector
        self.radio = self.streamer = None
        self.streaming = False
        self.last_receive_end = None
        self.retunes = 0
        self.cumulative_overflows = 0
        self.cumulative_timeouts = 0

    def open(self, config):
        c = validate_config(config)
        if c['mode'] != 'REAL':
            raise ValueError('ContinuousReceiver only accepts REAL reception')
        if self.radio is not None:
            return
        if self.images_selector is None:
            from hardware_manager import select_images
            self.images_selector = select_images
        images = self.images_selector()
        os.environ['UHD_IMAGES_DIR'] = images['path']
        if self.uhd is None:
            import uhd
            self.uhd = uhd
        try:
            self.radio = self.uhd.usrp.MultiUSRP('type=b200')
            if self.radio.get_rx_num_channels() < 1:
                raise RuntimeError('No RX channels available')
            if c['antenna_port'] not in self.radio.get_rx_antennas(0):
                raise ValueError('Requested receive antenna unavailable')
            self.radio.set_rx_rate(c['sample_rate_sps'], 0)
            self.radio.set_rx_gain(c['gain_db'], 0)
            self.radio.set_rx_bandwidth(c['bandwidth_hz'], 0)
            self.radio.set_rx_antenna(c['antenna_port'], 0)
            args = self.uhd.usrp.StreamArgs('fc32', 'sc16')
            args.channels = [0]
            self.streamer = self.radio.get_rx_stream(args)
        except Exception:
            self.close()
            raise

    def _stop_stream(self):
        if self.streamer is not None and self.streaming:
            self.streaming = False
            self.streamer.issue_stream_cmd(self.uhd.types.StreamCMD(self.uhd.types.StreamMode.stop_cont))

    def _drain(self):
        """Discard queued samples from the preceding tune; never label them anew."""
        if self.streamer is None:
            return 0
        discarded = 0
        buffer = np.empty((1, CHUNK), dtype=np.complex64)
        metadata = self.uhd.types.RXMetadata()
        for _ in range(16):
            n = int(self.streamer.recv(buffer, metadata, .01))
            discarded += n
            if not n or metadata.error_code == self.uhd.types.RXMetadataErrorCode.timeout:
                return discarded
        raise RuntimeError('RX queue did not drain after bounded stop; refusing retune contamination')

    def close(self):
        try:
            self._stop_stream()
        finally:
            # Drop streamer before radio: no native hardware owner survives release.
            self.streamer = None
            self.radio = None

    def receive(self, config, stop_event, yield_event=None):
        c = validate_config(config)
        self.open(c)
        created = utc()
        began = time.monotonic()
        self._stop_stream()
        discarded = self._drain() if self.retunes else 0
        tune_began = time.monotonic()
        self.radio.set_rx_freq(self.uhd.types.TuneRequest(c['frequency_hz']), 0)
        self.retunes += 1
        locked = None
        if 'lo_locked' in self.radio.get_rx_sensor_names(0):
            until = time.monotonic() + 1.
            locked = False
            while not stop_event.is_set() and time.monotonic() < until:
                locked = bool(self.radio.get_rx_sensor('lo_locked', 0).to_bool())
                if locked:
                    break
                stop_event.wait(.01)
            if not locked and not stop_event.is_set():
                raise RuntimeError('RX oscillator did not lock after retune')
        tune_settling_s = time.monotonic()-tune_began
        actual = {'frequency_hz': float(self.radio.get_rx_freq(0)),
                  'sample_rate_sps': float(self.radio.get_rx_rate(0)),
                  'gain_db': float(self.radio.get_rx_gain(0)),
                  'bandwidth_hz': float(self.radio.get_rx_bandwidth(0)),
                  'antenna_port': self.radio.get_rx_antenna(0)}
        rate, center = actual['sample_rate_sps'], actual['frequency_hz']
        target = int(rate*c['duration_s'])
        buffer = np.empty((1, CHUNK), dtype=np.complex64)
        metadata = self.uhd.types.RXMetadata()
        quality = {'overflow_events': 0, 'timeouts': 0, 'out_of_sequence_events': 0,
                   'timestamp_gap_samples': 0, 'estimated_missing_samples': None,
                   'lo_locked': locked, 'near_fullscale_fraction': 0., 'zero_fraction': 0.,
                   'rms': None, 'errors': []}
        total = zeros = clipped = weight = 0
        energy = 0.
        power_sum = peak_power = None
        powers = []
        previous_end = None
        first_sample_gap = None
        processing_s = 0.
        weak_signals = None
        weak_candidates = {}
        processed_blocks = 0
        cmd = self.uhd.types.StreamCMD(self.uhd.types.StreamMode.start_cont)
        cmd.stream_now = True
        self.streamer.issue_stream_cmd(cmd)
        self.streaming = True
        deadline = time.monotonic() + c['duration_s'] + 5.
        try:
            while total < target and not stop_event.is_set() and not (yield_event and yield_event.is_set()):
                if time.monotonic() > deadline:
                    raise RuntimeError('Continuous reception deadline exceeded')
                n = int(self.streamer.recv(buffer[:, :min(CHUNK, target-total)], metadata, .2))
                error = metadata.error_code
                if error == self.uhd.types.RXMetadataErrorCode.timeout:
                    quality['timeouts'] += 1
                    self.cumulative_timeouts += 1
                    if quality['timeouts'] >= 3:
                        raise RuntimeError('Three RX timeouts')
                elif error == self.uhd.types.RXMetadataErrorCode.overflow:
                    quality['overflow_events'] += 1
                    self.cumulative_overflows += 1
                    quality['out_of_sequence_events'] += int(metadata.out_of_sequence)
                elif error != self.uhd.types.RXMetadataErrorCode.none:
                    raise RuntimeError('UHD RX error: ' + metadata.strerror())
                if not n:
                    continue
                now = time.monotonic()
                if total == 0 and self.last_receive_end is not None:
                    first_sample_gap = max(0., now-self.last_receive_end)
                chunk = buffer[0, :n]
                if not np.all(np.isfinite(chunk)):
                    raise RuntimeError('Nonfinite I/Q samples rejected')
                if metadata.has_time_spec:
                    timestamp = metadata.time_spec.get_real_secs()
                    if previous_end is not None:
                        quality['timestamp_gap_samples'] += max(0, int(round((timestamp-previous_end)*rate)))
                    previous_end = timestamp+n/rate
                    quality['estimated_missing_samples'] = quality['timestamp_gap_samples']
                magnitude = np.abs(chunk)
                energy += float(np.sum(magnitude.astype(np.float64)**2))
                zeros += int(np.count_nonzero(chunk == 0))
                clipped += int(np.count_nonzero((np.abs(chunk.real)>=.95)|(np.abs(chunk.imag)>=.95)))
                powers.append(10*math.log10(max(float(np.mean(magnitude.astype(np.float64)**2)), 1e-20)))
                powers = powers[-256:]
                spec = _spectrum(chunk, rate, center)
                if spec is not None:
                    axis, _, linear = spec
                    frames = n//NFFT
                    power_sum = linear*frames if power_sum is None else power_sum+linear*frames
                    peak_power = linear.copy() if peak_power is None else np.maximum(peak_power, linear)
                    weight += frames
                if self.sample_processor is not None:
                    processing_began = time.monotonic()
                    weak_signals = self.sample_processor(chunk, center_hz=center,
                        sample_rate_sps=rate, gain_db=actual['gain_db'])
                    processing_s += time.monotonic()-processing_began
                    processed_blocks += 1
                    if isinstance(weak_signals, dict):
                        for candidate in weak_signals.get('candidates', [])[:16]:
                            key = round(float(candidate['frequency_hz'])/(rate/NFFT))
                            previous = weak_candidates.get(key)
                            score = lambda value: max(float(value.get('estimated_noise_excess_db', 0)), float(value.get('burst_peak_excess_db', 0))-10)
                            if previous is None or score(candidate) > score(previous):
                                weak_candidates[key] = dict(candidate)
                        if len(weak_candidates) > 16:
                            weak_candidates = dict(sorted(weak_candidates.items(), key=lambda pair: score(pair[1]), reverse=True)[:16])
                total += n
                self.last_receive_end = now
        finally:
            # Retuning a running stream would mislabel transition samples.
            self._stop_stream()
        quality.update(rms=math.sqrt(energy/total) if total else None,
                       zero_fraction=zeros/total if total else 0.,
                       near_fullscale_fraction=clipped/total if total else 0.)
        analysis = {}
        if weight:
            db = 10*np.log10(np.maximum(power_sum/weight, 1e-20))
            analysis = {'frequency_hz': axis, 'power_db': db.tolist(),
                        'peak_power_db': (10*np.log10(np.maximum(peak_power, 1e-20))).tolist(),
                        'noise_db': float(np.median(db)), 'frame_nfft': NFFT,
                        'block_power_dbfs': powers,
                        'block_nominal_duration_s': CHUNK/rate,
                        'units': 'relative uncalibrated full scale'}
        if isinstance(weak_signals, dict):
            weak_signals = dict(weak_signals)
            weak_signals['candidates'] = sorted(weak_candidates.values(), key=lambda value:max(float(value.get('estimated_noise_excess_db',0)),float(value.get('burst_peak_excess_db',0))-10), reverse=True)
            weak_signals['candidate_scope'] = 'Strongest event per frequency bin across this dwell, at most 16; not simultaneous devices'
            weak_signals['processed_blocks_this_dwell'] = processed_blocks
            analysis['weak_signals'] = weak_signals
        return {'mode': 'REAL', 'status': 'COMPLETE' if total >= target else 'STOPPED',
                'created_utc': created, 'ended_utc': utc(), 'config': c,
                'actual_hardware': actual, 'quality': quality, 'analysis': analysis,
                'samples': total, 'receive_only': True,
                'continuous_rx': {'persistent_hardware_session': True, 'retunes': self.retunes,
                    'cumulative_overflow_events': self.cumulative_overflows,
                    'cumulative_timeouts': self.cumulative_timeouts,
                    'wall_clock_dwell_s': time.monotonic()-began,
                    'signal_processing_s': processing_s,
                    'tune_and_lo_settling_s': tune_settling_s,
                    'discarded_queued_samples_before_retune': discarded,
                    'wall_clock_gap_before_first_block_s': first_sample_gap,
                    'gap_scope': 'Host wall-clock block-delivery gap, not calibrated RF dead time',
                    'simultaneous_channel_coverage': False}}
