"""Bounded time/frequency summaries of received samples, without protocol claims.

An event is connected energy in a sampled buffer, not an identified transmitter.
Times assume the announced sample rate; USB continuity is not established here.
"""
from __future__ import annotations

import math

import numpy as np


def _runs(mask):
    indices = np.flatnonzero(mask)
    if not indices.size:
        return []
    return np.split(indices, np.where(np.diff(indices) > 1)[0] + 1)


def analyze_temporal(samples, sample_rate_sps, center_hz, rf_bandwidth_hz, *,
                     max_time_rows=64, max_frequency_bins=128):
    """Return JSON-safe spectral events and a max-pooled waterfall.

    Five-bin smoothing suppresses isolated periodogram spikes. Energy exceeding
    the buffer's estimated spectral floor by 10 dB forms candidate regions.
    Adjacent frames with overlapping regions are grouped. The floor can learn a
    persistent full-band emission; absence of a region never proves silence.
    """
    values = np.asarray(samples)
    if (values.ndim != 1 or not np.iscomplexobj(values) or values.size < 4096
            or values.size > 4_194_304):
        raise ValueError('Expected 4096 to 4194304 complex samples')
    if not np.isfinite(values).all() or not np.any(values):
        raise ValueError('Non-finite or all-zero I/Q capture')
    rate, center, bandwidth = map(float, (sample_rate_sps, center_hz, rf_bandwidth_hz))
    if not all(math.isfinite(v) and v > 0 for v in (rate, center, bandwidth)):
        raise ValueError('Positive finite RF settings required')
    if (isinstance(max_time_rows, bool) or isinstance(max_frequency_bins, bool)
            or not isinstance(max_time_rows, int) or not isinstance(max_frequency_bins, int)
            or not 1 <= max_time_rows <= 64 or not 1 <= max_frequency_bins <= 128):
        raise ValueError('Preview bounds: 1..64 time rows and 1..128 frequency bins')
    nfft = 2048
    frame_count = values.size // nfft
    frames = values[:frame_count*nfft].reshape(-1, nfft)
    transformed = np.fft.fftshift(np.fft.fft(frames*np.hanning(nfft), axis=1), axes=1)
    power = np.abs(transformed)**2
    del transformed
    frequency = center + np.fft.fftshift(np.fft.fftfreq(nfft, 1/rate))
    step, frame_duration = rate/nfft, nfft/rate
    usable = np.abs(frequency-center) < min(rate*.44, bandwidth*.45)
    usable &= np.abs(frequency-center) > 2*step
    if np.count_nonzero(usable) < 5:
        raise ValueError('Usable RF band is narrower than temporal FFT resolution')
    # Smooth frequency only. Event times still use every original FFT frame.
    smooth = np.zeros_like(power)
    # Do not smear the excluded LO/DC peak or out-of-band energy into candidates.
    padded = np.pad(np.where(usable, power, 0), ((0, 0), (2, 2)), mode='edge')
    for offset in range(5):
        smooth += padded[:, offset:offset+nfft] / 5
    del padded
    floor = max(float(np.percentile(smooth[:, usable], 20)), 1e-30)
    threshold = floor * 10**(10/10)
    rail_fraction = float(np.mean((np.abs(values.real) >= .999) | (np.abs(values.imag) >= .999)))
    clipped = rail_fraction > .001
    regions = []
    active = []
    for frame_index in range(frame_count):
        following = []
        for bins in _runs((smooth[frame_index] > threshold) & usable):
            if bins.size < 2:
                continue
            low, high = int(bins[0]), int(bins[-1])
            matches = [event for event in active if low <= event['last_high']+1
                       and high >= event['last_low']-1]
            peak_bin = int(bins[np.argmax(power[frame_index, bins])])
            peak_power = float(power[frame_index, peak_bin])
            edge = (low == 0 or high == nfft-1 or not usable[max(0, low-1)]
                    or not usable[min(nfft-1, high+1)])
            event = {'start': frame_index, 'end': frame_index, 'last_low': low,
                     'last_high': high, 'widths': [int(bins.size)], 'frames': {frame_index},
                     'peak_bin': peak_bin, 'peak_power': peak_power, 'edge': bool(edge)}
            for prior in matches:
                active.remove(prior)
                event['start'] = min(event['start'], prior['start'])
                event['widths'].extend(prior['widths'])
                event['frames'].update(prior['frames'])
                event['edge'] |= prior['edge']
                if prior['peak_power'] > event['peak_power']:
                    event['peak_power'], event['peak_bin'] = prior['peak_power'], prior['peak_bin']
            following.append(event)
        regions.extend(active)
        active = following
    regions.extend(active)
    # Reject isolated time/frequency spikes. This is a heuristic, not a Pfa model.
    regions = [event for event in regions if len(event['frames']) >= 2]
    regions.sort(key=lambda event: event['peak_power'], reverse=True)
    events = []
    for region in regions[:24]:
        truncated = region['start'] == 0 or region['end'] == frame_count-1
        events.append({
            'kind': 'RF_ENERGY_REGION', 'protocol': 'UNKNOWN', 'bluetooth_state': 'UNKNOWN',
            'center_hz': float(frequency[region['peak_bin']]),
            'start_s': region['start']*frame_duration,
            'end_s': (region['end']+1)*frame_duration,
            'nominal_duration_s': (region['end']-region['start']+1)*frame_duration,
            'duration_truncated': bool(truncated), 'duration_valid': False,
            'time_basis': 'SAMPLE_INDEX_AT_REPORTED_RATE',
            'width_hz': float(np.median(region['widths'])*step),
            'width_valid': not clipped and not region['edge'],
            'touches_frequency_edge': bool(region['edge']),
            'above_floor_db': float(10*np.log10(max(region['peak_power'], 1e-30)/floor)),
            'frame_count': len(region['frames']),
        })
    # Max pooling retains brief bursts in the preview; it is not average PSD.
    time_groups = np.array_split(np.arange(frame_count), min(max_time_rows, frame_count))
    frequency_groups = np.array_split(np.arange(nfft), min(max_frequency_bins, nfft))
    max_power = max(float(power.max()), 1e-30)
    preview = []
    for rows in time_groups:
        peaks = power[rows].max(axis=0)
        preview.append([float(max(-80, 10*np.log10(max(float(peaks[bins].max()), 1e-30)/max_power)))
                        for bins in frequency_groups])
    return {
        'frame_count': frame_count, 'fft_size': nfft, 'frequency_resolution_hz': step,
        'frame_duration_s': frame_duration,
        'nominal_duration_s': frame_count*frame_duration,
        'discarded_tail_samples': int(values.size-frame_count*nfft),
        'time_basis': 'SAMPLE_INDEX_AT_REPORTED_RATE', 'continuity_verified': False,
        'protocol': 'UNKNOWN', 'bluetooth_state': 'UNKNOWN', 'hopping_rate_hz': None,
        'quality': {'clipping_detected': clipped, 'near_scale_limit_fraction': rail_fraction},
        'method': {'threshold_above_floor_db': 10, 'noise_floor_percentile': 20,
                   'frequency_smoothing_bins': 5,
                   'width_definition': 'Median contiguous threshold width after five-bin smoothing',
                   'minimum_consecutive_frames': 2, 'maximum_events': 24,
                   'width_edge_uncertainty_hz': 5*step},
        'waterfall': {
            'time_s': [float(rows[0]*frame_duration) for rows in time_groups],
            'frequency_hz': [float(np.mean(frequency[bins])) for bins in frequency_groups],
            'usable_frequency': [bool(np.all(usable[bins])) for bins in frequency_groups],
            'power_relative_db': preview, 'unit': 'RELATIVE_PEAK_NORMALIZED_DB',
            'aggregation': 'MAX_POWER_BLOCKS',
        },
        'events': events, 'retained_regions': len(events),
        'regions_truncated': len(regions) > 24,
        'notes': [
            'Régions d’énergie dans un tampon ; ni nombre d’appareils ni état de connexion.',
            'Temps nominaux selon le débit annoncé ; continuité USB non vérifiée.',
            'La moyenne de cinq bins élargit les bords ; pas une largeur occupée à 99 %.',
            'Le plancher peut absorber une émission persistante occupant toute la bande.',
            'Le saut de fréquence et le protocole nécessitent des observations et validations supplémentaires.',
        ],
    }
