"""Bind real system fixes to the radio receiver, with an explicit deployment role."""
import copy
import platform
import threading
from collections import deque

from position_manager import PositionManager, default_provider

MODES = {'LOCAL_SYSTEM', 'BROWSER_STATION', 'EXTERNAL_TELEMETRY', 'DECLARED_FIXED'}
ROLES = {'LOCAL_SENSOR', 'REMOTE_SENSOR'}


class ReceiverPositioning:
    def __init__(self, on_receiver, config=None, provider=None, clock=None):
        self.on_receiver = on_receiver
        self.lock = threading.RLock()
        self.provider = provider or default_provider
        self.config = {'source_mode': 'LOCAL_SYSTEM',
                       'receiver_role': 'LOCAL_SENSOR' if platform.system() == 'Darwin' else 'REMOTE_SENSOR'}
        self.track = deque(maxlen=100)
        self.generation = 0
        options = {'clock': clock} if clock is not None else {}
        self.manager = PositionManager(None, 'geographic-receiver', provider=self._provider,
                                       on_fix=self._on_fix, **options)
        if config is not None:
            self.configure(config)

    def configure(self, value):
        if not isinstance(value, dict):
            raise ValueError('Objet de configuration de position requis')
        mode, role = value.get('source_mode'), value.get('receiver_role')
        if mode not in MODES or role not in ROLES:
            raise ValueError('Source ou rôle de position inconnu')
        if mode == 'BROWSER_STATION' and role != 'LOCAL_SENSOR':
            raise ValueError('Le navigateur de la station ne positionne pas un capteur distant')
        with self.lock:
            changed = self.config != {'source_mode': mode, 'receiver_role': role}
            self.config = {'source_mode': mode, 'receiver_role': role}
            if changed:
                self.track.clear()
            self.generation += 1
            # Changing the source never promotes its earlier cached fix as new.
        if changed:
            # Do not hold the bridge lock while waiting for an in-flight accept.
            with self.manager.lock:
                self.manager.state = {'mode': 'REAL', 'status': 'WAITING_FOR_SOURCE', 'source': None,
                                      'fix': None, 'pose_delivered': False,
                                      'receiver_position_only': True, 'human_position': None}
        return self.snapshot()

    def _provider(self, stop_event):
        with self.lock:
            generation = self.generation
            selected = self.config['source_mode'] == 'LOCAL_SYSTEM'
            remote_mac = self.config['receiver_role'] == 'REMOTE_SENSOR' and platform.system() == 'Darwin'
        if not selected:
            return {'mode': 'REAL', 'status': 'SOURCE_NOT_SELECTED', 'source': None}
        if remote_mac:
            return {'mode': 'REAL', 'status': 'REMOTE_PROVIDER_REQUIRED', 'source': None,
                    'reason': 'La position système du Mac ne représente pas un capteur distant ; fournir la télémétrie du capteur.'}
        value = self.provider(stop_event)
        with self.lock:
            if generation != self.generation:
                return {'mode': 'REAL', 'status': 'SOURCE_CHANGED', 'source': None}
        return value

    def _on_fix(self, fix):
        with self.lock:
            if self.config['source_mode'] != 'LOCAL_SYSTEM' or (self.config['receiver_role'] == 'REMOTE_SENSOR' and platform.system() == 'Darwin'):
                return
            value = {'mode': 'REAL', 'provenance': 'MEASURED_TELEMETRY',
                     'latitude_deg': fix['latitude_deg'], 'longitude_deg': fix['longitude_deg'],
                     'accuracy_m': fix['horizontal_accuracy_m'], 'timestamp_s': fix['timestamp_s'],
                     'freshness_limit_s': 5, 'fixed_station': False,
                     'label': 'Position système du capteur (' + str(fix.get('source'))[:60] + ')'}
            value.update({key: fix[key] for key in ('altitude_m', 'heading_deg', 'speed_mps')
                          if fix.get(key) is not None})
            accepted = self.on_receiver(value)
            self.record_receiver(accepted, fix.get('source'))

    def record_receiver(self, position, source=None):
        if position.get('provenance') not in ('BROWSER_STATION_GEOLOCATION', 'MEASURED_TELEMETRY'):
            return
        point = {key: position.get(key) for key in
                 ('latitude_deg', 'longitude_deg', 'accuracy_m', 'timestamp_s', 'provenance', 'freshness_limit_s')}
        point.update({key: position[key] for key in ('altitude_m', 'heading_deg', 'speed_mps')
                      if key in position})
        point.update(mode='REAL', source=source or position.get('provenance'),
                     receiver_role=self.config['receiver_role'], semantics='MEASURED_RECEIVER_TRAIL_NOT_PLANNED_PATH')
        with self.lock:
            if not self.track or point['timestamp_s'] > self.track[-1]['timestamp_s']:
                self.track.append(point)

    def accepts_browser(self):
        with self.lock:
            return self.config['receiver_role'] == 'LOCAL_SENSOR' and self.config['source_mode'] in ('LOCAL_SYSTEM', 'BROWSER_STATION')

    def snapshot(self):
        with self.lock:
            config = dict(self.config)
            track = copy.deepcopy(list(self.track))
        state = self.manager.snapshot()
        if config['source_mode'] != 'LOCAL_SYSTEM':
            state.update(status={'BROWSER_STATION': 'WAITING_FOR_BROWSER',
                                 'EXTERNAL_TELEMETRY': 'WAITING_FOR_TELEMETRY',
                                 'DECLARED_FIXED': 'DECLARED_POSITION_SELECTED'}[config['source_mode']],
                         fix=None, pose_delivered=False, source=None)
        expected = {'BROWSER_STATION': 'BROWSER_STATION_GEOLOCATION', 'EXTERNAL_TELEMETRY': 'MEASURED_TELEMETRY'}.get(config['source_mode'])
        if expected and track and track[-1]['provenance'] == expected and track[-1]['receiver_role'] == config['receiver_role']:
            point = track[-1]
            age = self.manager.clock() - point['timestamp_s']
            state.update(status='FIX' if -5 <= age <= (point.get('freshness_limit_s') or 120) else 'STALE',
                         source=point['source'], fix_age_s=age,
                         fix={'latitude_deg': point['latitude_deg'], 'longitude_deg': point['longitude_deg'],
                              'horizontal_accuracy_m': point['accuracy_m'], 'timestamp_s': point['timestamp_s']})
        return {**state, **config, 'browser_position_allowed': self.accepts_browser(),
                'receiver_position_only': True, 'planned_path_is_position': False,
                'available_inputs': ['SYSTEM_LOCATION', 'GPSD', 'MODEMMANAGER_GNSS', 'EXPLICIT_MEASURED_TELEMETRY'],
                'connectivity_note': 'Internet Wi-Fi/4G is transport; a geographic fix still requires a location provider.',
                'receiver_track': track}

    def start(self):
        return self.manager.start()

    def stop(self, wait=True):
        self.manager.stop(wait=wait)
