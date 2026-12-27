"""Apply the guided search power comparison to attributed mission points."""
from datetime import datetime, timezone
import math


LIVE_AGE_S = 120
MAX_POINTS = 80


def compare_position_power(previous, current):
    change = current['power_db'] - previous['power_db']
    threshold = max(3., 2 * math.hypot(current['scatter_db'], previous['scatter_db']))
    return {'change_db': change, 'threshold_db': threshold, 'significant': abs(change) >= threshold}


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.timestamp() if parsed.utcoffset() is not None else None
    except (AttributeError, ValueError, OverflowError):
        return None


def _setup(row, mode):
    key = row.get('configuration_key')
    if not isinstance(key, str) or not key or not row.get('power_unit'):
        return None
    base = (row.get('sensor'), row.get('power_unit'), key, row.get('channel'), row.get('frequency_hz'))
    if mode == 'SIMULATED':
        return base
    if row.get('sensor') == 'WIFI' and row.get('source_kind') == 'WIFI_ACCESS_POINT':
        return base if row['source_id'].startswith('wifi:') and _finite(row.get('frequency_hz')) else None
    if row.get('sensor') == 'BLE_NATIVE' and row.get('source_kind') == 'BLE_ADVERTISER':
        return base
    if row.get('sensor') in ('PLUTO_SDR', 'USRP_B200MINI'):
        settings = row.get('settings') or {}
        antenna = row.get('antenna') or {}
        if (settings.get('gain_mode') == 'manual' and _finite(settings.get('gain_db'))
                and settings.get('antenna_port') and antenna.get('profile_id')
                and antenna.get('physically_confirmed') is True
                and (antenna.get('pattern') == 'OMNIDIRECTIONAL' or
                     (antenna.get('pattern') == 'DIRECTIONAL' and _finite(antenna.get('orientation_deg'))))
                and row.get('source_attribution') and row.get('quality', {}).get('source_clear_of_dc') is True):
            return (*base, settings['gain_db'], settings['antenna_port'], antenna['profile_id'],
                    antenna.get('orientation_deg'), antenna.get('cable_profile_id'),
                    settings.get('sample_rate_sps'), settings.get('rf_bandwidth_hz'))
    return None


def _point(row, mode, now):
    when = _timestamp(row.get('captured_utc'))
    position = row.get('position') or {}
    if (row.get('mode') != mode or when is None or
            (mode == 'REAL' and not -2 <= now - when <= LIVE_AGE_S) or
            row.get('quality', {}).get('eligible') is not True or
            row.get('association') != 'EXACT_RADIO_IDENTITY' or
            not row.get('evidence_sha256') or not _finite(row.get('power_db')) or
            not _finite(row.get('scatter_db')) or not 0 <= row['scatter_db'] <= 3 or
            not all(_finite(position.get(key)) for key in ('x_m', 'y_m', 'accuracy_m')) or
            position['accuracy_m'] < 0):
        return None
    return {'id': row['id'], 'captured_utc': row['captured_utc'], 'position': position,
            'power_db': row['power_db'], 'scatter_db': row['scatter_db'], 'power_unit': row['power_unit']}


def _distance(previous, current):
    a, b = previous['position'], current['position']
    return math.hypot(b['x_m'] - a['x_m'], b['y_m'] - a['y_m'])


def _position_threshold(previous, current):
    return max(.25, math.hypot(previous['position']['accuracy_m'], current['position']['accuracy_m']))


def _compare_points(points):
    for i, current in enumerate(points):
        current.update(tone='NEUTRAL', confidence='INSUFFICIENT', direction=None,
                       reason='Mesurer après un déplacement dans le même repère.')
        if i == 0:
            continue
        previous = points[i - 1]
        if _distance(previous, current) < _position_threshold(previous, current):
            current['reason'] = 'Déplacement non distinguable de l’incertitude de position.'
            continue
        comparison = compare_position_power(previous, current)
        current.update(comparison=comparison, comparison_position_id=previous['id'])
        if not comparison['significant']:
            current.update(tone='TEPID', confidence='UNRESOLVED',
                           reason='Variation inférieure au seuil : répéter la mesure ici.')
        elif comparison['change_db'] < 0:
            current.update(tone='COLD', confidence='SIGNIFICANT', direction='RETURN',
                           reason='Signal plus faible : revenir à la position précédente et mesurer.')
        else:
            current.update(tone='HOT', confidence='SIGNIFICANT', direction='CONTINUE',
                           reason='Signal plus fort : poursuivre sur le même axe et remesurer.')
            if (i > 1 and previous['tone'] == 'COLD' and
                    _distance(points[i - 2], current) <= _position_threshold(points[i - 2], current)):
                current.update(direction='SWITCH_AXIS',
                               reason='Le signal remonte au retour : essayer un autre axe et remesurer.')


def map_warm_cold(mission, *, now=None):
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    mode = mission.get('mode')
    runs = {}
    active_wifi_source = None
    for row in mission.get('events', []):
        if row.get('purpose') != 'VALIDATION':
            continue
        source_id = row.get('source_id')
        wifi = row.get('source_kind') == 'WIFI_ACCESS_POINT'
        if wifi and source_id != active_wifi_source:
            if active_wifi_source in runs:
                runs[active_wifi_source].update(key=None, reason='Point d’accès Wi-Fi changé ou non identifié.')
            active_wifi_source = source_id
        if not source_id:
            continue
        run = runs.setdefault(source_id, {'source_id': source_id, 'points': [], 'key': None})
        key = _setup(row, mode)
        point = _point(row, mode, now) if key else None
        if point is None:
            reason = ('Source ou réglages de comparaison insuffisamment établis.' if key is None else
                      'Dernière mesure périmée, non renouvelée ou de qualité insuffisante.')
            run.update(key=None, reason=reason)
            continue
        points = run['points']
        if points and (run['key'] != key or not 0 < _timestamp(point['captured_utc']) - _timestamp(points[-1]['captured_utc']) <= LIVE_AGE_S):
            points.clear()
        points.append(point)
        if len(points) > MAX_POINTS:
            del points[0]
        run.update(key=key, reason=None)
    if mode == 'REAL' and active_wifi_source in runs:
        # A failed getter may produce no Wi-Fi row, for example after disconnection.
        collected = next((a for a in reversed(mission.get('audit', []))
                          if a.get('action') == 'COLLECT' and 'WIFI' in (a.get('modules') or [])), None)
        last_wifi_state = ((collected or {}).get('sensor_states') or {}).get('WIFI') or {}
        if 'status' in last_wifi_state and last_wifi_state['status'] != 'OBSERVED':
            runs[active_wifi_source].update(key=None, reason='Dernière lecture Wi-Fi indisponible ou non renouvelée.')
    for run in runs.values():
        run['current'] = run.pop('key') is not None
        _compare_points(run['points'])
        if run['points'] and run['current']:
            run['reason'] = run['points'][-1]['reason']
    return {'mode': mode, 'method': 'SPIES_RELATIVE_POWER_COMPARISON', 'live_age_limit_s': LIVE_AGE_S,
            'sources': list(runs.values()),
            'unattributed': sum(e.get('association') == 'UNKNOWN' for e in mission.get('events', []))}
