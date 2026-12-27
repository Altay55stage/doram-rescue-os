import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'services/localization-engine'))
from rescue_navigation import RescueNavigation, ROUTE_BASE, MAX_BYTES, fetch_route_json, project


def origin(**changes):
    return dict(dict(mode='REAL', latitude_deg=48.85, longitude_deg=2.35,
        frame_id='local-test', provenance='OPERATOR_DECLARED', accuracy_m=3), **changes)


def team(**changes):
    return dict(dict(mode='REAL', latitude_deg=48.85, longitude_deg=2.35,
        timestamp_s=100, provenance='MEASURED_TELEMETRY', accuracy_m=5), **changes)


def mission():
    return {'mode':'REAL', 'frame_id':'local-test', 'poses':[
        dict(mode='REAL', frame_id='local-test', x_m=10,y_m=15,timestamp_s=100,position_sigma_m=2)],
        'zones':[dict(mode='REAL',frame_id='local-test',source_key='source-1',
            source_association='CONTROLLED_REFERENCE', association_verification='OPERATOR_DECLARED_NOT_INDEPENDENTLY_VERIFIED',
            last_timestamp_s=100,localization=dict(status='ESTIMATED',position={'x_m':50,'y_m':30},
                ellipse_95_axes_m=[4,8],ellipse_vectors=[[1,0],[0,1]]))]}


def response():
    start=[2.35,48.85]
    target=project(origin(),50,30)
    end=[target['longitude_deg']+.0001,target['latitude_deg']]
    return {'code':'Ok','waypoints':[{'location':start},{'location':end}],
        'routes':[{'distance':90,'duration':65,'geometry':{'type':'LineString','coordinates':[start,[2.3502,48.8501],end]},
            'legs':[{'steps':[{'name':'Chemin test','distance':90,'duration':65,'maneuver':{'type':'turn','modifier':'left'}}]}]}]}


class RescueNavigationTests(unittest.TestCase):
    def nav(self, fetcher=None):
        nav=RescueNavigation(route_fetcher=fetcher,clock=lambda:100)
        nav.set_origin(origin());nav.set_team(team());return nav

    def test_georeference_separates_receiver_source_and_rescuer_without_person_probability(self):
        nav=self.nav();s=nav.snapshot(mission())
        self.assertEqual(s['status'],'GEOREFERENCED_EVIDENCE')
        self.assertEqual(s['frame_id'],'local-test')
        self.assertEqual(s['receiver_positions'][0]['role'],'RECEIVER_POSITION_ONLY')
        target=s['targets'][0]
        self.assertGreater(target['latitude_deg'],s['team']['latitude_deg'])
        self.assertGreater(target['longitude_deg'],s['team']['longitude_deg'])
        self.assertEqual(len(target['ellipse_geojson']['coordinates'][0]),65)
        self.assertIsNone(target['human_probability']);self.assertIsNone(s['human_probability'])
        self.assertEqual(target['origin_accuracy_m'],3)
        self.assertEqual(target['temporal_status'],'RECENT')
        historical=RescueNavigation(clock=lambda:2000);historical.set_origin(origin())
        self.assertEqual(historical.snapshot(mission())['targets'][0]['temporal_status'],'HISTORICAL_OR_UNSYNCHRONIZED')
        self.assertIn('additional',target['uncertainty_note'])
        s['targets'].clear();self.assertEqual(len(nav.snapshot(mission())['targets']),1)
        json.dumps(s,allow_nan=False)

    def test_missing_anchor_frame_mismatch_and_simulation_never_project(self):
        nav=RescueNavigation(clock=lambda:100)
        self.assertEqual(nav.snapshot(mission())['frame_id'],'local-test')
        self.assertEqual(nav.snapshot(mission())['targets'],[])
        nav.set_origin(origin(frame_id='other'))
        self.assertEqual(nav.snapshot(mission())['status'],'FRAME_MISMATCH')
        nav.set_origin(origin())
        for change in [lambda m:m.update(mode='SIMULATED'),lambda m:m['zones'][0].update(mode='SIMULATED'),
                       lambda m:m['zones'][0].update(frame_id='other'),lambda m:m['zones'][0]['localization']['position'].update(x_m=30000),
                       lambda m:m['zones'][0]['localization'].update(ellipse_vectors=[[1,1],[1,1]]),
                       lambda m:m['zones'][0]['localization']['position'].update(x_m=float('nan'))]:
            m=mission();change(m)
            with self.subTest(m=m):self.assertEqual(nav.snapshot(m)['targets'],[])

    def test_invalid_locations_and_unsupported_projection_rejected(self):
        nav=self.nav()
        for field,value in [('mode','SIMULATED'),('latitude_deg',90),('latitude_deg',float('nan')),
                            ('longitude_deg',181),('accuracy_m',True),('accuracy_m',None),('provenance','IP_GUESS')]:
            with self.subTest(field=field,value=value),self.assertRaises(ValueError):nav.set_origin(origin(**{field:value}))
        with self.assertRaises(ValueError):nav.set_team(team(timestamp_s=106))
        with self.assertRaises(ValueError):project(origin(),20000,20000)
        with self.assertRaises(ValueError):nav.plan('source-1',mission(),fetch_route='true')

    def test_no_implicit_routing_no_stale_rescuer_route_and_no_fake_fallback(self):
        calls=[]
        nav=self.nav(lambda url:calls.append(url))
        out=nav.plan('source-1',mission())
        self.assertEqual(calls,[]);self.assertEqual(out['route']['reason'],'ROUTE_NOT_REQUESTED')
        self.assertGreater(out['straight_line']['distance_m'],40)
        self.assertEqual(out['straight_line']['semantics'],'STRAIGHT_LINE_NOT_A_PATH')
        self.assertIsNone(out['route']['geometry']);self.assertIsNone(out['human_probability'])
        self.assertEqual(nav.plan('missing',mission(),True)['route']['reason'],'NO_GEOREFERENCED_TARGET')
        nav=RescueNavigation(clock=lambda:500)
        nav.set_origin(origin());nav.set_team(team())
        self.assertEqual(nav.plan('source-1',mission(),True)['route']['reason'],'NO_RECENT_RESCUER_POSITION')

    def test_route_uses_foot_endpoint_reports_last_gap_and_caches(self):
        calls=[]
        def fetch(url):calls.append(url);return response()
        nav=self.nav(fetch)
        out=nav.plan('source-1',mission(),True);r=out['route']
        self.assertEqual(r['status'],'AVAILABLE');self.assertEqual(r['profile'],'FOOT')
        self.assertTrue(calls[0].startswith(ROUTE_BASE));self.assertIn('radiuses=100;100',calls[0])
        self.assertGreater(r['end_gap_m'],5);self.assertLess(r['end_gap_m'],10)
        self.assertEqual(r['initial_approach']['status'],'UNVERIFIED_NOT_A_ROUTE')
        self.assertEqual(r['final_approach']['status'],'UNVERIFIED_NOT_A_ROUTE')
        self.assertNotEqual(r['geometry']['coordinates'][-1],r['final_approach']['geometry']['coordinates'][-1])
        self.assertEqual(r['steps'][0]['modifier'],'left')
        self.assertTrue(nav.plan('source-1',mission(),True)['route']['cached']);self.assertEqual(len(calls),1)
        out['route']['geometry']['coordinates'][0][0]=99
        self.assertEqual(nav.plan('source-1',mission(),True)['route']['geometry']['coordinates'][0][0],2.35)
        nav.set_team(team(latitude_deg=48.85001))
        self.assertEqual(nav.plan('source-1',mission(),True)['route']['reason'],'ROUTING_RATE_LIMIT')

    def test_malformed_or_unavailable_provider_never_yields_route(self):
        def broken(url):raise OSError('offline')
        self.assertEqual(self.nav(broken).plan('source-1',mission(),True)['route']['status'],'NOT_AVAILABLE')
        variants=[lambda r:r.update(code='NoRoute'),lambda r:r['routes'][0]['geometry'].update(type='Polygon'),
                  lambda r:r['routes'][0]['geometry']['coordinates'][1].__setitem__(0,float('nan')),
                  lambda r:r['waypoints'][1].update(location=[4,50]),
                  lambda r:r['routes'][0].update(duration=True),
                  lambda r:r.update(routes=None), lambda r:r.update(routes=[None]),
                  lambda r:r['routes'][0].update(geometry=[]),
                  lambda r:r.update(waypoints=[None,None]),
                  lambda r:r['routes'][0].update(legs=[None]),
                  lambda r:r['routes'][0]['legs'][0].update(steps=[None]),
                  lambda r:r['routes'][0]['legs'][0]['steps'][0].update(maneuver=[])]
        for mutate in variants:
            r=response();mutate(r)
            with self.subTest(r=r):
                out=self.nav(lambda url:r).plan('source-1',mission(),True)
                self.assertEqual(out['route']['status'],'NOT_AVAILABLE');self.assertIsNone(out['route']['geometry'])
                self.assertIsNotNone(out['straight_line'])

    def test_transport_bounds_and_fixed_host(self):
        with self.assertRaises(ValueError):fetch_route_json('https://example.com')
        class Resp:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,count):
                self.count=count;return b'x'*(MAX_BYTES+1)
        class Opener:
            def open(self,*args,**kwargs):return Resp()
        with patch('rescue_navigation.build_opener',return_value=Opener()),self.assertRaises(ValueError):
            fetch_route_json(ROUTE_BASE+'2,48;2,49')


if __name__=='__main__':unittest.main()
