"""Local receiver measurement log for the simple view, not emitter localization."""
import copy
from datetime import datetime, timezone
import math
import statistics
import threading
import uuid


def now():
    return datetime.now(timezone.utc)


def number(value, lower, upper):
    if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError('Coordonnée ou mesure numérique hors limites')
    return float(value)


class FieldSession:
    """Only internal observer callbacks supply power. User supplies receiver poses."""
    def __init__(self):
        self.lock = threading.RLock()
        self.reset()

    def reset(self):
        with self.lock:
            self.id = uuid.uuid4().hex
            self.points = []
            self.origin = None
            self.settings = None
            self.pending = []
            self.seen = set()
            self.collection = {'status': 'IDLE', 'collected_captures': 0,
                               'target_captures': 3, 'last_error': None}
            return self.snapshot()

    def begin(self, value, timestamp=None):
        if not isinstance(value, dict) or set(value) != {'x_m', 'y_m'}:
            raise ValueError('Indiquer seulement la position de l’antenne : x_m et y_m')
        pose = {key: number(value[key], -10000, 10000) for key in ('x_m', 'y_m')}
        with self.lock:
            if self.collection['status'] == 'WAITING_FOR_CAPTURE':
                raise ValueError('Mesure déjà en cours ; rester immobile ou annuler')
            if len(self.points) >= 100:
                raise ValueError('100 positions atteintes ; exporter puis commencer une nouvelle session')
            self.pending = []
            self.collection = {'status': 'WAITING_FOR_CAPTURE', 'collected_captures': 0,
                               'target_captures': 3, 'last_error': None,
                               'pose': pose, 'requested_utc': (timestamp or now()).isoformat()}
            return self.snapshot(timestamp)

    def set_origin(self, value):
        if not isinstance(value, dict) or set(value) != {'latitude_deg', 'longitude_deg', 'accuracy_m'}:
            raise ValueError('Origine requise : latitude_deg, longitude_deg, accuracy_m')
        origin = {'latitude_deg': number(value['latitude_deg'], -89.9, 89.9),
                  'longitude_deg': number(value['longitude_deg'], -180, 180),
                  'accuracy_m': number(value['accuracy_m'], 0, 10000),
                  'provenance': 'OPERATOR_SUPPLIED_PLAN_ORIGIN',
                  'semantics': 'LOCAL_PLAN_ORIGIN_NOT_EMITTER_POSITION'}
        with self.lock:
            if self.points or self.collection['status'] == 'WAITING_FOR_CAPTURE':
                raise ValueError('Définir l’origine avant les mesures ; commencer une nouvelle session pour la changer')
            self.origin = origin
            return self.snapshot()

    def cancel(self):
        with self.lock:
            self.pending = []
            self.collection.update(status='IDLE', collected_captures=0, last_error=None)
            return self.snapshot()

    def fail(self, reason):
        with self.lock:
            if self.collection['status'] == 'WAITING_FOR_CAPTURE':
                self.pending = []
                self.collection.update(status='ERROR', last_error=str(reason)[:400])

    def collect(self, capture):
        with self.lock:
            if self.collection['status'] != 'WAITING_FOR_CAPTURE':
                return False
            requested = datetime.fromisoformat(self.collection['requested_utc'])
            captured = datetime.fromisoformat(capture['captured_utc'])
            identity = capture['capture_id']
            if captured.tzinfo is None or requested.tzinfo is None:
                raise ValueError('Date de capture avec fuseau requise')
            if captured < requested or identity in self.seen:
                return False
            if (now() - captured).total_seconds() > 90 or (captured - now()).total_seconds() > 5:
                raise ValueError('Capture trop ancienne ou datée dans le futur')
            settings = capture['settings']
            if capture['quality'].get('clipping_detected') is not False or settings.get('gain_mode') != 'manual':
                raise ValueError('Mesure refusée : saturation ou gain variable')
            level = number(capture['power_relative_db'], -500, 500)
            duration = number(capture['nominal_duration_s'], .0001, 60)
            if self.settings is not None and settings != self.settings:
                raise ValueError('Réglages modifiés ; commencer une nouvelle session pour comparer')
            if self.pending and settings != self.pending[0]['settings']:
                raise ValueError('Réglages modifiés pendant la mesure')
            self.seen.add(identity)
            self.pending.append({'capture_id': identity, 'captured_utc': captured.isoformat(),
                                 'power_relative_db': level, 'nominal_duration_s': duration,
                                 'settings': copy.deepcopy(settings)})
            self.collection['collected_captures'] = len(self.pending)
            if len(self.pending) < 3:
                return False
            median = statistics.median(p['power_relative_db'] for p in self.pending)
            scatter = statistics.median(abs(p['power_relative_db'] - median) for p in self.pending)
            point = {**self.collection['pose'], 'id': len(self.points) + 1,
                     'captured_utc': self.pending[-1]['captured_utc'],
                     'power_relative_db': median, 'scatter_db': scatter,
                     'variation_db': median - self.points[-1]['power_relative_db'] if self.points else None,
                     'nominal_duration_s': sum(p['nominal_duration_s'] for p in self.pending),
                     'captures': copy.deepcopy(self.pending),
                     'semantics': 'DECLARED_RECEIVER_POSITION_NOT_EMITTER'}
            self.settings = copy.deepcopy(settings)
            self.points.append(point)
            self.pending = []
            self.collection.update(status='IDLE', last_error=None)
            return True

    def snapshot(self, timestamp=None):
        with self.lock:
            if self.collection['status'] == 'WAITING_FOR_CAPTURE':
                age = ((timestamp or now()) - datetime.fromisoformat(self.collection['requested_utc'])).total_seconds()
                if age > 90:
                    self.fail('La mesure a expiré ; vérifier la réception puis recommencer ici')
            analysis = {'status': 'NO_POINTS', 'message': 'Mesurez ici, puis déplacez l’antenne pour comparer.',
                        'strongest_point_id': None, 'direction': None,
                        'emitter_zone': None, 'human_probability': None, 'distance_m': None}
            if self.points:
                analysis.update(status='RECEIVER_OBSERVATIONS', message='Point enregistré. Déplacez l’antenne, gardez son orientation, puis mesurez à nouveau.')
            distinct = {(p['x_m'], p['y_m']) for p in self.points}
            if len(distinct) >= 2:
                strongest = max(self.points, key=lambda p: p['power_relative_db'])
                weakest = min(self.points, key=lambda p: p['power_relative_db'])
                threshold = max(3, 2 * max(p['scatter_db'] for p in self.points))
                if strongest['power_relative_db'] - weakest['power_relative_db'] >= threshold:
                    analysis.update(status='LEVEL_DIFFERENCE', strongest_point_id=strongest['id'],
                                    message=f'Niveau radio le plus fort mesuré au point {strongest["id"]}. La position de l’émetteur reste indéterminée.')
                else:
                    analysis.update(status='NO_CLEAR_DIFFERENCE', message='Pas de différence nette entre les positions mesurées.')
            if self.collection['status'] == 'WAITING_FOR_CAPTURE':
                analysis.update(status='MEASURING', message='Mesure en cours : gardez l’antenne immobile.', strongest_point_id=None)
            elif self.collection['status'] == 'ERROR':
                analysis.update(status='ERROR', message=self.collection['last_error'], strongest_point_id=None)
            return {'id': self.id, 'mode': 'LOCAL_PLAN', 'points': copy.deepcopy(self.points),
                    'origin': copy.deepcopy(self.origin), 'settings': copy.deepcopy(self.settings),
                    'collection': copy.deepcopy(self.collection), 'analysis': analysis}
