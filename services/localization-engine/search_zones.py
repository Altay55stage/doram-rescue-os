"""Conditional, calibrated RF localization. Regions express model sensitivity, not a CI.

This module never infers people, invents geographic coordinates, or uses held-out
source truth while fitting. Input coordinates are metres in one local frame.
"""
from datetime import datetime, timezone
import math

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial import ConvexHull, QhullError

METHOD = 'CALIBRATED_LOG_DISTANCE_2D_SENSITIVITY'
SCOPE = 'MODEL_SENSITIVITY_NOT_VALIDATED_CONFIDENCE_INTERVAL'
INITIAL_METHOD = 'CALIBRATED_LOG_DISTANCE_SINGLE_POSITION'
INITIAL_MAX_AGE_S = 45
INITIAL_MAX_RADIUS_M = 250


def _time(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Timezone required')
    return parsed.astimezone(timezone.utc)


def _config(row):
    key = row.get('configuration_key', row.get('measurement_config_key'))
    # Frequency alone cannot establish equal receiver gains/processing settings.
    return str(key) if key is not None and str(key).strip() else None


def _unknown(reason, count=0):
    return {'status': 'UNKNOWN', 'estimate': None, 'polygon': [],
            'uncertainty': None, 'method': METHOD, 'justification': reason,
            'unique_positions': count, 'calibration': None,
            'human_presence': 'UNKNOWN'}


def _valid_row(row):
    try:
        p = row['position']
        values = [row['power_db'], row.get('scatter_db', 0), p['x_m'], p['y_m'], p.get('accuracy_m', 0)]
        return all(math.isfinite(float(v)) for v in values) and float(row.get('scatter_db', 0)) >= 0 and float(p.get('accuracy_m', 0)) >= 0
    except (KeyError, ValueError, TypeError):
        return False


def _fit_calibration(refs, observations):
    if len(refs) < 3 or any(r.get('quality', {}).get('eligible') is not True for r in refs):
        raise ValueError('Three eligible calibration observations for this source/configuration required.')
    distances = np.array([float(r['known_distance_m']) for r in refs])
    levels = np.array([float(r['power_db']) for r in refs])
    if not np.all(np.isfinite(distances)) or not np.all(np.isfinite(levels)) or np.any(distances <= 0) or len(set(distances)) < 3 or max(distances)/min(distances) < 2:
        raise ValueError('Calibration needs three distinct distances spanning at least a factor of two.')
    if any(not r.get('id') for r in refs + observations):
        raise ValueError('Capture identifiers required for calibration/validation separation.')
    if len({r['id'] for r in refs}) != len(refs):
        raise ValueError('Duplicate calibration capture identifiers.')
    if {r['id'] for r in refs} & {r['id'] for r in observations}:
        raise ValueError('Calibration/validation capture overlap.')
    design = np.column_stack((np.ones(len(refs)), np.log10(distances)))
    intercept, slope = np.linalg.lstsq(design, levels, rcond=None)[0]
    sigma = float(np.sqrt(np.mean((levels-design @ [intercept, slope])**2)))
    if not -60 <= slope <= -2 or sigma > 6:
        raise ValueError('Calibration model is flat, nonphysical or too inconsistent.')
    return intercept, slope, sigma, distances


def _range_bounds(power, scatter_db, intercept, slope, sigma, reference_count):
    # Joint 2D sensitivity scale and finite-sample inflation. The resulting
    # envelope has no empirical confidence level.
    factor = math.sqrt(5.991 * (1.0 + 1.0 / reference_count))
    sensitivity = np.maximum(2.0, np.maximum(max(1.0, sigma), scatter_db) * factor)
    low = 10 ** ((power+sensitivity-intercept)/slope)
    high = 10 ** ((power-sensitivity-intercept)/slope)
    return low, high, sensitivity


def initial_uncertainty_zone(observations, calibration_rows, *, now_utc=None):
    """Conditional outer disk from one effective REAL receiver position."""
    try:
        with np.errstate(over='raise', invalid='raise', divide='raise'):
            return _initial_uncertainty_zone(observations, calibration_rows, now_utc)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError,
            FloatingPointError, np.linalg.LinAlgError):
        return None


def _initial_uncertainty_zone(observations, calibration_rows, now_utc):
    rows = list(observations)
    if not rows:
        return None
    latest = max(rows, key=lambda row: _time(row['captured_utc']))
    source, config = latest.get('source_id'), _config(latest)
    if not isinstance(source, str) or not source or source.upper() in ('UNKNOWN', 'UNASSIGNED') or not config:
        return None
    captured = _time(latest['captured_utc'])
    clock = _time(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    if not -2 <= (clock - captured).total_seconds() <= INITIAL_MAX_AGE_S:
        return None

    def comparable(row, purpose):
        return (row.get('mode') == 'REAL' and row.get('association') == 'EXACT_RADIO_IDENTITY'
                and row.get('source_kind') == 'WIFI_ACCESS_POINT' and row.get('source_id') == source
                and _config(row) == config and row.get('purpose') == purpose
                and row.get('quality', {}).get('eligible') is True and _valid_row(row))

    if any(not comparable(row, 'VALIDATION') for row in rows):
        return None
    point = latest['position']
    if point.get('provenance') not in ('MEASURED_TELEMETRY', 'BROWSER_STATION_GEOLOCATION', 'OPERATOR_DECLARED'):
        return None
    x, y, accuracy = (float(point[key]) for key in ('x_m', 'y_m', 'accuracy_m'))
    # If distinct reception positions are resolved, use the multiposition
    # result or abstain rather than discard contradictory geometry.
    if any(math.hypot(float(row['position']['x_m']) - x, float(row['position']['y_m']) - y)
           > accuracy + float(row['position']['accuracy_m']) for row in rows):
        return None
    refs = [row for row in calibration_rows if comparable(row, 'CALIBRATION')
            and _time(row['captured_utc']) < captured]
    intercept, slope, sigma, distances = _fit_calibration(refs, rows)
    low, high, _ = _range_bounds(float(latest['power_db']), float(latest.get('scatter_db', 0)),
                                 intercept, slope, sigma, len(refs))
    # Keep the entire radio interval inside the measured calibration domain.
    # Radius adds the receiver accuracy and never represents a source point.
    radius = float(high) + accuracy
    if not float(min(distances)) <= low <= high <= float(max(distances)) or accuracy > high or radius > INITIAL_MAX_RADIUS_M:
        return None
    for row in rows:
        position = row['position']
        separation = math.hypot(float(position['x_m']) - x, float(position['y_m']) - y)
        padding = separation + accuracy + float(position['accuracy_m'])
        other_low, other_high, _ = _range_bounds(float(row['power_db']), float(row.get('scatter_db', 0)),
                                                 intercept, slope, sigma, len(refs))
        if low > other_high + padding or other_low > high + padding:
            return None
    return {'status': 'CONDITIONAL_INITIAL', 'method': INITIAL_METHOD, 'mode': 'REAL', 'source_id': source,
            'observation_id': latest['id'], 'observed_utc': captured.isoformat(),
            'max_age_s': INITIAL_MAX_AGE_S, 'receiver_center': {'x_m': x, 'y_m': y, 'accuracy_m': accuracy,
                                                              'provenance': point['provenance']},
            'radio_range_m': {'low': float(low), 'high': float(high)},
            'uncertainty': {'radius_m': radius, 'scope': SCOPE, 'confidence_probability': None},
            'calibration': {'capture_ids': [r['id'] for r in refs], 'configuration_key': config,
                            'range_m': [float(min(distances)), float(max(distances))],
                            'residual_rms_db': sigma, 'field_validated': False}, 'human_presence': 'UNKNOWN'}


def estimate_source(observations, calibration_rows, *, now_utc=None, mission_constraints=None):
    """Fail closed for malformed records and numerically unresolved geometry."""
    try:
        with np.errstate(over='raise', invalid='raise', divide='raise'):
            return _estimate_source(observations, calibration_rows, now_utc=now_utc,
                                    mission_constraints=mission_constraints)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError,
            FloatingPointError, QhullError, np.linalg.LinAlgError):
        return _unknown('Invalid or numerically unresolved observations; localization indeterminate.')


def _estimate_source(observations, calibration_rows, *, now_utc=None, mission_constraints=None):
    """Estimate one associated source in one mode/configuration; fail closed.

    configuration_key must identify frequency, antenna, receiver gain and power
    processing. Explicit quality.eligible=True is required. REAL samples expire
    after max_age_s (120 default). REPLAY/SIMULATED use their own latest timestamp
    unless an explicit evaluation clock is supplied.
    """
    rows = list(observations)
    if not rows:
        return _unknown('No observations.')
    identities = {(r.get('source_id'), r.get('mode'), _config(r)) for r in rows}
    if len(identities) != 1:
        return _unknown('Mixed sources, modes or measurement configurations; association required.')
    source, mode, config = next(iter(identities))
    if not source or str(source).upper() in ('UNKNOWN', 'UNASSIGNED') or mode not in ('REAL', 'REPLAY', 'SIMULATED') or config is None:
        return _unknown('Identified source, explicit mode and measurement configuration required.')
    if any(not _valid_row(r) for r in rows):
        return _unknown('Nonfinite or invalid measurement/position.')
    if any(r.get('quality', {}).get('eligible') is not True or r.get('association') in ('UNKNOWN', 'UNASSIGNED') for r in rows):
        return _unknown('Ineligible or unassociated observations.')
    if mode == 'REAL' and any(r.get('association') != 'EXACT_RADIO_IDENTITY' for r in rows):
        return _unknown('Exact radio identity required for live localization.')
    if any(r.get('purpose', 'VALIDATION') != 'VALIDATION' for r in rows):
        return _unknown('Calibration and validation observations must be separate.')
    try:
        times = [_time(r['captured_utc']) for r in rows]
        clock = _time(now_utc) if now_utc is not None else (datetime.now(timezone.utc) if mode == 'REAL' else max(times))
        max_age = float((mission_constraints or {}).get('max_age_s', 120))
        if not math.isfinite(max_age) or max_age <= 0:
            return _unknown('Finite positive observation lifetime required.')
        if any((clock-t).total_seconds() > max_age or (clock-t).total_seconds() < -5 for t in times):
            return _unknown('Stale or future observations; repeat measurements.')
    except (KeyError, TypeError, ValueError):
        return _unknown('Valid capture timestamps required.')
    # Duplicate emissions/requests cannot create additional receiver positions.
    unique = {}
    capture_positions = {}
    for r in rows:
        p = r['position']
        position = (float(p['x_m']), float(p['y_m']))
        if capture_positions.setdefault(r.get('id'), position) != position:
            return _unknown('One capture cannot provide independent receiver positions.')
        unique[position] = r
    independent_rows = list(unique.values())
    count = len(independent_rows)
    xy = np.array(list(unique), dtype=float)
    if count < 3 or np.linalg.matrix_rank(xy-xy.mean(axis=0), tol=1e-5) < 2:
        return _unknown('At least three noncollinear receiver positions required.', count)
    singular = np.linalg.svd(xy-xy.mean(axis=0), compute_uv=False)
    if singular[-1] / singular[0] < .05:
        return _unknown('Receiver geometry is nearly collinear; change axis.', count)
    accuracy = np.array([r['position'].get('accuracy_m', 0) for r in independent_rows], dtype=float)
    # This norm bounds the perturbation of the centered position matrix.
    if singular[-1] <= np.linalg.norm(accuracy):
        return _unknown('Position uncertainty can erase the second receiver axis.', count)
    power = np.array([r['power_db'] for r in independent_rows], dtype=float)
    if np.ptp(power) < 1:
        return _unknown('Flat power measurements do not support localization.', count)
    refs = [r for r in calibration_rows if r.get('purpose') == 'CALIBRATION'
            and (r.get('source_id'), r.get('mode'), _config(r)) == (source, mode, config)]
    # Never borrow calibration from a different source/configuration.
    try:
        intercept, slope, sigma, _ = _fit_calibration(refs, rows)
    except ValueError as error:
        return _unknown(str(error), count)
    except (KeyError, TypeError):
        return _unknown('Invalid calibration measurements.', count)
    scatter = np.array([float(r.get('scatter_db', 0)) for r in independent_rows])
    low, high, sensitivity = _range_bounds(power, scatter, intercept, slope, sigma, len(refs))
    low, high = np.maximum(0, low-accuracy), high+accuracy
    if not np.all(np.isfinite(high)) or not np.all(np.isfinite(low)):
        return _unknown('Unbounded range sensitivity.', count)
    lower = np.max(xy-high[:, None], axis=0)
    upper = np.min(xy+high[:, None], axis=0)
    if np.any(upper <= lower) or np.any(upper-lower > 500):
        return _unknown('Range sensitivities have no bounded, useful common region.', count)
    def residual(point):
        distance = np.maximum(np.linalg.norm(xy-point, axis=1), .05)
        return (intercept+slope*np.log10(distance)-power)/sensitivity
    epsilon = np.minimum((upper-lower)*.01, 1e-8)
    fits = [least_squares(residual, start, bounds=(lower, upper)) for start in [np.clip(xy.mean(axis=0), lower+epsilon, upper-epsilon), (lower+upper)/2]]
    fit = min(fits, key=lambda f: np.sum(f.fun**2))
    if not fit.success or np.max(np.abs(fit.fun)) > 2:
        return _unknown('Measurements conflict with calibrated propagation model (walls/multipath possible).', count)
    gx, gy = np.meshgrid(np.linspace(lower[0], upper[0], 181), np.linspace(lower[1], upper[1], 181))
    grid = np.column_stack((gx.ravel(), gy.ravel()))
    d = np.linalg.norm(grid[:, None, :]-xy[None, :, :], axis=2)
    keep = np.all((d >= low) & (d <= high), axis=1)
    points = grid[keep]
    if len(points) < 3:
        return _unknown('No resolved common sensitivity region; collect more measurements.', count)
    hull = points[ConvexHull(points).vertices]
    radius = float(np.max(np.linalg.norm(hull-fit.x, axis=1)))
    calibration = {'power_at_1m_db': float(intercept), 'path_loss_exponent': float(-slope/10),
                   'residual_rms_db': sigma, 'capture_ids': [r.get('id') for r in refs],
                   'configuration_key': config, 'field_validated': False}
    result = {'status': 'ESTIMATED', 'source_id': source, 'mode': mode,
              'estimate': {'x_m': float(fit.x[0]), 'y_m': float(fit.x[1])},
              'polygon': [{'x_m': float(p[0]), 'y_m': float(p[1])} for p in hull],
              'uncertainty': {'radius_m': radius, 'scope': SCOPE, 'confidence_probability': None},
              'method': METHOD, 'justification': 'Intersection of calibrated range sensitivity bounds from independent receiver positions; propagation assumptions remain conditional.',
              'unique_positions': count, 'calibration': calibration, 'human_presence': 'UNKNOWN',
              'residual_rms_db': float(np.sqrt(np.mean((fit.fun*sensitivity)**2))),
              'position_provenances': sorted({str(r['position'].get('provenance', 'UNKNOWN')) for r in independent_rows})}
    result['priority'] = prioritize_source(result, independent_rows, now_utc=clock, mission_constraints=mission_constraints)
    return result


def prioritize_source(zone, observations, *, now_utc=None, mission_constraints=None):
    """Transparent search priority, never a probability of human presence."""
    constraints = mission_constraints or {}
    rows = list(observations)
    freshness = 0.0
    if rows:
        try:
            latest = max(_time(r['captured_utc']) for r in rows)
            clock = _time(now_utc) if now_utc is not None else datetime.now(timezone.utc)
            freshness = max(0., 1-max(0., (clock-latest).total_seconds())/float(constraints.get('max_age_s', 120)))
        except (ValueError, KeyError, TypeError, ZeroDivisionError):
            pass
    quality = sum(r.get('quality', {}).get('eligible') is True for r in rows)/len(rows) if rows else 0.
    radius = (zone.get('uncertainty') or {}).get('radius_m')
    spatial = 1/(1+float(radius)) if zone.get('status') == 'ESTIMATED' and radius is not None else 0.
    try:
        mission = float(constraints.get('search_relevance', 0))
    except (TypeError, ValueError):
        mission = 0.
    mission = max(0., min(1., mission)) if math.isfinite(mission) else 0.
    weights = {'freshness': .35, 'eligible_fraction': .30, 'spatial_resolution': .25, 'declared_mission_relevance': .10}
    values = dict(zip(weights, [freshness, quality, spatial, mission]))
    return {'score': round(100*sum(weights[k]*values[k] for k in weights), 2),
            'weights': weights, 'indicators': values, 'human_presence': 'UNKNOWN',
            'meaning': 'Search-review priority, not a probability or confirmation of a person.'}


def evaluate_estimate(zone, truth):
    """Evaluate only finite, well-formed held-out references."""
    try:
        result = _evaluate_estimate(zone, truth)
        if result['error_m'] is not None and not math.isfinite(result['error_m']):
            raise ValueError('Nonfinite error')
        return result
    except (ValueError, TypeError, KeyError, QhullError):
        return {'error_m': None, 'covered': None, 'status': 'INVALID_REFERENCE'}


def _evaluate_estimate(zone, truth):
    """Held-out evaluation only. Truth never enters estimate_source."""
    if zone.get('status') != 'ESTIMATED':
        return {'error_m': None, 'covered': None, 'status': 'INDETERMINATE'}
    x, y = float(truth['x_m']), float(truth['y_m'])
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError('Finite held-out reference required')
    point = zone['estimate']
    polygon = np.array([[p['x_m'], p['y_m']] for p in zone['polygon']])
    hull = ConvexHull(polygon)
    covered = bool(np.all(hull.equations[:, :2] @ [x, y] + hull.equations[:, 2] <= 1e-8))
    return {'error_m': math.hypot(point['x_m']-x, point['y_m']-y), 'covered': covered,
            'status': 'HELD_OUT_EVALUATION', 'uncertainty_scope': SCOPE}
