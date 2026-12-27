"""Bounded lab records and conditional analysis; never operates RF hardware.

Truth is operator supplied, separate from observations. A hash proves integrity,
not emitter identity. No spectral energy is classified as a phone or a person.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import uuid

import numpy as np
from experiment_engine import atomic_json, sha256_file
from radio_guidance import analyze_points

MODES = ('REAL', 'REPLAY', 'SIMULATED')
KINDS = ('RF_DETECTION', 'BLUETOOTH', 'LOCALIZATION', 'TRILATERATION')
STATES = ('BLE_ADVERTISING', 'BLE_DISCOVERY', 'BLE_CONNECTED_IDLE',
          'BLE_CONNECTED_TRAFFIC', 'CLASSIC_DISCOVERY', 'CLASSIC_CONNECTED', 'RADIO_OFF', 'UNKNOWN')
METHODS = ('energy', 'adaptive_reference_window', 'robust_temporal')
LIMITS = ['Operator truth and source attribution require an independent controlled experiment.',
          'RF detection is not phone or human detection.',
          'Intervals are conditional on the supplied propagation/noise model, not field accuracy.',
          'No flight command is produced.']


def number(value, name, low=-10000, high=10000):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(name + ': finite bounded number required')
    return float(value)


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('UTC timestamp required')
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError('ISO timestamp required') from None
    if result.tzinfo is None:
        raise ValueError('Timestamp timezone required')
    return result


def label(value, name, limit=500):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(name + ': nonempty bounded text required')
    return value.strip()


def wilson(successes, count):
    if not count:
        return None
    z = 1.959963984540054
    p = successes / count
    center = (p + z*z/(2*count)) / (1 + z*z/count)
    radius = z*math.sqrt(p*(1-p)/count + z*z/(4*count*count)) / (1 + z*z/count)
    return [max(0., center-radius), min(1., center+radius)]


def classify_bluetooth(observation):
    """Only a CRC-valid decoded advertising PDU supports an advertising label.

    This is activity classification, NOT connection or pairing state. Discovery
    and connected states are deliberately UNKNOWN pending independent decoding.
    """
    decoded = observation.get('decoded', {})
    if (decoded.get('protocol') == 'BLE' and decoded.get('crc_valid') is True
            and decoded.get('pdu_type') in ('ADV_IND', 'ADV_NONCONN_IND', 'ADV_SCAN_IND', 'ADV_EXT_IND')):
        return {'state': 'BLE_ADVERTISING', 'connection_state': 'UNKNOWN',
                'basis': 'CRC_VALID_DECODED_ADVERTISING_PDU', 'confidence': None}
    return {'state': 'UNKNOWN', 'connection_state': 'UNKNOWN',
            'basis': 'NO_SUPPORTED_STATE_DISCRIMINANT', 'confidence': None}


def detection_metrics(records):
    result = {}
    for method in METHODS:
        counts = dict(TP=0, FP=0, FN=0, TN=0, excluded=0)
        latencies = []
        for record in records:
            truth = record.get('truth', {})
            decision = record.get('detectors', {}).get(method, {}).get('detected')
            present = truth.get('source_present')
            if not isinstance(present, bool) or not isinstance(decision, bool):
                counts['excluded'] += 1
                continue
            counts['TP' if present and decision else 'FN' if present else 'FP' if decision else 'TN'] += 1
            detected_at = record.get('detectors', {}).get(method, {}).get('detected_utc')
            onset = truth.get('source_onset_utc')
            # Latency only when the actual tagged capture contains the declared onset.
            if present and decision and detected_at and onset and truth.get('timing_reference') == 'SAME_CAPTURE':
                start, end = timestamp(record['captured_utc']), timestamp(record['ended_utc'])
                begin, detected = timestamp(onset), timestamp(detected_at)
                if start <= begin <= detected <= end:
                    latencies.append((detected-begin).total_seconds())
        positive = counts['TP'] + counts['FN']; negative = counts['FP'] + counts['TN']
        result[method] = {**counts, 'sensitivity': counts['TP']/positive if positive else None,
                          'sensitivity_ci95': wilson(counts['TP'], positive),
                          'false_positive_rate': counts['FP']/negative if negative else None,
                          'false_positive_rate_ci95': wilson(counts['FP'], negative),
                          'latency_samples': len(latencies), 'latency_median_s': float(np.median(latencies)) if latencies else None,
                          'unit_of_analysis': 'CAPTURE_TRIAL', 'independence': 'NOT_ESTABLISHED'}
    return result


def fit_calibration(records):
    """Fit only explicitly reserved calibration observations, never held-out truth."""
    used = [r for r in records if r.get('purpose') == 'CALIBRATION'
            and r.get('truth', {}).get('source_present') is True
            and r.get('settings', {}).get('gain_mode') == 'manual'
            and r.get('source_attribution', {}).get('method') in ('CONTROLLED_ON_OFF', 'DECODED_IDENTIFIER')]
    if len(used) < 3:
        return None
    distances = np.array([number(r.get('known_distance_m'), 'known_distance_m', .1, 10000) for r in used])
    if len(set(distances)) < 3 or distances.max()/distances.min() < 2:
        return None
    levels = np.array([number(r.get('power_db'), 'power_db', -300, 100) for r in used])
    design = np.column_stack((np.ones(len(used)), np.log10(distances)))
    coef = np.linalg.lstsq(design, levels, rcond=None)[0]
    if not -60 <= coef[1] <= -2:
        return None
    sigma = max(1.5, float(np.std(levels-design@coef)))
    return {'power_at_1m_db': float(coef[0]), 'path_loss_exponent': float(-coef[1]/10),
            'sigma_db': sigma, 'captures': [r['id'] for r in used],
            'status': 'MEASURED_CONDITIONAL_MODEL', 'field_validated': False}


class PhysicalExperiments:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.base = self.root / 'data' / 'physical_experiments'
        self.base.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def _folder(self, ident):
        if not isinstance(ident, str) or not re.fullmatch(r'physical_[0-9a-f]{32}', ident):
            raise ValueError('Invalid session id')
        return self.base / ident

    def create(self, config):
        if not isinstance(config, dict) or set(config)-{'mode', 'kind', 'source_id', 'source_identity', 'grid', 'ground_truth', 'note', 'tracking_band'}:
            raise ValueError('Invalid experiment configuration')
        if len(json.dumps(config,allow_nan=False)) > 65536:
            raise ValueError('Configuration limited to 64 KiB')
        if 'note' in config and (not isinstance(config['note'],str) or len(config['note'])>2000):
            raise ValueError('Note limited to 2000 characters')
        mode, kind = config.get('mode'), config.get('kind')
        if mode not in MODES or kind not in KINDS:
            raise ValueError('Explicit mode and experiment kind required')
        label(config.get('source_id'), 'source_id', 120)
        identity = config.get('source_identity', {})
        if not isinstance(identity,dict):
            raise ValueError('Source identity must be an object')
        if identity:
            if identity.get('method') not in ('CONTROLLED_FIXTURE', 'DECODED_IDENTIFIER'):
                raise ValueError('Source identity method unsupported')
            label(identity.get('evidence'), 'source identity evidence')
        tracking = config.get('tracking_band')
        if tracking is not None:
            if not isinstance(tracking,dict) or set(tracking) != {'frequency_hz','bandwidth_hz'}:
                raise ValueError('Tracking band requires frequency_hz and bandwidth_hz')
            number(tracking['frequency_hz'],'tracking frequency_hz',1e6,6e9)
            number(tracking['bandwidth_hz'],'tracking bandwidth_hz',30000,20e6)
        truth = config.get('ground_truth')
        if truth is not None:
            if not isinstance(truth,dict):
                raise ValueError('Ground truth must be an object')
            for k in ('x_m', 'y_m'):
                number(truth.get(k), k)
            label(truth.get('reference'), 'metric reference')
            number(truth.get('uncertainty_m'), 'reference uncertainty', .001, 100)
        grid = config.get('grid', {'min_x_m': -10, 'max_x_m': 10, 'min_y_m': -10, 'max_y_m': 10, 'cell_m': 1})
        if not isinstance(grid,dict):
            raise ValueError('Grid must be an object')
        for k in ('min_x_m', 'max_x_m', 'min_y_m', 'max_y_m'):
            number(grid.get(k), k)
        cell = number(grid.get('cell_m'), 'cell_m', .25, 10)
        if (grid['max_x_m'] <= grid['min_x_m'] or grid['max_y_m'] <= grid['min_y_m']
                or (1+(grid['max_x_m']-grid['min_x_m'])/cell)*(1+(grid['max_y_m']-grid['min_y_m'])/cell) > 10201):
            raise ValueError('Grid must contain at most 10201 cells')
        ident = 'physical_' + uuid.uuid4().hex
        obj = {'id': ident, 'created_utc': datetime.now(timezone.utc).isoformat(),
               'config': {**copy.deepcopy(config), 'grid': grid}, 'mode': mode,
               'source_identity_provenance': 'OPERATOR_DECLARED_NOT_AUTOMATICALLY_VERIFIED', 'limits': LIMITS}
        with self.lock:
            folder = self._folder(ident); folder.mkdir()
            atomic_json(folder / 'session.json', obj)
        return self.snapshot(ident)

    def _records(self, ident):
        folder = self._folder(ident)
        obj = json.loads((folder / 'session.json').read_text())
        records = [json.loads(p.read_text()) for p in sorted(folder.glob('observation_*.json'))]
        return obj, records

    def append(self, ident, observation):
        with self.lock:
            session, records = self._records(ident)
            if len(records) >= 1000:
                raise ValueError('Session limited to 1000 observations')
            if not isinstance(observation, dict) or len(json.dumps(observation, allow_nan=False)) > 65536:
                raise ValueError('Observation limited to 64 KiB')
            record = copy.deepcopy(observation)
            allowed = {'mode','captured_utc','ended_utc','capture_sha256','capture_path','source_id','settings',
                       'position','power_db','scatter_db','truth','detectors','decoded','source_attribution',
                       'purpose','known_distance_m','estimate','note'}
            if set(record)-allowed:
                raise ValueError('Unknown observation field')
            for key in ('settings','position','truth','detectors','decoded','source_attribution','estimate'):
                if key in record and not isinstance(record[key],dict):
                    raise ValueError(key+': object required')
            if record.get('mode') != session['mode']:
                raise ValueError('Mixed provenance refused')
            start, end = timestamp(record.get('captured_utc')), timestamp(record.get('ended_utc'))
            if end < start or (end-start).total_seconds() > 3600:
                raise ValueError('Capture duration invalid')
            sha = record.get('capture_sha256')
            if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha):
                raise ValueError('Capture SHA-256 required')
            if any(r['capture_sha256'] == sha for r in records):
                raise ValueError('Duplicate capture refused; not an independent trial')
            record['integrity_verified'] = False
            if session['mode'] in ('REAL','REPLAY'):
                path = (self.root / str(record.get('capture_path', ''))).resolve()
                if not path.is_relative_to(self.root/'data') or not path.is_file() or path.stat().st_size > 64*1024*1024:
                    raise ValueError('Local data capture file of at most 64 MiB required')
                if sha256_file(path) != sha:
                    raise ValueError('Capture integrity mismatch')
                record['capture_path'] = str(path.relative_to(self.root)); record['integrity_verified'] = True
            if record.get('source_id') != session['config']['source_id']:
                raise ValueError('Observation source differs from session source')
            truth = record.get('truth', {})
            if 'source_present' in truth and not isinstance(truth['source_present'],bool):
                raise ValueError('Source-present truth must be boolean')
            if truth.get('bluetooth_state', 'UNKNOWN') not in STATES:
                raise ValueError('Unknown Bluetooth truth state')
            for method, result in record.get('detectors', {}).items():
                if method not in METHODS or not isinstance(result,dict) or not isinstance(result.get('detected'), bool):
                    raise ValueError('Three supported detectors require boolean decisions')
                if result.get('detected_utc'):
                    timestamp(result['detected_utc'])
            if truth.get('source_onset_utc'):
                timestamp(truth['source_onset_utc'])
            if 'position' in record:
                for k in ('x_m','y_m'):
                    number(record['position'].get(k), k)
            for k in ('power_db','scatter_db','known_distance_m'):
                if k in record:
                    number(record[k], k, .1 if k=='known_distance_m' else 0 if k=='scatter_db' else -300, 10000 if k=='known_distance_m' else 100)
            if record.get('purpose','VALIDATION') not in ('CALIBRATION','VALIDATION'):
                raise ValueError('Purpose must be CALIBRATION or VALIDATION')
            attribution = record.get('source_attribution', {})
            if attribution:
                if attribution.get('method') not in ('CONTROLLED_ON_OFF','DECODED_IDENTIFIER'):
                    raise ValueError('Supported source attribution required')
                label(attribution.get('evidence'), 'source attribution evidence')
                identity_method=session['config'].get('source_identity',{}).get('method')
                expected={'CONTROLLED_FIXTURE':'CONTROLLED_ON_OFF','DECODED_IDENTIFIER':'DECODED_IDENTIFIER'}.get(identity_method)
                if expected and attribution['method'] != expected:
                    raise ValueError('Observation attribution does not match configured identity method')
            if record.get('purpose')=='CALIBRATION' and (not attribution or truth.get('source_present') is not True
                    or 'known_distance_m' not in record or 'power_db' not in record):
                raise ValueError('Calibration requires known distance, source attribution and present-source power')
            settings = record.get('settings', {})
            for k in ('frequency_hz','sample_rate_sps','rf_bandwidth_hz','gain_db'):
                number(settings.get(k), k, -100 if k=='gain_db' else 1, 1e10)
            if records and settings != records[0]['settings']:
                raise ValueError('Fixed settings required; start a new session after changes')
            if 'estimate' in record:
                estimate = record['estimate']
                for k in ('x_m','y_m'):
                    number(estimate.get(k), k)
                if estimate.get('uncertainty_m') is not None:
                    number(estimate['uncertainty_m'],'uncertainty_m',0,10000)
                if estimate.get('strategy') not in ('A','B','C','TRILATERATION'):
                    raise ValueError('Estimate strategy required')
            if 'power_db' in record:
                record['power_context']={'unit':'dB_RELATIVE_NOT_CALIBRATED_DBM',
                                         'tracking_band':session['config'].get('tracking_band'),
                                         'scope':'TRACKING_BAND' if session['config'].get('tracking_band') else 'UNSPECIFIED_WINDOW_NOT_SOURCE_SPECIFIC',
                                         'source_attribution':'OPERATOR_DECLARED_WITH_CAPTURE_REFERENCE',
                                         'scatter_interpretation':'Supplied level dispersion; not independent receiver-position uncertainty'}
            record.update(id='observation_'+str(len(records)+1).zfill(4),
                          registered_utc=datetime.now(timezone.utc).isoformat(),
                          observation_provenance='OPERATOR_ENTERED_WITH_CAPTURE_REFERENCE',
                          bluetooth_classification=classify_bluetooth(record))
            atomic_json(self._folder(ident)/(record['id']+'.json'), record)
            return self.snapshot(ident)

    def snapshot(self, ident):
        with self.lock:
            session, records = self._records(ident)
            return {**session, 'observations': records, 'evaluation': self._evaluate(session, records)}

    def list_sessions(self):
        with self.lock:
            paths = sorted(self.base.glob('physical_*/session.json'), key=lambda p:p.stat().st_mtime, reverse=True)[:100]
            return [json.loads(p.read_text()) for p in paths]

    def _evaluate(self, session, records):
        matrix = {truth:{pred:0 for pred in STATES} for truth in STATES}
        errors=[]
        ground = session['config'].get('ground_truth')
        for r in records:
            truth=r.get('truth',{}).get('bluetooth_state','UNKNOWN')
            matrix[truth][r['bluetooth_classification']['state']]+=1
            if ground and r.get('estimate') and r.get('purpose','VALIDATION')=='VALIDATION':
                e=r['estimate'];error=math.hypot(e['x_m']-ground['x_m'],e['y_m']-ground['y_m'])
                errors.append({'observation_id':r['id'],'strategy':e['strategy'],'error_m':error,
                               'reference_uncertainty_m':ground['uncertainty_m'],
                               'conditional_circle_covers_reference':error<=e['uncertainty_m'] if e.get('uncertainty_m') is not None else None})
        matched=[r for r in records if all(isinstance(r.get('detectors',{}).get(m,{}).get('detected'),bool) for m in METHODS)]
        return {'detection': detection_metrics(records),
                'same_capture_detection_comparison':{'captures_included':len(matched),'captures_excluded':len(records)-len(matched),
                                                     'methods':detection_metrics(matched)},
                'bluetooth_confusion_matrix': matrix,
                'bluetooth_connection_state':'UNKNOWN', 'calibration':fit_calibration(records),
                'localization_validation':errors, 'independent_repeated_runs':False,
                'field_validated':False,'limits':LIMITS}

    def evaluate(self, ident):
        with self.lock:
            session, records = self._records(ident)
            result = self._evaluate(session, records)
            result['same_observation_guidance'] = self._compare_strategies(session, records)
            return result

    def guidance(self, ident, strategy='A'):
        with self.lock:
            session, records = self._records(ident)
            return self._guidance(session, records, strategy)

    def _guidance(self, session, records, strategy, *, check_freshness=True):
        if strategy not in ('A','B','C'):
            raise ValueError('Strategy must be A, B or C')
        # Ordering and eligibility depend on observations, never validation truth.
        records = sorted(records, key=lambda row: timestamp(row['captured_utc']))
        out={'mode':session['mode'],'strategy':strategy,'status':'UNKNOWN','suggestion':None,
             'estimate':None,'source_association':'NOT_ESTABLISHED','drone_commands_enabled':False,'limits':LIMITS}
        if not session['config'].get('source_identity'):
            return {**out,'reason':'Source identity evidence required'}
        samples=[r for r in records if r.get('purpose','VALIDATION')=='VALIDATION' and r.get('position')
                 and r.get('source_attribution')
                 and r.get('settings', {}).get('gain_mode') == 'manual'
                 and 'power_db' in r and r.get('scatter_db',100)<=3]
        validation_records=[r for r in records if r.get('purpose','VALIDATION')=='VALIDATION']
        newest_record=max(validation_records,key=lambda r:timestamp(r['captured_utc'])) if validation_records else None
        if newest_record and newest_record.get('settings', {}).get('gain_mode') != 'manual':
            return {**out,'reason':'Verified manual gain mode required; automatic or unknown gain cannot guide'}
        if not samples or newest_record not in samples:
            return {**out,'reason':'Latest observation is not stable and source-attributed'}
        newest = max(timestamp(r['captured_utc']) for r in samples)
        age = (datetime.now(timezone.utc)-newest).total_seconds()
        if check_freshness and session['mode']=='REAL' and not -5 <= age <= 60:
            return {**out,'reason':'Latest source observation stale or in the future'}
        out['source_association']='OPERATOR_CONTROLLED_ATTRIBUTION_WITH_CAPTURE_REFERENCE'
        groups={}
        for r in samples:
            p=r['position'];groups.setdefault((p['x_m'],p['y_m']),[]).append(r)
        stable=[rows[-3:] for rows in groups.values() if len(rows)>=3]
        latest_position=newest_record['position']
        latest_group=groups[(latest_position['x_m'],latest_position['y_m'])]
        if not stable or len(latest_group)<3:
            return {**out,'reason':'Three distinct captures at the latest position required'}
        points=[{'x_m':r['position']['x_m'],'y_m':r['position']['y_m'],'power_db':r['power_db'],
                 'captured_utc':r['captured_utc']} for group in stable for r in group]
        if strategy=='A':
            result=analyze_points(points,{'controlled_source':True})
            return {**out,'status':result['status'],'reason':result['reason'],'suggestion':result['suggestion'],
                    'analysis':result}
        cal=fit_calibration(records)
        if not cal:
            return {**out,'reason':'B/C require measured calibration reserved independently from validation'}
        if len(stable)<3:
            return {**out,'reason':'At least three stable positions required'}
        xy=np.array([[g[-1]['position']['x_m'],g[-1]['position']['y_m']] for g in stable])
        if np.linalg.matrix_rank(xy-xy.mean(axis=0))<2:
            return {**out,'reason':'Non-collinear positions required'}
        cfg=session['config']['grid'];cell=cfg['cell_m']
        x=np.arange(cfg['min_x_m'],cfg['max_x_m']+cell*.001,cell)
        y=np.arange(cfg['min_y_m'],cfg['max_y_m']+cell*.001,cell)
        xx,yy=np.meshgrid(x,y);grid=np.column_stack((xx.ravel(),yy.ravel()))
        logw=np.zeros(len(grid))
        def prediction(point):
            return cal['power_at_1m_db']-10*cal['path_loss_exponent']*np.log10(np.maximum(.1,np.linalg.norm(grid-point,axis=1)))
        for group,point in zip(stable,xy):
            power=float(np.median([r['power_db'] for r in group]));scatter=max(1.5,max(r.get('scatter_db',1.5) for r in group))
            logw-=.5*((power-prediction(point))/math.hypot(scatter,cal['sigma_db']))**2
        weights=np.exp(logw-logw.max());weights/=weights.sum()
        mean=weights@grid;dist=np.linalg.norm(grid-mean,axis=1);order=np.argsort(dist)
        radius=float(dist[order[min(np.searchsorted(np.cumsum(weights[order]),.95),len(order)-1)]]+cell/math.sqrt(2))
        last=max(samples,key=lambda r:timestamp(r['captured_utc']))['position'];point=np.array([last['x_m'],last['y_m']])
        candidates=[point+cell*np.array(d) for d in ((1,0),(0,1),(-1,0),(0,-1))]
        candidates=[p for p in candidates if cfg['min_x_m']<=p[0]<=cfg['max_x_m'] and cfg['min_y_m']<=p[1]<=cfg['max_y_m']]
        if not candidates:
            return {**out,'reason':'Receiver outside declared search grid'}
        if strategy=='B':
            scores=[-np.linalg.norm(p-mean) for p in candidates]
        else:
            scores=[]
            for p in candidates:
                pred=prediction(p);variance=float(((pred-float(pred@weights))**2)@weights)
                revisit=sum(np.linalg.norm(p-q)<cell*.1 for q in xy)
                scores.append(math.log1p(variance/cal['sigma_db']**2)-.55*revisit)
        chosen=candidates[int(np.argmax(scores))]
        return {**out,'status':'EXPERIMENTAL_CONDITIONAL_GUIDANCE','reason':'Conditional calibrated grid posterior',
                'calibration':cal,'estimate':{'x_m':float(mean[0]),'y_m':float(mean[1]),'uncertainty_m':radius,
                'uncertainty_label':'Conditional 95% grid posterior circle plus half-cell diagonal; not field accuracy'},
                'suggestion':{'x_m':float(chosen[0]),'y_m':float(chosen[1]),'label':'Measure here; do not move automatically'}}

    def _compare_strategies(self, session, records):
        """Shadow A/B/C on identical chronological prefixes, without choosing a path.

        Capture timestamps define availability: later calibration and observations
        cannot inform earlier estimates. Held-out coordinates and presence labels
        are inspected only *after* each guidance result has been produced.
        """
        ordered = sorted(records, key=lambda row: timestamp(row['captured_utc']))
        candidates = [i for i, row in enumerate(ordered)
                      if row.get('purpose', 'VALIDATION') == 'VALIDATION']
        # Bound explicit evaluations; ordinary append/snapshot does not run this.
        selected = (list(np.unique(np.linspace(0, len(candidates)-1, 12, dtype=int)))
                    if candidates else [])
        ground = session['config'].get('ground_truth')
        estimator_config = {key: session['config'][key] for key in
                            ('mode', 'source_id', 'source_identity', 'grid', 'tracking_band')
                            if key in session['config']}
        config_digest = hashlib.sha256(json.dumps(estimator_config, sort_keys=True,
                                                  allow_nan=False).encode()).hexdigest()
        checkpoints = []
        for selected_index in selected:
            index = candidates[int(selected_index)]
            prefix = ordered[:index+1]
            current = prefix[-1]
            digest = hashlib.sha256(''.join(row['capture_sha256'] for row in prefix).encode()).hexdigest()
            estimator_input = [{key: row[key] for key in
                                ('captured_utc', 'settings', 'source_id', 'position', 'power_db',
                                 'scatter_db', 'purpose', 'known_distance_m', 'source_attribution',
                                 'capture_sha256') if key in row} for row in prefix]
            for source, inputs in zip(prefix, estimator_input):
                if source.get('purpose') == 'CALIBRATION':
                    inputs['calibration_source_present'] = source.get('truth', {}).get('source_present')
            input_digest = hashlib.sha256(json.dumps(estimator_input, sort_keys=True,
                                                     allow_nan=False).encode()).hexdigest()
            methods = {}
            for strategy in ('A', 'B', 'C'):
                result = self._guidance(session, prefix, strategy, check_freshness=False)
                estimate = result['estimate']
                present = current.get('truth', {}).get('source_present')
                error = (math.hypot(estimate['x_m']-ground['x_m'], estimate['y_m']-ground['y_m'])
                         if ground and estimate and present is True else None)
                methods[strategy] = {
                    'status': result['status'], 'reason': result['reason'],
                    'estimate': estimate, 'suggestion': result['suggestion'],
                    'error_m': error,
                    'false_estimate_when_source_absent': bool(estimate) if present is False else None,
                    'conditional_circle_covers_reference':
                        error <= estimate['uncertainty_m'] if error is not None else None,
                }
            checkpoints.append({'through_observation_id': current['id'],
                                'through_captured_utc': current['captured_utc'],
                                'input_capture_count': len(prefix), 'input_capture_digest': digest,
                                'estimator_input_digest': input_digest,
                                'truth_used_only_for_scoring': True,
                                'methods': methods})
        summaries = {}
        for strategy in ('A', 'B', 'C'):
            rows = [point['methods'][strategy] for point in checkpoints]
            errors = [row['error_m'] for row in rows if row['error_m'] is not None]
            absent = [row['false_estimate_when_source_absent'] for row in rows
                      if row['false_estimate_when_source_absent'] is not None]
            summaries[strategy] = {
                'point_estimates': sum(row['estimate'] is not None for row in rows),
                'movement_suggestions': sum(row['suggestion'] is not None for row in rows),
                'scored_estimates': len(errors),
                'median_error_m': float(np.median(errors)) if errors else None,
                'final_scored_error_m': errors[-1] if errors else None,
                'absent_source_checkpoints': len(absent),
                'false_estimates_when_source_absent': sum(absent),
            }
        return {
            'mode': session['mode'], 'execution': 'OFFLINE_SHADOW_ON_RECORDED_PREFIXES',
            'source_id': session['config']['source_id'],
            'input_capture_count': len(ordered), 'checkpoint_limit': 12,
            'estimator_config_digest': config_digest,
            'checkpoints': checkpoints, 'summaries': summaries,
            'reference_uncertainty_m': ground['uncertainty_m'] if ground else None,
            'freshness_check': 'BYPASSED_ONLY_FOR_OFFLINE_REPLAY_NOT_LIVE_GUIDANCE',
            'independent_trials': False, 'path_efficiency_validated': False,
            'field_validated': False, 'drone_commands_enabled': False,
            'limits': [
                'Identical prefixes compare estimates and shadow suggestions, not closed-loop path efficiency.',
                'A is directional hot/cold guidance and produces no point estimate; its position error is unavailable.',
                'B and C share the same posterior; C changes only the next measurement suggestion.',
                'Checkpoint errors are correlated within one trajectory, not independent trials.',
                'Reference uncertainty is reported separately and is not propagated into the posterior.',
                'Operator-supplied attribution remains an experimental assumption, not automatic source identification.',
            ],
        }

    def trilateration(self, ident, request):
        """Existing weighted-distance solver plus explicit metric reference/held-out truth."""
        from lab_experiments import trilaterate
        with self.lock:
            session, records = self._records(ident)
            if not session['config'].get('source_identity'):
                raise ValueError('Identify controlled source before trilateration')
            if not isinstance(request, dict) or set(request)-{'measurements','range_reference'}:
                raise ValueError('Measurements and range_reference required')
            reference=request.get('range_reference',{})
            if not isinstance(reference,dict) or reference.get('method') not in ('MEASURED_RANGES','CALIBRATED_RSS'):
                raise ValueError('Metric range reference required; angles are not ranges')
            for k in ('instrument','calibration_reference','uncertainty_basis'):
                label(reference.get(k),k)
            calibration=fit_calibration(records)
            if reference['method']=='CALIBRATED_RSS' and calibration is None:
                raise ValueError('Measured RSS calibration required')
            result=trilaterate({'source_label':session['config']['source_id'],
                               'measurements':request.get('measurements')})
            result.update(mode=session['mode'], technique='DISTANCE_TRILATERATION_NOT_ANGLE_TRIANGULATION',
                          range_reference=reference, calibration=calibration, field_validated=False,
                          reference_error_m=None)
            ground=session['config'].get('ground_truth')
            if ground:
                result['reference_error_m']=math.hypot(result['position']['x_m']-ground['x_m'],
                                                       result['position']['y_m']-ground['y_m'])
                result['reference_uncertainty_m']=ground['uncertainty_m']
            file=self._folder(ident)/('trilateration_'+uuid.uuid4().hex+'.json')
            atomic_json(file,result)
            return result

    def compare_runs(self, identifiers):
        """Report repeated session results without counting captures as independent runs."""
        if not isinstance(identifiers,list) or not 1<=len(identifiers)<=100 or len(set(identifiers))!=len(identifiers):
            raise ValueError('One to 100 distinct session identifiers required')
        summaries=[]
        modes=set()
        for ident in identifiers:
            snapshot=self.snapshot(ident);modes.add(snapshot['mode'])
            errors=snapshot['evaluation']['localization_validation']
            for method in ('A','B','C','TRILATERATION'):
                rows=[r for r in errors if r['strategy']==method]
                if rows:
                    summaries.append({'session_id':ident,'strategy':method,'final_error_m':rows[-1]['error_m'],
                                      'mode':snapshot['mode']})
        if len(modes)!=1:
            raise ValueError('Compare runs of identical provenance separately')
        aggregates={}
        for method in ('A','B','C','TRILATERATION'):
            errors=[r['final_error_m'] for r in summaries if r['strategy']==method]
            if errors:
                n=len(errors); successes=sum(e<=2 for e in errors)
                aggregates[method]={'runs':n,'median_error_m':float(np.median(errors)),
                                    'mean_error_m':float(np.mean(errors)),
                                    'within_2m_rate':successes/n,'within_2m_ci95':wilson(successes,n)}
        return {'mode':next(iter(modes)),'sessions':identifiers,'runs':summaries,'aggregates':aggregates,
                'independence':'Operator must ensure independent repeated trajectories',
                'field_validated':False,'limits':LIMITS}
