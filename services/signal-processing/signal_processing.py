"""Bounded-memory I/Q replay and temporal energy analysis; uncalibrated dB."""
from __future__ import annotations
from collections import deque
import math
from pathlib import Path
import numpy as np


def analyze_file(path, config: dict | None = None, stop_event=None) -> dict:
    """Replay little-endian complex64 without loading a complete capture.

    config sample_rate_sps and frequency_hz are required: a raw file has neither.
    A wrong historical sample-rate assumption is not corrected automatically.
    An optional threading.Event stops replay between bounded chunks and returns
    only processed samples with status STOPPED. The waterfall contains the last <=256 windows (one 32768-sample window by
    default), with explicit times; the mean spectrum covers the whole file.
    """
    cfg = dict(config or {})
    for key in ('sample_rate_sps', 'frequency_hz'):
        value = cfg.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'positive finite {key} required in replay config')
    nfft = cfg.get('nfft', 2048)
    if isinstance(nfft, bool) or not isinstance(nfft, int) or nfft < 128 or nfft > 8192 or nfft & (nfft-1):
        raise ValueError('nfft must be a power of two from 128 to 8192')
    chunk_samples = nfft*16
    p = Path(path)
    if not p.is_file() or p.stat().st_size % 8:
        raise ValueError('raw IQ must be a complete little-endian complex64 file')
    total_samples = p.stat().st_size//8
    if total_samples < nfft*2:
        raise ValueError('at least two FFT frames required')
    rate, center = cfg['sample_rate_sps'], cfg['frequency_hz']
    offsets = np.fft.fftshift(np.fft.fftfreq(nfft,1/rate))
    window = np.hanning(nfft).astype(np.float32)
    norm = float(np.sum(window)**2)
    total_power = np.zeros(nfft, dtype=np.float64)
    frame_count = 0
    waterfall, times, events = deque(maxlen=256), deque(maxlen=256), deque(maxlen=1000)
    count = zero_count = saturated = 0
    sum_squares = peak_amplitude = 0.0
    eligible = (np.abs(offsets) > .02*rate) & (np.abs(offsets) < .44*rate)
    with p.open('rb') as f:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            chunk = np.fromfile(f,dtype='<c8',count=chunk_samples)
            if not len(chunk):
                break
            if not np.isfinite(chunk).all():
                raise ValueError('capture contains nonfinite I/Q samples')
            amplitude_squared = chunk.real.astype(np.float64)**2 + chunk.imag.astype(np.float64)**2
            sum_squares += float(amplitude_squared.sum())
            zero_count += int(np.sum(amplitude_squared == 0))
            saturated += int(np.sum((np.abs(chunk.real)>=.95)|(np.abs(chunk.imag)>=.95)))
            peak_amplitude = max(peak_amplitude,float(np.sqrt(amplitude_squared.max())))
            frames = len(chunk)//nfft
            if frames:
                fft = np.fft.fftshift(np.fft.fft(chunk[:frames*nfft].reshape(frames,nfft)*window,axis=1),axes=1)
                powers = (np.abs(fft)**2)/norm
                total_power += powers.sum(axis=0)
                frame_count += frames
                db = 10*np.log10(np.maximum(powers.mean(axis=0),1e-20))
                # 512 display bins maximum; averaging power before dB avoids log averaging bias.
                stride = max(1,nfft//512)
                display = 10*np.log10(np.maximum(powers.mean(axis=0).reshape(-1,stride).mean(axis=1),1e-20))
                timestamp = count/rate
                waterfall.append(display.tolist()); times.append(timestamp)
                noise = float(np.median(db[eligible]))
                above = (db > noise+12) & eligible
                if above.any():
                    idx = int(np.argmax(np.where(eligible,db,-np.inf)))
                    events.append({'time_s':timestamp, 'duration_s':frames*nfft/rate,
                                   'frequency_hz':center+float(offsets[idx]),
                                   'power_db':float(db[idx]), 'noise_db':noise,
                                   'flagged_bins':int(above.sum()), 'kind':'ENERGY_ONLY'})
            count += len(chunk)
    stopped = stop_event is not None and stop_event.is_set() and count < total_samples
    if not frame_count:
        return {'frequency_hz': [], 'power_db': [], 'noise_db': None, 'waterfall': [],
                'waterfall_time_s': [], 'waterfall_frequency_hz': [], 'events': [],
                'samples': count, 'source_samples': total_samples, 'fft_frames': 0,
                'discarded_fft_tail_samples': count, 'duration_s': count/rate,
                'mode': cfg.get('mode','UNKNOWN'), 'status': 'STOPPED' if stopped else 'COMPLETE',
                'interrupted': stopped, 'quality': {'rms': None, 'overflow_count': None,
                'lost_samples': None, 'metadata_status': 'UNKNOWN_FOR_RAW_REPLAY'},
                'units': 'relative dB, not calibrated dBm'}
    mean_db = 10*np.log10(np.maximum(total_power/frame_count,1e-20))
    return {'frequency_hz':(center+offsets).tolist(),'power_db':mean_db.tolist(),
            'noise_db':float(np.median(mean_db[eligible])),
            'waterfall':list(waterfall),'waterfall_time_s':list(times),
            'waterfall_frequency_hz':(center+offsets.reshape(-1,max(1,nfft//512)).mean(axis=1)).tolist(),
            'waterfall_scope':'LAST_256_CHUNKS', 'events':list(events), 'events_scope':'LAST_1000_WINDOWS',
            'samples':count, 'source_samples':total_samples, 'status':'STOPPED' if stopped else 'COMPLETE',
            'interrupted':stopped, 'fft_frames':frame_count,'discarded_fft_tail_samples':count-frame_count*nfft,
            'duration_s':count/rate, 'mode':cfg.get('mode','UNKNOWN'),
            'units':'relative dB, not calibrated dBm',
            'quality':{'rms':math.sqrt(sum_squares/count),'max_amplitude':peak_amplitude,
                       'zero_fraction':zero_count/count,'near_fullscale_component_fraction':saturated/count,
                       'overflow_count':None,'lost_samples':None,'metadata_status':'UNKNOWN_FOR_RAW_REPLAY'},
            'limits':['Spectrum energy does not establish a protocol or source identity.',
                      'Raw replay cannot recover missing UHD overflow or timing metadata.']}
