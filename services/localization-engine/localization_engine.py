"""Receive-only source studies. RF power trends do not establish motion or identity."""
from __future__ import annotations
import math
import numpy as np


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def track(observations: list, reference: dict) -> dict:
    """Compare three power-domain estimators on observations of a controlled source.

    UTC/monotonic timestamps are accepted as seconds. Frequencies are Hz. Levels
    and noise must share a relative-dB scale and fixed acquisition configuration.
    Frequency agreement alone never identifies an emitter. Input records are
    retained in the result; callers persist that result with their experiment.
    """
    if not isinstance(observations, list) or len(observations) > 10000:
        raise ValueError('observations must be a list of at most 10000 entries')
    if not isinstance(reference, dict):
        raise ValueError('reference must be an object')
    for name in ('frequency_hz', 'tolerance_hz'):
        if not _finite(reference.get(name)) or reference[name] <= 0:
            raise ValueError(f'positive finite reference {name} required')
    settings_keys = ('gain_db', 'sample_rate_sps', 'antenna_port', 'antenna_label')
    ref_settings = reference.get('config', reference)
    if not isinstance(ref_settings, dict):
        raise ValueError('reference config must be an object')
    baseline_settings = {key: ref_settings[key] for key in settings_keys if key in ref_settings}
    def settings_of(obs):
        nested = obs.get('config', {})
        if not isinstance(nested, dict):
            return None
        return {key: obs.get(key, nested.get(key)) for key in settings_keys if key in obs or key in nested}
    def settings_valid(settings):
        if settings is None:
            return False
        for key, value in settings.items():
            if key in ('gain_db', 'sample_rate_sps'):
                if not _finite(value) or (key == 'gain_db' and not 0 <= value <= 100) or (key == 'sample_rate_sps' and value <= 0):
                    return False
            elif not isinstance(value, str) or not 1 <= len(value) <= 100:
                return False
        return True
    if not settings_valid(baseline_settings):
        raise ValueError('invalid recorded reference acquisition configuration')
    accepted, rejected, accepted_indices = [], [], []
    mode = None
    for index, obs in enumerate(observations):
        reason = None
        if not isinstance(obs, dict) or any(not _finite(obs.get(k)) for k in ('timestamp_s', 'power_db', 'frequency_hz', 'noise_db')):
            reason = 'invalid or nonfinite observation'
        elif not settings_valid(settings_of(obs)):
            reason = 'invalid recorded acquisition configuration'
        elif any(key in baseline_settings and value != baseline_settings[key] for key, value in settings_of(obs).items()):
            reason = 'acquisition configuration changed'
        elif not (abs(obs['timestamp_s']) < 1e12 and -400 <= obs['power_db'] <= 100 and -400 <= obs['noise_db'] <= 100 and 0 < obs['frequency_hz'] <= 1e11):
            reason = 'observation outside supported physical or timestamp bounds'
        elif obs.get('mode') not in ('REAL', 'SIMULATED'):
            reason = 'explicit REAL or SIMULATED mode required'
        elif mode is not None and obs['mode'] != mode:
            reason = 'mixed provenance modes'
        elif abs(obs['frequency_hz'] - reference['frequency_hz']) > reference['tolerance_hz']:
            reason = 'frequency outside reference tolerance'
        elif obs['power_db'] - obs['noise_db'] < 6:
            reason = 'signal below 6 dB noise margin'
        elif accepted and obs['timestamp_s'] <= accepted[-1]['timestamp_s']:
            reason = 'nonincreasing timestamp'
        elif len(accepted) >= 4:
            recent = np.array([o['power_db'] for o in accepted[-9:]])
            differences = np.diff(recent)
            predicted = recent[-1] + float(np.median(differences))
            dispersion = max(1.0, 1.4826 * float(np.median(np.abs(differences - np.median(differences)))))
            if abs(obs['power_db'] - predicted) > max(12.0, 6 * dispersion):
                reason = 'incoherent power jump'
        if reason:
            rejected.append({'index': index, 'reason': reason, 'observation': obs})
        else:
            mode = obs['mode']
            accepted.append(dict(obs))
            accepted_indices.append(index)
            baseline_settings.update(settings_of(obs))
    out = {'mode': mode or 'UNKNOWN', 'attribution': 'attribution non établie',
           'source_label': str(reference.get('source_label', ''))[:120],
           'accepted': accepted, 'rejected': rejected, 'approaches': [],
           'trend': 'UNKNOWN', 'distance_m': None, 'distance_status': 'distance inconnue',
           'configuration_status': 'RECORDED_SETTINGS_UNCHANGED' if accepted and all(len(settings_of(obs)) == len(settings_keys) for obs in accepted) else 'UNKNOWN',
           'recorded_configuration': baseline_settings,
           'motion': 'UNKNOWN', 'tracking_status': 'INSUFFICIENT_DATA',
           'limits': ['A power increase can result from multipath, antenna orientation, obstacles or transmitter variation.',
                      'Frequency coincidence alone does not establish source identity.',
                      'No signal is not evidence of an absent person.']}
    if out['configuration_status'] == 'UNKNOWN':
        out['limits'].append('Acquisition gain, sample rate, antenna port or label is missing; fixed configuration cannot be verified from every observation.')
    controlled = reference.get('controlled_source') is True and bool(out['source_label'])
    if controlled:
        out['attribution'] = 'KNOWN_TEST_SOURCE_UNDER_CONTROLLED_CONDITIONS'
    if not accepted:
        out['tracking_status'] = 'LOST' if observations else 'INSUFFICIENT_DATA'
        return out
    if len(accepted) < 4:
        return out
    t = np.array([o['timestamp_s'] for o in accepted], dtype=float)
    t -= t[0]
    y = np.array([o['power_db'] for o in accepted], dtype=float)
    # EWMA uses only past observations; uncertainty is residual scale.
    smooth = [float(y[0])]
    for value in y[1:]:
        smooth.append(0.35 * float(value) + 0.65 * smooth[-1])
    # Theil-Sen pair slopes on a bounded recent window suppress isolated outliers.
    tx, yy = t[-100:], y[-100:]
    slopes = [(yy[j]-yy[i])/(tx[j]-tx[i]) for i in range(len(tx)) for j in range(i+1, len(tx))]
    slope = float(np.median(slopes))
    intercept = float(np.median(yy - slope * tx))
    residual = yy - (intercept + slope * tx)
    sigma = max(0.25, 1.4826 * float(np.median(np.abs(residual - np.median(residual)))))
    span = float(tx[-1] - tx[0])
    slope_sigma = sigma / max(span, 1e-6) * math.sqrt(12 / len(tx))
    # Scalar Kalman filter in power domain: random-walk level, no spatial claim.
    estimate, variance = float(y[0]), 4.0
    filtered = [estimate]
    for value in y[1:]:
        variance += 0.5
        gain = variance / (variance + max(sigma**2, 1.0))
        estimate += gain * (float(value) - estimate)
        variance *= 1-gain
        filtered.append(estimate)
    out['approaches'] = [
        {'method': 'smoothed_rssi', 'level_db': smooth[-1], 'series_db': smooth,
         'uncertainty_db': float(np.std(y - smooth)), 'status': 'ESTIMATED'},
        {'method': 'robust_temporal_regression', 'slope_db_per_s': slope,
         'slope_95_interval': [slope - 1.96*slope_sigma, slope + 1.96*slope_sigma],
         'residual_sigma_db': sigma, 'status': 'ESTIMATED'},
        {'method': 'probabilistic_power_filter', 'level_db': estimate,
         'sigma_db': math.sqrt(variance), 'series_db': filtered, 'status': 'ESTIMATED'}]
    out['trend'] = 'POWER_INCREASING' if slope - 1.96*slope_sigma > 0.02 else ('POWER_DECREASING' if slope + 1.96*slope_sigma < -0.02 else 'STABLE_OR_UNCERTAIN')
    out['tracking_status'] = 'TRACKED' if controlled else 'FREQUENCY_CANDIDATE_ONLY'
    if rejected and rejected[-1]['index'] > accepted_indices[-1]:
        out['tracking_status'] = 'LOST'
    max_gap = reference.get('max_gap_s', 30.0)
    if not _finite(max_gap) or max_gap <= 0:
        raise ValueError('max_gap_s must be positive finite')
    if np.any(np.diff(t) > max_gap):
        out['tracking_status'] = 'GAPS_PRESENT'
    calibration = reference.get('calibration', {})
    required = ('power_at_reference_db', 'reference_distance_m', 'path_loss_exponent', 'sigma_db')
    if controlled and out['tracking_status'] != 'LOST' and isinstance(calibration, dict) and calibration.get('same_configuration') is True and all(_finite(calibration.get(k)) for k in required):
        p0, d0, exponent, cal_sigma = [calibration[k] for k in required]
        if d0 > 0 and exponent > 0 and cal_sigma > 0:
            log_distance = math.log10(d0) + (p0-estimate)/(10*exponent)
            log_sigma = math.hypot(cal_sigma, math.sqrt(variance))/(10*exponent)
            if abs(log_distance) < 10 and log_sigma < 10:
                out['distance_m'] = 10**log_distance
                out['distance_95_interval_m'] = [10**(log_distance-1.96*log_sigma), 10**(log_distance+1.96*log_sigma)]
                out['distance_status'] = 'ESTIMATED_CALIBRATED_PROPAGATION_MODEL'
                out['limits'].append('Distance interval is conditional on the calibrated propagation model; environmental model error can exceed it.')
    return out


def triangulate(bearings: list) -> dict:
    """Intersect calibrated local-plane bearings; degrees clockwise from north.

    Coordinates are operator-provided local meters, never inferred GNSS. Sensor
    orientation alone is not a bearing. sigma_deg is one standard deviation.
    """
    if not isinstance(bearings, list) or not 2 <= len(bearings) <= 100:
        raise ValueError('2..100 calibrated bearings required')
    for b in bearings:
        if not isinstance(b, dict) or any(not _finite(b.get(k)) for k in ('x_m', 'y_m', 'bearing_deg', 'sigma_deg')):
            raise ValueError('finite local x_m, y_m, bearing_deg and sigma_deg required')
        if abs(b['x_m']) > 1e7 or abs(b['y_m']) > 1e7 or not 0 <= b['bearing_deg'] < 360:
            raise ValueError('local coordinates must be within 10000 km; bearing_deg in [0,360)')
        if b.get('calibrated') is not True or not 0 < b['sigma_deg'] <= 45:
            raise ValueError('calibrated directional bearing and sigma_deg in (0,45] required')
        if b.get('mode') not in ('REAL', 'SIMULATED'):
            raise ValueError('explicit provenance required')
    if len({b['mode'] for b in bearings}) != 1:
        raise ValueError('cannot combine real and simulated bearings')
    points = np.array([[b['x_m'], b['y_m']] for b in bearings], dtype=float)
    angles = np.radians([b['bearing_deg'] for b in bearings])
    normals = np.column_stack([np.cos(angles), -np.sin(angles)])
    rhs = np.sum(normals * points, axis=1)
    information = normals.T @ normals
    if np.linalg.cond(information) > 1e4:
        return {'status': 'UNKNOWN', 'position': None, 'reason': 'parallel or ill-conditioned bearing geometry'}
    estimate = np.linalg.solve(information, normals.T @ rhs)
    covariance = np.eye(2)
    for _ in range(5):
        distances = np.maximum(np.linalg.norm(points-estimate, axis=1), 1.0)
        cross_sigma = distances * np.radians([b['sigma_deg'] for b in bearings])
        weights = 1/np.maximum(cross_sigma, 0.01)**2
        information = normals.T @ (weights[:, None]*normals)
        if np.linalg.cond(information) > 1e6:
            return {'status': 'UNKNOWN', 'position': None, 'reason': 'insufficient independent bearing geometry'}
        covariance = np.linalg.inv(information)
        estimate = covariance @ normals.T @ (weights*rhs)
    directions = np.column_stack([np.sin(angles), np.cos(angles)])
    if np.any(np.sum((estimate-points)*directions, axis=1) <= 0):
        return {'status': 'UNKNOWN', 'position': None, 'reason': 'intersection lies behind a directional bearing'}
    residual = normals @ estimate-rhs
    reduced = float(np.sum(weights*residual**2)/max(len(bearings)-2, 1))
    if reduced > 9:
        return {'status': 'UNKNOWN', 'position': None, 'reason': 'bearings inconsistent with stated uncertainty'}
    covariance *= max(1.0, reduced)
    eigenvalues, vectors = np.linalg.eigh(covariance)
    return {'status': 'ESTIMATED', 'mode': bearings[0]['mode'],
            'position': {'x_m': float(estimate[0]), 'y_m': float(estimate[1]), 'frame': 'LOCAL_OPERATOR_SUPPLIED'},
            'covariance_m2': covariance.tolist(),
            'ellipse_95_axes_m': (np.sqrt(np.maximum(eigenvalues,0)*5.991)).tolist(),
            'ellipse_vectors': vectors.tolist(), 'residual_m': residual.tolist(),
            'gps': None, 'limits': 'Conditional on independent calibrated bearing errors and local-plane coordinates; not a GNSS fix.'}


def directional_sweep(observations: list, calibration: dict | None = None) -> dict:
    """Expose prerequisites; a maximum power orientation is not an RF bearing."""
    return {'status': 'UNKNOWN', 'bearing_deg': None, 'observations': observations,
            'requirements': ['characterized directional antenna pattern at measured frequency',
                             'calibrated receiver and antenna orientation',
                             'stable controlled source and repeated rotation sweep',
                             'multipath and ambiguity validation'],
            'reason': 'No validated antenna-pattern inversion is implemented; orientation alone is not source direction.'}
