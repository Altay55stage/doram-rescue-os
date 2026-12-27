"""Experimental local-plane guidance from fixed-configuration real RF samples.

No flight commands, automatic emitter identity, GNSS fix or human inference.
Positions/antenna headings here are operator declarations, not telemetry.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import math
import threading

import numpy as np


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


LIMITS = [
    'Positions et orientation déclarées dans un repère local ; aucun GPS déduit du signal.',
    'Conseil de prochain relevé expérimental ; aucune commande de vol.',
    'Réflexions, obstacles, orientation et puissance émise peuvent modifier le niveau.',
    'La même fréquence ne prouve pas la même source ; association contrôlée requise pour le guidage.',
    'Une source radio ne prouve pas une présence humaine.',
]


def analyze_points(points, session):
    out = {'status': 'INSUFFICIENT_DATA', 'reason': 'Trois captures distinctes par position sont nécessaires.',
           'suggestion': None, 'gradient_db_per_m': None, 'distance_m': None,
           'distance_interval_m': None, 'gps': None, 'position_groups': [],
           'limits': list(LIMITS), 'drone_commands_enabled': False,
           'source_association': 'OPERATOR_DECLARED_CONTROLLED_SOURCE' if session.get('controlled_source') else 'NOT_ESTABLISHED'}
    grouped = {}
    for point in points:
        grouped.setdefault((point['x_m'], point['y_m']), []).append(point)
    groups = []
    for (x, y), values in grouped.items():
        # A revisit uses its newest three captures, not an average of old visits.
        levels = np.array([v['power_db'] for v in values[-3:]])
        median = float(np.median(levels))
        scatter = max(1.5, 1.4826 * float(np.median(np.abs(levels-median))))
        groups.append({'x_m': x, 'y_m': y, 'captures': len(values), 'power_db': median,
                       'scatter_db': scatter, 'ready': len(values) >= 3,
                       'last_captured_utc': values[-1]['captured_utc'],
                       'known_distance_m': values[-1].get('known_distance_m')})
    groups.sort(key=lambda g: g['last_captured_utc'])
    out['position_groups'] = groups
    ready = [g for g in groups if g['ready']]
    if not session.get('controlled_source'):
        out.update(status='SOURCE_UNCONFIRMED', reason='Relevés disponibles ; identifier une source de test avant de proposer un déplacement.')
        return out
    if not groups or not groups[-1]['ready']:
        return out
    out['anchor_position'] = {'x_m': groups[-1]['x_m'], 'y_m': groups[-1]['y_m']}
    # Calibration uses known separations in the same fixed setup, not dBi labels.
    calibrated = [g for g in ready if finite(g.get('known_distance_m')) and g['known_distance_m'] > 0]
    if len(calibrated) >= 3:
        distances = np.array([g['known_distance_m'] for g in calibrated])
        if len(set(distances)) >= 3 and distances.max() / distances.min() >= 2:
            design = np.column_stack([np.ones(len(calibrated)), np.log10(distances)])
            levels = np.array([g['power_db'] for g in calibrated])
            coefficients = np.linalg.lstsq(design, levels, rcond=None)[0]
            intercept, slope = coefficients
            sigma = max(1.5, float(np.std(levels-design@coefficients)))
            if -60 <= slope <= -2 and ready:
                level = ready[-1]['power_db']
                log_distance = (level-intercept)/slope
                # Conditional log-distance interval; includes fitted coefficient variance.
                inverse = np.linalg.inv(design.T@design)
                leverage = float(np.array([1., log_distance])@inverse@np.array([1., log_distance]))
                uncertainty = math.hypot(sigma*math.sqrt(1+leverage), ready[-1]['scatter_db'])/abs(slope)
                if abs(log_distance) < 6 and uncertainty < 3:
                    out['distance_m'] = float(10**log_distance)
                    out['distance_interval_m'] = [float(10**(log_distance-1.96*uncertainty)), float(10**(log_distance+1.96*uncertainty))]
                    out['calibration'] = {'path_loss_exponent': float(-slope/10),
                                          'power_at_1m_db': float(intercept), 'residual_sigma_db': sigma,
                                          'positions': len(calibrated), 'status': 'CONDITIONAL_MODEL_NOT_FIELD_VALIDATED'}
                    out['limits'].append('Intervalle de distance conditionnel au modèle étalonné ; aucune précision terrain garantie.')
    if len(ready) < 2:
        return out
    last = ready[-1]
    if len(ready) >= 3:
        xy = np.array([[g['x_m'], g['y_m']] for g in ready])
        origin = xy.mean(axis=0)
        design = np.column_stack([np.ones(len(ready)), xy-origin])
        scales = np.array([g['scatter_db'] for g in ready])
        weighted = design / scales[:, None]
        if np.linalg.matrix_rank(weighted) == 3 and np.linalg.cond(weighted) < 100:
            levels = np.array([g['power_db'] for g in ready])
            coefficients = np.linalg.lstsq(weighted, levels/scales, rcond=None)[0]
            residual = (levels-design@coefficients)/scales
            reduced = float(np.sum(residual**2)/max(1, len(ready)-3))
            covariance = np.linalg.inv(weighted.T@weighted)*max(1., reduced)
            gradient = coefficients[1:]
            significance = float(np.linalg.norm(gradient)/max(1e-9, math.sqrt(float(np.trace(covariance[1:, 1:])))))
            out['gradient_db_per_m'] = gradient.tolist()
            out['gradient_signal_to_uncertainty'] = significance
            if significance > 2 and reduced <= 9:
                direction = gradient / np.linalg.norm(gradient)
                out.update(status='EXPERIMENTAL_GUIDANCE', reason='Gradient spatial mesurable sous les hypothèses du test.',
                           suggestion={'label': 'Tester un relevé de 1 m dans le sens du gradient reçu.',
                                       'x_m': float(last['x_m']+direction[0]), 'y_m': float(last['y_m']+direction[1])})
                return out
            out.update(status='UNCERTAIN', reason='Gradient trop incertain ou incompatible avec les variations mesurées ; répéter les relevés.')
            return out
    previous = ready[-2]
    delta = np.array([last['x_m']-previous['x_m'], last['y_m']-previous['y_m']])
    length = float(np.linalg.norm(delta))
    if length < .5:
        out.update(status='INSUFFICIENT_BASELINE', reason='Espacer les positions d’au moins 0,5 m.')
        return out
    change = last['power_db']-previous['power_db']
    threshold = max(3., 2*math.hypot(last['scatter_db'], previous['scatter_db']))
    if abs(change) < threshold:
        out.update(status='UNCERTAIN', reason='Variation inférieure au seuil de stabilité ; répéter avant de changer de direction.')
    elif change > 0:
        step = delta/length
        out.update(status='EXPERIMENTAL_GUIDANCE', reason=f'Niveau médian en hausse de {change:.1f} dB.',
                   suggestion={'label': 'Poursuivre un essai de 1 m dans la même direction.',
                               'x_m': float(last['x_m']+step[0]), 'y_m': float(last['y_m']+step[1])})
    else:
        out.update(status='EXPERIMENTAL_GUIDANCE', reason=f'Niveau médian en baisse de {abs(change):.1f} dB.',
                   suggestion={'label': 'Revenir au meilleur des deux points, puis tester un axe perpendiculaire.',
                               'x_m': previous['x_m'], 'y_m': previous['y_m']})
    return out


def band_level(values, latest, session):
    """Integrate a fixed band in actual IQ, never a peak-normalized UI spectrum."""
    settings = latest['settings']
    rate, center, bandwidth = (settings[k] for k in ('sample_rate_sps', 'frequency_hz', 'rf_bandwidth_hz'))
    target, width = session['frequency_hz'], session['bandwidth_hz']
    edge = min(rate*.44, bandwidth*.45)
    if abs(target-center)+width/2 >= edge or abs(target-center)-width/2 <= 2*rate/2048:
        raise ValueError('Bande demandée tronquée ou proche du DC ; choisir une bande entièrement observable.')
    stable = np.asarray(values)[32768:]
    if stable.ndim != 1 or stable.size < 32768 or not np.iscomplexobj(stable) or not np.isfinite(stable).all():
        raise ValueError('I/Q réels exploitables requis')
    n = 2048
    frames = stable[:stable.size//n*n].reshape(-1, n)
    window = np.hanning(n)
    power = np.mean(np.abs(np.fft.fftshift(np.fft.fft(frames*window, axis=1), axes=1))**2, axis=0)/(n*np.sum(window**2))
    frequencies = center+np.fft.fftshift(np.fft.fftfreq(n, 1/rate))
    selected = abs(frequencies-target) <= width/2
    reference = (abs(frequencies-center) < edge) & (abs(frequencies-center) > 2*rate/n) & ~selected
    if selected.sum() < 2 or reference.sum() < 20:
        raise ValueError('Bande ou plancher de bruit insuffisamment résolus')
    measured = float(power[selected].sum())
    noise = float(np.percentile(power[reference], 20)*selected.sum())
    if measured <= 0 or noise <= 0:
        raise ValueError('Puissance ou bruit non mesurable')
    return 10*math.log10(measured), 10*math.log10(noise)


class RadioGuidance:
    def __init__(self):
        self.lock = threading.RLock()
        self.session = None
        self.points = []
        self.collection = {'status': 'IDLE', 'collected_captures': 0, 'target_captures': 3, 'last_error': None}

    def configure(self, config):
        allowed = {'frequency_hz', 'bandwidth_hz', 'antenna_label', 'source_label', 'controlled_source'}
        if set(config)-allowed:
            raise ValueError('Champ de configuration inconnu')
        for key, low, high in [('frequency_hz', 2.4e9, 2.484e9), ('bandwidth_hz', 30000, 20e6)]:
            if not finite(config.get(key)) or not low <= config[key] <= high:
                raise ValueError(key+': valeur hors limites')
        for key in ('antenna_label', 'source_label'):
            if not isinstance(config.get(key), str) or not 1 <= len(config[key].strip()) <= 120:
                raise ValueError(key+': libellé requis (120 caractères maximum)')
        if not isinstance(config.get('controlled_source'), bool):
            raise ValueError('controlled_source doit être explicite')
        with self.lock:
            self.session = copy.deepcopy(config)
            self.points = []
            self.collection = {'status': 'IDLE', 'collected_captures': 0, 'target_captures': 3, 'last_error': None}
            return self.snapshot()

    def snapshot(self, now=None):
        with self.lock:
            analysis = analyze_points(self.points, self.session or {})
            if self.points:
                age = ((now or datetime.now(timezone.utc))-datetime.fromisoformat(self.points[-1]['captured_utc'])).total_seconds()
                analysis['age_s'] = max(0, age)
                if age > 60 or self.collection['status'] in ('WAITING_FOR_CAPTURE', 'ERROR', 'CANCELLED'):
                    analysis.update(status='STALE' if age > 60 else 'AWAITING_NEW_POINT',
                                    reason='Attendre trois nouvelles captures à la position déclarée.' if age <= 60 else 'Dernier point trop ancien pour proposer un déplacement.',
                                    suggestion=None, distance_m=None, distance_interval_m=None)
            return {'session': copy.deepcopy(self.session), 'points': copy.deepcopy(self.points),
                    'collection': copy.deepcopy(self.collection), 'analysis': analysis}

    @staticmethod
    def validate_pose(pose):
        if set(pose)-{'x_m', 'y_m', 'heading_deg', 'known_distance_m'}:
            raise ValueError('Position déclarée uniquement ; puissance cliente refusée')
        for key, limit in [('x_m', 10000), ('y_m', 10000), ('heading_deg', 360)]:
            if not finite(pose.get(key)) or abs(pose[key]) > limit:
                raise ValueError(key+': valeur locale finie requise')
        if not 0 <= pose['heading_deg'] < 360:
            raise ValueError('Orientation dans [0,360)')
        distance = pose.get('known_distance_m')
        if distance is not None and (not finite(distance) or not .1 <= distance <= 10000):
            raise ValueError('Distance témoin entre 0,1 et 10000 m')

    def begin_collection(self, pose, now=None):
        with self.lock:
            if not self.session:
                raise ValueError('Configurer l’expérience avant un relevé')
            self.validate_pose(pose)
            if self.collection['status'] == 'WAITING_FOR_CAPTURE':
                raise ValueError('Mesure déjà en cours ; attendre ou annuler avant de déplacer le récepteur')
            self.collection = {'status': 'WAITING_FOR_CAPTURE', 'pose': copy.deepcopy(pose),
                               'requested_utc': (now or datetime.now(timezone.utc)).isoformat(),
                               'collected_captures': 0, 'target_captures': 3, 'last_error': None}
            return self.snapshot(now)

    def cancel(self):
        with self.lock:
            self.collection['status'] = 'CANCELLED'
            return self.snapshot()

    def collect(self, latest, values):
        with self.lock:
            if self.collection['status'] != 'WAITING_FOR_CAPTURE':
                return False
            captured = datetime.fromisoformat(latest['captured_utc'])
            requested = datetime.fromisoformat(self.collection['requested_utc'])
            if captured < requested:
                return False
            if (datetime.now(timezone.utc)-requested).total_seconds() > 90:
                self.fail('Délai de mesure dépassé ; garder la position puis relancer.')
                return False
            try:
                self.add(latest, values, self.collection['pose'])
            except ValueError as error:
                self.fail(str(error))
                return False
            self.collection['collected_captures'] += 1
            if self.collection['collected_captures'] >= 3:
                self.collection['status'] = 'COMPLETE'
            return True

    def fail(self, reason):
        with self.lock:
            if self.points or self.collection['status'] == 'WAITING_FOR_CAPTURE':
                self.collection.update(status='ERROR', last_error=str(reason)[:500])

    def add(self, latest, values, pose, now=None):
        with self.lock:
            if not self.session:
                raise ValueError('Configurer l’expérience avant un relevé')
            self.validate_pose(pose)
            if len(self.points) >= 300:
                raise ValueError('Expérience limitée à 300 relevés ; démarrer une nouvelle session')
            distance = pose.get('known_distance_m')
            stamp = datetime.fromisoformat(latest['captured_utc'])
            if stamp.tzinfo is None:
                raise ValueError('Horodatage UTC requis')
            age = ((now or datetime.now(timezone.utc))-stamp).total_seconds()
            if not -2 <= age <= 30:
                raise ValueError('Capture trop ancienne ; attendre un nouveau relevé')
            if latest.get('quality', {}).get('clipping_detected') is not False:
                raise ValueError('Qualité non validée ou saturation')
            settings = latest['settings']
            if settings.get('gain_mode') != 'manual':
                raise ValueError('Gain manuel requis pour comparer les positions')
            if any(not finite(settings.get(k)) for k in ('gain_db', 'sample_rate_sps', 'frequency_hz', 'rf_bandwidth_hz')):
                raise ValueError('Réglages matériels incomplets')
            ident = latest.get('capture_id')
            if not ident or any(p['capture_id'] == ident for p in self.points):
                raise ValueError('Capture déjà utilisée ou sans identifiant ; attendre la suivante')
            if values.size != latest.get('sample_count'):
                raise ValueError('Nombre d’échantillons incohérent')
            if self.points:
                first = self.points[0]
                if first['settings'] != settings:
                    raise ValueError('Réglages modifiés ; recommencer une expérience')
                angle = abs((pose['heading_deg']-first['heading_deg']+180)%360-180)
                if angle > 10:
                    raise ValueError('Orientation modifiée ; conserver le même axe pendant les déplacements')
                if stamp <= datetime.fromisoformat(self.points[-1]['captured_utc']):
                    raise ValueError('Horodatage non croissant')
                for previous in self.points:
                    if previous['x_m'] == pose['x_m'] and previous['y_m'] == pose['y_m'] and previous.get('known_distance_m') != distance:
                        raise ValueError('Distance témoin incohérente pour une même position')
            power, noise = band_level(values, latest, self.session)
            if power-noise < 6:
                raise ValueError('Émission sous la marge de 6 dB au bruit ; aucun conseil de déplacement')
            point = {**pose, 'known_distance_m': distance, 'capture_id': ident,
                     'iq_sha256': latest.get('iq_sha256'),
                     'captured_utc': latest['captured_utc'], 'settings': copy.deepcopy(settings),
                     'power_db': power, 'noise_db': noise, 'mode': 'REAL',
                     'position_source': 'OPERATOR_DECLARED', 'frame': 'LOCAL_OPERATOR_SUPPLIED',
                     'antenna_label': self.session['antenna_label']}
            self.points.append(point)
            return self.snapshot()
