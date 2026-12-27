"""Georeferenced inspection leads and separate, explicitly requested foot routes.

No radio event is converted into a person probability. An anchor declares where
(0 east, 0 north) of a mission frame lies; it is not inferred from an IP address.
"""
from __future__ import annotations
import copy
import json
import math
import threading
import time
from urllib.request import Request, build_opener, HTTPRedirectHandler

ROUTE_BASE = 'https://routing.openstreetmap.de/routed-foot/route/v1/foot/'
MAX_BYTES = 1024 * 1024
PROVENANCE = ('OPERATOR_DECLARED', 'MEASURED_TELEMETRY')
ROUTE_LIMITS = [
    'Walking route from OpenStreetMap/OSRM; access, hazards and terrain are not verified.',
    'The route reaches a mapped-network point near a radio-source estimate, not a confirmed person.',
    'Any final gap is an unverified straight-line indication, not a traversable route.',
]


def number(value, name, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(name + ': finite number outside supported bounds')
    return float(value)


def label(value, name):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or any(ord(c) < 32 for c in value):
        raise ValueError(name + ': bounded nonempty label required')
    return value.strip()


def coordinates(value):
    if not isinstance(value, dict):
        raise ValueError('coordinate object required')
    return {'latitude_deg': number(value.get('latitude_deg'), 'latitude_deg', -89.9, 89.9),
            'longitude_deg': number(value.get('longitude_deg'), 'longitude_deg', -180, 180)}


def real_location(value):
    out = coordinates(value)
    if value.get('mode') != 'REAL' or value.get('provenance') not in PROVENANCE:
        raise ValueError('explicit REAL location and measured/operator provenance required')
    out.update(mode='REAL', provenance=value['provenance'],
               accuracy_m=number(value.get('accuracy_m'), 'accuracy_m', 0, 1000))
    return out


def distance_bearing(start, end):
    """Spherical ground distance / initial clockwise true-north bearing."""
    a, b = math.radians(start['latitude_deg']), math.radians(end['latitude_deg'])
    dlat, dlon = b-a, math.radians(end['longitude_deg']-start['longitude_deg'])
    h = math.sin(dlat/2)**2 + math.cos(a)*math.cos(b)*math.sin(dlon/2)**2
    distance = 6371008.8 * 2 * math.asin(math.sqrt(min(1., max(0., h))))
    bearing = math.degrees(math.atan2(math.sin(dlon)*math.cos(b),
        math.cos(a)*math.sin(b)-math.sin(a)*math.cos(b)*math.cos(dlon))) % 360
    return {'distance_m': distance, 'bearing_deg': bearing if distance > .001 else None,
            'semantics': 'STRAIGHT_LINE_NOT_A_PATH', 'traversability': 'UNKNOWN'}


def project(origin, x, y):
    x, y = number(x, 'x_m', -20000, 20000), number(y, 'y_m', -20000, 20000)
    if math.hypot(x, y) > 20000:
        raise ValueError('local projection limited to 20 km from anchor')
    lat0 = math.radians(origin['latitude_deg'])
    e2, a = 6.69437999014e-3, 6378137.
    d = 1-e2*math.sin(lat0)**2
    meridian, prime = a*(1-e2)/d**1.5, a/math.sqrt(d)
    lat = origin['latitude_deg']+math.degrees(y/meridian)
    lon = (origin['longitude_deg']+math.degrees(x/(prime*math.cos(lat0)))+180) % 360-180
    return coordinates({'latitude_deg': lat, 'longitude_deg': lon})


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('routing redirects are not accepted')


def fetch_route_json(url):
    """Only our fixed HTTPS host; no redirects and a bounded JSON response."""
    if not isinstance(url, str) or not url.startswith(ROUTE_BASE):
        raise ValueError('fixed walking routing endpoint required')
    request = Request(url, headers={'User-Agent': 'DORaM-Research/1.0 (local research prototype)',
                                   'Accept': 'application/json'})
    with build_opener(_NoRedirect).open(request, timeout=6) as response:
        body = response.read(MAX_BYTES+1)
        if len(body) > MAX_BYTES:
            raise ValueError('routing response exceeds 1 MiB')
        return json.loads(body, parse_constant=lambda text: (_ for _ in ()).throw(ValueError('non-finite JSON')))


def _pair(value):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError('GeoJSON coordinate pair required')
    return [number(value[0], 'longitude', -180, 180), number(value[1], 'latitude', -90, 90)]


class RescueNavigation:
    def __init__(self, route_fetcher=None, clock=time.time, max_team_age_s=300):
        self.route_fetcher, self.clock = route_fetcher or fetch_route_json, clock
        self.max_team_age_s = number(max_team_age_s, 'max_team_age_s', 1, 3600)
        self._origin = self._team = None
        self._lock = threading.RLock()
        self._route_lock = threading.Lock()
        self._cache = {}
        self._last_request = None

    def set_origin(self, value):
        out = real_location(value)
        out.update(frame_id=label(value.get('frame_id'), 'frame_id'),
                   semantics='WGS84 location of local x=0 east, y=0 north',
                   accuracy_semantics='DECLARED_HORIZONTAL_ACCURACY_NOT_CALIBRATED_SIGMA')
        with self._lock:
            self._origin = out
        return copy.deepcopy(out)

    def set_team(self, value):
        out = real_location(value)
        out.update(timestamp_s=number(value.get('timestamp_s'), 'timestamp_s', 0, 4e9),
                   role='RESCUER_START_NOT_DRONE_POSITION')
        if out['timestamp_s']-self.clock() > 5:
            raise ValueError('team timestamp more than 5 s in future')
        with self._lock:
            self._team = out
        return copy.deepcopy(out)

    def snapshot(self, mission):
        with self._lock:
            origin, team = copy.deepcopy(self._origin), copy.deepcopy(self._team)
        if team is not None:
            team['age_s'] = self.clock()-team['timestamp_s']
            team['status'] = 'CURRENT' if -5 <= team['age_s'] <= self.max_team_age_s else 'STALE'
        out = {'mode': 'REAL', 'frame_id': mission.get('frame_id') if isinstance(mission, dict) else None, 'origin': origin, 'team': team, 'receiver_positions': [],
               'targets': [], 'status': 'NO_GEOGRAPHIC_ANCHOR' if origin is None else 'NO_PROJECTABLE_EVIDENCE',
               'human_probability': None, 'human_probability_status': 'NOT_CALIBRATED',
               'human_presence': 'UNKNOWN',
               'attribution': '© OpenStreetMap contributors · routing by OSRM/FOSSGIS',
               'attribution_url': 'https://www.openstreetmap.org/copyright',
               'fix_map_url': 'https://www.openstreetmap.org/fixthemap',
               'routing_privacy': 'Explicit route calculation sends start and destination coordinates to FOSSGIS; its server logs requests.'}
        if not origin or not isinstance(mission, dict) or mission.get('mode') != 'REAL' or mission.get('frame_id') != origin['frame_id']:
            if origin and isinstance(mission, dict) and mission.get('frame_id') != origin['frame_id']:
                out['status'] = 'FRAME_MISMATCH'
            return out
        for row in (mission.get('poses') or [])[-500:]:
            if not isinstance(row, dict) or row.get('mode') != 'REAL' or row.get('frame_id') != origin['frame_id']:
                continue
            try:
                point = project(origin, row.get('x_m'), row.get('y_m'))
                point.update(mode='REAL', frame_id=origin['frame_id'], role='RECEIVER_POSITION_ONLY',
                             timestamp_s=number(row.get('timestamp_s'), 'timestamp_s', 0, 4e9),
                             position_sigma_m=number(row.get('position_sigma_m'), 'position_sigma_m', 0, 1000))
            except (ValueError, TypeError):
                continue
            out['receiver_positions'].append(point)
        for zone in (mission.get('zones') or [])[-20:]:
            if not isinstance(zone, dict) or zone.get('mode') != 'REAL' or zone.get('frame_id') != origin['frame_id']:
                continue
            loc = zone.get('localization')
            if not isinstance(loc, dict) or loc.get('status') != 'ESTIMATED':
                continue
            try:
                pos = loc.get('position')
                x, y = (pos.get('x_m'), pos.get('y_m')) if isinstance(pos, dict) else pos
                point = project(origin, x, y)
                axes = loc.get('ellipse_95_axes_m')
                vectors = loc.get('ellipse_vectors')
                if not isinstance(axes, list) or len(axes) != 2 or not isinstance(vectors, list) or len(vectors) != 2:
                    raise ValueError('ellipse required')
                axes = [number(v, 'ellipse axis', 0, 20000) for v in axes]
                if any(not isinstance(r, list) or len(r) != 2 for r in vectors):
                    raise ValueError('ellipse eigenvectors required')
                vectors = [[number(v, 'ellipse vector', -1, 1) for v in r] for r in vectors]
                # Enforce orthonormal axes instead of rendering a malformed ellipse.
                if any(abs(sum(vectors[i][j]**2 for i in range(2))-1) > .001 for j in range(2)) or abs(sum(vectors[i][0]*vectors[i][1] for i in range(2))) > .001:
                    raise ValueError('orthonormal ellipse vectors required')
                ring = []
                for i in range(65):
                    a = 2*math.pi*i/64
                    p = project(origin, x+axes[0]*math.cos(a)*vectors[0][0]+axes[1]*math.sin(a)*vectors[0][1],
                                y+axes[0]*math.cos(a)*vectors[1][0]+axes[1]*math.sin(a)*vectors[1][1])
                    ring.append([p['longitude_deg'], p['latitude_deg']])
                point.update(source_key=label(zone.get('source_key'), 'source_key'), mode='REAL', frame_id=origin['frame_id'],
                    role='RADIO_SOURCE_ESTIMATE_TO_INSPECT', human_presence='UNKNOWN', human_probability=None,
                    localization_status='CONDITIONAL_ESTIMATE', source_association=zone.get('source_association'),
                    association_verification=zone.get('association_verification'),
                    last_timestamp_s=number(zone.get('last_timestamp_s'), 'last_timestamp_s', 0, 4e9), ellipse_95_axes_m=axes,
                    ellipse_geojson={'type': 'Polygon', 'coordinates': [ring]},
                    origin_accuracy_m=origin['accuracy_m'],
                    uncertainty_note='Model-conditional ellipse; field coverage not validated. Anchor accuracy is additional and is not included statistically in this ellipse.')
            except (ValueError, TypeError, KeyError):
                continue
            point['age_s'] = self.clock()-point['last_timestamp_s']
            point['temporal_status'] = 'RECENT' if -5 <= point['age_s'] <= 900 else 'HISTORICAL_OR_UNSYNCHRONIZED'
            out['targets'].append(point)
        if out['targets'] or out['receiver_positions']:
            out['status'] = 'GEOREFERENCED_EVIDENCE'
        return out

    def plan(self, zone_key, mission, fetch_route=False):
        label(zone_key, 'zone_key')
        if type(fetch_route) is not bool:
            raise ValueError('fetch_route must be boolean')
        state = self.snapshot(mission)
        target = next((t for t in state['targets'] if t['source_key'] == zone_key), None)
        start = state['team']
        out = {'mode': 'REAL', 'start': start, 'target': target, 'straight_line': None, 'bounds': None,
               'human_presence': 'UNKNOWN', 'human_probability': None, 'human_probability_status': 'NOT_CALIBRATED',
               'route': {'status': 'NOT_AVAILABLE', 'reason': 'ROUTE_NOT_REQUESTED', 'geometry': None, 'limits': ROUTE_LIMITS.copy()},
               'routing_privacy': state['routing_privacy'], 'attribution': state['attribution'],
               'attribution_url': state['attribution_url'], 'fix_map_url': state['fix_map_url']}
        if target is None:
            out['route']['reason'] = 'NO_GEOREFERENCED_TARGET'
            return out
        if start is None or start['status'] != 'CURRENT':
            out['route']['reason'] = 'NO_RECENT_RESCUER_POSITION'
            return out
        out['straight_line'] = distance_bearing(start, target)
        out['bounds'] = [[min(start['latitude_deg'], target['latitude_deg']), min(start['longitude_deg'], target['longitude_deg'])],
                         [max(start['latitude_deg'], target['latitude_deg']), max(start['longitude_deg'], target['longitude_deg'])]]
        if out['straight_line']['distance_m'] > 50000:
            out['route']['reason'] = 'ROUTE_LIMIT_50_KM'
            return out
        if fetch_route:
            out['route'] = self._route(start, target)
        return out

    def _route(self, start, target):
        key = tuple(round(point[k], 6) for point in (start, target) for k in ('longitude_deg', 'latitude_deg'))
        with self._route_lock:
            now = self.clock()
            cached = self._cache.get(key)
            if cached and 0 <= now-cached[0] <= 60:
                out = copy.deepcopy(cached[1]); out['cached'] = True
                return out
            if self._last_request is not None and now-self._last_request < 1:
                return {'status': 'NOT_AVAILABLE', 'reason': 'ROUTING_RATE_LIMIT', 'geometry': None, 'limits': ROUTE_LIMITS.copy()}
            self._last_request = now
            url = ROUTE_BASE+f'{key[0]:.6f},{key[1]:.6f};{key[2]:.6f},{key[3]:.6f}?overview=full&geometries=geojson&steps=true&alternatives=false&generate_hints=false&radiuses=100;100'
            try:
                response = self.route_fetcher(url)
                if not isinstance(response, dict) or response.get('code') != 'Ok':
                    raise ValueError('routing service did not return a route')
                routes = response.get('routes')
                if not isinstance(routes, list) or not 1 <= len(routes) <= 3 or not isinstance(routes[0], dict):
                    raise ValueError('bounded route objects required')
                route = routes[0]
                geometry = route.get('geometry')
                if not isinstance(geometry, dict):
                    raise ValueError('route geometry object required')
                coords = geometry.get('coordinates')
                if geometry.get('type') != 'LineString' or not isinstance(coords, list) or not 2 <= len(coords) <= 30000:
                    raise ValueError('bounded route LineString required')
                coords = [_pair(v) for v in coords]
                waypoints = response['waypoints']
                if not isinstance(waypoints, list) or len(waypoints) != 2:
                    raise ValueError('two snapped waypoints required')
                if any(not isinstance(w, dict) for w in waypoints):
                    raise ValueError('snapped waypoint objects required')
                points = [_pair(w.get('location')) for w in waypoints]
                # Geometry endpoints must agree with the provider's snapped points.
                gaps = []
                for endpoint, snapped in zip((coords[0], coords[-1]), points):
                    gap = distance_bearing({'latitude_deg': endpoint[1], 'longitude_deg': endpoint[0]}, {'latitude_deg': snapped[1], 'longitude_deg': snapped[0]})['distance_m']
                    if gap > 10:
                        raise ValueError('route endpoints disagree with snapped waypoints')
                for original, snapped in zip((start, target), points):
                    gap = distance_bearing(original, {'latitude_deg': snapped[1], 'longitude_deg': snapped[0]})['distance_m']
                    if gap > 110:
                        raise ValueError('network snap over 100 m tolerance')
                    gaps.append(gap)
                steps = []
                legs = route.get('legs', [])
                if not isinstance(legs, list) or len(legs) > 2:
                    raise ValueError('bounded route legs required')
                for leg in legs:
                    if not isinstance(leg, dict) or not isinstance(leg.get('steps', []), list):
                        raise ValueError('route leg steps required')
                    for step in leg.get('steps', [])[:500]:
                        if not isinstance(step, dict):
                            raise ValueError('route step object required')
                        maneuver = step.get('maneuver', {})
                        if not isinstance(maneuver, dict):
                            raise ValueError('route maneuver required')
                        steps.append({'name': str(step.get('name', ''))[:200],
                            'distance_m': number(step.get('distance'), 'step distance', 0, 1e7),
                            'duration_s': number(step.get('duration'), 'step duration', 0, 1e7),
                            'type': str(maneuver.get('type', ''))[:80], 'modifier': str(maneuver.get('modifier', ''))[:80]})
                result = {'status': 'AVAILABLE', 'provider': 'OSRM_FOSSGIS', 'profile': 'FOOT', 'cached': False,
                    'geometry': {'type': 'LineString', 'coordinates': coords},
                    'distance_m': number(route.get('distance'), 'route distance', 0, 1e7),
                    'duration_s': number(route.get('duration'), 'route duration', 0, 1e7), 'steps': steps,
                    'start_gap_m': gaps[0], 'end_gap_m': gaps[1],
                    'snapped_start': {'longitude_deg': points[0][0], 'latitude_deg': points[0][1]},
                    'snapped_end': {'longitude_deg': points[1][0], 'latitude_deg': points[1][1]},
                    'initial_approach': {'status': 'UNVERIFIED_NOT_A_ROUTE',
                        'geometry': {'type': 'LineString', 'coordinates': [[start['longitude_deg'], start['latitude_deg']], points[0]]},
                        'distance_m': gaps[0]},
                    'final_approach': {'status': 'UNVERIFIED_NOT_A_ROUTE',
                        'geometry': {'type': 'LineString', 'coordinates': [points[1], [target['longitude_deg'], target['latitude_deg']]]},
                        'distance_m': gaps[1]}, 'limits': ROUTE_LIMITS.copy()}
            except (ValueError, OSError, KeyError, IndexError, TypeError) as error:
                result = {'status': 'NOT_AVAILABLE', 'reason': 'ROUTING_UNAVAILABLE_OR_INVALID',
                          'detail': str(error)[:200], 'geometry': None, 'limits': ROUTE_LIMITS.copy()}
            self._cache = {k: v for k, v in self._cache.items() if 0 <= now-v[0] <= 60}
            if len(self._cache) >= 20:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = now, result
            return copy.deepcopy(result)
