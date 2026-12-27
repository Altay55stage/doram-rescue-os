"""Persistent local warm/cold search, with declared motion and no radio writes."""
from __future__ import annotations
import copy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import threading
import uuid
import numpy as np
from experiment_engine import atomic_json
from physical_experiments import PhysicalExperiments, label, number, timestamp
from map_warm_cold import compare_position_power

STATES = ('IDLE','SOURCE_SELECTION','BASELINE','MOVE_FORWARD','MEASURE','CONTINUE','RETURN_BEST','SWITCH_AXIS','TRY_LEFT','TRY_RIGHT','REFINE','SIGNAL_LOST','INCONCLUSIVE','COMPLETED')
MOVING = ('MOVE_FORWARD','CONTINUE','RETURN_BEST','TRY_LEFT','TRY_RIGHT')
LABELS = dict(zip(STATES, ('COMMENCER UNE RECHERCHE','CHOISIR UNE SOURCE','MESURER ICI','AVANCER','MESURER ICI','CONTINUER','REVENIR AU MEILLEUR POINT','CHANGER D’AXE','ESSAYER À GAUCHE','ESSAYER À DROITE','RÉDUIRE LE PAS','SIGNAL PERDU','MESURE INSUFFISANTE','ZONE CANDIDATE')))
def utc():
    return datetime.now(timezone.utc).isoformat()

class GuidedSearch:
    def __init__(self, root, physical_store=None):
        self.root=Path(root).resolve(); self.base=self.root/'data/guided_search'; self.base.mkdir(parents=True,exist_ok=True)
        self.physical=physical_store or PhysicalExperiments(root); self.lock=threading.RLock()
    def _path(self, ident):
        if not isinstance(ident,str) or not re.fullmatch(r'guided_[0-9a-f]{32}',ident): raise ValueError('Invalid guided search id')
        return self.base/(ident+'.json')
    def _load(self, ident):
        obj = json.loads(self._path(ident).read_text())
        # A persisted arrow must expire even when the browser merely reloads it.
        if obj.get('measurement_source') == 'NATIVE_WIFI':
            last = obj.get('wifi_last_read_utc')
            if last and obj.get('best') is not None and (datetime.now(timezone.utc)-timestamp(last)).total_seconds() > 60:
                obj.update(state='SIGNAL_LOST', target=None, best=None, last_measurement=None,
                    reason='Mesures Wi-Fi obsolètes ; rester immobile et mesurer de nouveau.',
                    measurement_started_utc=utc(), phase='FORWARD')
                obj.pop('comparison', None); obj.pop('after_return', None)
                obj['history'].append({'utc':utc(),'event':'WIFI_STALE','state':obj['state'],'position':copy.deepcopy(obj['position'])})
                atomic_json(self._path(ident), obj)
            return obj
        if obj['mode'] == 'REAL' and obj.get('best') is not None and obj['state'] != 'COMPLETED':
            guide = self.physical.guidance(obj['physical_session_id'], 'A')
            if guide.get('source_association') == 'NOT_ESTABLISHED':
                obj['history'].append({'utc': utc(), 'event': 'SOURCE_TRACK_LOST',
                    'state': 'SIGNAL_LOST', 'position': copy.deepcopy(obj['position']),
                    'cancelled_target': obj.get('target'), 'previous_best': obj.get('best')})
                obj.update(state='SIGNAL_LOST', target=None, best=None,
                    last_measurement=None, measurement_started_utc=utc(), phase='FORWARD',
                    reason=guide.get('reason') or 'Source perdue ; mesurer à nouveau sans se déplacer.',
                    updated_utc=utc())
                obj.pop('after_return', None)
                atomic_json(self._path(ident), obj)
        return obj
    def _save(self, obj, event):
        obj['updated_utc']=utc(); obj['history'].append({'utc':obj['updated_utc'],'event':event,'state':obj['state'],'position':copy.deepcopy(obj['position'])})
        if len(obj['history'])>2000: raise ValueError('Guided search limited to 2000 actions')
        atomic_json(self._path(obj['id']),obj); return self.snapshot(obj['id'])
    def create(self, config):
        if not isinstance(config,dict) or set(config)-{'mode','orientation_reference','heading_deg','step_m','measurement_source'}: raise ValueError('Explicit mode and declared orientation reference required')
        if config.get('mode') not in ('REAL','REPLAY','SIMULATED'): raise ValueError('Explicit mode required')
        measurement_source=config.get('measurement_source','SDR')
        if measurement_source not in ('SDR','NATIVE_WIFI'): raise ValueError('Unknown measurement source')
        if measurement_source == 'NATIVE_WIFI' and config['mode'] != 'REAL': raise ValueError('Native Wi-Fi requires REAL mode')
        reference=label(config.get('orientation_reference'),'orientation_reference',200)
        heading=number(config.get('heading_deg',0),'heading_deg',0,359.999999); step=number(config.get('step_m',2),'step_m',.5,10)
        angle=math.radians(heading); direction=[math.cos(angle),math.sin(angle)]
        obj={'id':'guided_'+uuid.uuid4().hex,'mode':config['mode'],'state':'SOURCE_SELECTION','created_utc':utc(),'physical_session_id':None,'orientation_reference':reference,'heading_deg':heading,'position':{'x_m':0.,'y_m':0.},'position_source':'OPERATOR_DECLARED_LOCAL_DISPLACEMENTS','step_m':step,'direction':direction,'initial_direction':direction,'target':None,'phase':'FORWARD','best':None,'last_measurement':None,'measurement_started_utc':None,'consumed_capture_sha256':[],'reason':'Choisir une source de laboratoire attribuable avant de se déplacer.','history':[],'drone_commands_enabled':False}
        obj['measurement_source']=measurement_source
        if measurement_source == 'NATIVE_WIFI':
            obj.update(state='BASELINE', measurement_started_utc=utc(), native_source=None, wifi_batches=[],
                reason='Rester immobile : relire cinq fois le RSSI du point d’accès connecté. Le BSSID doit être disponible.')
        with self.lock: return self._save(obj,'CREATED')
    def latest(self):
        paths=sorted(self.base.glob('guided_*.json'),key=lambda p:p.stat().st_mtime,reverse=True)
        return self.snapshot(paths[0].stem) if paths else self.snapshot()
    def snapshot(self, ident=None):
        if ident is None: return {'id':None,'state':'IDLE','label':LABELS['IDLE'],'target':None,'reason':'Aucune recherche commencée.','drone_commands_enabled':False}
        with self.lock:
            obj=self._load(ident); result=copy.deepcopy(obj); result['label']=LABELS[obj['state']]
            result['action_label']='JE SUIS ARRIVÉ' if obj['state'] in MOVING else 'MESURER ICI' if obj['state'] in ('BASELINE','MEASURE','INCONCLUSIVE','SIGNAL_LOST') else 'POURSUIVRE'
            result['position_notice']='Déplacements et orientation déclarés ; aucun GPS mesuré.'
            if obj.get('measurement_source') == 'NATIVE_WIFI':
                result['direction_status']='UNKNOWN_EXPLORATORY' if obj['state']=='MOVE_FORWARD' else 'RSSI_TREND' if obj['state'] in MOVING and obj.get('comparison',{}).get('significant') else 'UNKNOWN'
                if result['direction_status']=='UNKNOWN_EXPLORATORY':
                    result['label']='DÉPLACEMENT TEST'
                    power=(obj.get('last_measurement') or {}).get('power_db')
                    level=f' ({power:g} dBm)' if power is not None else ''
                    result['reason']=f'Point de référence enregistré{level}. Direction inconnue : tester {obj["step_m"]:g} m dans le repère déclaré, puis comparer. Si la box est déjà repérée, aucun déplacement supplémentaire n’est nécessaire. Le RSSI seul ne confirme ni distance ni arrivée.'
                result['source_id']=(obj.get('native_source') or {}).get('bssid') or 'Point d’accès connecté non identifié'
                result['observations']=sum(len(b.get('samples',[])) for b in obj['wifi_batches'])
                last=obj['wifi_batches'][-1] if obj['wifi_batches'] else {}
                result['last_wifi_batch']=copy.deepcopy(last)
                try:
                    here=last.get('position')==obj['position'] and timestamp(last['started_utc'])>=timestamp(obj['measurement_started_utc'])
                except (KeyError,ValueError,TypeError):
                    here=False
                result['captures_here']=len(last.get('samples',[])) if here else 0
                result['captures_required']=5
                result['guidance']={'A':{'label':LABELS[obj['state']],'reason':obj['reason']},
                    'B':{'status':'NOT_CALIBRATED','reason':'Pas de calibration métrique Wi-Fi.'},
                    'C':{'status':'NOT_CALIBRATED','reason':'Sélection active non étalonnée pour ce parcours.'}}
            elif obj['physical_session_id']:
                session=self.physical.snapshot(obj['physical_session_id']); result['source_id']=session['config']['source_id']
                result['guidance']={s:self.physical.guidance(session['id'],s) for s in ('A','B','C')}
                result['observations']=len(session['observations']); result['captures_here']=len(self._rows(obj,session)); result['captures_required']=3
            return result
    def select_source(self, ident, physical_session_id):
        with self.lock:
            obj=self._load(ident)
            if obj['state']!='SOURCE_SELECTION': raise ValueError('Start a new search to change source')
            session=self.physical.snapshot(physical_session_id); cfg=session['config']
            if session['mode']!=obj['mode'] or cfg['kind']!='LOCALIZATION': raise ValueError('Matching mode and LOCALIZATION session required')
            if not cfg.get('source_identity') or not cfg.get('tracking_band'): raise ValueError('Source identity evidence and a fixed tracking band required')
            obj.update(physical_session_id=physical_session_id,state='BASELINE',measurement_started_utc=utc(),reason='Garder le récepteur immobile et recueillir trois nouvelles captures attribuées.')
            return self._save(obj,'SOURCE_SELECTED')
    @staticmethod
    def _rows(obj,session):
        now = datetime.now(timezone.utc)
        return [r for r in session['observations'] if r.get('purpose','VALIDATION')=='VALIDATION'
                and r.get('position')==obj['position'] and 'power_db' in r
                and r.get('capture_sha256') not in obj['consumed_capture_sha256']
                and timestamp(r['captured_utc'])>=timestamp(obj['measurement_started_utc'])
                and (obj['mode'] != 'REAL' or -5 <= (now-timestamp(r['captured_utc'])).total_seconds() <= 60)]
    def measurement_request(self, ident):
        with self.lock:
            obj=self._load(ident)
            if obj['state'] not in ('BASELINE','MEASURE','INCONCLUSIVE','SIGNAL_LOST'): raise ValueError('Declare arrival before measuring')
            if obj.get('measurement_source') == 'NATIVE_WIFI':
                return {'measurement_source':'NATIVE_WIFI','position':copy.deepcopy(obj['position'])}
            session=self.physical.snapshot(obj['physical_session_id']); identity=session['config']['source_identity']
            return {'session_id':session['id'],'position':obj['position'],'purpose':'VALIDATION','source_attribution':{'method':{'CONTROLLED_FIXTURE':'CONTROLLED_ON_OFF','DECODED_IDENTIFIER':'DECODED_IDENTIFIER'}[identity['method']],'evidence':identity['evidence']}}
    def arrive(self, ident):
        with self.lock:
            obj=self._load(ident)
            if obj['state'] not in MOVING or obj['target'] is None: raise ValueError('No movement awaiting arrival')
            state=obj.pop('after_return','MEASURE') if obj['state']=='RETURN_BEST' else 'MEASURE'
            obj.update(position=obj['target'],target=None,measurement_started_utc=utc(),state=state,reason='Position déclarée enregistrée. Conserver l’orientation de référence.')
            return self._save(obj,'OPERATOR_DECLARED_ARRIVAL')
    @staticmethod
    def _propose(obj,state,direction=None,target=None):
        if direction is not None: obj['direction']=list(direction)
        obj['state']=state; obj['target']=target if target is not None else {k:round(obj['position'][k]+obj['step_m']*obj['direction'][i],6) for i,k in enumerate(('x_m','y_m'))}
        obj['reason']=f"{LABELS[state]} ; déplacement déclaré, pas {obj['step_m']:g} m. Garder l’antenne orientée comme au départ."
    def advance(self, ident):
        with self.lock:
            obj=self._load(ident)
            if obj['state']=='SWITCH_AXIS':
                dx,dy=obj['initial_direction']
                if obj['phase']=='RIGHT_PENDING':
                    obj['phase']='RIGHT'; self._propose(obj,'TRY_RIGHT',[dy,-dx])
                else:
                    obj['phase']='LEFT'; self._propose(obj,'TRY_LEFT',[-dy,dx])
                obj['axis_improved']=False
                # Restart the level comparison at the returned best point.
                obj['last_measurement']=copy.deepcopy(obj['best'])
                return self._save(obj,'PERPENDICULAR_AXIS_PROPOSED')
            if obj['state']=='REFINE':
                obj['step_m']/=2
                if obj['step_m']<.5:
                    obj.update(state='COMPLETED',target=None,reason='Meilleur point radio de ce parcours déclaré. Zone à inspecter ; aucune présence humaine ni précision métrique démontrée.')
                else:
                    obj['phase']='FORWARD'; obj['last_measurement']=copy.deepcopy(obj['best']); self._propose(obj,'MOVE_FORWARD',obj['initial_direction'])
                return self._save(obj,'STEP_REFINED')
            if obj.get('measurement_source') == 'NATIVE_WIFI': raise ValueError('Relire le Wi-Fi natif pour mesurer cette position')
            if obj['state'] not in ('BASELINE','MEASURE','INCONCLUSIVE','SIGNAL_LOST'): raise ValueError('Measure or confirm arrival before advancing')
            session=self.physical.snapshot(obj['physical_session_id']); guide=self.physical.guidance(session['id'],'A'); rows=self._rows(obj,session)
            recent_rows=sorted(rows,key=lambda r:timestamp(r['captured_utc']))[-3:]
            eligible=[r for r in recent_rows if r.get('source_attribution') and r.get('settings',{}).get('gain_mode')=='manual' and r.get('scatter_db',100)<=3]
            if guide.get('source_association')=='NOT_ESTABLISHED' or len(eligible)<3 or len(eligible)!=len(recent_rows):
                lost = obj['best'] is not None and guide.get('source_association')=='NOT_ESTABLISHED'
                obj.update(state='SIGNAL_LOST' if lost else 'INCONCLUSIVE',reason=guide.get('reason') or 'Trois captures fraîches et stables nécessaires.')
                return self._save(obj,'MEASUREMENT_REFUSED')
            recent=sorted(eligible,key=lambda r:timestamp(r['captured_utc']))[-3:]; levels=np.array([r['power_db'] for r in recent]); median=float(np.median(levels))
            scatter=max(1.5,max(r.get('scatter_db',100) for r in recent),1.4826*float(np.median(np.abs(levels-median))))
            if scatter>3:
                obj.update(state='INCONCLUSIVE',reason='Dispersion trop grande ; répéter sans déplacer le récepteur.'); return self._save(obj,'UNSTABLE_MEASUREMENT')
            measured={'position':copy.deepcopy(obj['position']),'power_db':median,'scatter_db':scatter,'captured_utc':recent[-1]['captured_utc'],'capture_sha256':[r['capture_sha256'] for r in recent]}
            return self._accept_measurement(obj, measured)

    def _accept_measurement(self, obj, measured):
        median=measured['power_db']; scatter=measured['scatter_db']; previous=obj['last_measurement']
        if previous is not None:
            obj['comparison']=compare_position_power(previous, measured)
            if not obj['comparison']['significant']:
                obj.update(state='INCONCLUSIVE',reason='Variation inférieure au seuil de bruit ; refaire les mesures ici.',measurement_started_utc=utc()); obj['consumed_capture_sha256'].extend(measured['capture_sha256']); return self._save(obj,'NON_SIGNIFICANT_CHANGE')
        obj['consumed_capture_sha256'].extend(measured['capture_sha256']); obj['last_measurement']=measured
        if obj['best'] is None or median>obj['best']['power_db']: obj['best']=copy.deepcopy(measured)
        if previous is None: self._propose(obj,'MOVE_FORWARD',obj['initial_direction'])
        elif median>previous['power_db']:
            if obj['phase'] in ('LEFT','RIGHT'): obj['axis_improved']=True
            self._propose(obj,'CONTINUE')
        else:
            try_opposite = obj['phase']=='LEFT' and not obj.get('axis_improved', False)
            after='SWITCH_AXIS' if obj['phase']=='FORWARD' or try_opposite else 'REFINE'
            if try_opposite: obj['phase']='RIGHT_PENDING'
            self._propose(obj,'RETURN_BEST',target=copy.deepcopy(obj['best']['position'])); obj['after_return']=after
        return self._save(obj,'MEASUREMENT_ACCEPTED')

    def record_wifi_measurement(self, ident, batch):
        """Consume only a server-collected CoreWLAN batch, never browser powers.

        Read timestamps prove repeated API calls, not RF freshness. Equal integer
        RSSI readings are conservatively refused even if the radio is stable.
        """
        with self.lock:
            obj=self._load(ident)
            if obj.get('measurement_source')!='NATIVE_WIFI': raise ValueError('Native Wi-Fi session required')
            if obj['state'] not in ('BASELINE','MEASURE','INCONCLUSIVE','SIGNAL_LOST'):
                raise ValueError('Declare arrival before measuring')
            if not isinstance(batch,dict) or batch.get('mode')!='REAL' or batch.get('source')!='NATIVE_CONNECTED_WIFI':
                raise ValueError('Server-native REAL batch required')
            samples=batch.get('samples',[])
            if not isinstance(samples,list) or len(samples)>20 or any(not isinstance(r,dict) for r in samples):
                raise ValueError('Bounded native samples required')
            # Keep complete attempts, including refusals and identity transitions.
            record=copy.deepcopy(batch)
            json.dumps(record,allow_nan=False)
            record.update(position=copy.deepcopy(obj['position']), position_source=obj['position_source'],
                received_utc=utc(), accepted=False)
            if len(obj['wifi_batches'])>=1000: raise ValueError('Wi-Fi search limited to 1000 batches')
            obj['wifi_batches'].append(record)
            def refuse(status, reason, hard=False):
                record.update(acceptance_status=status, refusal_reason=reason)
                obj.update(state='SIGNAL_LOST' if hard else 'INCONCLUSIVE',target=None,reason=reason)
                obj.pop('comparison',None)
                if hard:
                    obj.update(best=None,last_measurement=None,phase='FORWARD')
                    obj.pop('after_return',None)
                return self._save(obj,'WIFI_'+status)
            if obj.get('wifi_restart_required'):
                return refuse('RESTART_REQUIRED','BSSID ou canal modifié : commencer un nouveau parcours.',True)
            if batch.get('status') in ('ROAMING','CHANNEL_CHANGED') or any(r.get('identity_changed_during_read') is True or (r.get('bssid_after_read') is not None and r.get('bssid_after_read','').lower() != str(r.get('bssid','')).lower()) for r in samples):
                obj['wifi_restart_required']=True
                return refuse('ROAMING_OR_CHANNEL_CHANGED','BSSID ou canal modifié pendant la lecture : commencer un nouveau parcours.',True)
            if len(samples)<5:
                return refuse(str(batch.get('status','INCOMPLETE')),'Cinq lectures du point d’accès connecté sont nécessaires.',True)
            try:
                times=[timestamp(r['read_utc']) for r in samples]
                start=timestamp(batch['started_utc']); end=timestamp(batch['ended_utc'])
                now=datetime.now(timezone.utc)
                earliest=timestamp(obj['measurement_started_utc'])
                if (len(set(times))!=len(times) or times!=sorted(times) or times[0]<start or times[-1]>end
                        or start<earliest or (end-start).total_seconds()>20 or (end-start).total_seconds()<.5
                        or any((b-a).total_seconds()<.45 for a,b in zip(times,times[1:]))
                        or any(not -2 <= (now-t).total_seconds() <= 20 for t in times)):
                    return refuse('STALE','Mesures obsolètes, répétées ou antérieures au déplacement ; relire ici.')
                previous_reads={r['read_utc'] for old in obj['wifi_batches'][:-1] for r in old.get('samples',[]) if 'read_utc' in r}
                if any(r['read_utc'] in previous_reads for r in samples):
                    return refuse('DUPLICATE','Mesure non renouvelée : lectures déjà utilisées.')
                if any(r.get('connected') is not True for r in samples):
                    return refuse('DISCONNECTED','Wi-Fi déconnecté ; aucune direction disponible.',True)
                bssids=[r.get('bssid') for r in samples]; channels=[r.get('channel') for r in samples]
                if any(not isinstance(b,str) or not re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}',b) for b in bssids):
                    return refuse('IDENTITY_UNAVAILABLE','BSSID indisponible : source non vérifiable, guidage refusé.',True)
                bssids=[b.lower() for b in bssids]
                if any(type(c) is not int or not 1<=c<=233 for c in channels):
                    return refuse('CHANNEL_UNKNOWN','Canal inconnu ; comparaison refusée.',True)
                source={'bssid':bssids[0],'channel':channels[0]}
                if len(set(bssids))!=1 or (obj['native_source'] and obj['native_source']['bssid']!=source['bssid']):
                    obj['wifi_restart_required']=True
                    return refuse('ROAMING','Changement de BSSID / roaming : commencer un nouveau parcours.',True)
                if len(set(channels))!=1 or (obj['native_source'] and obj['native_source']['channel']!=source['channel']):
                    obj['wifi_restart_required']=True
                    return refuse('CHANNEL_CHANGED','Canal du point d’accès modifié : commencer un nouveau parcours.',True)
                obj['native_source']=source
                levels=np.array([number(r.get('rssi_dbm'),'rssi_dbm',-127,-1) for r in samples])
                noise=[r.get('noise_dbm') for r in samples]
                if any(type(n) not in (int,float) or not math.isfinite(n) or not -127<=n<=-1 for n in noise):
                    return refuse('INVALID_QUALITY','Bruit Wi-Fi invalide ; comparaison refusée.')
                if any(r['rssi_dbm']-n<6 for r,n in zip(samples,noise)):
                    return refuse('LOW_SNR','Qualité Wi-Fi insuffisante : rapport signal/bruit inférieur à 6 dB.')
                if len(set(levels))==1:
                    return refuse('MEASUREMENT_NOT_RENEWED','Mesure non renouvelée : les lectures RSSI sont identiques ; aucun guidage.')
                if batch.get('guidance_eligible') is not True:
                    return refuse(str(batch.get('status','INELIGIBLE')),'Lectures Wi-Fi non éligibles ; rester immobile et recommencer.')
                median=float(np.median(levels)); mad=1.4826*float(np.median(np.abs(levels-median)))
                scatter=max(1.5,mad)
                # MAD alone can conceal large outliers in a small batch.
                if scatter>3 or float(np.ptp(levels))>8:
                    return refuse('UNSTABLE','Dispersion Wi-Fi excessive ; répéter sans se déplacer.')
            except (KeyError,TypeError,ValueError,OverflowError):
                return refuse('INVALID','Lectures Wi-Fi invalides ; aucune direction disponible.')
            record.update(accepted=True, acceptance_status='ACCEPTED', median_dbm=median,
                scatter_db=scatter, raw_mad_db=mad, range_db=float(np.ptp(levels)),
                freshness='VALUE_VARIATION_OBSERVED_RF_TIMESTAMP_UNKNOWN')
            obj['wifi_last_read_utc']=samples[-1]['read_utc']
            measured={'position':copy.deepcopy(obj['position']),'power_db':median,'scatter_db':scatter,
                'captured_utc':samples[-1]['read_utc'],'capture_sha256':[],
                'batch_index':len(obj['wifi_batches'])-1,'bssid':source['bssid'],'channel':source['channel'],
                'measurement_source':'NATIVE_WIFI','rf_timestamp_known':False}
            return self._accept_measurement(obj,measured)

    def report(self, ident):
        """Scientific export; positions are declarations, RSSI are OS readings."""
        session=self.snapshot(ident)
        report={'schema':'DORAM_GUIDED_SEARCH_REPORT_V1','mode':session['mode'],
            'created_utc':utc(),'session':session,'measurement_source':session.get('measurement_source','SDR'),
            'position_provenance':'OPERATOR_DECLARED_LOCAL_DISPLACEMENTS',
            'distance_to_source_m':None,'source_position':None,
            'limitations':['Les positions sont déclarées par l’opérateur, sans mesure GPS.',
                'Le RSSI Wi-Fi concerne uniquement le BSSID du point d’accès connecté, pas les clients ni une télévision.',
                'Les heures de lecture API ne sont pas des timestamps RF ; la variation RSSI ne prouve pas une actualisation RF.',
                'RSSI constant : mesure non renouvelée par prudence, sans preuve que le cache est effectivement en cause.',
                'Murs, multi-trajets, orientation, contrôle automatique de puissance et bruit peuvent créer un maximum local.',
                'Aucune distance absolue ni zone métrique calibrée n’est démontrée par ce parcours.']}
        atomic_json(self.base/('report_'+ident+'.json'),report)
        return report
