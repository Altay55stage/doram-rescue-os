"""Bounded field evidence: receiver positions are never emitter positions.

Spatial convergence requires independently calibrated bearings associated with a
source by an explicitly declared method. Energy/frequency coincidence alone is
not such an association and never establishes human presence.
"""
from __future__ import annotations
from collections import deque
import copy
from datetime import datetime
import math
import threading
import numpy as np
from localization_engine import triangulate


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(name + ': finite number outside supported bounds')
    return float(value)


def label(value, name, limit=80):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or any(ord(c) < 32 for c in value):
        raise ValueError(name + ': nonempty bounded label required')
    return value.strip()


def epoch(value):
    if not isinstance(value, str):
        raise ValueError('UTC acquisition timestamp required')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('timezone required')
    return number(parsed.timestamp(), 'acquisition time', 0, 4e9)


class MissionEvidence:
    def __init__(self, max_pose_age_s=1.):
        self.max_pose_age_s = number(max_pose_age_s, 'max_pose_age_s', .01, 1.)
        self._lock = threading.RLock()
        self._poses = deque(maxlen=500)
        self._observations = deque(maxlen=200)
        self._seen = deque(maxlen=500)
        self._zones = {}
        self._frame = None

    def ingest_pose(self, pose):
        if not isinstance(pose, dict):
            raise ValueError('pose object required')
        if pose.get('mode', 'REAL') != 'REAL':
            raise ValueError('simulated poses cannot enter a field mission')
        frame = label(pose.get('frame_id'), 'frame_id')
        provenance = pose.get('provenance')
        if provenance not in ('MEASURED_TELEMETRY', 'OPERATOR_DECLARED'):
            raise ValueError('explicit real pose provenance required')
        clean = {key: number(pose.get(key), key, 0 if key == 'timestamp_s' else -1e7, 4e9 if key == 'timestamp_s' else 1e7)
                 for key in ('timestamp_s', 'x_m', 'y_m')}
        clean.update(z_m=number(pose.get('z_m', 0), 'z_m', -1e5, 1e5), frame_id=frame,
                     source=label(pose.get('source'), 'source'), provenance=provenance,
                     position_sigma_m=number(pose.get('position_sigma_m'), 'position_sigma_m', 0, 1000), mode='REAL')
        with self._lock:
            if self._frame is not None and frame != self._frame:
                raise ValueError('coordinate frame cannot change within this mission')
            if self._poses and clean['timestamp_s'] <= self._poses[-1]['timestamp_s']:
                raise ValueError('pose timestamps must strictly increase')
            self._frame = frame
            self._poses.append(clean)
        return copy.deepcopy(clean)

    def observe_monitor(self, snapshot):
        if not isinstance(snapshot, dict) or snapshot.get('mode') != 'REAL':
            raise ValueError('REAL monitor snapshot required')
        channels = snapshot.get('channels', [])
        if not isinstance(channels, list):
            raise ValueError('channels list required')
        added = 0
        with self._lock:
            for channel in channels[:6]:
                if not isinstance(channel, dict) or channel.get('mode') != 'REAL' or channel.get('status') != 'MEASURED_RF_ENERGY':
                    continue
                try:
                    frequency = number(channel.get('frequency_hz'), 'frequency_hz', 50e6, 6e9)
                    end = epoch(channel.get('source_ended_utc'))
                    start = epoch(channel.get('source_created_utc'))
                    if end < start or end-start > 60:
                        continue
                except (ValueError, TypeError, OverflowError):
                    continue
                key = (frequency, end)
                if key in self._seen:
                    continue
                self._seen.append(key)
                midpoint = .5*(start+end)
                pose = min(self._poses, key=lambda p: abs(p['timestamp_s']-midpoint)) if self._poses else None
                if pose is not None and abs(pose['timestamp_s']-midpoint) > self.max_pose_age_s:
                    pose = None
                weak = channel.get('weak_signals')
                raw = weak.get('candidates', []) if isinstance(weak, dict) else []
                candidates = []
                if isinstance(raw, list):
                    for event in raw[:16]:
                        if not isinstance(event, dict):
                            continue
                        try:
                            candidates.append({'frequency_hz': number(event.get('frequency_hz'), 'candidate frequency', 50e6, 6e9),
                                               'estimated_noise_excess_db': number(event.get('estimated_noise_excess_db'), 'estimated noise excess', -200, 200)})
                        except (ValueError, TypeError):
                            continue
                power = channel.get('power_dbfs_rms')
                if isinstance(power, bool) or not isinstance(power, (int, float)) or not math.isfinite(power):
                    power = None
                self._observations.append({'mode': 'REAL', 'timestamp_s': midpoint,
                    'frequency_hz': frequency, 'power_dbfs_rms': power, 'candidates': candidates,
                    'receiver_pose': copy.deepcopy(pose),
                    'pose_time_offset_s': abs(pose['timestamp_s']-midpoint) if pose else None,
                    'spatial_status': 'RECEIVER_POSITION_ONLY' if pose else 'NO_SYNCHRONIZED_POSE',
                    'emitter_position': None, 'human_presence': 'UNKNOWN',
                    'source_association': 'NOT_ESTABLISHED',
                    'pose_scope': 'Nearest receiver pose to acquisition midpoint; no interpolation or compensation for motion during dwell',
                    'interpretation': 'RF measured at receiver position; not source location or proof of people'})
                added += 1
        return added

    def ingest_bearings(self, request):
        if not isinstance(request, dict):
            raise ValueError('bearing evidence object required')
        key = label(request.get('source_key'), 'source_key')
        # Labels are operator aliases, not network identifiers.
        if any(not (c.isalnum() or c in ' _-.') for c in key):
            raise ValueError('source_key must be a local alias, not a network address')
        association = request.get('source_association')
        if association not in ('CONTROLLED_REFERENCE', 'DECODED_IDENTIFIER'):
            raise ValueError('frequency alone cannot associate bearings to a source')
        frame = label(request.get('frame_id'), 'frame_id')
        raw = request.get('bearings')
        if not isinstance(raw, list) or not 3 <= len(raw) <= 100:
            raise ValueError('3..100 calibrated bearings required')
        bearings = []
        for row in raw:
            if not isinstance(row, dict) or row.get('mode') != 'REAL' or row.get('frame_id') != frame:
                raise ValueError('REAL bearings in the same coordinate frame required')
            if row.get('calibrated') is not True:
                raise ValueError('independent calibrated bearing required; heading is not a bearing')
            clean = {name: number(row.get(name), name, low, high) for name, low, high in
                     (('timestamp_s',0,4e9), ('x_m',-1e7,1e7), ('y_m',-1e7,1e7),
                      ('bearing_deg',0,359.999999999), ('sigma_deg',.001,45))}
            clean.update(mode='REAL', calibrated=True, frame_id=frame,
                         position_sigma_m=number(row.get('position_sigma_m',0), 'position_sigma_m',0,1000))
            if bearings and clean['timestamp_s'] <= bearings[-1]['timestamp_s']:
                raise ValueError('bearing timestamps must strictly increase')
            bearings.append(clean)
        points = {(r['x_m'], r['y_m']) for r in bearings}
        if len(points) < 3 or max(math.dist(a,b) for a in points for b in points) < 1.:
            raise ValueError('three distinct receiver positions and >=1 m baseline required')
        with self._lock:
            if self._frame is not None and self._frame != frame:
                raise ValueError('bearing frame differs from mission frame')
            if key in self._zones and bearings[-1]['timestamp_s'] < self._zones[key]['last_timestamp_s']:
                raise ValueError('older bearing evidence cannot replace newer source evidence')
            result = triangulate(bearings)
            zone = {'mode':'REAL', 'source_key':key, 'frame_id':frame,
                    'source_association':association, 'association_verification':'OPERATOR_DECLARED_NOT_INDEPENDENTLY_VERIFIED',
                    'human_presence':'UNKNOWN', 'persons':None, 'bearing_count':len(bearings),
                    'first_timestamp_s':bearings[0]['timestamp_s'], 'last_timestamp_s':bearings[-1]['timestamp_s'],
                    'status':'RF_CONVERGENCE_TO_INSPECT' if result.get('status') == 'ESTIMATED' else 'INDETERMINATE',
                    'localization':result,
                    'limits':['Conditional on declared source association and calibrated bearing/pose errors.',
                              'A stationary radio source may be unattended equipment, not a person.',
                              'RF convergence is an inspection lead, not an autonomous flight instruction.']}
            if result.get('status') == 'ESTIMATED':
                result['position_uncertainty_handling'] = 'Maximum declared receiver-position variance added on both local axes; model-conditional ellipse, not field-validated coverage'
                covariance = np.array(result['covariance_m2']) + np.eye(2)*max(r['position_sigma_m'] for r in bearings)**2
                values, vectors = np.linalg.eigh(covariance)
                result['covariance_m2'] = covariance.tolist()
                result['ellipse_95_axes_m'] = np.sqrt(np.maximum(values,0)*5.991).tolist()
                result['ellipse_vectors'] = vectors.tolist()
                result['position']['frame'] = frame
            if key not in self._zones and len(self._zones) >= 20:
                self._zones.pop(next(iter(self._zones)))
            self._frame = frame
            self._zones[key] = zone
            return copy.deepcopy(zone)

    def snapshot(self):
        with self._lock:
            localized = sum(o['receiver_pose'] is not None for o in self._observations)
            converged = sum(z['status'] == 'RF_CONVERGENCE_TO_INSPECT' for z in self._zones.values())
            return {'mode':'REAL', 'frame_id':self._frame, 'poses':copy.deepcopy(list(self._poses)),
                    'observations':copy.deepcopy(list(self._observations)), 'zones':copy.deepcopy(list(self._zones.values())),
                    'spatial_status':'RF_CONVERGENCE_TO_INSPECT' if converged else ('RECEIVER_POSITIONS_ONLY' if localized else 'NO_SYNCHRONIZED_POSE'),
                    'human_presence':'UNKNOWN', 'counts':{'poses':len(self._poses), 'observations':len(self._observations),
                    'observations_with_pose':localized, 'zones_to_inspect':converged},
                    'requirements':['Measured receiver poses synchronized to RX timestamps in a common local frame.',
                                    'Source-associated calibrated bearings for emitter localization; power/frequency alone are insufficient.'],
                    'max_pose_age_s':self.max_pose_age_s}
