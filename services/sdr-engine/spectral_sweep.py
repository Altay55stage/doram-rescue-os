"""Sequential spectral sweep estimator for partial-bandwidth SDRs.

Clearly separates cumulative multi-slice occupancy (observed sequentially over
time) from instantaneous bandwidth measured simultaneously in one capture.
No hardware is opened here; slices come from archived or live IQ buffers.
"""
from __future__ import annotations

import math
import numpy as np


def _validate_slice(iq, center_hz, sample_rate_sps, captured_utc):
    arr = np.asarray(iq, dtype=np.complex64).reshape(-1)
    if arr.size < 4096 or not np.isfinite(arr).all():
        raise ValueError('Each sweep slice requires >= 4096 finite complex samples')
    if not (math.isfinite(center_hz) and center_hz > 0 and math.isfinite(sample_rate_sps) and sample_rate_sps > 0):
        raise ValueError('Finite positive center frequency and sample rate required')
    return arr


def slice_psd(iq, center_hz, sample_rate_sps, *, nfft=2048, usable_fraction=0.80, exclude_dc_bins=2):
    """Compute Welch-like PSD for one slice, discarding roll-off edges and DC leakage."""
    arr = _validate_slice(iq, center_hz, sample_rate_sps, None)
    frames = arr[:(arr.size // nfft) * nfft].reshape(-1, nfft)
    window = np.hanning(nfft)
    spec = np.fft.fftshift(np.fft.fft(frames * window, axis=1), axes=1)
    psd = np.mean(np.abs(spec) ** 2, axis=0) / (nfft * float(np.sum(window ** 2)))
    freqs = center_hz + np.fft.fftshift(np.fft.fftfreq(nfft, 1.0 / sample_rate_sps))
    half_usable = 0.5 * usable_fraction * sample_rate_sps
    dc_half = exclude_dc_bins * sample_rate_sps / nfft
    valid = (np.abs(freqs - center_hz) <= half_usable) & (np.abs(freqs - center_hz) > dc_half)
    return {
        'center_hz': float(center_hz),
        'sample_rate_sps': float(sample_rate_sps),
        'frequencies_hz': freqs[valid],
        'psd_linear': np.maximum(psd[valid], 1e-30),
        'psd_rel_db': 10.0 * np.log10(np.maximum(psd[valid], 1e-30)),
        'bin_width_hz': float(sample_rate_sps / nfft),
        'frame_count': int(frames.shape[0]),
    }


def plan_sweep(target_center_hz, target_bandwidth_hz, slice_rate_sps, *, usable_fraction=0.75):
    """Return overlapping slice centers covering target_bandwidth_hz sequentially."""
    if min(target_bandwidth_hz, slice_rate_sps) <= 0 or not 0.2 < usable_fraction <= 0.9:
        raise ValueError('Invalid sweep parameters')
    step_hz = usable_fraction * slice_rate_sps
    low = target_center_hz - target_bandwidth_hz / 2.0
    high = target_center_hz + target_bandwidth_hz / 2.0
    if target_bandwidth_hz <= step_hz:
        return [float(target_center_hz)]
    count = int(math.ceil((high - low) / step_hz))
    span = (count - 1) * step_hz
    start = target_center_hz - span / 2.0
    return [float(start + i * step_hz) for i in range(count)]


def stitch_cumulative_spectrum(slices, target_center_hz, target_bandwidth_hz, *,
                               grid_bins=256, threshold_above_floor_db=6.0, mode='REAL'):
    """Combine sequential slices onto a common frequency grid.

    Returns cumulative occupancy metrics, NEVER labeled as instantaneous capture.
    """
    if mode not in ('REAL', 'REPLAY', 'SIMULATED'):
        raise ValueError('Explicit provenance mode required')
    if not slices:
        raise ValueError('At least one slice required')
    low = target_center_hz - target_bandwidth_hz / 2.0
    high = target_center_hz + target_bandwidth_hz / 2.0
    edges = np.linspace(low, high, grid_bins + 1)
    centers = 0.5 * (edges[:-1] + edges[1:])
    max_psd = np.full(grid_bins, np.nan, dtype=np.float64)
    hit_counts = np.zeros(grid_bins, dtype=np.int32)
    timestamps = []
    for entry in slices:
        s = slice_psd(entry['iq'], entry['center_hz'], entry['sample_rate_sps'],
                      nfft=entry.get('nfft', 2048),
                      usable_fraction=entry.get('usable_fraction', 0.80))
        if entry.get('captured_utc'):
            timestamps.append(entry['captured_utc'])
        freqs = s['frequencies_hz']
        vals = s['psd_rel_db']
        idx = np.searchsorted(edges, freqs, side='right') - 1
        mask = (idx >= 0) & (idx < grid_bins)
        for bin_i, val in zip(idx[mask], vals[mask]):
            if np.isnan(max_psd[bin_i]) or val > max_psd[bin_i]:
                max_psd[bin_i] = val
            hit_counts[bin_i] += 1

    observed = ~np.isnan(max_psd)
    coverage_fraction = float(np.mean(observed))
    if not np.any(observed):
        return {
            'status': 'NO_COVERAGE',
            'mode': mode,
            'measurement_basis': 'CUMULATIVE_SEQUENTIAL_SWEEP_NOT_INSTANTANEOUS',
            'coverage_fraction': 0.0,
            'occupied_bandwidth_cumulative_hz': None,
            'instantaneous_bandwidth_verified': False,
        }
    floor_db = float(np.percentile(max_psd[observed], 20))
    threshold_db = floor_db + threshold_above_floor_db
    active = observed & (max_psd >= threshold_db)
    bin_hz = target_bandwidth_hz / grid_bins
    occupied_hz = float(np.sum(active) * bin_hz)
    return {
        'status': 'EVALUATED',
        'mode': mode,
        'measurement_basis': 'CUMULATIVE_SEQUENTIAL_SWEEP_NOT_INSTANTANEOUS',
        'instantaneous_bandwidth_verified': False,
        'target_center_hz': float(target_center_hz),
        'target_bandwidth_hz': float(target_bandwidth_hz),
        'slice_count': len(slices),
        'timestamps_utc': sorted(timestamps),
        'grid_bins': int(grid_bins),
        'observed_bins': int(np.sum(observed)),
        'coverage_fraction': round(coverage_fraction, 4),
        'noise_floor_p20_rel_db': round(floor_db, 2),
        'threshold_rel_db': round(threshold_db, 2),
        'active_bins': int(np.sum(active)),
        'occupied_bandwidth_cumulative_hz': round(occupied_hz, 1),
        'occupied_fraction_of_observed': round(float(np.sum(active)) / float(np.sum(observed)), 4),
        'max_peak_rel_db': round(float(np.nanmax(max_psd)), 2),
        'calibrated_dbm': False,
        'limits': [
            'Balayage séquentiel : les tranches ne sont pas acquises simultanément.',
            'La bande occupée cumulée ne prouve pas une largeur instantanée d’émission.',
            'Puissance en dB relatifs non étalonnés en dBm.',
        ],
    }
