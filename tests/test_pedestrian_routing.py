"""Contract checks use synthetic provider replies and never contact HeiGIT."""
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'packages' / 'shared'))
import pedestrian_routing as routing


class PedestrianRoutingTests(unittest.TestCase):
    def setUp(self):
        self.receiver = dict(status='CURRENT', mode='REAL', latitude_deg=47.5,
                             longitude_deg=6.8, accuracy_m=4)
        self.source = dict(source_id='WIFI:test', freshness='CURRENT_ELIGIBLE',
                           zone=dict(status='ESTIMATED', mode='REAL',
                                     estimate=dict(x_m=80, y_m=0), polygon=[{}, {}, {}]))
        self.session = dict(id='test', mode='REAL', sources=[self.source],
                            anchor=dict(latitude_deg=47.5, longitude_deg=6.8,
                                        x_axis_bearing_deg=90, accuracy_m=3))
        self.start = [6.8, 47.5]
        self.end = [6.801063734986, 47.5]
        self.payload = dict(mission_id='test', source_id='WIFI:test', consent=True,
                            confirmed_origin=dict(latitude_deg=47.5, longitude_deg=6.8),
                            confirmed_destination=dict(latitude_deg=47.5, longitude_deg=self.end[0]))
        self.provider = {
            'type': 'FeatureCollection', 'features': [{
                'geometry': {'type': 'LineString', 'coordinates': [self.start, self.end]},
                'properties': {'summary': {'distance': 80, 'duration': 60},
                               'segments': [{'steps': [{'instruction': 'Aller vers l’est', 'distance': 80}]}]},
            }],
        }

    def request(self):
        return routing.pedestrian_route(self.payload, session=self.session, receiver=self.receiver)

    @patch.dict('os.environ', {'DORAM_ORS_API_KEY': ''})
    @patch.object(routing, 'build_opener')
    def test_unconfigured_never_connects(self, opener):
        self.assertEqual(self.request()['status'], 'NOT_CONFIGURED')
        self.assertEqual(routing.route_status()['status'], 'NOT_CONFIGURED')
        opener.assert_not_called()

    @patch.dict('os.environ', {'DORAM_ORS_API_KEY': 'secret-test-key'})
    @patch.object(routing, 'build_opener')
    def test_consent_live_data_and_confirmed_points_required(self, opener):
        self.payload['consent'] = 1
        with self.assertRaisesRegex(ValueError, 'Confirmez'):
            self.request()
        self.payload['consent'] = True
        self.receiver['status'] = 'STALE'
        with self.assertRaisesRegex(ValueError, 'Position actuelle'):
            self.request()
        self.receiver['status'] = 'CURRENT'
        self.session['mode'] = 'REPLAY'
        with self.assertRaisesRegex(ValueError, 'mission REAL'):
            self.request()
        self.session['mode'] = 'REAL'
        self.source['freshness'] = 'NO_ELIGIBLE_MEASUREMENTS'
        with self.assertRaisesRegex(ValueError, 'Zone géoréférencée'):
            self.request()
        self.source['freshness'] = 'CURRENT_ELIGIBLE'
        self.payload['confirmed_destination']['longitude_deg'] = 6.81
        with self.assertRaisesRegex(ValueError, 'modifiés'):
            self.request()
        opener.assert_not_called()

    @patch.dict('os.environ', {'DORAM_ORS_API_KEY': 'secret-test-key'})
    @patch.object(routing, 'build_opener')
    def test_success_uses_osm_provider_once_in_lonlat_order(self, opener):
        opener.return_value.open.return_value = BytesIO(json.dumps(self.provider).encode())
        result = self.request()
        req, = opener.return_value.open.call_args.args
        self.assertEqual(req.full_url, routing.URL)
        self.assertEqual(req.get_header('Authorization'), 'secret-test-key')
        self.assertEqual(req.get_method(), 'POST')
        sent = json.loads(req.data)
        self.assertEqual(sent['coordinates'][0], self.start)
        self.assertAlmostEqual(sent['coordinates'][1][0], self.end[0], places=7)
        self.assertEqual(sent['radiuses'], [50, 50])
        self.assertEqual(result['status'], 'AVAILABLE')
        self.assertEqual(result['geometry_lonlat'], [self.start, self.end])
        self.assertEqual(result['distance_m'], 80)
        self.assertEqual(result['initial_bearing_deg'], 90)
        self.assertEqual(result['steps'][0]['instruction'], 'Aller vers l’est')
        self.assertNotIn('secret-test-key', repr(result))
        self.assertIsNone(opener.call_args.args[0].redirect_request(None))
        opener.return_value.open.assert_called_once()

    @patch.dict('os.environ', {'DORAM_ORS_API_KEY': 'secret-test-key'})
    @patch.object(routing, 'build_opener')
    def test_degraded_states_never_fabricate_geometry(self, opener):
        connection = opener.return_value.open
        for error, status in (
                (HTTPError(routing.URL, 404, '', {}, BytesIO()), 'NO_ROUTE'),
                (HTTPError(routing.URL, 403, '', {}, BytesIO()), 'PROVIDER_UNAVAILABLE'),
                (URLError('network unavailable'), 'PROVIDER_UNAVAILABLE')):
            connection.side_effect = error
            result = self.request()
            self.assertEqual(result['status'], status)
            self.assertNotIn('geometry_lonlat', result)
        connection.side_effect = None
        connection.return_value = BytesIO(b'{"features":[]}')
        self.assertEqual(self.request()['status'], 'PROVIDER_UNAVAILABLE')
        self.provider['features'][0]['geometry']['coordinates'] = [self.start, [7, 47.5]]
        connection.return_value = BytesIO(json.dumps(self.provider).encode())
        self.assertEqual(self.request()['status'], 'NO_ROUTE')


if __name__ == '__main__':
    unittest.main()
