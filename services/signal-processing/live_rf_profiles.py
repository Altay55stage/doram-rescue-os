"""Multi-profile live RF AI router adapted to actual B200mini USB 2.0 sample rates.

Profile 1 (1 MS/s): Fast lightweight statistical/DSP anomaly detector (real-time).
Profile 2 (4 MS/s): BLE DSP + CRC-24 verification priority (Blue Dragon).
Profile 3 (>=10 MS/s): Wideband TorchSig YOLO11n (CPU/MPS async, when rate matches).
"""
from __future__ import annotations

import math
import time
import numpy as np


def extract_dsp_features(iq, sample_rate_sps, *, nfft=2048):
    """Compact deterministic DSP feature vector for 1 MS/s live monitoring."""
    arr = np.asarray(iq, dtype=np.complex64).reshape(-1)
    if arr.size < nfft or not np.isfinite(arr).all():
        raise ValueError(f'Need >= {nfft} finite complex samples')
    t0 = time.perf_counter()
    # Remove DC offset
    centered = arr - np.mean(arr)
    mag = np.abs(centered)
    rms = float(np.sqrt(np.mean(mag ** 2)))
    peak = float(np.max(mag))
    crest_db = 20.0 * math.log10(max(peak, 1e-12) / max(rms, 1e-12))
    frames = centered[:(centered.size // nfft) * nfft].reshape(-1, nfft)
    w = np.hanning(nfft)
    psd = np.mean(np.abs(np.fft.fftshift(np.fft.fft(frames * w, axis=1), axes=1)) ** 2, axis=0) / (nfft * float(np.sum(w ** 2)))
    psd_db = 10.0 * np.log10(np.maximum(psd, 1e-30))
    floor_db = float(np.percentile(psd_db, 20))
    p99_db = float(np.percentile(psd_db, 99))
    max_db = float(np.max(psd_db))
    # Spectral flatness (geometric / arithmetic mean)
    lin = np.maximum(psd, 1e-30)
    flatness = float(np.exp(np.mean(np.log(lin))) / np.mean(lin))
    occupied_frac = float(np.mean(psd_db > floor_db + 6.0))
    # Frame-to-frame power variance (intermittency cue)
    frame_pwr_db = 10.0 * np.log10(np.maximum(np.mean(np.abs(frames) ** 2, axis=1), 1e-30))
    pwr_std_db = float(np.std(frame_pwr_db))
    return {
        'rms': round(rms, 6),
        'crest_factor_db': round(crest_db, 2),
        'psd_floor_p20_db': round(floor_db, 2),
        'psd_p99_db': round(p99_db, 2),
        'psd_max_db': round(max_db, 2),
        'snr_peak_db': round(max_db - floor_db, 2),
        'spectral_flatness': round(flatness, 4),
        'occupied_fraction': round(occupied_frac, 4),
        'frame_power_std_db': round(pwr_std_db, 2),
        'elapsed_ms': round((time.perf_counter() - t0) * 1000.0, 3),
    }


def detect_anomaly_profile1(iq, sample_rate_sps, *, baseline=None):
    """Lightweight real-time anomaly scorer for 1 MS/s monitoring (no heavy runtime)."""
    feats = extract_dsp_features(iq, sample_rate_sps)
    if baseline is None:
        # Self-contained heuristic thresholds relative to noise floor
        score = 0.0
        reasons = []
        if feats['snr_peak_db'] >= 12.0:
            score += 0.45
            reasons.append('HIGH_SNR_PEAK')
        if feats['occupied_fraction'] >= 0.15:
            score += 0.30
            reasons.append('ELEVATED_OCCUPIED_BAND')
        if feats['frame_power_std_db'] >= 3.0:
            score += 0.25
            reasons.append('BURSTY_POWER_VARIANCE')
        score = min(1.0, score)
    else:
        z_snr = abs(feats['snr_peak_db'] - baseline['snr_peak_db']) / max(baseline.get('snr_std', 2.0), 1.0)
        z_occ = abs(feats['occupied_fraction'] - baseline['occupied_fraction']) / max(baseline.get('occ_std', 0.05), 0.02)
        z_var = abs(feats['frame_power_std_db'] - baseline['frame_power_std_db']) / max(baseline.get('var_std', 1.0), 0.5)
        score = min(1.0, (z_snr + z_occ + z_var) / 9.0)
        reasons = [name for name, z in (('SNR_SHIFT', z_snr), ('OCCUPANCY_SHIFT', z_occ), ('BURSTINESS_SHIFT', z_var)) if z >= 2.5]

    return {
        'profile': 'PROFILE_1_MONITOR_1MSPS',
        'model': 'DSP_STATISTICAL_ANOMALY_V1',
        'sample_rate_sps': float(sample_rate_sps),
        'anomaly_detected': bool(score >= 0.45),
        'anomaly_score': round(score, 4),
        'reasons': reasons,
        'features': feats,
        'human_presence_probability': None,
        'protocol': 'UNKNOWN',
        'note': 'Score d’anomalie RF relatif au plancher ; ne prouve ni protocole ni présence humaine.',
    }


def select_profile(sample_rate_sps):
    """Select the scientifically compatible analysis profile for the actual sample rate."""
    rate = float(sample_rate_sps)
    if abs(rate - 4_000_000.0) <= 1.0:
        return {
            'profile': 'PROFILE_2_BLE_4MSPS',
            'primary': 'BLUE_DRAGON_CRC24',
            'secondary': 'DSP_STATISTICAL_ANOMALY_V1',
            'torchsig_compatible': False,
        }
    if rate >= 10_000_000.0:
        return {
            'profile': 'PROFILE_3_WIDEBAND_10MSPS_PLUS',
            'primary': 'TORCHSIG_YOLO11N_MPS_OR_CPU',
            'secondary': 'DSP_SPECTRAL_ENERGY',
            'torchsig_compatible': True,
        }
    return {
        'profile': 'PROFILE_1_MONITOR_1MSPS',
        'primary': 'DSP_STATISTICAL_ANOMALY_V1',
        'secondary': None,
        'torchsig_compatible': False,
    }
