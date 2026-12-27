"""Empirical, conditional range for a reference transmitter in a measured setup."""

import hashlib
import json
import math
from pathlib import Path
import re
from statistics import mean

from runtime import finite

_EVIDENCE = re.compile(r'[a-f0-9]{64}')
_SETTINGS = {
    'frequency_hz': (1e6, 20e9), 'gain_db': (0, 100),
    'sample_rate_sps': (1, 200e6), 'rf_bandwidth_hz': (1, 200e6),
}


def _unknown(reason):
    return {'status': 'RANGE_UNKNOWN', 'mode': 'REAL', 'geometry': None,
            'radius_m': None, 'reason': reason}


def _evidence_id(value):
    if not isinstance(value, str) or not _EVIDENCE.fullmatch(value):
        raise ValueError('Empreinte de preuve RF manquante')
    return value


def _label(record, field):
    value = record.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError(f'{field} : identifiant requis')
    return value


def _setting(record, field):
    return finite(record.get(field), field, *_SETTINGS[field])


def _points(calibration, key, *, directional):
    records = calibration.get(key)
    if not isinstance(records, list) or not 3 <= len(records) <= 500:
        raise ValueError(f'{key} : au moins trois positions référencées sont requises')
    points = []
    for row in records:
        if not isinstance(row, dict):
            raise ValueError(f'{key} : mesure instrumentale requise')
        points.append((
            finite(row.get('distance_m'), 'distance_m', .1, 50_000),
            finite(row.get('rssi_dbm'), 'rssi_dbm', -160, 30),
            _evidence_id(row.get('evidence_sha256')),
            finite(row.get('bearing_offset_deg'), 'bearing_offset_deg', -180, 180) if directional else 0,
        ))
    if len({point[0] for point in points}) < 3:
        raise ValueError(f'{key} : trois distances distinctes sont requises')
    return points


def _model(calibration, beamwidth):
    training = _points(calibration, 'fit', directional=beamwidth is not None)
    holdout = _points(calibration, 'holdout', directional=beamwidth is not None)
    points = [*training, *holdout]
    if len({row[2] for row in points}) != len(points):
        raise ValueError('Validation indépendante requise : empreintes répétées')
    low = max(min(p[0] for p in training), min(p[0] for p in holdout))
    high = min(max(p[0] for p in training), max(p[0] for p in holdout))
    if high <= low:
        raise ValueError('Les distances de validation doivent recouvrir les distances d’ajustement')
    if beamwidth is not None:
        half = beamwidth / 2
        if (any(abs(p[3]) > min(5, half * .25) for p in training)
                or any(abs(p[3]) > half for p in holdout)
                or not any(p[3] <= -.75 * half for p in holdout)
                or not any(p[3] >= .75 * half for p in holdout)):
            raise ValueError('Mesurer l’axe et valider indépendamment les deux bords du faisceau')
    x_mean = mean(math.log10(p[0]) for p in training)
    y_mean = mean(p[1] for p in training)
    slope = (sum((math.log10(p[0])-x_mean)*(p[1]-y_mean) for p in training)
             / sum((math.log10(p[0])-x_mean)**2 for p in training))
    if slope >= -5:
        raise ValueError('La décroissance mesurée est insuffisante pour estimer une portée')
    intercept = y_mean - slope*x_mean
    errors = [abs(p[1] - (intercept + slope*math.log10(p[0]))) for p in holdout]
    return intercept, slope, low, high, errors


def _coverage_polygon(lat_deg, lon_deg, radius, bearing, beamwidth):
    """Geodesic sector in local OSM use, with polar/dateline cases refused."""
    lat, lon, arc = math.radians(lat_deg), math.radians(lon_deg), radius / 6_371_008.8
    start = bearing-beamwidth/2 if bearing is not None else 0
    span = beamwidth if bearing is not None else 360
    ring = [[lon_deg, lat_deg]] if bearing is not None else []
    for index in range(73):
        direction = math.radians(start + span*index/72)
        target_lat = math.asin(math.sin(lat)*math.cos(arc) + math.cos(lat)*math.sin(arc)*math.cos(direction))
        target_lon = lon + math.atan2(math.sin(direction)*math.sin(arc)*math.cos(lat),
                                     math.cos(arc)-math.sin(lat)*math.sin(target_lat))
        lng = math.degrees(target_lon)
        if not -180 <= lng <= 180:
            raise ValueError('Couverture à cheval sur l’antiméridien')
        ring.append([lng, math.degrees(target_lat)])
    ring.append(ring[0])
    return {'type': 'Polygon', 'coordinates': [ring]}


def evaluate_coverage(calibration, setup, observation):
    """Evaluate validated calibration metadata, never infer it from spectrum or S11.

    The caller must verify the physical artifact provenance of calibration records
    before accepting them. Fit and holdout are conducted with the same receiver,
    antenna/cable, frequency, gain, filter and reference transmitter in this terrain.
    """
    if not isinstance(calibration, dict):
        return _unknown('Portée inconnue · aucun étalonnage RF compatible')
    if not isinstance(setup, dict) or setup.get('status') != 'OPERATOR_CONFIRMED':
        return _unknown('Portée inconnue · branchement à confirmer')
    if not isinstance(observation, dict) or observation.get('mode') != 'REAL' or observation.get('band_eligible') is not True:
        return _unknown('Portée inconnue · fenêtre RF réelle exploitable requise')
    if calibration.get('mode') != 'REAL' or calibration.get('kind') != 'REFERENCE_BEACON_RANGE':
        return _unknown('Portée inconnue · une calibration RF réelle sur balise est nécessaire')
    try:
        confirmation = setup['confirmation']
        receiver = setup['receiver']
        if any(calibration.get(key) != value or not value for key, value in {
            'receiver_id': receiver['receiver_id'], 'rx_port': receiver['rx_port'],
            'antenna_id': setup['antenna_id'], 'cable_id': confirmation.get('cable_id'),
            'terrain_id': observation.get('terrain_id'),
        }.items()) or any(observation.get(key) != value for key, value in {
            'receiver_id': receiver['receiver_id'], 'antenna_port': receiver['rx_port'],
            'connection_id': receiver['connection_id'],
            'antenna_confirmed_utc': confirmation['confirmed_utc'],
        }.items()):
            raise ValueError('Configuration antenne, câble, récepteur ou terrain différente')
        ident = _label(calibration, 'id')
        for field in _SETTINGS:
            if not math.isclose(_setting(calibration, field), _setting(observation, field), rel_tol=1e-9, abs_tol=.05):
                raise ValueError(f'Lecture UHD différente : {field}')
        cable_loss = finite(calibration.get('cable_loss_db'), 'cable_loss_db', 0, 80)
        if confirmation.get('cable_loss_db') != cable_loss:
            raise ValueError('Pertes du câble non confirmées ou différentes')
        beamwidth, orientation = None, None
        shape = calibration.get('directivity')
        _evidence_id(calibration.get('pattern_evidence_sha256'))
        if shape == 'DIRECTIONAL':
            _evidence_id(calibration.get('beamwidth_evidence_sha256'))
            beamwidth = finite(calibration.get('beamwidth_deg'), 'beamwidth_deg', 1, 179)
            if confirmation.get('bearing_reference') != 'TRUE_NORTH':
                raise ValueError('Azimut par rapport au nord vrai requis')
            orientation = finite(confirmation.get('bearing_deg'), 'bearing_deg', 0, 360)
        elif shape != 'OMNIDIRECTIONAL':
            raise ValueError('Directivité instrumentale inconnue')
        sensitivity = finite(calibration.get('sensitivity_dbm'), 'sensitivity_dbm', -160, -10)
        antenna_gain = finite(calibration.get('antenna_gain_dbi'), 'antenna_gain_dbi', -40, 60)
        _evidence_id(calibration.get('sensitivity_evidence_sha256'))
        _evidence_id(calibration.get('antenna_gain_evidence_sha256'))
        reference = _label(calibration, 'reference_source_id')
        eirp = finite(calibration.get('reference_eirp_dbm'), 'reference_eirp_dbm', -100, 50)
        instrument_error = finite(calibration.get('instrument_uncertainty_db'), 'instrument_uncertainty_db', .01, 30)
        intercept, slope, low, high, errors = _model(calibration, beamwidth)
        margin = max(errors) + instrument_error
        crossings = [10 ** ((threshold-intercept)/slope)
                     for threshold in (sensitivity+margin, sensitivity, sensitivity-margin)]
        if not low <= crossings[0] <= crossings[1] <= crossings[2] <= high:
            raise ValueError('Seuil ou incertitude hors des distances expérimentales communes')
        pose = observation.get('receiver')
        if not isinstance(pose, dict):
            raise ValueError('Position du récepteur non géoréférencée')
        lat = finite(pose.get('latitude_deg'), 'latitude_deg', -89, 89)
        lon = finite(pose.get('longitude_deg'), 'longitude_deg', -180, 180)
        accuracy = finite(pose.get('accuracy_m'), 'accuracy_m', .01, 50_000)
        if accuracy > crossings[0]:
            raise ValueError('Incertitude de position supérieure à la portée basse')
        geometry = _coverage_polygon(lat, lon, crossings[1], orientation, beamwidth)
    except (ValueError, KeyError, TypeError) as error:
        return _unknown(f'Portée inconnue · {error}')
    return {'status': 'CALIBRATED_CONDITIONAL', 'mode': 'REAL',
            'basis': 'EMPIRICAL_LOG_DISTANCE_REFERENCE_BEACON_SAME_SETUP',
            'radius_m': crossings[1], 'beamwidth_deg': beamwidth, 'orientation_deg': orientation,
            'orientation_provenance': confirmation.get('provenance') if orientation is not None else None,
            'calibration_id': ident, 'geometry': geometry, 'receiver': pose,
            'uncertainty': {'radius_interval_m': [crossings[0], crossings[2]],
                            'receiver_accuracy_m': accuracy, 'holdout_count': len(errors),
                            'holdout_mae_db': mean(errors), 'holdout_max_abs_error_db': max(errors),
                            'instrument_uncertainty_db': instrument_error,
                            'observed_margin_db': margin, 'statistical_confidence_interval': False},
            'assumptions': {'terrain_id': observation['terrain_id'], 'reference_source_id': reference,
                            'reference_eirp_dbm': eirp, 'antenna_gain_dbi': antenna_gain,
                            'cable_loss_db': cable_loss, 'usable_sensitivity_dbm': sensitivity,
                            'frequency_hz': float(observation['frequency_hz']), 'measured_span_m': [low, high]},
            'reason': 'Modèle conditionnel sur balise et terrain étalonnés. La forme ne décrit pas une zone effectivement observée.'}


def _verified_evidence(calibration, directory):
    """Verify local, operator-curated physical evidence manifest bytes."""
    confidence_fields = ['sensitivity_evidence_sha256', 'antenna_gain_evidence_sha256', 'pattern_evidence_sha256']
    if calibration.get('directivity') == 'DIRECTIONAL':
        confidence_fields.append('beamwidth_evidence_sha256')
    expected = {_evidence_id(calibration.get(field)): (field, None) for field in confidence_fields}
    for role in ('fit', 'holdout'):
        for row in calibration[role]:
            expected[_evidence_id(row.get('evidence_sha256'))] = (role, row)
    if len(expected) != len(confidence_fields) + len(calibration['fit']) + len(calibration['holdout']):
        return False
    for identity, (role, row) in expected.items():
        path = directory / 'evidence' / (identity + '.json')
        if not path.is_file() or path.stat().st_size > 256_000:
            return False
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != identity:
            return False
        evidence = json.loads(data)
        if (not isinstance(evidence, dict) or evidence.get('mode') != 'REAL'
                or evidence.get('calibration_id') != calibration.get('id')
                or evidence.get('role') != role or not evidence.get('measured_utc')
                or not evidence.get('instrument') or not evidence.get('raw_artifact_reference')):
            return False
        if row and any(evidence.get(field) != row.get(field) for field in
                       ('distance_m', 'rssi_dbm', 'bearing_offset_deg')):
            return False
    return True


def coverage_for_observation(root, setup, observation):
    """Select one compatible calibration from the local inventory, if verified."""
    if not isinstance(observation, dict) or not observation.get('terrain_id'):
        return _unknown('Portée inconnue · aucun terrain de calibration déclaré')
    base = Path(root) / 'data/antenna_rf_calibrations'
    candidates = []
    reason = 'Portée inconnue · aucun étalonnage vérifiable pour cette configuration'
    for path in sorted(base.glob('*/calibration.json'))[:50]:
        try:
            if path.stat().st_size > 256_000:
                continue
            calibration = json.loads(path.read_bytes())
            output = evaluate_coverage(calibration, setup, observation)
            if output['status'] != 'CALIBRATED_CONDITIONAL':
                reason = output['reason']
                continue
            if not _verified_evidence(calibration, path.parent):
                reason = 'Portée inconnue · preuves RF de calibration absentes ou altérées'
                continue
            candidates.append(output)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        return _unknown('Portée inconnue · plusieurs calibrations compatibles exigent une sélection')
    return _unknown(reason)
