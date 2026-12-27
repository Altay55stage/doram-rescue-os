"""Bounded real reception evidence tied to receiver positions, never emitters.

A coordinate describes where an observation was received. It is not a radio
coverage radius, an inferred transmitter position, or a person probability.
"""
from collections import deque
import os
import copy
from datetime import datetime, timezone
import math
import re
import threading
import time

MAX_EVENTS = 240
MAX_KEYS = 1024
MAX_ZONES = 100
MAX_GROUPS = 2048
WINDOW_S = 300
WEAK_LEVEL_DB = -75
PROVENANCE = {'BROWSER_STATION_GEOLOCATION', 'OPERATOR_DECLARED', 'MEASURED_TELEMETRY'}
# A reporting domain for the coverage gaps, independent of the tuning plan.
COVERAGE_BAND_HZ = (2_400_000_000, 2_483_500_000)


def _number(value, name, lower, upper):
    if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError(f'{name}: finite number in [{lower}, {upper}] required')
    return float(value)


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result.timestamp() if result.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _utc(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def _count(value, maximum=200_000):
    return value if type(value) is int and 0 <= value <= maximum else 0


def _distance(a, b):
    lat1, lat2 = math.radians(a['latitude_deg']), math.radians(b['latitude_deg'])
    dlat = lat2-lat1
    dlon = math.radians(b['longitude_deg']-a['longitude_deg'])
    h = math.sin(dlat/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return 6371008.8*2*math.asin(math.sqrt(min(1, max(0, h))))


def _frequency_gaps(windows):
    """Unobserved parts of the reporting domain over the retained windows."""
    cursor, upper = COVERAGE_BAND_HZ
    gaps = []
    for low, high in sorted((w['frequency_min_hz'], w['frequency_max_hz']) for w in windows):
        if high <= cursor or low >= upper:
            continue
        if low > cursor:
            gaps.append([cursor, low])
        cursor = min(upper, max(cursor, high))
    if cursor < upper:
        gaps.append([cursor, upper])
    return gaps


class SearchEvidence:
    """Thread-safe five-minute evidence window with capped event/ID histories."""
    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.RLock()
        self._poses = deque(maxlen=100)
        self._events = deque(maxlen=MAX_EVENTS)
        self._coverage = deque(maxlen=MAX_EVENTS)
        self._keys = deque()
        self._seen = set()
        self._ai = None
        self._sequence = 0

    def set_receiver(self, value):
        if not isinstance(value, dict) or value.get('mode') != 'REAL' or value.get('provenance') not in PROVENANCE:
            raise ValueError('REAL receiver position with explicit provenance required')
        now = self.clock()
        provenance = value['provenance']
        fixed = value.get('fixed_station', False)
        if type(fixed) is not bool or fixed and provenance != 'OPERATOR_DECLARED':
            raise ValueError('fixed_station requires explicit operator declaration')
        timestamp = _number(value.get('timestamp_s'), 'timestamp_s', 0, now+5)
        ttl = 300 if provenance == 'OPERATOR_DECLARED' else 120
        if provenance in ('MEASURED_TELEMETRY', 'BROWSER_STATION_GEOLOCATION') and 'freshness_limit_s' in value:
            ttl = _number(value['freshness_limit_s'], 'freshness_limit_s', 1, 120)
        if not fixed and now-timestamp > ttl:
            raise ValueError('Receiver position is stale; provide a current fix')
        out = {'mode': 'REAL', 'provenance': provenance,
               'latitude_deg': _number(value.get('latitude_deg'), 'latitude_deg', -89.9, 89.9),
               'longitude_deg': _number(value.get('longitude_deg'), 'longitude_deg', -180, 180),
               'accuracy_m': _number(value.get('accuracy_m'), 'accuracy_m', 0, 10000),
               'timestamp_s': timestamp, 'valid_from_s': now, 'fixed_station': fixed,
               'semantics': 'FIXED_STATION_DECLARED_NOT_GPS' if fixed else 'RECEIVER_LOCATION_NOT_EMITTER',
               'freshness_limit_s': None if fixed else ttl}
        if not fixed and provenance in ('MEASURED_TELEMETRY', 'BROWSER_STATION_GEOLOCATION'):
            for key, lower, upper in (('altitude_m', -1000, 100000), ('heading_deg', 0, 360), ('speed_mps', 0, 1000)):
                if value.get(key) is not None:
                    out[key] = _number(value[key], key, lower, upper)
        if isinstance(value.get('label'), str):
            out['label'] = value['label'].strip()[:160]
        if value.get('accuracy_basis') == 'APPROXIMATE_ADDRESS_ASSUMPTION_NOT_GPS':
            out['accuracy_basis'] = value['accuracy_basis']
        with self._lock:
            self._poses.append(out)
            return self._receiver_snapshot(now)

    def clear_receiver(self):
        """A deployment/source change is a barrier, not a new measured pose."""
        with self._lock:
            self._poses.append({'invalidated': True, 'valid_from_s': self.clock()})

    def _receiver_snapshot(self, now):
        if not self._poses:
            return None
        pose = copy.deepcopy(self._poses[-1])
        if pose.get('invalidated'):
            return None
        pose['age_s'] = max(0, now-pose['timestamp_s'])
        pose['status'] = 'CURRENT' if pose['fixed_station'] or now-pose['timestamp_s'] <= pose['freshness_limit_s'] else 'STALE'
        return pose

    def _pose_at(self, observed_at):
        # Pose intervals begin on receipt, never before. New positions do not
        # backfill previously unpositioned RF observations.
        for pose in reversed(self._poses):
            if pose['valid_from_s'] <= observed_at:
                if pose.get('invalidated'):
                    return None
                if pose['fixed_station'] or observed_at-pose['timestamp_s'] <= pose['freshness_limit_s']:
                    return copy.deepcopy(pose)
                return None
        return None

    def _append(self, key, observed_at, kind, groups=(), packets=0, weak_packets=0, rf=0):
        now = self.clock()
        if observed_at is None or not now-120 <= observed_at <= now+5 or key in self._seen:
            return
        if len(self._keys) >= MAX_KEYS:
            self._seen.discard(self._keys.popleft())
        self._keys.append(key)
        self._seen.add(key)
        self._sequence += 1
        self._events.append({'sequence': self._sequence, 'timestamp_s': observed_at,
            'utc': _utc(observed_at), 'kind': kind, 'groups': tuple(sorted(set(groups))[:MAX_GROUPS]),
            'ble_packets': packets, 'weak_ble_packets': weak_packets, 'rf_candidates': rf,
            'receiver': self._pose_at(observed_at)})

    def ingest(self, ble=None, monitor=None, ai=None):
        with self._lock:
            if isinstance(ble, dict) and ble.get('mode') == 'REAL' and ble.get('source') == 'USRP_RX2':
                for capture in ble.get('captures', [])[:3]:
                    if not isinstance(capture, dict) or capture.get('mode') != 'REAL' or capture.get('antenna_port') != 'RX2':
                        continue
                    run_id = capture.get('run_id')
                    if not isinstance(run_id, str) or not 1 <= len(run_id) <= 100:
                        continue
                    sources = [s for s in capture.get('sources', [])[:MAX_GROUPS] if isinstance(s, dict)]
                    groups, weak, advertising = [], 0, 0
                    for source in sources:
                        ident, count = source.get('id'), _count(source.get('packet_count'))
                        if not isinstance(ident, str) or not 1 <= len(ident) <= 100 or not count:
                            continue
                        groups.append(ident)
                        advertising += count
                        power = source.get('relative_power_db_median')
                        if type(power) in (float, int) and math.isfinite(power) and power <= WEAK_LEVEL_DB:
                            weak += count
                    packets = _count(capture.get('decoded_crc_packets')) or advertising
                    if packets:
                        self._append(('BLE', run_id), _time(capture.get('source_created_utc')),
                                     'BLE_VALIDATED', groups, packets, weak)
            if isinstance(monitor, dict):
                monitor = monitor.get('monitor', monitor)
                if monitor.get('mode') == 'REAL':
                    for channel in monitor.get('channels', [])[:6]:
                        if not isinstance(channel, dict) or channel.get('mode') != 'REAL' or channel.get('status') != 'MEASURED_RF_ENERGY':
                            continue
                        stamp = channel.get('source_created_utc')
                        frequency = channel.get('frequency_hz')
                        if type(frequency) not in (int, float) or not math.isfinite(frequency):
                            continue
                        weak = channel.get('weak_signals') or {}
                        candidates = weak.get('candidates', []) if isinstance(weak, dict) else []
                        narrow = channel.get('narrowband_candidates', [])
                        count = min(16, max(len(candidates) if isinstance(candidates, list) else 0,
                                           len(narrow) if isinstance(narrow, list) else 0))
                        if count:
                            self._append(('RF', frequency, stamp), _time(stamp), 'RF_ENERGY_UNCLASSIFIED', rf=count)
            if isinstance(ai, dict) and ai.get('mode') == 'REAL' and ai.get('scope') == 'RF_EVENT_REGION':
                regions = ai.get('regions', [])
                self._ai = {'status': 'RF_REGIONS_OBSERVED' if regions else 'NO_RF_REGIONS',
                    'label': 'RF_EVENT_REGION', 'regions': len(regions) if isinstance(regions, list) else 0,
                    'model': str(ai.get('model', ''))[:100], 'human_probability': None,
                    'field_validated': ai.get('field_validated') is True,
                    'score_semantics': 'UNCALIBRATED_RF_MODEL_SCORE_NOT_HUMAN_PROBABILITY'}

    def ingest_coverage(self, capture, *, antenna_profile=None, antenna_setup=None):
        """Store completed actual RX sample windows with capture-time provenance."""
        if not isinstance(capture, dict) or any(capture.get(key) != expected for key, expected in {
            'mode': 'REAL', 'operation': 'CAPTURE', 'status': 'COMPLETE',
        }.items()) or capture.get('receive_only') is not True:
            return False
        backend = capture.get('backend')
        pluto = backend == 'GNU_RADIO_IIO'
        if not (pluto or backend == 'UHD' and capture.get('serial') == os.environ.get('DORAM_B200MINI_SERIAL', 'DORAM_UNCONFIGURED')):
            return False
        quality = capture.get('quality')
        settings = capture.get('settings')
        stamp = capture.get('rx_started_utc' if pluto else 'captured_utc')
        capture_at = _time(stamp)
        ended_utc = capture.get('rx_ended_utc') or capture.get('ended_utc')
        completed_at = _time(ended_utc)
        metadata_only = not pluto and capture.get('iq_retained') is False
        sha = capture.get('iq_samples_sha256' if metadata_only else 'iq_sha256')
        samples = capture.get('sample_count')
        if (completed_at is None or capture_at is None or not 0 <= completed_at-capture_at <= 60
                or not isinstance(settings, dict) or not isinstance(quality, dict)
                or not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha)
                or type(samples) is not int or not 1 <= samples <= 10_000_000
                or (metadata_only and capture.get('iq_sha256') is not None)
                or (not pluto and settings.get('antenna_port') != 'RX2')):
            return False
        center = settings.get('frequency_hz')
        rate = settings.get('sample_rate_sps')
        bandwidth = settings.get('rf_bandwidth_hz')
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0
                   for v in (center, rate, bandwidth)):
            return False
        duration = samples / rate
        if duration > completed_at-capture_at+.001:
            return False
        # Use the inner 88% of Nyquist (the existing spectral guard) and cap by
        # RF filter readback. This is a conservative reporting band, not a
        # calibration of filter shape, sensitivity, or probability of detection.
        half = min(.44 * rate, bandwidth / 2)
        clipping = quality.get('clipping_detected')
        metadata_errors = quality.get('uhd_metadata_errors')
        quality_known = type(clipping) is bool and type(metadata_errors) is int and metadata_errors >= 0
        if pluto:
            eligible = (clipping is False and quality.get('parameter_stability') == 'MATCHED_ENDPOINTS'
                        and (quality.get('delivery') or {}).get('delivered_count_matches') is True)
        else:
            eligible = quality_known and not clipping and metadata_errors == 0
        with self._lock:
            now = self.clock()
            key = ('RF_COVERAGE', stamp, metadata_only, sha)
            if not now-120 <= completed_at <= now+5 or key in self._seen:
                return False
            if len(self._keys) >= MAX_KEYS:
                self._seen.discard(self._keys.popleft())
            self._keys.append(key)
            self._seen.add(key)
            # Host timestamps bracket the RX samples. With a changing pose,
            # the bracket alone cannot tell where the samples were received.
            pose = self._pose_at(capture_at)
            if pose != self._pose_at(completed_at) or (pose and pose['timestamp_s'] > capture_at):
                pose = None
            setup = antenna_setup or {}
            confirmation = setup.get('confirmation') or {}
            hardware = setup.get('receiver') or {}
            confirmed_at = _time(confirmation.get('confirmed_utc'))
            bound = (not pluto and setup.get('status') == 'OPERATOR_CONFIRMED' and confirmed_at is not None
                     and confirmed_at <= capture_at and hardware.get('connection_id') == capture.get('connection_id')
                     and hardware.get('rx_port') == settings['antenna_port'])
            candidates = (capture.get('temporal') or {}).get('events') or []
            record = {'mode': 'REAL', 'time_utc': stamp, 'timestamp_s': completed_at,
                'capture_started_s': capture_at,
                'ended_utc': ended_utc, 'timestamp_basis': 'HOST_TIMES_BRACKET_RX', 'sample_count': samples,
                'nominal_duration_s': duration, 'center_hz': center, 'sample_rate_sps': rate,
                'rf_bandwidth_readback_hz': bandwidth, 'frequency_min_hz': center-half,
                'frequency_max_hz': center+half, 'iq_sha256': None if metadata_only else sha,
                'iq_retained': not metadata_only, 'iq_samples_sha256': sha if metadata_only else None, 'receiver': pose,
                'backend': backend, 'antenna_port': settings.get('antenna_port'), 'antenna_profile': setup.get('antenna_id') if bound else (antenna_profile if isinstance(antenna_profile, str) else None),
                'antenna_orientation_deg': confirmation.get('bearing_deg') if bound else None,
                'receiver_id': hardware.get('receiver_id') if bound else None,
                'connection_id': hardware.get('connection_id') if bound else None,
                'antenna_confirmed_utc': confirmation.get('confirmed_utc') if bound else None,
                'terrain_id': confirmation.get('terrain_id') if bound else None,
                'frequency_hz': center, 'gain_db': settings.get('gain_db'), 'rf_bandwidth_hz': bandwidth,
                'band_eligible': eligible,
                'candidates': [{k: c.get(k) for k in ('center_hz', 'width_hz', 'width_valid',
                                'above_floor_db', 'start_s', 'end_s', 'duration_truncated')}
                               for c in candidates[:4] if isinstance(c, dict)] if eligible else [],
                'quality': {'clipping_detected': clipping if type(clipping) is bool else None,
                            'uhd_metadata_errors': metadata_errors if quality_known else None,
                            'continuity_verified': quality.get('continuity_verified') is True}}
            self._coverage.append(record)
            return copy.deepcopy(record)

    def _coverage_snapshot(self, now):
        windows = sorted((w for w in self._coverage if now-WINDOW_S <= w['timestamp_s'] <= now+5),
                         key=lambda w: w['timestamp_s'])
        eligible = [w for w in windows if w['band_eligible']]
        # Host processing time is part of each receipt bracket. Intervals
        # between brackets therefore give a lower bound on unobserved time.
        end = None
        gaps = []
        for w in sorted(windows, key=lambda w: w['capture_started_s']):
            start = w['capture_started_s']
            if end is not None and start > end:
                gaps.append(start-end)
            end = max(w['timestamp_s'], end) if end is not None else w['timestamp_s']
        return {'mode': 'REAL', 'scope': 'SAMPLED_FREQUENCY_WINDOWS_AT_RECEIVER_POSITIONS',
            'sampling': 'DISCRETE_WINDOWS', 'continuous': False, 'window_s': WINDOW_S,
            'capture_windows': len(windows), 'usable_windows': len(eligible),
            'retention_limit': MAX_EVENTS, 'buffer_at_capacity': len(self._coverage) == MAX_EVENTS,
            'oldest_window_utc': windows[0]['time_utc'] if windows else None,
            'georeferenced_windows': sum(w['receiver'] is not None for w in eligible),
            'sampled_duration_s': sum(w['nominal_duration_s'] for w in eligible),
            'between_receipts_gap_count': len(gaps), 'between_receipts_gap_s': sum(gaps),
            'reference_band_hz': list(COVERAGE_BAND_HZ),
            'unobserved_frequency_intervals_hz': _frequency_gaps(eligible),
            'spatial_coverage': 'INDETERMINATE', 'coverage_area_m2': None, 'radius_m': None,
            'human_presence': 'UNKNOWN', 'windows': copy.deepcopy(windows)}

    def snapshot(self):
        with self._lock:
            now = self.clock()
            events = sorted((e for e in self._events if now-WINDOW_S <= e['timestamp_s'] <= now+5),
                            key=lambda event: event['timestamp_s'])
            zones, all_groups, timeline = [], set(), []
            unlocated_packets = unlocated_rf = 0
            for event in events:
                all_groups.update(event['groups'])
                pose = event['receiver']
                if pose is None:
                    unlocated_packets += event['ble_packets']
                    unlocated_rf += event['rf_candidates']
                else:
                    zone = next((z for z in zones if _distance(z, pose) <= max(10, pose['accuracy_m'])), None)
                    if zone is None and len(zones) < MAX_ZONES:
                        zone = {'id': 'reception-'+str(event['sequence']),
                            'latitude_deg': pose['latitude_deg'], 'longitude_deg': pose['longitude_deg'],
                            'position_accuracy_m': pose['accuracy_m'], 'kind': 'RECEPTION_LOCATION_NOT_EMITTER',
                            'first_seen_utc': event['utc'], 'last_seen_utc': event['utc'],
                            'ble_packets': 0, 'weak_ble_packets': 0, 'rf_candidates': 0,
                            'source_position_known': False, 'receiver_provenance': pose['provenance'],
                            'protocols': set(), '_groups': set(), '_last_s': event['timestamp_s']}
                        zones.append(zone)
                    if zone is not None:
                        zone['position_accuracy_m'] = max(zone['position_accuracy_m'], _distance(zone, pose)+pose['accuracy_m'])
                        zone['last_seen_utc'] = event['utc']
                        zone['_last_s'] = max(zone['_last_s'], event['timestamp_s'])
                        zone['_groups'].update(event['groups'])
                        zone['protocols'].add(event['kind'])
                        for key in ('ble_packets', 'weak_ble_packets', 'rf_candidates'):
                            zone[key] += event[key]
                timeline.append({'utc': event['utc'], 'kind': event['kind'],
                    'message': (f"{event['ble_packets']} paquets BLE validés reçus" if event['kind'] == 'BLE_VALIDATED'
                                else f"{event['rf_candidates']} candidats énergétiques RF observés")+
                               (' · position du récepteur inconnue' if pose is None else ' · position de réception connue')})
            for zone in zones:
                zone['ble_groups'] = min(MAX_GROUPS, len(zone.pop('_groups')))
                zone['protocols'] = sorted(zone['protocols'])
                zone['age_s'] = max(0, now-zone.pop('_last_s'))
                zone['status'] = 'CURRENT' if zone['age_s'] <= 120 else 'HISTORICAL'
            return {'mode': 'REAL', 'receiver': self._receiver_snapshot(now), 'zones': zones,
                'rf_coverage': self._coverage_snapshot(now),
                'summary': {'ble_groups': min(MAX_GROUPS, len(all_groups)),
                    'ble_packets': sum(e['ble_packets'] for e in events),
                    'weak_ble_packets': sum(e['weak_ble_packets'] for e in events),
                    'rf_candidates': sum(e['rf_candidates'] for e in events),
                    'unlocated_ble_packets': unlocated_packets, 'unlocated_rf_candidates': unlocated_rf,
                    'human_presence': 'UNKNOWN', 'window_s': WINDOW_S,
                    'retained_observations': len(events), 'maximum_observations': MAX_EVENTS},
                'events': list(reversed(timeline[-30:])), 'ai': copy.deepcopy(self._ai),
                'human_probability': None, 'source_position_known': False,
                'weak_level_threshold': {'value': WEAK_LEVEL_DB, 'units': 'DECODER_RELATIVE_DB_NOT_DBM',
                    'semantics': 'PACKETS_OF_GROUPS_WITH_WEAK_CAPTURE_MEDIAN_NOT_PER_PACKET_THRESHOLD_NO_FILTER'},
                'limits': ['La carte situe la réception, pas l’émetteur ni une personne.',
                    'Le cercle représente la précision de position du récepteur, pas la portée radio.',
                    'Une énergie RF dans une bande Wi-Fi ne valide pas le protocole Wi-Fi.',
                    'Les groupes temporaires ne sont pas un nombre d’appareils physiques.',
                    'Les signaux faibles reçus sont conservés ; les émissions manquées restent inconnues.',
                    'Fenêtre bornée à cinq minutes et 240 observations ; ce n’est pas un inventaire exhaustif.']}
