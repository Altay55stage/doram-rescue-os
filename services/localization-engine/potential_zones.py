"""DORaM Rescue OS — Multi-sensor fusion, Potential Zones, and Zone Guidance.

Core principle:
  Observations -> DSP/AI -> Fusion -> Potential Zones -> Priority -> Warm/Cold Guidance.
Never triggers automatic tracking of every individual phone/AP, never merges
incompatible sources blindly, and never treats RF activity as proof of a person.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
import statistics

ZONE_STATES = (
    'UNEXPLORED',
    'OBSERVED',
    'TO_VERIFY',
    'ATYPICAL_RF',
    'CONTRADICTORY',
    'INSUFFICIENT_DATA',
)

GUIDANCE_ACTIONS = (
    'ADVANCE',
    'RETREAT',
    'CHANGE_AXIS',
    'EXPLORE_OTHER_SECTOR',
    'REPEAT',
    'WAIT',
    'ABSTAIN',
)

PROVENANCE_MODES = ('REAL_LIVE', 'REAL_REPLAY', 'PUBLIC_REFERENCE', 'SIMULATION', 'UNKNOWN')


def _parse_utc(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('Timezone offset required')
    return dt.astimezone(timezone.utc)


def normalize_observation(obs, *, now_utc=None, max_age_s=120.0):
    """Validate and canonicalize one multi-sensor observation."""
    required = ('id', 'sensor', 'provenance', 'timestamp_utc', 'signal_type')
    for key in required:
        if key not in obs or obs[key] is None or not str(obs[key]).strip():
            raise ValueError(f'Missing required observation field: {key}')
    prov = str(obs['provenance'])
    if prov not in PROVENANCE_MODES:
        raise ValueError(f'Unsupported provenance: {prov}')
    ts = _parse_utc(obs['timestamp_utc'])
    clock = _parse_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    age_s = (clock - ts).total_seconds()
    freshness = 'FRESH' if -5.0 <= age_s <= max_age_s else ('FUTURE' if age_s < -5.0 else 'STALE')
    pos = obs.get('position')
    pos_known = (
        isinstance(pos, dict)
        and all(isinstance(pos.get(k), (int, float)) and math.isfinite(pos[k]) for k in ('x_m', 'y_m'))
    )
    freq = obs.get('frequency_hz')
    rel_pwr = obs.get('relative_power_db')
    return {
        'id': str(obs['id']),
        'sensor': str(obs['sensor']),
        'provenance': prov,
        'timestamp_utc': ts.isoformat(),
        'age_s': round(age_s, 3),
        'freshness': freshness,
        'position': {'x_m': float(pos['x_m']), 'y_m': float(pos['y_m'])} if pos_known else None,
        'position_known': pos_known,
        'frequency_hz': float(freq) if isinstance(freq, (int, float)) and math.isfinite(freq) else None,
        'relative_power_db': float(rel_pwr) if isinstance(rel_pwr, (int, float)) and math.isfinite(rel_pwr) else None,
        'quality': float(obs.get('quality', 0.0)),
        'uncertainty_db': float(obs.get('uncertainty_db', 3.0)),
        'signal_type': str(obs['signal_type']),
        'source_key': str(obs.get('source_key') or 'UNKNOWN'),
        'validation_level': str(obs.get('validation_level') or 'UNVALIDATED'),
        'cached': bool(obs.get('cached', False)),
        'atypical': bool(obs.get('atypical', False)),
    }


def fuse_observations(raw_observations, *, now_utc=None, max_age_s=120.0):
    """Deduplicate and group compatible observations without cross-source merging."""
    dedup = {}
    rejected = []
    for raw in raw_observations:
        try:
            norm = normalize_observation(raw, now_utc=now_utc, max_age_s=max_age_s)
        except (ValueError, TypeError) as exc:
            rejected.append({'reason': str(exc), 'raw_id': raw.get('id') if isinstance(raw, dict) else None})
            continue
        # Deduplicate exact id or identical (sensor, timestamp_utc, frequency_hz, source_key)
        key = (norm['sensor'], norm['timestamp_utc'], norm['frequency_hz'], norm['source_key'])
        existing = dedup.get(norm['id']) or dedup.get(key)
        if existing is None or norm['quality'] > existing['quality']:
            dedup[norm['id']] = norm
            dedup[key] = norm

    unique = list({id(v): v for v in dedup.values()}.values())
    # Group strictly by (source_key, signal_type, provenance) — never merge different emitters!
    groups = {}
    for obs in unique:
        gkey = (obs['source_key'], obs['signal_type'], obs['provenance'])
        groups.setdefault(gkey, []).append(obs)
    return {
        'observation_count': len(unique),
        'duplicate_or_rejected_count': len(raw_observations) - len(unique),
        'rejected': rejected,
        'groups': groups,
        'human_presence': 'UNKNOWN',
    }


def build_potential_zones(raw_observations, *, sector_radius_m=3.0, now_utc=None, max_age_s=120.0):
    """Cluster spatially known observations into Potential Zones.

    If spatial data is missing, returns INSUFFICIENT_DATA instead of inventing coordinates.
    """
    fused = fuse_observations(raw_observations, now_utc=now_utc, max_age_s=max_age_s)
    spatial = [o for group in fused['groups'].values() for o in group if o['position_known'] and not o['cached']]
    non_spatial = [o for group in fused['groups'].values() for o in group if not o['position_known'] or o['cached']]

    if not spatial:
        return {
            'status': 'INSUFFICIENT_SPATIAL_DATA',
            'zone_count': 0,
            'zones': [],
            'non_spatial_observation_count': len(non_spatial),
            'human_presence': 'UNKNOWN',
            'note': 'Aucune zone géographique créée sans positions locales connues et non mises en cache.',
        }

    # Greedy spatial clustering in local frame
    clusters = []
    for obs in spatial:
        x, y = obs['position']['x_m'], obs['position']['y_m']
        placed = False
        for c in clusters:
            if math.hypot(x - c['cx'], y - c['cy']) <= sector_radius_m:
                c['obs'].append(obs)
                c['cx'] = statistics.mean(o['position']['x_m'] for o in c['obs'])
                c['cy'] = statistics.mean(o['position']['y_m'] for o in c['obs'])
                placed = True
                break
        if not placed:
            clusters.append({'cx': x, 'cy': y, 'obs': [obs]})

    zones = []
    for idx, c in enumerate(clusters, 1):
        obs_list = c['obs']
        fresh_list = [o for o in obs_list if o['freshness'] == 'FRESH']
        sensors = sorted({o['sensor'] for o in obs_list})
        sources = sorted({o['source_key'] for o in obs_list})
        provenances = sorted({o['provenance'] for o in obs_list})
        powers = [o['relative_power_db'] for o in obs_list if o['relative_power_db'] is not None]
        spread_db = (max(powers) - min(powers)) if len(powers) >= 2 else 0.0
        atypical_any = any(o['atypical'] for o in obs_list)
        # Contradiction only meaningful for same source at nearby location
        by_source = {}
        for o in obs_list:
            if o['source_key'] != 'UNKNOWN' and o['relative_power_db'] is not None:
                by_source.setdefault(o['source_key'], []).append(o['relative_power_db'])
        contradictory = any((max(vs) - min(vs)) > 12.0 for vs in by_source.values() if len(vs) >= 2)
        if not fresh_list:
            state = 'INSUFFICIENT_DATA'
            next_action = 'REPEAT'
        elif contradictory:
            state = 'CONTRADICTORY'
            next_action = 'REPEAT'
        elif atypical_any:
            state = 'ATYPICAL_RF'
            next_action = 'TO_VERIFY_CLOSER'
        elif len(obs_list) < 3:
            state = 'TO_VERIFY'
            next_action = 'COLLECT_MORE_SAMPLES'
        else:
            state = 'OBSERVED'
            next_action = 'EXPLORE_OTHER_SECTOR'

        # Verification priority (NOT probability of human presence!)
        freshness_score = len(fresh_list) / len(obs_list)
        diversity_score = min(1.0, len(sensors) / 3.0)
        atypical_bonus = 0.25 if atypical_any else 0.0
        contradiction_bonus = 0.20 if contradictory else 0.0
        priority = round(min(100.0, 100.0 * (0.4 * freshness_score + 0.2 * diversity_score + atypical_bonus + contradiction_bonus)), 1)
        zid = hashlib.sha256(f"{idx}:{c['cx']:.2f}:{c['cy']:.2f}".encode()).hexdigest()[:10]
        zones.append({
            'zone_id': f'zone-{zid}',
            'state': state,
            'center_local_m': {'x_m': round(c['cx'], 3), 'y_m': round(c['cy'], 3)},
            'radius_m': float(sector_radius_m),
            'observation_count': len(obs_list),
            'fresh_count': len(fresh_list),
            'sensors': sensors,
            'source_keys': sources,
            'provenances': provenances,
            'power_spread_db': round(spread_db, 2),
            'verification_priority': priority,
            'next_recommended_measurement': next_action,
            'missing_info': ([] if len(obs_list) >= 3 else ['Moins de 3 mesures indépendantes']),
            'human_presence_probability': None,
            'human_presence': 'UNKNOWN',
        })

    zones.sort(key=lambda z: -z['verification_priority'])
    return {
        'status': 'ZONES_READY',
        'zone_count': len(zones),
        'zones': zones,
        'non_spatial_observation_count': len(non_spatial),
        'human_presence': 'UNKNOWN',
        'note': 'La priorité de vérification n’est jamais une probabilité de présence humaine.',
    }


def guide_zone_step(history, *, min_delta_db=3.0, max_uncertainty_db=6.0):
    """Academic warm/cold decision rule (François Spies) for a zone/target.

    Each item in history: {'x_m', 'y_m', 'power_db', 'uncertainty_db', 'source_key', 'signal_present'}
    Refuses to compute a gradient across mixed unrelated emitters.
    """
    if not history:
        return {'action': 'WAIT', 'reason': 'Aucune mesure initiale disponible.'}
    sources = {str(h.get('source_key') or 'UNKNOWN') for h in history}
    if len(sources) > 1 or 'UNKNOWN' in sources:
        return {
            'action': 'ABSTAIN',
            'reason': 'Sources multiples ou non identifiées : ne pas appliquer de gradient RSSI brut.',
        }
    last = history[-1]
    if not last.get('signal_present', True) or last.get('power_db') is None:
        return {'action': 'REPEAT', 'reason': 'Signal absent ou perdu ; répéter la mesure avant de conclure.'}
    if float(last.get('uncertainty_db', 0.0)) > max_uncertainty_db:
        return {'action': 'REPEAT', 'reason': 'Incertitude excessive ; stabiliser et répéter.'}
    if len(history) == 1:
        return {'action': 'ADVANCE', 'reason': 'Point initial A acquis ; effectuer une mesure en B.'}
    prev = history[-2]
    if not prev.get('signal_present', True) or prev.get('power_db') is None:
        return {'action': 'ADVANCE', 'reason': 'Signal retrouvé ; poursuivre la comparaison.'}
    delta = float(last['power_db']) - float(prev['power_db'])
    thresh = max(min_delta_db, math.hypot(float(last.get('uncertainty_db', 1.5)), float(prev.get('uncertainty_db', 1.5))))
    if delta >= thresh:
        return {'action': 'ADVANCE', 'delta_db': round(delta, 2), 'threshold_db': round(thresh, 2),
                'reason': f'Amélioration significative (+{delta:.1f} dB) : poursuivre sur cet axe.'}
    if delta <= -thresh:
        # Return to best point and change axis perpendicular
        return {'action': 'RETREAT', 'delta_db': round(delta, 2), 'threshold_db': round(thresh, 2),
                'next_after_retreat': 'CHANGE_AXIS',
                'reason': f'Baisse significative ({delta:.1f} dB) : revenir au meilleur point puis changer d’axe.'}
    return {'action': 'CHANGE_AXIS', 'delta_db': round(delta, 2), 'threshold_db': round(thresh, 2),
            'reason': f'Plateau / écart non significatif ({delta:+.1f} dB < ±{thresh:.1f} dB) : tester un axe perpendiculaire.'}
