"""Conditional BLE ranging from measured, same-configuration USRP levels.

This module estimates a propagation model from operator-supplied reference
distances. It never supplies a generic RSSI-to-meters default or human score.
"""
import math


ASSUMPTIONS = [
    'Known distances and receiver coordinates are supplied by the operator, not measured by the radio.',
    'One stationary source, unchanged transmit power, antenna orientation and receive configuration are assumed.',
    'A temporary address is a grouping key, not verified physical-device identity.',
    'Decoder levels are uncalibrated relative dB; only a fitted same-configuration model is used.',
    'Distance bounds show model sensitivity, not a validated confidence interval or probability.',
    'Multipath, obstructions, address rotation and AGC effects can invalidate this model.',
    'The map is a local 2D measurement plane, not a reconstruction of the room.',
]


def _number(value, name, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be finite in [{low}, {high}]')
    return float(value)


def _validated(observations):
    if not isinstance(observations, list) or len(observations) > 60:
        raise ValueError('observations must be a list with at most 60 entries')
    clean, seen = [], set()
    for row in observations:
        if not isinstance(row, dict) or row.get('mode') != 'REAL':
            raise ValueError('explicit REAL observations required')
        item = {}
        for key in ('source_id', 'run_id'):
            value = row.get(key)
            if not isinstance(value, str) or not 1 <= len(value) <= 100:
                raise ValueError(f'{key} required')
            item[key] = value
        for key, bounds in {'x_m': (-1000, 1000), 'y_m': (-1000, 1000),
                            'frequency_hz': (2.4e9, 2.482e9), 'gain_db': (0, 100),
                            'relative_power_db': (-200, 100)}.items():
            item[key] = _number(row.get(key), key, *bounds)
        distance = row.get('known_distance_m')
        item['known_distance_m'] = None if distance is None else _number(distance, 'known_distance_m', .2, 1000)
        identity = (item['run_id'], item['source_id'], item['frequency_hz'])
        if identity in seen:
            raise ValueError('a capture cannot be counted twice')
        seen.add(identity)
        clean.append(item)
    if clean:
        reference = clean[0]
        if any(r['source_id'] != reference['source_id'] for r in clean):
            raise ValueError('one temporary source group required')
        if any(abs(r['frequency_hz'] - reference['frequency_hz']) > .001 for r in clean):
            raise ValueError('one advertising frequency required')
        if any(abs(r['gain_db'] - reference['gain_db']) > .001 for r in clean):
            raise ValueError('unchanged receive gain required')
    return clean


def _position(ranges):
    """Weighted nonlinear range fit, with independent 2D geometry checks."""
    unique = {(r['x_m'], r['y_m']) for r in ranges}
    if len(unique) < 3:
        return None, 'At least three distinct receiver positions are required.'
    cx = sum(x for x, _ in unique) / len(unique)
    cy = sum(y for _, y in unique) / len(unique)
    xx = sum((x-cx)**2 for x, _ in unique)
    yy = sum((y-cy)**2 for _, y in unique)
    xy = sum((x-cx)*(y-cy) for x, y in unique)
    trace = xx + yy
    if trace < .01 or xx*yy-xy*xy <= 1e-4*trace*trace:
        return None, 'Receiver positions are collinear or provide insufficient 2D geometry.'
    weights = [1 / max(.1, (r['upper_m']-r['lower_m']) / 2)**2 for r in ranges]

    def loss(x, y):
        return sum(w*(math.hypot(x-r['x_m'], y-r['y_m'])-r['distance_m'])**2
                   for r, w in zip(ranges, weights))

    # Multiple starts avoid the two-circle/local-minimum ambiguities of a
    # single centroid start. Bounds limit computation, not physical certainty.
    spread = max(max(abs(x-cx), abs(y-cy)) for x, y in unique)
    reach = min(2000, max(spread, sorted(r['distance_m'] for r in ranges)[len(ranges)//2], 1))
    starts = sorted(((cx+reach*i/2, cy+reach*j/2) for i in range(-4, 5) for j in range(-4, 5)),
                    key=lambda p: loss(*p))[:8]
    solutions = []
    for x, y in starts:
        for _ in range(60):
            a = b = c = gx = gy = 0.
            for r, w in zip(ranges, weights):
                dx, dy = x-r['x_m'], y-r['y_m']
                distance = max(math.hypot(dx, dy), 1e-7)
                ux, uy = dx/distance, dy/distance
                residual = distance-r['distance_m']
                a += w*ux*ux
                b += w*ux*uy
                c += w*uy*uy
                gx += w*ux*residual
                gy += w*uy*residual
            det = a*c-b*b
            if det <= 1e-12*max((a+c)**2, 1e-30):
                break
            sx, sy = (c*gx-b*gy)/det, (a*gy-b*gx)/det
            old = loss(x, y)
            scale = 1.
            while scale > 1/128 and loss(x-scale*sx, y-scale*sy) > old:
                scale /= 2
            x, y = x-scale*sx, y-scale*sy
            if math.hypot(scale*sx, scale*sy) < 1e-7:
                break
        solutions.append((loss(x, y), x, y))
    _, x, y = min(solutions)
    if not math.isfinite(x+y) or abs(x) > 1000 or abs(y) > 1000:
        return None, 'Fit falls outside the supported local plane.'
    rms = math.sqrt(sum((math.hypot(x-r['x_m'], y-r['y_m'])-r['distance_m'])**2 for r in ranges)/len(ranges))
    if rms > max(1., .5*sum(r['distance_m'] for r in ranges)/len(ranges)):
        return None, 'Ranges are inconsistent with a stationary source in the local plane.'
    return {'x_m': x, 'y_m': y, 'residual_rms_m': rms,
            'method': 'WEIGHTED_NONLINEAR_LEAST_SQUARES', 'confidence_probability': None}, None


def analyze(observations):
    """Fit same-source log-distance calibration, ranges and optional local XY."""
    rows = _validated(observations)
    result = {'status': 'NEEDS_CALIBRATION', 'mode': 'REAL', 'model': None,
              'ranges': [], 'position': None, 'human_probability': None,
              'distance_interval_kind': 'MODEL_SENSITIVITY_NOT_CONFIDENCE_INTERVAL',
              'assumptions': list(ASSUMPTIONS), 'observation_count': len(rows),
              'source_id': rows[0]['source_id'] if rows else None}
    refs = [r for r in rows if r['known_distance_m'] is not None]
    result['reason'] = 'At least three reference captures spanning a distance ratio of two are required.'
    if len(refs) < 3 or max(r['known_distance_m'] for r in refs)/min(r['known_distance_m'] for r in refs) < 2:
        return result
    logs = [math.log10(r['known_distance_m']) for r in refs]
    powers = [r['relative_power_db'] for r in refs]
    xm, ym = sum(logs)/len(logs), sum(powers)/len(powers)
    denominator = sum((x-xm)**2 for x in logs)
    slope = sum((x-xm)*(y-ym) for x, y in zip(logs, powers))/denominator
    n, reference = -slope/10, ym-slope*xm
    rmse = math.sqrt(sum((y-reference-slope*x)**2 for x, y in zip(logs, powers))/len(logs))
    if not .5 <= n <= 6 or rmse > 8:
        result['reason'] = 'Reference levels do not support a stable decreasing log-distance model (n 0.5..6, residual <= 8 dB).'
        return result
    sensitivity = max(6., 2*rmse)
    factor = 10**(sensitivity/(10*n))
    model = {'n': n, 'reference_power_db': reference, 'reference_distance_m': 1.,
             'rmse_db': rmse, 'sensitivity_db': sensitivity, 'calibration_count': len(refs),
             'calibration_distance_span_m': [min(r['known_distance_m'] for r in refs), max(r['known_distance_m'] for r in refs)],
             'formula': 'd = 10^((reference_power_db - relative_power_db) / (10*n))'}
    for row in rows:
        distance = 10**((reference-row['relative_power_db'])/(10*n))
        if not .02 <= distance <= 10000:
            result['ranges'] = []
            result['reason'] = 'A measured level extrapolates beyond the supported range; collect new references.'
            return result
        result['ranges'].append({'run_id': row['run_id'], 'x_m': row['x_m'], 'y_m': row['y_m'],
                                 'distance_m': distance, 'lower_m': distance/factor, 'upper_m': distance*factor,
                                 'known_reference': row['known_distance_m'] is not None,
                                 'extrapolated': not model['calibration_distance_span_m'][0] <= distance <= model['calibration_distance_span_m'][1]})
    result['model'] = model
    result['status'] = 'CALIBRATED_RANGE'
    result['reason'] = 'Ranges are conditional on the supplied references and propagation assumptions.'
    if len({(r['x_m'], r['y_m']) for r in rows}) >= 3:
        position, reason = _position(result['ranges'])
        result['position'] = position
        result['status'] = 'POSITION_ESTIMATED' if position else 'INSUFFICIENT_GEOMETRY'
        result['reason'] = reason or 'Position is a model fit, not a verified physical-device position.'
    return result
