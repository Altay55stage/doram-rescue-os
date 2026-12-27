"""Offline comparison on identical I/Q; no radio access or protocol inference.

Frame statistics use the first eight frames as a *declared quiet reference*.
That assumption is unverified on an arbitrary real capture and is reported.
"""
from __future__ import annotations

import math
import time

import numpy as np
from spectral_events import analyze_temporal


def _regions(mask):
    indices = np.flatnonzero(mask)
    return np.split(indices, np.where(np.diff(indices) > 1)[0] + 1) if indices.size else []


def compare_detectors(samples, settings, truth=None, provenance='UNKNOWN'):
    """Characterize at most 1,048,576 complex samples, without altering inputs.

    Settings require frequency_hz, sample_rate_sps and rf_bandwidth_hz.
    Optional truth is a bool vector per 2048-sample frame; it is accepted only
    for SIMULATED fixtures. The common scoring domain excludes reference frames.
    """
    started = time.perf_counter()
    if provenance not in ('REAL', 'REPLAY', 'SIMULATED', 'UNKNOWN'):
        raise ValueError('Explicit REAL, REPLAY, SIMULATED or UNKNOWN provenance required')
    values = np.asarray(samples)
    if (values.ndim != 1 or not np.iscomplexobj(values)
            or not 2048*24 <= values.size <= 1_048_576
            or not np.isfinite(values).all() or not np.any(values)):
        raise ValueError('24..512 finite nonzero complex 2048-sample frames required')
    if not isinstance(settings, dict):
        raise ValueError('RF settings required')
    config = {}
    for key in ('frequency_hz', 'sample_rate_sps', 'rf_bandwidth_hz'):
        raw = settings.get(key)
        if isinstance(raw, bool):
            raise ValueError(key + ': positive finite number required')
        try:
            value = float(raw)
        except (ValueError, TypeError):
            raise ValueError(key + ': positive finite number required') from None
        if not math.isfinite(value) or value <= 0:
            raise ValueError(key + ': positive finite number required')
        config[key] = value
    rate, center, bandwidth = (config[k] for k in ('sample_rate_sps', 'frequency_hz', 'rf_bandwidth_hz'))
    nfft = 2048
    count = values.size // nfft
    frames = values[:count*nfft].reshape(-1, nfft)
    frame_power = np.mean(np.abs(frames) ** 2, axis=1)
    frame_db = 10*np.log10(np.maximum(frame_power, 1e-30))
    reference = float(np.median(frame_power[:8]))
    fixed = frame_power > reference*10**(.8)
    adaptive = np.zeros(count, dtype=bool)
    temporal = np.zeros(count, dtype=bool)
    adaptive_threshold = np.full(count, np.nan)
    temporal_threshold = np.full(count, np.nan)
    # Causal reference-window adaptive detector, not a calibrated CFAR Pfa.
    # Two preceding guard frames keep a leading edge out of its own background.
    for i in range(18, count):
        training = frame_power[i-18:i-2]
        adaptive_threshold[i] = float(np.mean(training))*4
        adaptive[i] = frame_power[i] > adaptive_threshold[i]
        previous = frame_db[max(0, i-32):i]
        median = float(np.median(previous))
        sigma = max(1., 1.4826*float(np.median(np.abs(previous-median))))
        threshold = median+max(4.5, 3*sigma)
        temporal_threshold[i] = threshold
        temporal[i] = frame_db[i] > threshold and frame_db[i-1] > threshold
    eligible = np.arange(count) >= 18
    fixed[~eligible] = False
    labels = None
    if truth is not None:
        labels = np.asarray(truth)
        if provenance != 'SIMULATED' or labels.shape != (count,) or labels.dtype.kind != 'b':
            raise ValueError('Frame truth must be a bool vector and is valid only for SIMULATED fixtures')
    methods = {}
    for name, mask in (('energy', fixed), ('adaptive_reference_window', adaptive), ('robust_temporal', temporal)):
        regions = _regions(mask)
        entry = {'active_frames': int(mask.sum()), 'event_count': len(regions),
                 'active_frame_indices': np.flatnonzero(mask).tolist(),
                 'events': [{'start_s': int(region[0])*nfft/rate,
                             'end_s': (int(region[-1])+1)*nfft/rate,
                             'nominal_duration_s': len(region)*nfft/rate,
                             'duration_truncated': bool(region[0] == 18 or region[-1] == count-1)}
                            for region in regions], 'metrics': None}
        if labels is not None:
            tp, fp, fn, tn = [int(np.sum(term & eligible)) for term in
                             (mask & labels, mask & ~labels, ~mask & labels, ~mask & ~labels)]
            entry['metrics'] = {'true_positive_frames': tp, 'false_positive_frames': fp,
                                'false_negative_frames': fn, 'true_negative_frames': tn,
                                'eligible_frames': int(eligible.sum()),
                                'false_positive_rate': fp/(fp+tn) if fp+tn else None}
        methods[name] = entry
    spectral = analyze_temporal(values, rate, center, bandwidth,
                                max_time_rows=24, max_frequency_bins=64)
    window = np.hanning(nfft)
    spectrum = np.abs(np.fft.fftshift(np.fft.fft(frames*window, axis=1), axes=1))**2
    step = rate/nfft
    offsets = np.arange(-nfft//2, nfft//2)*step
    frequencies = center+offsets
    useful_half = min(rate*.44, bandwidth*.45)
    dc = np.abs(offsets) <= 2*step
    passband = np.abs(offsets) < useful_half
    usable = passband & ~dc
    detected = fixed | adaptive | temporal
    occupied = None
    occupied_status = 'NO_ACTIVITY_ABOVE_REFERENCE'
    signal_to_reference_db = None
    if np.any(detected):
        active_psd = np.mean(spectrum[detected], axis=0)
        noise_psd = np.mean(spectrum[:8], axis=0)
        delta = active_psd-noise_psd
        bins = np.flatnonzero(usable)
        edge_bins = np.concatenate((bins[:3], bins[-3:]))
        edge = bool(np.any(active_psd[edge_bins] > 4*np.maximum(noise_psd[edge_bins], 1e-30)))
        # A burst can trigger the broadband time detectors while contributing
        # almost nothing to the measurable spectrum. Percentiles of the small
        # positive noise residual would then appear to fill the usable band.
        dc_activity = active_psd[dc].sum() > 4*max(noise_psd[dc].sum(), 1e-30)
        total_excess = float(delta.sum())
        visible_excess = float(delta[usable].sum())
        reference_power = float(noise_psd.sum())
        clipping = spectral['quality']['clipping_detected']
        if not clipping and total_excess > 0 and reference_power > 0:
            signal_to_reference_db = float(10*np.log10(total_excess/reference_power))
        if clipping:
            occupied_status = 'INVALID_CLIPPING'
        elif edge:
            occupied_status = 'PARTIAL_BAND_NOT_MEASURABLE'
        elif dc_activity:
            occupied_status = 'DC_EXCLUSION_NOT_MEASURABLE'
        elif total_excess <= 0 or visible_excess < .99*total_excess:
            occupied_status = 'OUTSIDE_USABLE_BAND_NOT_MEASURABLE'
        else:
            energy = np.maximum(delta[bins], 0)
            if energy.sum() > 0:
                cumulative = np.cumsum(energy)/energy.sum()
                quantiles = np.minimum(
                    np.searchsorted(cumulative, [.005, .025, .975, .995]), len(bins) - 1
                )
                low, inner_low, inner_high, high = bins[quantiles]
                span_99 = high - low + 1
                span_95 = inner_high - inner_low + 1
                if np.any(dc[low:high+1]):
                    occupied_status = 'DC_EXCLUSION_NOT_MEASURABLE'
                # Positive noise residuals in distant bins can dominate the
                # outer one percent while leaving the energy core stable.
                # Abstain when the wings disproportionately determine the
                # result beyond ordinary bin-level quantization.
                elif span_99 > 1.5*span_95 and span_99 - span_95 > 4:
                    occupied_status = 'OUTER_ENERGY_SENSITIVE_NOT_MEASURABLE'
                else:
                    occupied = {'width_hz': float((high-low+1)*step),
                                'center_hz': float((frequencies[low]+frequencies[high])/2),
                                'lower_hz': float(frequencies[low]-step/2),
                                'upper_hz': float(frequencies[high]+step/2),
                                'definition': ('99% of positive reference-subtracted energy'
                                               ' inside usable band'),
                                'resolution_hz': step,
                                'scope': 'CONDITIONAL_ON_QUIET_REFERENCE_AND_FULL_OBSERVABILITY'}
                    occupied_status = 'CONDITIONAL_ESTIMATE'
    return {'mode': provenance, 'sample_count': int(values.size), 'analyzed_sample_count': count*nfft,
            'settings': config, 'nominal_duration_s': values.size/rate,
            'frame_duration_s': nfft/rate, 'frame_count': count,
            'common_evaluation_start_frame': 18,
            'power_relative_db': float(10*np.log10(max(float(np.mean(frame_power)), 1e-30))),
            'noise_reference_relative_db': float(10*np.log10(max(reference, 1e-30))),
            'noise_reference_status': 'FIRST_8_FRAMES_ASSUMED_QUIET_NOT_PHYSICALLY_VALIDATED',
            'signal_to_reference_db': signal_to_reference_db,
            'usable_contiguous_width_hz': float(
                np.count_nonzero(usable & (offsets > 0))*step),
            'methods': methods, 'occupied_bandwidth_status': occupied_status,
            'occupied_bandwidth_99': occupied, 'temporal': spectral,
            'protocol': 'UNKNOWN', 'classification_confidence': None,
            'physical_continuity_verified': False, 'wall_s': time.perf_counter()-started,
            'limits': ['Same I/Q and common eligible frames for all three detectors.',
                       'Adaptive reference-window threshold is not a validated constant false-alarm probability.',
                       'Energy events are not devices, people, Bluetooth or Wi-Fi proof.',
                       'The first eight frames may contain an emitter: reference contamination can cause misses.',
                       'Relative power is not calibrated dBm or a protocol RSSI.',
                       ('Signal-to-reference ratio uses active-frame excess over the first'
                        ' eight frames. It is conditional, not a calibrated SNR.'),
                       'Durations use sample indices and reported rate; USB gaps remain unknown.',
                       'Occupied 99% width differs from contiguous threshold widths in temporal events.']}
