"""Bounded-memory I/Q acquisition, explicit deterministic simulation, RX-only UHD.

UHD API reference: https://uhd.readthedocs.io/en/latest/page_stream.html
Overflow semantics: https://github.com/EttusResearch/uhd/blob/master/host/examples/python/benchmark_rate.py
"""
from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import time
import numpy as np

CHUNK = 65536
NFFT = 1024


def validate_config(config):
    c = {'mode': 'SIMULATED', 'frequency_hz': 2412e6, 'sample_rate_sps': 1e6,
         'gain_db': 20., 'bandwidth_hz': 1e6, 'antenna_port': 'RX2', 'duration_s': 1.,
         'seed': 20261105}
    c.update(config)
    if c['mode'] not in ('SIMULATED', 'REAL'):
        raise ValueError('mode must be SIMULATED or REAL; automatic fallback is prohibited')
    ranges = {'frequency_hz': (50e6, 6e9), 'sample_rate_sps': (200000, 4e6),
              'gain_db': (0, 76), 'bandwidth_hz': (200000, 56e6), 'duration_s': (.05, 3600)}
    for key, (low, high) in ranges.items():
        value = c[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f'{key} must be finite in [{low}, {high}]')
        c[key] = float(value)
    if c['antenna_port'] not in ('RX2', 'TX/RX'):
        raise ValueError('antenna_port must be RX2 or TX/RX (receive only)')
    if type(c['seed']) is not int or not 0 <= c['seed'] <= 2**32-1:
        raise ValueError('seed must be uint32 integer')
    return c


def _spectrum(chunk, rate, center):
    frames = chunk[:len(chunk)//NFFT*NFFT].reshape(-1, NFFT)
    if not len(frames):
        return None
    window = np.hanning(NFFT)
    power = np.mean(np.abs(np.fft.fftshift(np.fft.fft(frames * window, axis=1), axes=1))**2, axis=0) / np.sum(window)**2
    db = 10*np.log10(np.maximum(power, 1e-20))
    offsets = np.fft.fftshift(np.fft.fftfreq(NFFT, 1/rate))
    return (center+offsets).tolist(), db.tolist(), power


def capture_stream(config, folder, stop_event, on_frame=None):
    c = validate_config(config)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    raw = folder/'capture.iq.complex64'
    if raw.exists():
        raise ValueError('Refusing to overwrite existing I/Q capture')
    required = int(c['sample_rate_sps'] * c['duration_s']) * 8
    if shutil.disk_usage(folder).free < required + 64*1024*1024:
        raise RuntimeError('Insufficient free disk for requested raw I/Q capture')
    created = datetime.now(timezone.utc).isoformat()
    quality = {'overflow_events': 0, 'timeouts': 0, 'out_of_sequence_events': 0,
               'estimated_missing_samples': None, 'timestamp_gap_samples': 0, 'rx_metadata': [],
               'loss_estimate_scope': 'Positive gaps between timestamped received blocks only; zero does not prove no RF/USB loss',
               'near_fullscale_fraction': 0., 'zero_fraction': 0., 'rms': None,
               'lo_locked': None, 'sample_units': 'relative uncalibrated full scale', 'errors': []}
    record = {'id': folder.name, 'created_utc': created, 'mode': c['mode'], 'config': c,
              'quality': quality, 'analysis': {}, 'samples': 0, 'raw_file': raw.name,
              'status': 'RUNNING', 'receive_only': True, 'distance_m': None,
              'attribution': 'NOT_ESTABLISHED'}
    radio = streamer = uhd = None
    waterfall = deque(maxlen=256)
    frame_times = deque(maxlen=256)
    count = zeros = clipped = 0
    energy = 0.
    power_sum = None
    spectral_weight = 0
    digest = hashlib.sha256()
    started = time.monotonic()
    previous_end = None
    last_callback = float("-inf")
    try:
        if c['mode'] == 'REAL':
            from hardware_manager import select_images
            images = select_images()
            os.environ['UHD_IMAGES_DIR'] = images['path']
            import uhd
            radio = uhd.usrp.MultiUSRP('type=b200')
            # UHD has loaded and accepted this image pair for this device.
            # This runtime compatibility check does not establish authenticity.
            images = dict(images, compatibility='UHD_INITIALIZED')
            if radio.get_rx_num_channels() < 1:
                raise RuntimeError('No RX channels available')
            available = list(radio.get_rx_antennas(0))
            if c['antenna_port'] not in available:
                raise ValueError('RX antenna unavailable: ' + str(available))
            radio.set_rx_rate(c['sample_rate_sps'], 0)
            radio.set_rx_freq(uhd.types.TuneRequest(c['frequency_hz']), 0)
            radio.set_rx_gain(c['gain_db'], 0)
            radio.set_rx_bandwidth(c['bandwidth_hz'], 0)
            radio.set_rx_antenna(c['antenna_port'], 0)
            record['actual_hardware'] = {'frequency_hz': float(radio.get_rx_freq(0)),
                'sample_rate_sps': float(radio.get_rx_rate(0)), 'gain_db': float(radio.get_rx_gain(0)),
                'bandwidth_hz': float(radio.get_rx_bandwidth(0)), 'antenna_port': radio.get_rx_antenna(0),
                'uhd_version': uhd.get_version_string(), 'images': images, 'rx_info': dict(radio.get_usrp_rx_info(0))}
            if 'lo_locked' in radio.get_rx_sensor_names(0):
                until = time.monotonic() + 2.
                while time.monotonic() < until and not stop_event.is_set():
                    quality['lo_locked'] = bool(radio.get_rx_sensor('lo_locked', 0).to_bool())
                    if quality['lo_locked']:
                        break
                    stop_event.wait(.05)
                if quality['lo_locked'] is not True and not stop_event.is_set():
                    raise RuntimeError('RX local oscillator did not lock')
            args = uhd.usrp.StreamArgs('fc32', 'sc16')
            args.channels = [0]
            streamer = radio.get_rx_stream(args)
            metadata = uhd.types.RXMetadata()
            cmd = uhd.types.StreamCMD(uhd.types.StreamMode.start_cont)
            cmd.stream_now = True
            streamer.issue_stream_cmd(cmd)
        rate = record.get('actual_hardware', c)['sample_rate_sps']
        center = record.get('actual_hardware', c)['frequency_hz']
        requested = int(rate*c['duration_s'])
        if shutil.disk_usage(folder).free < requested*8+64*1024*1024:
            raise RuntimeError('Actual sample rate exceeds available disk budget')
        record['requested_samples'] = requested
        buffer = np.empty((1, CHUNK), dtype=np.complex64)
        rng = np.random.default_rng(c['seed'])
        deadline = time.monotonic() + c['duration_s'] + 10.
        with raw.open('xb') as output:
            while count < requested and not stop_event.is_set():
                n = min(CHUNK, requested-count)
                if time.monotonic() > deadline:
                    raise RuntimeError('Acquisition wall-clock deadline exceeded')
                if streamer is None:
                    indices = np.arange(count, count+n)
                    t = indices/rate
                    noise = .012*(rng.normal(size=n)+1j*rng.normal(size=n))
                    gate = ((t % .4) < .22).astype(float)
                    chunk = (noise+.065*gate*np.exp(2j*np.pi*min(123000, .2*rate)*t)).astype('<c8')
                else:
                    n = int(streamer.recv(buffer[:, :n], metadata, 1.0))
                    error = metadata.error_code
                    if error != uhd.types.RXMetadataErrorCode.none:
                        if len(quality['rx_metadata']) < 100:
                            quality['rx_metadata'].append({'sample_offset': count, 'error': metadata.strerror(),
                                'out_of_sequence': bool(metadata.out_of_sequence)})
                        if error == uhd.types.RXMetadataErrorCode.timeout:
                            quality['timeouts'] += 1
                            if quality['timeouts'] >= 3:
                                raise RuntimeError('Three RX timeouts; partial capture preserved')
                        elif error == uhd.types.RXMetadataErrorCode.overflow:
                            quality['overflow_events'] += 1
                            quality['out_of_sequence_events'] += int(metadata.out_of_sequence)
                        else:
                            raise RuntimeError('UHD RX error: ' + metadata.strerror())
                    if n <= 0:
                        continue
                    chunk = np.asarray(buffer[0, :n], dtype='<c8')
                    if metadata.has_time_spec:
                        timestamp = metadata.time_spec.get_real_secs()
                        if previous_end is not None:
                            gap = int(round((timestamp-previous_end)*rate))
                            if gap > 1:
                                quality['timestamp_gap_samples'] += gap
                        previous_end = timestamp+n/rate
                        quality['estimated_missing_samples'] = quality['timestamp_gap_samples']
                if not np.all(np.isfinite(chunk)):
                    raise RuntimeError('Nonfinite I/Q samples rejected')
                payload = chunk.tobytes()
                output.write(payload)
                digest.update(payload)
                magnitude = np.abs(chunk)
                zeros += int(np.count_nonzero(chunk == 0))
                clipped += int(np.count_nonzero((np.abs(chunk.real)>=.95)|(np.abs(chunk.imag)>=.95)))
                energy += float(np.sum(magnitude.astype(np.float64)**2))
                spec = _spectrum(chunk, rate, center)
                if spec:
                    axis, db, power = spec
                    weight = len(chunk)//NFFT
                    power_sum = power*weight if power_sum is None else power_sum+power*weight
                    spectral_weight += weight
                    waterfall.append(db)
                    frame_times.append(count/rate)
                    record['analysis'] = {'frequency_hz': axis, 'power_db': (10*np.log10(np.maximum(power_sum/spectral_weight, 1e-20))).tolist(),
                        'waterfall': list(waterfall), 'waterfall_time_s': list(frame_times),
                        'noise_db': float(np.median(db)), 'units': 'relative dBFS; not dBm',
                        'frame_nfft': NFFT, 'attribution': 'Energy only; no device or protocol identification'}
                count += n
                record['samples'] = count
                quality.update(zero_fraction=zeros/count, near_fullscale_fraction=clipped/count, rms=math.sqrt(energy/count))
                if on_frame and (time.monotonic()-last_callback >= .2 or count >= requested):
                    # Rows are immutable after creation; avoid serializing the entire
                    # waterfall on the RX thread and starving USB reception.
                    snapshot = dict(record)
                    snapshot['config'] = dict(c)
                    snapshot['quality'] = dict(quality)
                    snapshot['quality']['rx_metadata'] = list(quality['rx_metadata'])
                    snapshot['quality']['errors'] = list(quality['errors'])
                    snapshot['analysis'] = dict(record['analysis'])
                    on_frame(snapshot)
                    last_callback = time.monotonic()
                if streamer is None:
                    stop_event.wait(max(0., count/rate-(time.monotonic()-started)))
        record['status'] = 'STOPPED' if stop_event.is_set() else 'COMPLETE'
    except Exception as exc:
        quality['errors'].append(str(exc))
        record['status'] = 'FAILED'
        raise
    finally:
        if streamer is not None:
            try:
                cmd = uhd.types.StreamCMD(uhd.types.StreamMode.stop_cont)
                streamer.issue_stream_cmd(cmd)
            except Exception as exc:
                quality['errors'].append('Stop stream failed: ' + str(exc))
        record['samples'] = count
        record['elapsed_s'] = time.monotonic()-started
        record['sha256'] = digest.hexdigest() if raw.exists() else None
        record['ended_utc'] = datetime.now(timezone.utc).isoformat()
        (folder/'record.json').write_text(json.dumps(record, indent=2, allow_nan=False))
        manifest = {raw.name: record['sha256']} if raw.exists() else {}
        manifest['record.json'] = hashlib.sha256((folder/'record.json').read_bytes()).hexdigest()
        (folder/'manifest.json').write_text(json.dumps({'sha256': manifest}, indent=2))
    return record
