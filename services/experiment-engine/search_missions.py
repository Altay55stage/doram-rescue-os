"""Persistent multi-source RF experiments. No hardware commands or human inference."""
from pathlib import Path
from datetime import datetime, timezone
import copy
import hashlib
import html
import json
import math
import re
import threading
import uuid
from runtime import utc, write_json
from search_zones import estimate_source, evaluate_estimate, initial_uncertainty_zone
from capture_binding import bound_ble_advertising
from map_warm_cold import map_warm_cold


def number(v, lower=-100000, upper=100000):
    if isinstance(v, bool): raise ValueError('Nombre requis')
    v = float(v)
    if not math.isfinite(v) or not lower <= v <= upper: raise ValueError('Valeur hors limites')
    return v


def pose(p):
    return {'x_m': number(p['x_m']), 'y_m': number(p['y_m']),
            'accuracy_m': number(p.get('accuracy_m', 1), 0, 1000),
            'provenance': 'OPERATOR_DECLARED'}


def instant(t):
    try:
        when = datetime.fromisoformat(t.replace('Z', '+00:00'))
        return when if when.utcoffset() is not None else None
    except (ValueError, TypeError, AttributeError):
        return None


def fresh(t, seconds=45):
    when = instant(t)
    return when is not None and -2 <= (datetime.now(timezone.utc) - when).total_seconds() <= seconds


def radio_metadata(sensor, power, *, frequency=None, channel=None, announced_width=None, duration=None):
    units = {'WIFI': 'dBm', 'BLE_NATIVE': 'dBm', 'PLUTO_SDR': 'dB_RELATIVE', 'USRP_B200MINI': 'dBFS'}
    return {'sensor': sensor, 'power_unit': units[sensor] if power is not None else None,
            'calibration': 'UNVERIFIED', 'frequency_hz': frequency, 'channel': channel,
            'announced_width_hz': announced_width, 'measured_width_hz': None, 'duration_s': duration}


class SearchMissions:
    def __init__(self, root):
        self.root = Path(root)
        self.folder = self.root/'data/search_missions'
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def _path(self, ident):
        if not isinstance(ident,str) or not re.fullmatch(r'search_[0-9a-f]{32}',ident): raise ValueError('Mission invalide')
        return self.folder/(ident+'.json')

    def _load(self, ident=None):
        if ident is None:
            paths = sorted(self.folder.glob('search_*.json'),key=lambda p:p.stat().st_mtime)
            if not paths: return None
            return json.loads(paths[-1].read_text())
        p = self._path(ident)
        if not p.exists(): raise ValueError('Mission inconnue')
        return json.loads(p.read_text())

    def _save(self, m): write_json(self._path(m['id']),m)

    def list_missions(self):
        """Recent persisted missions, without recalculating their estimates."""
        with self.lock:
            paths = sorted(self.folder.glob('search_*.json'), key=lambda p:p.stat().st_mtime, reverse=True)[:50]
            return [{key: value for key, value in json.loads(p.read_text()).items()
                     if key in ('id', 'mode', 'label', 'created_utc', 'source_mission_id')}
                    for p in paths]

    def create(self, config):
        if set(config)-{'mode','label','bounds','anchor','source_mission_id','mission_constraints'}: raise ValueError('Paramètre de mission inconnu')
        mode = config.get('mode','REAL')
        if mode not in ('REAL','REPLAY','SIMULATED'): raise ValueError('Mode invalide')
        constraints=config.get('mission_constraints',{})
        if not isinstance(constraints,dict) or set(constraints)-{'search_relevance','justification'}: raise ValueError('Contrainte inconnue')
        relevance=number(constraints.get('search_relevance',0),0,1)
        justification=str(constraints.get('justification','')).strip()[:2000]
        if relevance and not justification: raise ValueError('Justification de mission requise')
        constraints={'search_relevance':relevance,'justification':justification,'provenance':'OPERATOR_CONSTRAINT_NOT_HUMAN_PROBABILITY'}
        if mode=='REPLAY':
            if not config.get('source_mission_id'): raise ValueError('Mission REAL source requise')
            with self.lock: original=self._load(config.get('source_mission_id'))
            if not original or original['mode']!='REAL': raise ValueError('Mission REAL archivée requise')
            m=copy.deepcopy(original)
            m.update(id='search_'+uuid.uuid4().hex,mode='REPLAY',original_mode='REAL',source_mission_id=original['id'],
                     replay_created_utc=utc(),mission_constraints=constraints)
            for row in m['events']+m['calibration']:
                row.update(mode='REPLAY',original_mode='REAL',original_mission_id=original['id'])
            with self.lock:self._save(m)
            return self.snapshot(m['id'])
        b=config.get('bounds',{'min_x_m':-20,'max_x_m':20,'min_y_m':-20,'max_y_m':20})
        b={k:number(b[k]) for k in ('min_x_m','max_x_m','min_y_m','max_y_m')}
        if b['min_x_m']>=b['max_x_m'] or b['min_y_m']>=b['max_y_m']: raise ValueError('Zone invalide')
        anchor=None
        if config.get('anchor'):
            a=config['anchor']
            anchor={'latitude_deg':number(a['latitude_deg'],-85,85),'longitude_deg':number(a['longitude_deg'],-180,180),
                    'accuracy_m':number(a.get('accuracy_m',10),0,10000),'x_axis_bearing_deg':number(a.get('x_axis_bearing_deg',90),0,360),
                    'provenance':'OPERATOR_DECLARED'}
        m={'id':'search_'+uuid.uuid4().hex,'mode':mode,'label':str(config.get('label','Recherche'))[:160],
           'created_utc':utc(),'mission_constraints':constraints,'bounds':b,'anchor':anchor,'events':[],'track':[],'calibration':[],
           'truth':{},'confirmations':{},'audit':[],'seen':[],'incidents':[]}
        with self.lock: self._save(m)
        return self.snapshot(m['id'])

    def validate_collect(self, ident, payload):
        with self.lock: m=self._load(ident)
        if m['mode']=='REPLAY': raise ValueError('Positions et mesures archivées immuables en REPLAY')
        pose(payload['position'])
        modules=payload.get('modules',['WIFI'])
        if not isinstance(modules,list) or not modules or any(k not in ('WIFI','BLUETOOTH','SDR') for k in modules): raise ValueError('Modules invalides')
        if payload.get('purpose','VALIDATION') not in ('VALIDATION','CALIBRATION'): raise ValueError('Usage invalide')
        if m['mode']=='REAL' and any(k not in ('id','position','modules','purpose') for k in payload): raise ValueError('Mesures REAL exclusivement serveur')
        return {'mode':m['mode'],'modules':modules}

    def collect(self, ident, payload, *, wifi=None, native=None, radio=None, decoded=None, sensor_states=None,
                receiver_provenance=None):
        self.validate_collect(ident,payload)
        with self.lock:
            m=self._load(ident); p=pose(payload['position']); purpose=payload.get('purpose','VALIDATION')
            if m['mode'] == 'REAL' and receiver_provenance in ('MEASURED_TELEMETRY', 'BROWSER_STATION_GEOLOCATION'):
                p['provenance'] = receiver_provenance
            if purpose not in ('VALIDATION','CALIBRATION'): raise ValueError('Usage invalide')
            modules=payload.get('modules',['WIFI'])
            if not isinstance(modules,list) or not modules or any(k not in ('WIFI','BLUETOOTH','SDR') for k in modules): raise ValueError('Modules invalides')
            if len(payload.get('observations',[]))>200 or len(m['events'])>=20000 or len(m['track'])>=20000: raise ValueError('Limite de mesures atteinte')
            rows=[]; stamp=utc();m.setdefault('incidents',[])
            if m['mode']=='REAL':
                if 'observations' in payload: raise ValueError('Mesures REAL exclusivement serveur')
                if 'WIFI' in modules and wifi:
                    w=wifi; b=w.get('bssid'); samples=w.get('samples',[])
                    valid=(w.get('mode')=='REAL' and w.get('guidance_eligible') is True and w.get('status')=='OBSERVED'
                           and isinstance(b,str) and re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}',b)
                           and len(samples)>=5 and fresh(w.get('ended_utc'))
                           and all(s.get('bssid')==b and s.get('bssid_after_read')==b and s.get('connected') is True
                                   and s.get('channel')==w.get('channel') and fresh(s.get('read_utc')) for s in samples)
                           and len({s.get('rssi_dbm') for s in samples})>1)
                    identity_known=bool(isinstance(b,str) and re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}',b) and samples and all(s.get('bssid')==b and s.get('bssid_after_read')==b for s in samples))
                    prior=next((r.get('source_id') for r in reversed(m['events']) if r.get('source_kind')=='WIFI_ACCESS_POINT' and r.get('source_id')),None)
                    current='wifi:'+b.lower() if identity_known else None
                    if prior and current and prior!=current: m['audit'].append({'action':'BSSID_CHANGED','utc':stamp,'previous':prior,'current':current})
                    rows.append({'source_id':current,'source_kind':'WIFI_ACCESS_POINT','protocol':'WIFI',
                        'captured_utc':w.get('ended_utc',stamp),'power_db':w.get('rssi_dbm'),'scatter_db':w.get('scatter_db',0),
                        'configuration_key':json.dumps(['CoreWLAN',w.get('frequency_hz'),w.get('announced_width_hz')]),
                        **radio_metadata('WIFI', w.get('rssi_dbm'), frequency=w.get('frequency_hz'),
                                         channel=w.get('channel'), announced_width=w.get('announced_width_hz')),
                        'timestamp_scope':'GETTER_READ_TIME_NOT_RF_SAMPLE_TIME',
                        'quality':{'eligible':bool(valid),'reason':w.get('reason',w.get('status'))},'evidence':w})
                if 'WIFI' in modules and native and native.get('mode') == 'REAL' and native.get('include_wifi_cache') is True:
                    scope = native.get('identity_scope') or native.get('created_utc')
                    for d in native.get('devices', []):
                        if d.get('kind') != 'WIFI_ACCESS_POINT':
                            continue
                        pseudonym = d.get('id')
                        known = scope and d.get('identity_redacted_by_os') is False and isinstance(pseudonym, str) and re.fullmatch(r'[0-9a-f]{20}', pseudonym)
                        rows.append({'source_id': f'wifi-cache:{scope}:{pseudonym}' if known else None,
                            'source_kind': 'WIFI_ACCESS_POINT_CACHE', 'protocol': 'WIFI', 'position': None, 'captured_utc': None,
                            'retrieved_utc': d.get('observed_at_utc'), 'timestamp_scope': 'CACHE_READ_TIME_NOT_RF_SAMPLE_TIME',
                            'power_db': d.get('rssi_dbm'), 'configuration_key': 'COREWLAN_CACHED_SCAN_RESULTS',
                            **radio_metadata('WIFI', d.get('rssi_dbm'), frequency=d.get('frequency_hz'),
                                             channel=d.get('channel'), announced_width=d.get('announced_width_hz')),
                            'quality': {'eligible': False, 'reason': 'Cache système : heure et position de la mesure RF inconnues.'},
                            'evidence': dict(d, identity_scope=scope)})
                if 'BLUETOOTH' in modules and native and native.get('mode')=='REAL':
                    scope=native.get('identity_scope') or native.get('created_utc')
                    for d in native.get('devices',[]):
                        if d.get('kind')!='BLE_ADVERTISER': continue
                        t=d.get('last_seen_utc') or d.get('observed_at_utc')
                        valid=bool(scope and d.get('id') and fresh(t,5))
                        rows.append({'source_id':'ble:'+str(scope)+':'+str(d.get('id')) if valid else None,
                            'source_kind':'BLE_ADVERTISER','protocol':'BLE','captured_utc':t,'power_db':d.get('rssi_dbm'),
                            'timestamp_scope':'COREBLUETOOTH_CALLBACK_TIME','position':p if valid else None,
                            'scatter_db':0,'configuration_key':'COREBLUETOOTH_UNCALIBRATED',
                            **radio_metadata('BLE_NATIVE', d.get('rssi_dbm')),
                            'quality':{'eligible':False, 'reason':'Annonce BLE décodée ; mesures répétées et dispersion à chaque position non démontrées'},'evidence':dict(d,identity_scope=scope)})
                if 'SDR' in modules and radio:
                    latest=radio.get('latest') or {}
                    captured=latest.get('captured_utc')
                    request_start=instant(radio.get('measurement_started_utc'))
                    valid_capture=bool(request_start and fresh(captured) and radio.get('stale') is False
                        and radio.get('mode', 'REAL') == 'REAL' and latest.get('mode', 'REAL') == 'REAL'
                        and radio.get('status') != 'ERROR' and not radio.get('last_error')
                        and instant(captured) >= request_start)
                    if valid_capture:
                        settings = latest.get('settings') or {}
                        sha256 = latest.get('iq_sha256')
                        receiver = 'USRP_B200MINI' if (latest.get('receiver_sensor') or radio.get('receiver_sensor')) == 'USRP_B200MINI' else 'PLUTO_SDR'
                        duration = latest.get('nominal_duration_s')
                        samples, rate = latest.get('samples'), settings.get('sample_rate_sps')
                        if duration is None and type(samples) is int and samples > 0 and type(rate) in (float, int) and rate > 0:
                            duration = samples / rate
                        candidates = [{'frequency_hz': c.get('center_hz'),
                                       'measured_width_hz': c.get('width_hz') if c.get('bandwidth_valid') is True else None,
                                       'width_definition': c.get('width_definition'),
                                       'relative_power_db': c.get('above_floor_db'),
                                       'power_reference': 'ABOVE_ESTIMATED_NOISE_FLOOR',
                                       'duration_s': c.get('duration_s'), 'protocol': 'UNKNOWN'}
                                      for c in latest.get('candidates') or []]
                        protocol_evidence = None
                        if receiver == 'PLUTO_SDR' and isinstance(sha256, str) and re.fullmatch(r'[0-9a-f]{64}', sha256):
                            protocol_evidence = bound_ble_advertising(decoded, latest, sha256)
                        rows.append({'source_id':None,'source_kind':'RF_ENERGY','protocol':'UNKNOWN','captured_utc':captured,
                            'timestamp_scope':'RECEIVER_HOST_CAPTURE_START',
                            'power_db':latest.get('power_relative_db'),
                            **radio_metadata(receiver, latest.get('power_relative_db'), frequency=settings.get('frequency_hz'),
                                             duration=duration),
                            'duration_scope':'NOMINAL_FROM_SAMPLE_COUNT_AND_RATE' if duration is not None else None,
                            'receiver_bandwidth_hz':settings.get('rf_bandwidth_hz', settings.get('bandwidth_hz')),
                            'receiver_quality':latest.get('quality'),
                            'capture_sha256':sha256, 'spectral_candidates':candidates,
                            'raw_data_path':latest.get('iq_path'), 'raw_data_retention':latest.get('raw_iq_retention'),
                            'quality':{'eligible':False,'reason':'Énergie RF sans identité et puissance par source démontrées'},
                            **({'decoded': protocol_evidence} if protocol_evidence else {}), 'evidence':latest})
                    else:
                        m['incidents'].append({'utc':stamp,'module':'SDR','status':'NO_CURRENT_CAPTURE_AT_DECLARED_POSITION'})
            else:
                for r in payload.get('observations',[]):
                    if r.get('mode')!=m['mode']: raise ValueError('Modes incompatibles')
                    if r.get('source_id') is not None and (not isinstance(r['source_id'],str) or not r['source_id'].strip()): raise ValueError('Identité de source invalide')
                    rows.append(copy.deepcopy(r))
            if not rows: m['incidents'].append({'utc':stamp,'modules':modules,'status':'NO_ADMISSIBLE_SERVER_OBSERVATION'})
            for r in rows:
                evidence=r.pop('evidence',copy.deepcopy(r))
                raw=json.dumps(evidence,sort_keys=True,allow_nan=False).encode()
                digest=hashlib.sha256(raw).hexdigest()
                if digest in m['seen']:
                    if r.get('decoded'):
                        existing = next(event for event in m['events'] if event['evidence_sha256'] == digest)
                        existing.setdefault('decoded', r['decoded'])
                    continue
                if r.get('power_db') is not None: r['power_db']=number(r['power_db'],-200,100)
                r['scatter_db']=number(r.get('scatter_db',0),0,100)
                association = 'UNKNOWN'
                if r.get('source_id'):
                    association = 'SCOPED_CACHE_PSEUDONYM' if r.get('source_kind') == 'WIFI_ACCESS_POINT_CACHE' else 'EXACT_RADIO_IDENTITY'
                r.update(id=uuid.uuid4().hex,mode=m['mode'],position=r.get('position',p) if m['mode']=='REAL' else p,
                         purpose=purpose,evidence_sha256=digest,association=association)
                ep=self.folder/(digest+'.evidence.json'); write_json(ep,evidence)
                r['evidence_path']=str(ep.relative_to(self.root))
                m['events'].append(r);m['seen'].append(digest)
            m['track'].append(dict(p,captured_utc=stamp,position=p))
            m['audit'].append({'action':'COLLECT','utc':stamp,'modules':modules,'purpose':purpose,
                               'position':p,'sensor_states':copy.deepcopy(sensor_states)})
            self._save(m)
            return self.snapshot(ident)

    def calibrate(self, ident, payload):
        if set(payload)-{'id','observation_id','known_distance_m'}: raise ValueError('Paramètre inconnu')
        with self.lock:
            m=self._load(ident); row=next((r for r in m['events'] if r['id']==payload['observation_id']),None)
            if not row or row['purpose']!='CALIBRATION' or not row.get('source_id') or row['quality'].get('eligible') is not True: raise ValueError('Observation de calibration admissible requise')
            r=copy.deepcopy(row);r['known_distance_m']=number(payload['known_distance_m'],.05,10000)
            m['calibration']=[c for c in m['calibration'] if c['id']!=r['id']]+[r]
            self._save(m);return self.snapshot(ident)

    def set_truth(self, ident, payload):
        if set(payload)-{'id','source_id','position'}: raise ValueError('Paramètre inconnu')
        with self.lock:
            m=self._load(ident)
            if payload['source_id'] not in {r.get('source_id') for r in m['events']}: raise ValueError('Source inconnue')
            m['truth'][payload['source_id']]=pose(payload['position']);self._save(m);return self.snapshot(ident)

    def confirm(self, ident, payload):
        if set(payload)-{'id','source_id','status','note'}: raise ValueError('Paramètre inconnu')
        with self.lock:
            m=self._load(ident);status=payload['status']
            if status not in ('CONFIRMED','REJECTED','UNKNOWN') or not str(payload.get('note','')).strip(): raise ValueError('Statut et preuve humaine requis')
            if payload['source_id'] not in {r.get('source_id') for r in m['events']}: raise ValueError('Source inconnue')
            m['confirmations'][payload['source_id']]={'status':status,'note':str(payload['note'])[:2000],'utc':utc(),'provenance':'EXPLICIT_OPERATOR_CONFIRMATION'}
            self._save(m);return self.snapshot(ident)

    def snapshot(self, ident=None):
        with self.lock: m=self._load(ident)
        if not m: return {'status':'IDLE','sources':[],'events':[],'track':[],'zones':[]}
        sources=[]
        for source in sorted({r['source_id'] for r in m['events'] if r.get('source_id')}):
            allrows=[r for r in m['events'] if r.get('source_id')==source]
            rows=[r for r in allrows if r['purpose']=='VALIDATION']
            # Different channels/configurations are never pooled for a range model.
            config=allrows[-1].get('configuration_key')
            excluded={}
            selected=[]
            for r in rows:
                reason=None
                if r.get('configuration_key')!=config: reason='OTHER_CONFIGURATION'
                elif r.get('quality',{}).get('eligible') is not True: reason='QUALITY_INELIGIBLE'
                elif m['mode']=='REAL' and not fresh(r.get('captured_utc'),120): reason='STALE_OR_FUTURE'
                if reason: excluded[reason]=excluded.get(reason,0)+1
                else: selected.append(r)
            z=estimate_source(selected,m['calibration'],mission_constraints=m.get('mission_constraints'))
            sources.append({'id':source,'source_id':source,'source_kind':allrows[-1].get('source_kind','UNKNOWN'),
                'last_detection_utc':allrows[-1]['captured_utc'],'quality':allrows[-1]['quality'],
                'excluded_count':sum(excluded.values()),'excluded_by_reason':excluded,
                'freshness':({'REAL':'CURRENT_ELIGIBLE','REPLAY':'REPLAY_ARCHIVED_ELIGIBLE','SIMULATED':'SIMULATED_ELIGIBLE'}[m['mode']] if selected else 'NO_ELIGIBLE_MEASUREMENTS'),
                'positions':len({(r['position']['x_m'],r['position']['y_m']) for r in selected}),
                'zone':z,'initial_zone':initial_uncertainty_zone(selected, m['calibration'])
                if m['mode']=='REAL' and z['status']!='ESTIMATED' else None,
                'human_presence':'UNKNOWN','confirmation':m['confirmations'].get(source,{'status':'UNKNOWN'}),
                'evaluation':evaluate_estimate(z,m['truth'][source]) if source in m['truth'] else {'status':'NO_INDEPENDENT_TRUTH','error_m':None}})
        return dict(m,status='ACTIVE',sources=sources,zones=[s['zone'] for s in sources if s['zone']['status']=='ESTIMATED'],
            map_guidance=map_warm_cold(m),
            human_presence='UNKNOWN',coverage={'scope':'VISITED_RECEIVER_POSITIONS_NOT_RF_SEARCH_COVERAGE',
                'remaining_area':'UNKNOWN','visited_positions':len({(p['x_m'],p['y_m']) for p in m['track']})})

    def report(self, ident):
        s=self.snapshot(ident);b=s['bounds'];w=max(1,b['max_x_m']-b['min_x_m']);h=max(1,b['max_y_m']-b['min_y_m'])
        def xy(p): return (30+540*(p['x_m']-b['min_x_m'])/w,570-540*(p['y_m']-b['min_y_m'])/h)
        items=[]
        if s['track']:
            route=' '.join('%g,%g'%xy(p) for p in s['track'])
            items.append('<polyline points="'+route+'" fill="none" stroke="#265e90"/>')
        for z in s['zones']:
            points=' '.join('%g,%g'%xy(p) for p in z['polygon'])
            items.append('<polygon points="'+points+'" fill="#d9efe8" stroke="#12634b"/>')
        for p in s['track']:
            x,y=xy(p);items.append(f'<circle cx="{x}" cy="{y}" r="3" fill="#265e90"/>')
        colors={'NEUTRAL':'#bcc5d0','TEPID':'#e4ae4f','HOT':'#e56944','COLD':'#4474d3'}
        for source in s['map_guidance']['sources']:
            for point in source['points']:
                x,y=xy(point['position'])
                label=html.escape(f"{source['source_id']} · {point['tone']} · {point['captured_utc']}")
                items.append(f'<circle cx="{x}" cy="{y}" r="4" fill="{colors[point["tone"]]}"><title>{label}</title></circle>')
        svg='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 620"><rect width="600" height="620" fill="white"/>'+''.join(items)+'<text x="30" y="590">X (m)</text><text x="5" y="20">Y (m)</text><text x="20" y="610">'+html.escape(s['mode'])+' · Repère local métrique · positions déclarées</text></svg>'
        limitations=['Présence humaine non déterminée.','Zone conditionnelle au modèle calibré ; intervalle de confiance non validé.',
                      'Positions déclarées et ancrage géographique déclarés, indépendants des mesures RF.',
                      'Le Wi-Fi connecté observe le point d’accès courant. Les entrées du cache Wi-Fi sont sans heure RF ni position.',
                      'BLE pseudonymisé : aucune fusion entre captures sans preuve. Énergie SDR non attribuée.',
                      'Couverture RF et zones effectivement fouillées non déterminées.']
        body='<html lang="fr"><meta charset="utf-8"><title>Rapport DORaM</title><h1>Recherche radio '+html.escape(s['mode'])+'</h1>'+svg+'<h2>Sources et résultats</h2><pre>'+html.escape(json.dumps(s['sources'],ensure_ascii=False,indent=2))+'</pre><h2>Repère, calibration, vérité indépendante et preuves</h2><pre>'+html.escape(json.dumps({k:s.get(k) for k in ('anchor','bounds','calibration','truth','events','audit','incidents','coverage','map_guidance')},ensure_ascii=False,indent=2))+'</pre><h2>Limites</h2><ul>'+''.join('<li>'+html.escape(x)+'</li>' for x in limitations)+'</ul></html>'
        folder=self.folder/'reports';folder.mkdir(exist_ok=True)
        prefix=folder/ident
        result={'snapshot':s,'limitations':limitations,'html':body,'svg':svg,'generated_utc':utc()}
        write_json(prefix.with_suffix('.json'),result)
        prefix.with_suffix('.html').write_text(body);prefix.with_suffix('.svg').write_text(svg)
        result['paths']={kind:str(prefix.with_suffix('.'+kind).relative_to(self.root)) for kind in ('json','html','svg')}
        return result
