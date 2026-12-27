#!/usr/bin/env python3
"""Exercise the live API using explicitly SIMULATED signals, never RF proof."""
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://127.0.0.1:8765'
OUT = ROOT / 'data/validation/search_map_20261216'

def call(path, body=None):
    req = Request(BASE+path, data=json.dumps(body).encode() if body is not None else None,
                  headers={'Content-Type':'application/json'})
    with urlopen(req, timeout=30) as r:
        return json.load(r)

def run():
    OUT.mkdir(parents=True,exist_ok=True)
    mission = call('/api/search-missions',{'mode':'SIMULATED','label':'TEST LOGICIEL · deux sources synthétiques',
        'bounds':{'min_x_m':-5,'max_x_m':15,'min_y_m':-5,'max_y_m':15},
        'anchor':{'latitude_deg':47.51,'longitude_deg':6.8,'accuracy_m':2,'x_axis_bearing_deg':90}})
    ident = mission['id']
    targets = {'synthetic-ap-a':(3,4),'synthetic-ap-b':(9,2)}
    def measure(x,y,purpose,distances=None):
        rows=[]
        for source,(tx,ty) in targets.items():
            distance = distances if distances is not None else math.hypot(x-tx,y-ty)
            rows.append({'mode':'SIMULATED','source_id':source,'source_kind':'WIFI_ACCESS_POINT',
                'power_db':-35-20*math.log10(max(.1,distance)),'scatter_db':1,
                'captured_utc':datetime.now(timezone.utc).isoformat(),
                'configuration_key':'SYNTHETIC_FIXED','quality':{'eligible':True}})
        return call('/api/search-missions/measure',{'id':ident,'position':{'x_m':x,'y_m':y,'accuracy_m':.1},
            'modules':['WIFI'],'purpose':purpose,'observations':rows})
    for distance in (1,2,4):
        current=measure(-distance,-distance,'CALIBRATION',distance)
        for row in current['events'][-2:]:
            call('/api/search-missions/calibration',{'id':ident,'observation_id':row['id'],'known_distance_m':distance})
    for x,y in ((0,0),(8,0),(0,9),(9,9)):
        current=measure(x,y,'VALIDATION')
    before=[s['zone']['estimate'] for s in current['sources']]
    for source,(x,y) in targets.items():
        current=call('/api/search-missions/truth',{'id':ident,'source_id':source,'position':{'x_m':x,'y_m':y,'accuracy_m':.1}})
    assert [s['zone']['estimate'] for s in current['sources']]==before,'Truth leaked into fitting'
    assert len(current['sources'])==2 and len(current['zones'])==2
    assert current['human_presence']=='UNKNOWN'
    assert all(s['evaluation']['error_m']<.1 for s in current['sources'])
    report=call('/api/search-missions/report?id='+ident)
    (OUT/'http_pipeline.json').write_text(json.dumps({'mode':'SIMULATED','physical_rf_validation':False,
        'reproduce':'python experiments/validate_search_mission_http.py','mission_id':ident,
        'sources':current['sources'],'events':len(current['events']),
        'truth_did_not_change_estimates':True,'reports':report['paths']},indent=2))
    print(json.dumps({'mode':'SIMULATED','id':ident,'sources':len(current['sources']),'zones':len(current['zones']),
                      'physical_rf_validation':False}))

if __name__=='__main__':run()
