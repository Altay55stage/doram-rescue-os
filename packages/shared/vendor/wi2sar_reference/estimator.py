# Copyright 2026 Weiying Hou, AIoT Lab, The University of Hong Kong
# Licensed under the Apache License, Version 2.0.
# http://www.apache.org/licenses/LICENSE-2.0
# Adapted for DORaM from Wi2SAR module/evaluation.py, a_BcRxB.
"""First-frame RSS beam-pattern convolution/correlation, without plotting.

Angles refer to calibrated antenna-frame directions, not compass bearings.
The score is an uncalibrated similarity, never a probability or a distance.
"""
import numpy as np


def estimate_direction(layout, rssi_dbm, beam_pattern, positive_elevation=True):
    values = np.asarray(rssi_dbm, dtype=float)
    tags = layout.antenna_tags
    if not layout.is_3d or values.shape != (len(tags),) or len(tags) < 3:
        raise ValueError('A calibrated 3D layout and at least three tagged RSS measurements are required')
    if not np.all(np.isfinite(values)) or np.std(values) < 1e-8:
        raise ValueError('Finite, non-flat directional RSS measurements are required')
    locations = [(int(t.location.azimuth), int(t.location.elevation)) for t in tags]
    if len(set(locations)) < 3:
        raise ValueError('At least three different antenna directions are required')
    # Upstream adds 127 dB before z-score. A constant shift cancels exactly.
    normalized = (values - values.mean()) / values.std()
    pattern = np.zeros((360, 181))
    for (az, el), value in beam_pattern.items():
        if not (0 <= int(az) < 360 and -90 <= int(el) <= 90):
            raise ValueError('Invalid beam-pattern angle')
        pattern[int(az), int(el) + 90] = value
    if not np.all(np.isfinite(pattern)) or np.std(pattern) < 1e-8:
        raise ValueError('Finite, non-flat calibrated beam pattern required')
    pattern = (pattern - pattern.mean()) / pattern.std()
    cyclic = np.concatenate((pattern, np.flip(np.roll(pattern[:, 1:-1], 180, axis=0), axis=1)), axis=1)
    measurements = np.zeros((360, 360))
    for (az, el), value in zip(locations, normalized):
        if not (0 <= az < 360 and -90 <= el <= 90):
            raise ValueError('Invalid measured antenna angle')
        measurements[az, el + 90] = value
    fp = np.fft.rfft2(cyclic)
    convolution = np.fft.irfft2(fp * np.fft.rfft2(measurements), s=(360, 360)).real
    scores = np.fft.irfft2(np.fft.rfft2(convolution) * np.conj(fp), s=(360, 360)).real
    if positive_elevation:
        scores[:, :90] = scores.min()
        scores[:, 270:] = scores.min()
    az, j = np.unravel_index(np.argmax(scores), scores.shape)
    if j >= 180:
        az, elevation = (az + 180) % 360, 270 - j
    else:
        elevation = j - 90
    return {'azimuth_deg': int(az), 'elevation_deg': int(elevation),
            'similarity_score': float(scores.max()), 'distance_m': None,
            'confidence_probability': None, 'method': 'Wi2SAR_a_BcRxB_CPU_ADAPTATION'}
