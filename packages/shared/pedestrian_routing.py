"""Explicit pedestrian routing over OpenStreetMap via the HeiGIT ORS service."""

import json
import math
import os
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

PROVIDER = 'openrouteservice (HeiGIT)'
URL = 'https://api.heigit.org/openrouteservice/v2/directions/foot-walking/geojson'
ATTRIBUTION = 'openrouteservice (HeiGIT) · © OpenStreetMap contributors'
MAX_SNAP_M = 50
MAX_BYTES = 2 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # The key and coordinates are scoped to this provider only.
        return None


def route_status():
    configured = bool(os.getenv('DORAM_ORS_API_KEY', '').strip())
    return {
        'status': 'CONFIGURED' if configured else 'NOT_CONFIGURED',
        'provider': PROVIDER,
        'reason': None if configured else 'Routage piéton indisponible : DORAM_ORS_API_KEY absente.',
    }


def _numeric(value, lower, upper):
    if (type(value) not in (int, float) or not lower <= value <= upper):
        raise ValueError('Valeur d’itinéraire hors limites')
    return float(value)


def _lonlat(longitude, latitude):
    return [_numeric(longitude, -180, 180), _numeric(latitude, -90, 90)]


def _coordinate(point):
    if not isinstance(point, dict):
        raise ValueError('Coordonnées de routage manquantes')
    return _lonlat(point.get('longitude_deg'), point.get('latitude_deg'))


def _distance(a, b):
    lon_a, lat_a = map(math.radians, a)
    lon_b, lat_b = map(math.radians, b)
    h = (math.sin((lat_b-lat_a)/2)**2 +
         math.cos(lat_a)*math.cos(lat_b)*math.sin((lon_b-lon_a)/2)**2)
    return 12742000 * math.asin(math.sqrt(min(1, h)))


def _bearing(a, b):
    lon_a, lat_a = map(math.radians, a)
    lon_b, lat_b = map(math.radians, b)
    delta = lon_b-lon_a
    return round(math.degrees(math.atan2(
        math.sin(delta)*math.cos(lat_b),
        math.cos(lat_a)*math.sin(lat_b)-math.sin(lat_a)*math.cos(lat_b)*math.cos(delta),
    ))) % 360


def _route_points(session, receiver, source_id):
    if not isinstance(receiver, dict) or receiver.get('status') != 'CURRENT' or receiver.get('mode') != 'REAL':
        raise ValueError('Position actuelle du récepteur indisponible')
    origin = _coordinate(receiver)
    _numeric(receiver.get('accuracy_m'), 0, MAX_SNAP_M)
    if not isinstance(session, dict) or session.get('mode') != 'REAL':
        raise ValueError('Une mission REAL est requise pour le routage')
    if not isinstance(source_id, str) or source_id.strip() in ('', 'UNKNOWN'):
        raise ValueError('Sélectionnez une source identifiable')
    source = next((row for row in session.get('sources', [])
                   if (row.get('source_id') or row.get('id')) == source_id), {})
    zone = source.get('zone') or {}
    if source.get('freshness') != 'CURRENT_ELIGIBLE' or zone.get('status') != 'ESTIMATED' or zone.get('mode') != 'REAL':
        raise ValueError('Zone géoréférencée actuelle et suffisamment caractérisée requise')
    if len(zone.get('polygon') or []) < 3:
        raise ValueError('Zone sans enveloppe spatiale')
    anchor = session.get('anchor')
    longitude, latitude = _coordinate(anchor)
    _numeric(anchor.get('accuracy_m'), 0, 100000)
    if abs(latitude) >= 89.9:
        raise ValueError('Projection locale indisponible à cette latitude')
    estimate = zone.get('estimate') or {}
    x = _numeric(estimate.get('x_m'), -1e6, 1e6)
    y = _numeric(estimate.get('y_m'), -1e6, 1e6)
    bearing = math.radians(_numeric(anchor.get('x_axis_bearing_deg'), 0, 360))
    north = x*math.cos(bearing) + y*math.sin(bearing)
    east = x*math.sin(bearing) - y*math.cos(bearing)
    destination = _lonlat(longitude+east/(111320*math.cos(math.radians(latitude))),
                          latitude+north/111320)
    if _distance(origin, destination) < 1:
        raise ValueError('Le départ et la destination doivent être distincts')
    return origin, destination


def _parse_route(data, origin, destination):
    feature = data['features'][0]
    geometry = feature['geometry']
    if data['type'] != 'FeatureCollection' or geometry['type'] != 'LineString':
        raise ValueError('Géométrie fournisseur inattendue')
    points = [_lonlat(p[0], p[1]) for p in geometry['coordinates']]
    if len(points) < 2:
        raise ValueError('Géométrie fournisseur vide')
    start_gap = _distance(origin, points[0])
    end_gap = _distance(destination, points[-1])
    if max(start_gap, end_gap) > MAX_SNAP_M:
        return _unavailable('NO_ROUTE', 'Les points du parcours cartographié sont trop éloignés de la demande.')

    props = feature['properties']
    summary = props['summary']
    distance = _numeric(summary['distance'], 0.1, 4e7)
    duration = _numeric(summary['duration'], 0, 4e7)
    steps = []
    for segment in props['segments']:
        for step in segment['steps']:
            instruction = step['instruction']
            if not isinstance(instruction, str) or not instruction.strip():
                raise ValueError('Instruction fournisseur vide')
            steps.append({'instruction': instruction[:500],
                          'distance_m': _numeric(step['distance'], 0, 4e7)})
    if not steps:
        raise ValueError('Instructions fournisseur manquantes')
    forward = next((p for p in points[1:] if _distance(points[0], p) >= 1), None)
    if forward is None:
        raise ValueError('Géométrie fournisseur sans déplacement')
    return {'status': 'AVAILABLE', 'provider': PROVIDER, 'profile': 'foot-walking',
            'attribution': ATTRIBUTION, 'distance_m': distance,
            'duration_s': duration, 'steps': steps, 'geometry_lonlat': points,
            'initial_bearing_deg': _bearing(points[0], forward),
            'origin_snap_m': round(start_gap, 1), 'destination_snap_m': round(end_gap, 1)}


def _unavailable(status, reason):
    return {'status': status, 'provider': PROVIDER, 'reason': reason}


def pedestrian_route(payload, *, session, receiver):
    """Call the approved endpoint once after validating current evidence and consent."""
    if payload.get('consent') is not True:
        raise ValueError('Confirmez l’envoi des deux coordonnées au fournisseur de routage')
    configured = route_status()
    if configured['status'] != 'CONFIGURED':
        return configured
    if not isinstance(session, dict) or not session.get('id') or payload.get('mission_id') != session['id']:
        raise ValueError('Mission de routage introuvable')
    origin, destination = _route_points(session, receiver, payload.get('source_id'))
    if (_distance(origin, _coordinate(payload.get('confirmed_origin'))) > 1 or
            _distance(destination, _coordinate(payload.get('confirmed_destination'))) > 1):
        raise ValueError('Départ ou destination modifiés. Vérifiez et confirmez les coordonnées affichées.')

    req = Request(URL, data=json.dumps({
        'coordinates': [origin, destination], 'instructions': True, 'language': 'fr',
        'radiuses': [MAX_SNAP_M, MAX_SNAP_M], 'units': 'm', 'instructions_format': 'text',
    }).encode(), headers={
        'Content-Type': 'application/json', 'Accept': 'application/geo+json',
        'Authorization': os.environ['DORAM_ORS_API_KEY'].strip(),
        'User-Agent': 'DORaM/1 (explicit pedestrian routing)',
    })
    try:
        with build_opener(_NoRedirect()).open(req, timeout=6) as response:
            data = response.read(MAX_BYTES+1)
        if len(data) > MAX_BYTES:
            raise ValueError('Réponse trop volumineuse')
        return _parse_route(json.loads(data), origin, destination)
    except HTTPError as error:
        # Never echo details that could contain coordinates or credentials.
        with error:
            if error.code == 404:
                return _unavailable('NO_ROUTE', 'Aucun itinéraire piéton retourné pour ces points.')
            if error.code in (401, 403):
                return _unavailable('PROVIDER_UNAVAILABLE', 'Clé de routage refusée par le fournisseur.')
            if error.code == 429:
                return _unavailable('PROVIDER_UNAVAILABLE', 'Quota de routage atteint.')
        return _unavailable('PROVIDER_UNAVAILABLE', f'Routage indisponible (HTTP {error.code}).')
    except (URLError, OSError):
        return _unavailable('PROVIDER_UNAVAILABLE', 'Fournisseur de routage inaccessible ou délai dépassé.')
    except (ValueError, KeyError, TypeError, IndexError):
        return _unavailable('PROVIDER_UNAVAILABLE', 'Réponse de routage inexploitable.')
