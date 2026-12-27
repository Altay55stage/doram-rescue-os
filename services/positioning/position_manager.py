"""Receiver positioning from real OS/GNSS fixes, never from public-IP guesses."""
import copy
import math
import platform
import threading
import time


def default_provider(stop_event):
    if platform.system() == 'Darwin':
        from mac_location import get_location
        return get_location(timeout_s=10, stop_event=stop_event)
    if platform.system() == 'Linux':
        from linux_position import get_location
        return get_location(timeout_s=3, stop_event=stop_event)
    return {'status': 'UNAVAILABLE', 'source': 'UNSUPPORTED_PLATFORM', 'mode': 'REAL'}


def finite(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


class PositionManager:
    def __init__(self, on_pose, frame_id, provider=None, clock=time.time, on_fix=None):
        self.on_pose, self.frame_id = on_pose, frame_id
        self.on_fix = on_fix
        self.last_fix_timestamp = None
        self.provider, self.clock = provider or default_provider, clock
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self.thread = None
        self.origin = None
        self.last_timestamp = None
        self.state = {'mode': 'REAL', 'status': 'STARTING', 'source': None,
                      'fix': None, 'pose_delivered': False,
                      'receiver_position_only': True, 'human_position': None}

    def accept(self, result):
        with self.lock:
            state = {'mode': 'REAL', 'status': str(result.get('status', 'ERROR')),
                     'source': result.get('source'), 'fix': None, 'pose_delivered': False,
                     'receiver_position_only': True, 'human_position': None,
                     'reason': str(result.get('reason') or result.get('message') or result.get('note') or result.get('detail') or '')[:1000]}
            if result.get('status') != 'FIX':
                self.state = state
                return self.snapshot()
            if result.get('mode') != 'REAL' or not all(finite(result.get(k), low, high) for k, low, high in
                    (('latitude_deg', -90, 90), ('longitude_deg', -180, 180), ('timestamp_s', 0, 4e9))):
                state.update(status='INVALID_FIX', reason='Finite real coordinates and acquisition time required')
                self.state = state
                return self.snapshot()
            age = self.clock()-result['timestamp_s']
            if not -2 <= age <= 5:
                state.update(status='STALE_OR_UNSYNCHRONIZED', reason='Fix older than 5 s or more than 2 s in the future')
                self.state = state
                return self.snapshot()
            accuracy = result.get('horizontal_accuracy_m')
            if accuracy is not None and not finite(accuracy, 0, 1e6):
                state.update(status='INVALID_ACCURACY')
                self.state = state
                return self.snapshot()
            altitude = result.get('altitude_m')
            if altitude is not None and not finite(altitude, -10000, 100000):
                state.update(status='INVALID_ALTITUDE')
                self.state = state
                return self.snapshot()
            fix = {k: result.get(k) for k in ('latitude_deg', 'longitude_deg', 'timestamp_s', 'horizontal_accuracy_m', 'altitude_m')}
            fix['accuracy_semantics'] = result.get('accuracy_semantics', 'SYSTEM_ESTIMATE_NOT_CALIBRATED_ONE_SIGMA')
            state['fix'] = fix
            if (accuracy is not None and accuracy <= 1000 and abs(result['latitude_deg']) <= 89.9
                    and (self.last_fix_timestamp is None or result['timestamp_s'] > self.last_fix_timestamp)):
                if self.on_fix is not None:
                    try:
                        self.on_fix({**fix, 'mode': 'REAL', 'source': result.get('source'), 'status': 'FIX'})
                    except (ValueError, OSError) as error:
                        state.update(status='FIX_REJECTED', reason=str(error)[:1000])
                        self.state = state
                        return self.snapshot()
                self.last_fix_timestamp = result['timestamp_s']
                state['receiver_fix_delivered'] = self.on_fix is not None
            if accuracy is None or accuracy > 1000:
                state.update(status='CONTEXT_ONLY', reason='Accuracy unknown or over 1000 m; no mission pose generated')
            elif self.last_timestamp is not None and result['timestamp_s'] <= self.last_timestamp:
                state.update(status='CACHED_FIX', reason='No new acquisition timestamp; no repeated pose generated')
            elif self.on_pose is None:
                self.last_timestamp = result['timestamp_s']
            else:
                lat, lon = result['latitude_deg'], result['longitude_deg']
                if abs(lat) > 89.9:
                    state.update(status='CONTEXT_ONLY', reason='Polar projection unsupported')
                else:
                    if self.origin is None:
                        self.origin = dict(latitude_deg=lat, longitude_deg=lon, altitude_m=altitude)
                    lat0 = math.radians(self.origin['latitude_deg'])
                    e2, a = 6.69437999014e-3, 6378137.
                    divisor = 1-e2*math.sin(lat0)**2
                    meridian = a*(1-e2)/divisor**1.5
                    prime = a/math.sqrt(divisor)
                    x = math.radians((lon-self.origin['longitude_deg']+180)%360-180)*prime*math.cos(lat0)
                    y = math.radians(lat-self.origin['latitude_deg'])*meridian
                    if math.hypot(x, y) > 20000:
                        state.update(status='CONTEXT_ONLY', reason='Over 20 km from local origin; projection requires a new mission')
                    else:
                        z = altitude-self.origin['altitude_m'] if altitude is not None and self.origin['altitude_m'] is not None else None
                        pose = {'mode': 'REAL', 'timestamp_s': result['timestamp_s'], 'x_m': x, 'y_m': y, 'z_m': z,
                                'frame_id': self.frame_id, 'source': str(result.get('source', 'POSITION_PROVIDER'))[:80],
                                'provenance': 'MEASURED_TELEMETRY', 'position_sigma_m': accuracy,
                                'uncertainty_kind': 'SYSTEM_HORIZONTAL_ACCURACY',
                                'uncertainty_note': 'Reported horizontal accuracy is a system estimate, not verified one-sigma error'}
                        try:
                            self.on_pose(pose)
                        except (ValueError, OSError) as error:
                            state.update(status='POSE_REJECTED', reason=str(error)[:1000])
                        else:
                            self.last_timestamp = result['timestamp_s']
                            state.update(pose_delivered=True, pose=pose)
            state['origin'] = copy.deepcopy(self.origin)
            self.state = state
            return self.snapshot()

    def snapshot(self):
        with self.lock:
            state = copy.deepcopy(self.state)
        if state.get('fix'):
            state['fix_age_s'] = self.clock()-state['fix']['timestamp_s']
            if state['fix_age_s'] > 5:
                state.update(status='STALE', pose_delivered=False)
        return state

    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return False
        self.stop_event.clear()
        def run():
            while not self.stop_event.is_set():
                try:
                    self.accept(self.provider(self.stop_event))
                except Exception as error:
                    self.accept({'status': 'ERROR', 'reason': str(error)[:1000]})
                self.stop_event.wait(2)
        self.thread = threading.Thread(target=run, name='doram-receiver-position', daemon=True)
        self.thread.start()
        return True

    def stop(self, wait=True):
        self.stop_event.set()
        if wait and self.thread is not None:
            self.thread.join(timeout=5)
