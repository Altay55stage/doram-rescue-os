"""CPU RF cues for archived B200mini bursts. Reads no hardware and decodes no protocol."""
from __future__ import annotations

from datetime import datetime
import math
import re

import numpy as np

from spectral_events import analyze_temporal


_FRAME_SAMPLES = 2048
_BASELINE_FRAMES = 8
_BLE_REQUIRED_RATE = 4_000_000
_MODEL_REQUIRED_SAMPLES = 262_144
_MODEL_REFERENCE_RATE = 10_000_000


def _power_anomalies(iq, rate):
    frame_count = iq.size // _FRAME_SAMPLES
    frames = iq[:frame_count * _FRAME_SAMPLES].reshape(frame_count, _FRAME_SAMPLES)
    # Subtract each frame's DC component to reduce sensitivity to RX DC leakage.
    residual = frames - frames.mean(axis=1, keepdims=True)
    power_db = 10 * np.log10(np.maximum(np.mean(np.abs(residual)**2, axis=1), 1e-30))
    frame_duration = _FRAME_SAMPLES / rate
    result = {'status': 'INSUFFICIENT_BASELINE', 'unit': 'DB_RELATIVE_TO_UNIT_COMPLEX_POWER',
              'frame_samples': _FRAME_SAMPLES, 'frame_count': frame_count,
              'baseline_frames': _BASELINE_FRAMES, 'frame_duration_s': frame_duration,
              'baseline_median_db': None, 'threshold_db': None, 'episodes': []}
    if frame_count < _BASELINE_FRAMES + 2:
        return result
    baseline = power_db[:_BASELINE_FRAMES]
    median = float(np.median(baseline))
    mad = float(np.median(np.abs(baseline - median)))
    threshold = median + max(6.0, 4.0 * 1.4826 * mad)
    indices = np.flatnonzero(power_db[_BASELINE_FRAMES:] > threshold) + _BASELINE_FRAMES
    for consecutive in np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1):
        if consecutive.size < 2:
            continue
        first, last = int(consecutive[0]), int(consecutive[-1])
        result['episodes'].append({'start_s': first * frame_duration,
                                   'end_s': (last + 1) * frame_duration,
                                   'peak_above_baseline_db': float(power_db[first:last + 1].max() - median),
                                   'truncated_at_end': last == frame_count - 1})
    result.update(status='EVALUATED', baseline_median_db=median, threshold_db=threshold)
    return result


def analyze_b200_window(iq, settings, *, captured_utc, iq_sha256, mode='REAL', temporal=None,
                        iq_samples_sha256=None):
    """Return traceable, bounded evidence from one B200mini RX2 buffer.

    The producer owns the archive hash and capture timestamp. A processor may
    reuse its own spectral event analysis of these same I/Q samples via `temporal`.
    Results are per retune/window; they cannot establish continuity across bursts.
    """
    if mode not in ('REAL', 'REPLAY', 'SIMULATED'):
        raise ValueError('Explicit RF provenance is required')
    if iq_sha256 is not None or mode != 'REAL':
        checksum = iq_sha256
    else:
        checksum = iq_samples_sha256
    if not isinstance(checksum, str) or re.fullmatch(r'[0-9a-f]{64}', checksum) is None:
        raise ValueError('I/Q SHA-256 is required')
    if not isinstance(captured_utc, str) or datetime.fromisoformat(captured_utc).utcoffset() is None:
        raise ValueError('Capture timestamp must include its UTC offset')
    values = np.asarray(iq)
    if (values.dtype.kind != 'c' or values.ndim != 1 or not 4096 <= values.size <= _MODEL_REQUIRED_SAMPLES
            or not np.isfinite(values).all() or not np.any(values)
            or np.max(np.abs(values.real)) > 1.01 or np.max(np.abs(values.imag)) > 1.01):
        raise ValueError('A bounded, nonzero, normalized B200mini complex capture is required')
    rate, center, bandwidth = (float(settings[key]) for key in ('sample_rate_sps', 'frequency_hz', 'rf_bandwidth_hz'))
    if (not all(math.isfinite(value) and value > 0 for value in (rate, center, bandwidth))
            or settings.get('antenna_port') != 'RX2'):
        raise ValueError('Finite read-back RX2 settings are required')
    if temporal is None:
        temporal = analyze_temporal(values, rate, center, bandwidth, max_time_rows=1, max_frequency_bins=1)
    clipped = bool(temporal['quality']['clipping_detected'])
    power = _power_anomalies(values, rate)
    if clipped:
        power.update(status='ABSTAINED_CLIPPING', episodes=[])
    regions = [] if clipped else temporal['events']
    activity = 'ABSTAINED_CLIPPING' if clipped else (
        'ENERGY_CANDIDATE' if regions or power['episodes'] else 'NO_CANDIDATE_IN_WINDOW')
    usable_half_band = min(.44 * rate, .45 * bandwidth)
    center_mhz = round(center / 1_000_000)
    if rate != _BLE_REQUIRED_RATE:
        ble_status = 'INCOMPATIBLE_SAMPLE_RATE'
    elif not 2400 <= center_mhz <= 2482 or abs(center - center_mhz * 1_000_000) > .001:
        ble_status = 'INCOMPATIBLE_CENTER_FREQUENCY'
    elif clipped:
        ble_status = 'ABSTAINED_CLIPPING'
    else:
        ble_status = 'EXPLICIT_OFFLINE_DECODE_REQUIRED'
    model_reasons = ['NO_FIELD_CALIBRATION_FOR_B200MINI']
    if rate != _MODEL_REFERENCE_RATE:
        model_reasons.append('REFERENCE_DOMAIN_SAMPLE_RATE_MISMATCH')
    if values.size < _MODEL_REQUIRED_SAMPLES:
        model_reasons.append('INSUFFICIENT_INPUT_SAMPLES')
    return {
        'mode': mode, 'captured_utc': captured_utc, 'input_iq_sha256': iq_sha256,
        'input_iq_samples_sha256': iq_samples_sha256, 'iq_retained': iq_sha256 is not None,
        'input_samples': int(values.size), 'sample_rate_sps': rate, 'center_hz': center, 'antenna_port': 'RX2',
        'usable_frequency_low_hz': center - usable_half_band,
        'usable_frequency_high_hz': center + usable_half_band,
        'excluded_dc_half_width_hz': 2 * rate / _FRAME_SAMPLES,
        'nominal_duration_s': values.size / rate, 'time_basis': 'SAMPLE_INDEX_AT_REPORTED_RATE',
        'capture_continuity_verified': False, 'status': activity, 'protocol': 'UNKNOWN',
        'bluetooth_state': 'UNKNOWN', 'source_identity': None, 'human_probability': None,
        'calibrated_confidence': None,
        'detectors': {
            'spectral_energy': {'method': 'HANN_2048_SMOOTHED_THRESHOLD', 'implementation_version': 1,
                                'quality': temporal['quality'], 'parameters': temporal['method'],
                                'regions': regions, 'regions_truncated': temporal['regions_truncated']},
            'power_anomaly': {'method': 'CAUSAL_PREFIX_MEDIAN_MAD', 'implementation_version': 1,
                              'minimum_consecutive_frames': 2, 'minimum_excess_db': 6.0,
                              'scaled_mad_multiplier': 4.0, **power},
        },
        'ble_decoder': {'name': 'Blue Dragon', 'status': ble_status,
                        'required_sample_rate_sps': _BLE_REQUIRED_RATE,
                        'crc_valid_packets': None},
        'rf_model': {'name': 'TorchSig YOLO11n wideband v1.0.0', 'status': 'NOT_RUN',
                     'execution_status': 'MODEL_UNAVAILABLE', 'field_validated': False, 'reason_codes': model_reasons,
                     'required_samples': _MODEL_REQUIRED_SAMPLES, 'reference_sample_rate_sps': _MODEL_REFERENCE_RATE},
        'nvidia_isac': {'status': 'INCOMPATIBLE_INPUT', 'required_signal': '5G_SRS_WITH_REFERENCE_METADATA'},
        'limits': [
            'Détection d’énergie sans calibration de probabilité ni identification de protocole.',
            'Bande d’analyse nominale hors DC ; aucun étalonnage de la réponse du récepteur.',
            'Une seule fenêtre ; l’intermittence, l’absence d’émission et la continuité restent indéterminées.',
            'Le bruit et les signaux persistants peuvent modifier l’estimation du niveau de référence.',
        ],
    }
