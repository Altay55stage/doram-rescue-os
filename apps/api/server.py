#!/usr/bin/env python3
"""Loopback-only DORaM API and offline web application, receive only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import argparse
import hashlib
import hmac
import secrets
import collections
import json
import math
import platform
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'packages' / 'shared'))
from runtime import RUNS, REPORTS, ALLOWED_DATA, capture_config, safe_data_path, utc, write_json

WEB = ROOT / 'apps' / 'web'
LOGS = collections.deque(maxlen=300)
JOBS = {}
GUARD = threading.RLock()
POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='doram-research')
ACTIVE = None
RADIO_LOCK = threading.Lock()
RECEIVER_SELECT_LOCK = threading.RLock()
RADIO_REQUESTED = threading.Event()
MONITOR = None
PLUTO = None
PLUTO_GUIDANCE = None
FIELD_SESSION = None
PLUTO_BLE = None
RESCUE_WORKFLOW = None
FIELD_STORE_LOCK = threading.Lock()
ACTIVE_RECEIVER = 'usrp'
MONITOR_ENABLED = False
NATIVE_ONLY = False
CONTROLLED_PLUTO = None
CONTROLLED_B200MINI = None
B200MINI_OBSERVATION = None
SERVICES_STOP = threading.Event()
PROTOCOL_THREAD = None
NATIVE_SCAN_CANCEL = threading.Event()
NATIVE_SCAN_ACTIVE = threading.Event()
NATIVE_ASSIST = True
OPERATION_RUN = None
OPERATION_BLE_ALLOWED = False
BLE_LAB_RESULT = {}
BLE_LAB_LOCK = threading.Lock()
BLE_LAB_CANCEL = threading.Event()
MISSION = None
RESCUE = None
RF_AI = None
AI_LAST_RESULT = None
BLE_LAST_RESULT = None
SEARCH = None
POSITIONING = None
AUTO_THREAD = None
AUTO_WAKE = threading.Event()
AUTO_BLE_KIND = 'BLE USRP RX2 automatique'
AUTO_INTERVAL_S = 60
AUTO_AI_INTERVAL_S = 300
AUTO_AI_CHECKED_AT = float('-inf')
AUTO_ARTIFACTS = collections.deque()
AUTO_STATE = {'enabled': True, 'status': 'STARTING', 'next_scan_at_s': 0.0,
              'last_completed_utc': None, 'last_job_id': None, 'completed_passes': 0,
              'last_packet_count': None, 'last_source_group_count': None, 'error': None,
              'ai_status': 'NOT_YET_CHECKED', 'ai_error': None}
MISSION_STORE_LOCK = threading.Lock()
MISSION_SESSION = uuid.uuid4().hex
PROTOCOL_WAKE = threading.Event()
DECODER_CACHE = None
DECODER_CHECKED = 0.0
PROTOCOL_STATE = {'mode': 'REAL', 'status': 'STARTING', 'sensors': {}, 'devices': []}
SETTINGS_FILE = ROOT / 'data' / 'settings.json'
ANTENNAS_FILE = ROOT / 'data' / 'antennas.json'
ANTENNA_MEASUREMENTS_FILE = ROOT / 'data' / 'antenna_measurements.json'
PHYSICAL_EXPERIMENTS = None
ANTENNA_PROFILES = None
GUIDED_SEARCH = None
SEARCH_MISSIONS = None
SEARCH_MEASUREMENT_LOCK = threading.Lock()
SEARCH_IDENTITY_SECRET = secrets.token_bytes(32)
GNU_RADIO_JOBS = None
RADIO_HISTORY = None
ISAC_LOCK = threading.Lock()


def nvidia_isac_report(run=False, compare=False):
    """Local SRS replay only; cannot download, transmit or change radio settings."""
    if run or compare:
        if not ISAC_LOCK.acquire(blocking=False):
            raise BlockingIOError('Recalcul NVIDIA déjà en cours')
        try:
            command = [sys.executable, str(ROOT / 'experiments/nvidia_isac_replay.py')]
            if compare:
                command.append('--compare')
            completed = subprocess.run(command,
                cwd=ROOT, capture_output=True, text=True, timeout=120)
            if completed.returncode:
                raise ValueError('Recalcul SRS refusé : ' + completed.stderr[-1000:])
        except subprocess.TimeoutExpired:
            raise ValueError('Calcul CPU interrompu après 120 secondes') from None
        finally:
            ISAC_LOCK.release()
    directory = ROOT / 'data/research/nvidia-aerial-isac/replay'
    path = directory / 'report.json'
    report = json.loads(path.read_text()) if path.is_file() else {
        'status': 'NOT_RUN', 'mode': 'REPLAY',
        'message': 'Extrait NVIDIA non traité. Aucun résultat matériel actuel.',
    }
    if report.get('mode') != 'REPLAY':
        raise ValueError('Provenance NVIDIA REPLAY requise')
    for key, filename in [('comparison', 'comparison.json'), ('neural_comparison', 'neural-comparison.json')]:
        comparison_path = directory / filename
        if not comparison_path.is_file():
            continue
        comparison = json.loads(comparison_path.read_text())
        if comparison.get('mode') != 'REPLAY' or comparison.get('input_kind') != 'NVIDIA_5G_SRS_TRACE':
            raise ValueError('Provenance de comparaison NVIDIA invalide')
        report[key] = comparison
    return report

def research_model_status():
    directory = ROOT / 'data/research/nvidia-aerial-isac/replay'
    cpu_check = directory / 'neural-mti-cpu-check.json'
    smoke = json.loads(cpu_check.read_text()) if cpu_check.is_file() else {}
    neural_path = directory / 'neural-comparison.json'
    neural = json.loads(neural_path.read_text()) if neural_path.is_file() else {}
    paired = neural.get('mode') == 'REPLAY' and neural.get('status') == 'COMPLETED'
    neural_metrics = neural.get('methods', {}).get('gram_rank_1_neural_mti', {}).get('metrics', {})
    sig = rf_ai().status()
    with GUARD:
        latest = (AI_LAST_RESULT or {}).copy()
    return [
        {'name': sig['model'], 'version': '1.0.0', 'license': sig['checkpoint_and_framework_license'],
         'input': 'I/Q → spectrogramme large bande', 'hardware': 'CPU, environnement RF isolé',
         'weights_verified': sig['model_integrity_verified'], 'weights_installed': sig['model_integrity_verified'],
         'available': sig['available'],
         'status': sig['status'], 'runtime_s': latest.get('runtime_s'), 'metrics': None,
         'mode': latest.get('mode', 'UNKNOWN'), 'limits': sig['limits']},
        {'name': 'NVIDIA NeuralMTI', 'version': '0.1.0', 'license': 'OpenMDW-1.1',
         'input': 'Historique Range-Doppler 5G SRS de géométrie entraînée',
         'hardware': 'PyTorch CPU ARM64 testé hors chaîne live',
         'weights_verified': bool(smoke.get('checkpoint_sha256')), 'weights_installed': False, 'available': False,
         'status': 'REPLAY_VALIDATED_WEIGHTS_NOT_INSTALLED' if paired else smoke.get('status', 'NOT_INSTALLED'),
         'runtime_s': neural.get('neural_inference_wall_s') if paired else smoke.get('runtime_s'),
         'metrics': {key: neural_metrics.get(key) for key in
                     ('matched_samples', 'missed_truth_samples', 'unmatched_detections')} if paired else None,
         'mode': 'REPLAY' if paired else smoke.get('mode', 'UNKNOWN'),
         'limits': ['Poids utilisés dans un environnement temporaire. Aucune inférence dans la chaîne live.']},
    ]


def search_missions():
    global SEARCH_MISSIONS
    with GUARD:
        if SEARCH_MISSIONS is None:
            from search_missions import SearchMissions
            SEARCH_MISSIONS = SearchMissions(ROOT)
        return SEARCH_MISSIONS


def measure_search_pose(ident, modules, automatic):
    from mission_sensors import acquire, read_radio
    from protocol_sensors import measure_connected_wifi, scan

    started = utc()
    receiver = ACTIVE_RECEIVER
    monitor = MONITOR
    readers = {}
    if 'WIFI' in modules:
        readers['wifi'] = lambda: measure_connected_wifi(ROOT)
    if 'BLUETOOTH' in modules:
        salt = hmac.new(SEARCH_IDENTITY_SECRET, ident.encode(), hashlib.sha256).hexdigest()

        def read_native():
            scan_started = utc()
            return dict(scan(duration_s=3, allow_native_requests=native_assist_enabled(), identity_salt=salt),
                        identity_scope=MISSION_SESSION + ':' + ident, identity_scope_verified=True,
                        measurement_started_utc=scan_started, include_wifi_cache=automatic)
        readers['native'] = read_native
    if 'SDR' in modules:
        if receiver == 'pluto':
            readers['radio'] = lambda: read_radio(pluto_observer().snapshot, receiver, started,
                                                   wait_s=8 if automatic else 0)
        elif monitor is not None:
            readers['radio'] = lambda: read_radio(monitor.snapshot, receiver, started,
                                                   wait_s=8 if automatic else 0)

    values, failures = acquire(readers)
    states = {}
    if 'WIFI' in modules:
        wifi = values.get('wifi', {})
        states['WIFI'] = failures.get('wifi') or {
            'status': wifi.get('status') or 'UNKNOWN', 'read_utc': wifi.get('ended_utc'),
            'frequency_hz': wifi.get('frequency_hz'), 'channel': wifi.get('channel'),
            'quality': wifi.get('freshness'), 'reason': wifi.get('reason'),
        }
    if 'BLUETOOTH' in modules:
        native = values.get('native', {})
        sensors = native.get('sensors', {})
        for key, name in [('ble', 'BLUETOOTH'), ('wifi', 'WIFI_CACHE')]:
            if key == 'wifi' and not automatic:
                continue
            sensor = sensors.get(key, {})
            states[name] = failures.get('native') or {
                'status': sensor.get('status') or native.get('status') or 'UNKNOWN',
                'read_utc': native.get('ended_utc'), 'observation_count': sensor.get('observation_count'),
                'reason': sensor.get('note'), 'quality': sensor.get('cache_freshness'),
            }
    if 'SDR' in modules:
        radio = values.get('radio', {})
        latest = radio.get('latest') or {}
        states['SDR'] = failures.get('radio') or {
            'status': radio.get('status') or 'UNAVAILABLE', 'receiver': receiver,
            'fresh_at_pose': radio.get('stale') is False,
            'last_capture_utc': latest.get('captured_utc'),
            'frequency_hz': (latest.get('settings') or {}).get('frequency_hz'),
            'quality': latest.get('quality'),
            'error': radio.get('last_error') or ('Moniteur SDR indisponible.' if not radio else None),
        }
        if receiver == 'pluto' and radio.get('stale') is False and PLUTO_BLE is not None:
            optional, decoder_failure = acquire({'decoded': PLUTO_BLE.snapshot})
            values.update(optional)
            if decoder_failure:
                states['SDR']['decoder'] = decoder_failure['decoded']
    return values, states


def guided_search():
    global GUIDED_SEARCH
    with GUARD:
        if GUIDED_SEARCH is None:
            from guided_search import GuidedSearch
            GUIDED_SEARCH = GuidedSearch(ROOT, physical_store=physical_experiments())
        return GUIDED_SEARCH


def gnuradio_jobs():
    global GNU_RADIO_JOBS
    with GUARD:
        if GNU_RADIO_JOBS is None:
            from gnuradio_jobs import GNUradioJobs
            GNU_RADIO_JOBS = GNUradioJobs(ROOT, pluto_observer())
        return GNU_RADIO_JOBS


def physical_experiments():
    global PHYSICAL_EXPERIMENTS
    with GUARD:
        if PHYSICAL_EXPERIMENTS is None:
            from physical_experiments import PhysicalExperiments
            PHYSICAL_EXPERIMENTS = PhysicalExperiments(ROOT)
        return PHYSICAL_EXPERIMENTS


def antenna_profiles():
    global ANTENNA_PROFILES
    with GUARD:
        if ANTENNA_PROFILES is None:
            from antenna_profiles import AntennaProfiles
            ANTENNA_PROFILES = AntennaProfiles(ROOT)
        return ANTENNA_PROFILES


def rescue_workflow():
    global RESCUE_WORKFLOW
    with GUARD:
        if RESCUE_WORKFLOW is None:
            from rescue_workflow import RescueWorkflow
            RESCUE_WORKFLOW = RescueWorkflow(ROOT)
        return RESCUE_WORKFLOW


def controlled_pluto():
    global CONTROLLED_PLUTO
    with GUARD:
        if CONTROLLED_PLUTO is None:
            from controlled_pluto import ControlledPluto
            CONTROLLED_PLUTO = ControlledPluto(ROOT, RADIO_LOCK)
        return CONTROLLED_PLUTO


def controlled_b200mini():
    global CONTROLLED_B200MINI
    with GUARD:
        if CONTROLLED_B200MINI is None:
            from controlled_b200mini import ControlledB200mini
            CONTROLLED_B200MINI = ControlledB200mini(ROOT, RADIO_LOCK)
        return CONTROLLED_B200MINI


def b200mini_antenna_hardware(proof=None):
    if ACTIVE_RECEIVER != 'b200mini':
        return None
    if proof is None:
        state = controlled_b200mini().snapshot()
        latest = state.get('latest') or {}
        # A historical capture cannot establish the port on a new USB attachment.
        if not state['connected'] or latest.get('connection_id') != state.get('connection_id'):
            return None
        proof = latest
    return {'receiver_id': 'B200mini:' + proof['serial'],
            'rx_port': proof['settings']['antenna_port'], 'connection_id': proof['connection_id']}


def process_b200mini_window(proof):
    from io import BytesIO

    import numpy as np
    from live_rf_analysis import analyze_b200_window

    retained = proof.get('iq_retained', True)
    if retained:
        archive = (ROOT / proof['iq_path']).read_bytes()
        if hashlib.sha256(archive).hexdigest() != proof['iq_sha256']:
            raise RuntimeError('Empreinte I/Q différente du reçu UHD')
        samples = np.load(BytesIO(archive), allow_pickle=False)
        analysis = analyze_b200_window(samples, proof['settings'], captured_utc=proof['captured_utc'],
                                       iq_sha256=proof['iq_sha256'], temporal=proof.get('temporal'))
    else:
        analysis = proof['acquisition_analysis']
    setup = antenna_profiles().setup(b200mini_antenna_hardware(proof))
    coverage = search_evidence().ingest_coverage(proof, antenna_setup=setup)
    with GUARD:
        run = OPERATION_RUN
        if retained and run and MONITOR_ENABLED and operation_recent(proof.get('captured_utc'), run['started_s'], 10):
            if run.get('model_consumer'):
                run['model_consumer'].submit(proof)
            if run.get('ble_consumer'):
                run['ble_consumer'].schedule(proof)
    return {**analysis, 'capture_continuity_verified': proof.get('continuity_verified') is True,
            'coverage_window': coverage or None}


def b200_window_digest_matches(capture, other, *, analysis=False):
    digest_field = 'iq_samples_sha256' if capture.get('iq_retained') is False else 'iq_sha256'
    other_field = 'input_' + digest_field if analysis else digest_field
    return bool(capture.get(digest_field) and capture.get('captured_utc') == other.get('captured_utc')
                and capture[digest_field] == other.get(other_field))


def b200mini_observation():
    global B200MINI_OBSERVATION
    with GUARD:
        if B200MINI_OBSERVATION is None:
            from b200mini_observation import B200miniObservation
            B200MINI_OBSERVATION = B200miniObservation(ROOT, controlled_b200mini, process_b200mini_window)
        return B200MINI_OBSERVATION


def search_map_snapshot(ident):
    mission = search_missions().snapshot(ident)
    evidence = search_snapshot()
    from antenna_coverage import coverage_for_observation

    coverage = evidence.get('rf_coverage') or {}
    setup = antenna_profiles().setup(b200mini_antenna_hardware())
    window = next((point for point in reversed(coverage.get('windows', []))
                   if point.get('receiver') and point.get('band_eligible')), None)
    coverage['conditional_coverage'] = coverage_for_observation(ROOT, setup, window)
    coverage['antenna_setup'] = setup
    return {**mission, 'rf_coverage': coverage,
            'receiver': evidence.get('receiver'), 'receiver_track': evidence.get('receiver_track', [])}


def select_controlled_receiver(receiver):
    global ACTIVE_RECEIVER
    with RECEIVER_SELECT_LOCK:
        if receiver == ACTIVE_RECEIVER:
            return
        if ACTIVE_RECEIVER == 'b200mini':
            BLE_LAB_CANCEL.set()
            if B200MINI_OBSERVATION is not None:
                B200MINI_OBSERVATION.stop(wait=True)
        if any(controller is not None and controller.running
               for controller in (CONTROLLED_PLUTO, CONTROLLED_B200MINI)):
            raise BlockingIOError('Arrêter la capture en cours avant de changer de récepteur')
        with GUARD:
            current_job = JOBS.get(ACTIVE, {})
            if current_job.get('status') in ('queued', 'running'):
                raise BlockingIOError('Attendre la fin du travail radio avant de changer de récepteur')
        if ACTIVE_RECEIVER == 'usrp' and MONITOR is not None:
            MONITOR.stop(wait=True)
        if ACTIVE_RECEIVER == 'pluto' and PLUTO is not None:
            PLUTO.stop(wait=True)
            fail_pluto_collections('Récepteur changé pendant la collecte Pluto')
        if not RADIO_LOCK.acquire(blocking=False):
            raise BlockingIOError('Une opération utilise encore un récepteur')
        try:
            ACTIVE_RECEIVER = receiver
        finally:
            RADIO_LOCK.release()


def lab_snapshot():
    global RADIO_HISTORY
    # Cached observations only: opening the view does not run hardware diagnostics.
    from protocol_sensors import lab_ble_scope

    field = field_snapshot()
    with GUARD:
        protocols = {key: PROTOCOL_STATE.get(key) for key in
                     ('mode', 'status', 'ended_utc', 'sensors', 'counts', 'devices')}
        records = json.loads(ANTENNA_MEASUREMENTS_FILE.read_text()) if ANTENNA_MEASUREMENTS_FILE.exists() else []
    with GUARD:
        if RADIO_HISTORY is None:
            from radio_history import RadioHistory
            RADIO_HISTORY = RadioHistory(ROOT)
    radio = pluto_observer().snapshot()
    if not radio.get('latest'):
        radio['latest'] = RADIO_HISTORY.last_sdr()
    events = RADIO_HISTORY.observe(radio, protocols)
    return {'field': field, 'radio': radio, 'events': events, 'active_receiver': ACTIVE_RECEIVER,
            'monitoring': {'active': MONITOR_ENABLED, 'native_only': NATIVE_ONLY},
            'controlled_pluto': {**controlled_pluto().snapshot(), 'enabled': not NATIVE_ONLY},
            'controlled_b200mini': {**controlled_b200mini().snapshot(), 'enabled': not NATIVE_ONLY},
            'b200mini_observation': b200mini_observation().snapshot(),
            'ble_lab': {**BLE_LAB_RESULT, 'configured': lab_ble_scope() is not None},
            'guidance': pluto_guidance().snapshot(), 'guided_search': guided_search().latest(), 'protocols': protocols,
            'antennas': json.loads(ANTENNAS_FILE.read_text()), 'antenna_measurements': records,
            'bluetooth_state': {'state': 'UNKNOWN', 'label': 'État de connexion non déterminé',
                'reason': 'Une annonce BLE ou des sauts de fréquence ne prouvent pas une association.'}}


def b200_reference_evidence():
    """Expose the curated historical experiments separately from live observations."""
    manifest = ROOT / 'data/research/b200-reference/summary.json'
    try:
        with manifest.open() as stream:
            result = json.loads(stream.read(16 * 1024))
    except (OSError, ValueError):
        return None
    if not isinstance(result, dict) or result.get('mode') != 'REPLAY' or result.get('iq_origin') != 'REAL':
        return None
    return result


def live_torchsig_evidence():
    """Only serve fresh, real RX inference receipts from the local lab runner."""
    manifest = ROOT / 'data/research/b200-reference/live-torchsig.json'
    try:
        with manifest.open() as stream:
            proof = json.loads(stream.read(64 * 1024))
        if (proof.get('mode') != 'REAL' or proof.get('status') != 'LIVE'
                or proof.get('receive_only') is not True or proof.get('sample_rate_sps') != 10_000_000):
            return None
        latest = proof['latest']
        updated = datetime.fromisoformat(proof['updated_utc'])
        captured = datetime.fromisoformat(latest['captured_utc'])
        now = datetime.now(timezone.utc)
        if any(not 0 <= (now - timestamp).total_seconds() <= 5 for timestamp in (updated, captured)):
            return None
        checksum = latest['iq_sha256']
        if not isinstance(checksum, str) or re.fullmatch(r'[0-9a-f]{64}', checksum) is None:
            return None
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return None
    regions = latest.get('model_region_count')
    return {'mode': 'REAL', 'status': 'LIVE', 'sample_rate_sps': proof['sample_rate_sps'],
            'captured_utc': latest['captured_utc'], 'iq_sha256': checksum, 'field_validated': False,
            'center_hz': proof.get('center_hz'), 'model_region_count': regions if type(regions) is int and regions >= 0 else None,
            'dsp_candidate': latest.get('dsp_status') == 'ENERGY_CANDIDATE'}


def rescue_dashboard_health(lab):
    """Project verified evidence into the dashboard without opening a receiver."""
    b200 = lab.get('controlled_b200mini')
    pluto = lab.get('controlled_pluto')
    if b200 is None or pluto is None:
        return None
    last = b200['latest'] or {}
    operation = b200['last_operation'] or {}
    current = (b200['connected'] and b200.get('connection_id') is not None
               and last.get('connection_id') == b200['connection_id'])
    setup = antenna_profiles().setup(b200mini_antenna_hardware(last) if current else None)
    position = receiver_positioning().snapshot()
    observation = lab.get('b200mini_observation') or {}
    stamp = last.get('captured_utc')
    age = None
    if stamp:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace('Z', '+00:00'))).total_seconds()
        except (ValueError, TypeError):
            pass
    recent = current and age is not None and 0 <= age <= 10
    quality = last.get('quality') or {}
    latest_window = observation.get('latest_window') or {}
    analysis = observation.get('analysis') or {}
    matching_analysis = current and b200_window_digest_matches(last, analysis, analysis=True)
    low, high = (analysis.get(key) for key in ('usable_frequency_low_hz', 'usable_frequency_high_hz'))
    digitized_band = high - low if matching_analysis and isinstance(low, (int, float)) and isinstance(high, (int, float)) else None
    error = observation.get('error') if observation.get('status') == 'ERROR' else None
    if b200['status'] == 'ERROR' and operation.get('status') != 'CANCELLED':
        error = error or operation.get('error')
    if error or b200['status'] == 'ERROR':
        display_status = 'Erreur UHD'
    elif recent and b200['running']:
        display_status = 'Actif · mesure réelle'
    elif b200['status'] == 'BOOTSTRAP' or (b200['running'] and not current):
        display_status = 'En initialisation'
    elif b200['connected']:
        display_status = 'Connecté · réception en attente' if b200['running'] else 'Connecté · acquisition arrêtée'
    elif not b200.get('enabled', True) or b200['usb'].get('status') == 'PRESENT':
        display_status = 'Configuration requise'
    else:
        display_status = 'Indisponible'
    usb_mode = None
    if current and (last.get('batch_id') or last.get('capture_path')):
        batch_id = last.get('batch_id')
        journal = (ROOT / 'data/b200mini' / batch_id / 'process.log' if batch_id
                   else (ROOT / last['capture_path']).with_name('process.log'))
        try:
            with journal.open(errors='replace') as stream:
                match = re.search(r'Operating over USB ([23])\.', stream.read(8192))
            if match:
                usb_mode = f'USB {match[1]}.0'
        except OSError:
            pass
    return {
        'b200mini': {
            'status': b200['status'], 'usb': b200['usb'], 'usb_mode': usb_mode,
            'serial': last.get('serial') if current else operation.get('serial') if b200['connected'] else None,
            'uhd_version': (last.get('uhd_version') if current else None) or operation.get('uhd_version'),
            'running': b200['running'], 'last_error': error, 'display_status': display_status,
            'last_capture_utc': stamp, 'age_s': age, 'recent_measurement': recent,
            'sample_count': last.get('sample_count') if current else None,
            'analyzed_bandwidth_hz': digitized_band,
            'clipping_detected': quality.get('clipping_detected') if current else None,
            'continuity_verified': quality.get('continuity_verified') if current else None,
            'gap_s': latest_window.get('gap_s') if current and b200_window_digest_matches(last, latest_window) else None,
            'iq_retained': last.get('iq_retained', True) if current else None,
            'firmware_version': None, 'fpga_version': None,
            'settings': last.get('settings') if current else None,
        },
        'pluto': {'running': pluto['running'], 'usb': pluto['usb'],
                  'last_operation_status': (pluto['last_operation'] or {}).get('status'),
                  'last_capture_utc': (pluto['latest'] or {}).get('captured_utc')},
        'antenna': {'id': setup['antenna_id'], 'status': setup['status'],
                    'confirmed_by_operator': setup['status'] == 'OPERATOR_CONFIRMED'},
        'b200_reference': b200_reference_evidence(),
        'live_torchsig': live_torchsig_evidence(),
        'native': {'wifi': lab['field']['modules']['wifi'], 'bluetooth': lab['field']['modules']['bluetooth'],
                   'positioning': {'status': position['status'], 'source_mode': position['source_mode'],
                                   'age_s': position.get('fix_age_s')}},
    }


def log(message, level='INFO'):
    entry = {'utc': utc(), 'level': level, 'message': str(message)[:2000]}
    with GUARD:
        LOGS.append(entry)
        with (ROOT / 'data' / 'research_journal.jsonl').open('a', encoding='utf-8') as journal:
            journal.write(json.dumps(entry, ensure_ascii=False) + '\n')
    print(f"[DORaM {level}] {entry['message']}", flush=True)


def run_records():
    records = []
    for path in sorted(RUNS.glob('*/record.json'), reverse=True)[:100]:
        try:
            record = json.loads(path.read_text())
            record.pop('analysis', None)
            records.append(record)
        except (ValueError, OSError):
            log('Métadonnées illisibles: ' + path.parent.name, 'WARN')
    return records


def provenance(path):
    record = path.parent / 'record.json'
    if record.is_file():
        try:
            return json.loads(record.read_text()).get('mode', 'UNKNOWN')
        except (ValueError, OSError):
            pass
    name = str(path).upper()
    if any(tag in name for tag in ('SYNTHETIC', 'SIMULATION', 'DEMO')):
        return 'SIMULATED'
    if any(tag in name for tag in ('PASSIVE_RX', 'V03_RX', '_RX/')):
        return 'REAL'
    return 'UNKNOWN'


def inventory():
    files = []
    for base in ALLOWED_DATA:
        for path in sorted((ROOT / base).rglob('*')):
            if not path.is_file() or path.suffix not in ('.json', '.csv', '.md', '.html', '.pdf', '.complex64', '.bin', '.svg', '.png', '.jsonl'):
                continue
            if path.is_symlink():
                continue
            try:
                safe_data_path(str(path.relative_to(ROOT)))
            except (ValueError, FileNotFoundError):
                continue
            files.append({'path': str(path.relative_to(ROOT)), 'size': path.stat().st_size,
                          'kind': 'IQ' if path.suffix in ('.bin', '.complex64') else path.suffix[1:].upper(),
                          'mode': provenance(path), 'provenance_basis': 'record_or_archive_label_not_hardware_validation'})
    saved_antennas = json.loads(ANTENNAS_FILE.read_text()) if ANTENNAS_FILE.exists() else []
    return {'files': files[:5000], 'antennas': saved_antennas + [
        {'id': 'petite_antenne', 'label': 'Petite antenne historique', 'frequency_range_hz': None, 'gain_dbi': None, 'connector': 'UNKNOWN', 'polarization': 'UNKNOWN', 'calibrated': False},
        {'id': 'grande_antenne', 'label': 'Grande antenne historique', 'frequency_range_hz': None, 'gain_dbi': None, 'connector': 'UNKNOWN', 'polarization': 'UNKNOWN', 'calibrated': False}]}


def job_public(job):
    return {key: value for key, value in job.items() if key != 'stop_event'}


def create_job(kind, operation):
    global ACTIVE
    with GUARD:
        if ACTIVE and JOBS[ACTIVE]['status'] in ('queued', 'running'):
            raise BlockingIOError('Une opération est déjà en cours')
        ident = uuid.uuid4().hex
        job = {'id': ident, 'status': 'queued', 'kind': kind, 'created_utc': utc(),
               'progress': None, 'result': None, 'error': None, 'stop_event': threading.Event()}
        JOBS[ident] = job
        ACTIVE = ident
        # Keep bounded job metadata in memory; full results persist on disk.
        for old in list(JOBS)[:-40]:
            JOBS.pop(old, None)
    def execute():
        job['status'] = 'running'
        log(kind + ' démarré : ' + ident)
        try:
            job['result'] = operation(job)
            job['status'] = 'stopped' if job['stop_event'].is_set() else 'completed'
        except Exception as error:
            job['error'] = str(error)
            job['status'] = 'failed'
            log(kind + ': ' + str(error), 'ERROR')
        finally:
            job['finished_utc'] = utc()
            log(kind + ' : ' + job['status'])
    POOL.submit(execute)
    return ident


def mission_evidence():
    global MISSION
    with GUARD:
        if MISSION is None:
            from mission_evidence import MissionEvidence
            MISSION = MissionEvidence()
        return MISSION


def rescue_navigation():
    global RESCUE
    with GUARD:
        if RESCUE is None:
            from rescue_navigation import RescueNavigation
            RESCUE = RescueNavigation()
        return RESCUE


def rf_ai():
    global RF_AI
    with GUARD:
        if RF_AI is None:
            from pretrained_rf import PretrainedRF
            RF_AI = PretrainedRF(ROOT)
        return RF_AI


def decode_ble_record(ident):
    """Use recorded effective RX settings; never accept an arbitrary I/Q path."""
    if not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', ident):
        raise ValueError('Identifiant de capture requis')
    folder = RUNS / ident
    record = json.loads((folder / 'record.json').read_text())
    file = safe_data_path(record.get('raw_path'))
    if not file.is_relative_to(folder.resolve()):
        raise ValueError('Le fichier I/Q doit appartenir à la capture sélectionnée')
    config = record.get('actual_hardware') or record.get('actual_config') or record.get('config') or {}
    if config.get('antenna_port') != 'RX2':
        raise ValueError('Ce protocole de mesure utilise uniquement le port RX2')
    from ble_decoder import decode_file
    result = decode_file(file, sample_rate_sps=config.get('sample_rate_sps'),
                         frequency_hz=config.get('frequency_hz'), mode=record.get('mode', 'UNKNOWN'))
    return {**result, 'run_id': ident, 'source_created_utc': record.get('created_utc'),
            'frequency_hz': config.get('frequency_hz'), 'sample_rate_sps': config.get('sample_rate_sps'),
            'gain_db': config.get('gain_db'), 'antenna_port': config['antenna_port'],
            'quality': record.get('quality', {})}


def aggregate_ble(captures):
    """Logical address groups within this process; no physical-device census."""
    from statistics import median
    groups = {}
    for capture in captures:
        for source in capture.get('sources', []):
            key = source['id']
            group = groups.setdefault(key, {'id': key, 'packet_count': 0, 'frequencies_hz': [],
                                           'packet_types': {}, 'measurements': []})
            group['packet_count'] += source['packet_count']
            group['frequencies_hz'] = sorted(set(group['frequencies_hz'] + source.get('frequencies_hz', [])))
            for kind, count in source.get('packet_types', {}).items():
                group['packet_types'][kind] = group['packet_types'].get(kind, 0) + count
            group['measurements'].append({k: source.get(k) for k in ('relative_power_db_median', 'relative_power_db_range')} |
                {k: capture.get(k) for k in ('run_id', 'frequency_hz', 'gain_db', 'source_created_utc')})
    for group in groups.values():
        powers = [m['relative_power_db_median'] for m in group['measurements']
                  if type(m.get('relative_power_db_median')) in (float, int) and math.isfinite(m['relative_power_db_median'])]
        ranges = [m['relative_power_db_range'] for m in group['measurements'] if m.get('relative_power_db_range')]
        group['relative_power_db_median'] = median(powers) if powers else None
        group['relative_power_db_range'] = [min(r[0] for r in ranges), max(r[1] for r in ranges)] if ranges else None
    modes = {c.get('mode') for c in captures}
    return {'mode': next(iter(modes)) if len(modes) == 1 else 'UNKNOWN', 'source': 'USRP_RX2',
            'created_utc': utc(), 'decoder': 'blue-dragon', 'native_bluetooth_used': False,
            'decoded_crc_packets': sum(c.get('decoded_crc_packets', 0) for c in captures),
            'advertising_packets': sum(c.get('advertising_packets', 0) for c in captures),
            'source_group_count': len(groups), 'sources': list(groups.values()), 'captures': captures,
            'power_summary_method': 'MEDIAN_OF_CAPTURE_MEDIANS_UNCALIBRATED_AGC',
            'distance_m': None, 'human_probability': None,
            'limits': ['Groupes d’adresses temporaires, pas un nombre de téléphones ou de personnes.',
                       'Les changements d’adresse peuvent séparer un appareil en plusieurs groupes.',
                       'Les niveaux relatifs dépendent du gain, de la propagation et de la chaîne de décodage.',
                       'Les médianes regroupées sont des médianes de captures ; aucune conversion en mètres.',
                       'Les horodatages des paquets sont relatifs aux échantillons, avec des trous RX possibles.']}


def _remove_automatic_raw(folder, job_id):
    """Only this job's newly created, explicitly marked automatic raw data."""
    folder = Path(folder)
    if folder.is_symlink() or folder.parent.resolve() != RUNS.resolve():
        return
    request_file = folder / 'request.json'
    if not request_file.is_file():
        return
    request = json.loads(request_file.read_text())
    config = request.get('config', {})
    if config.get('automatic_capture_job_id') != job_id:
        return
    file = folder / 'record.json'
    record = json.loads(file.read_text()) if file.is_file() else {
        'id': folder.name, 'mode': 'REAL', 'config': config, 'status': 'FAILED'}
    removed = []
    for raw in folder.iterdir():
        if raw.name.endswith(('.complex64', '.bin', '.cfile', '.iq')) and raw.is_file() and not raw.is_symlink():
            removed.append(raw.name)
            raw.unlink()
    record.update(automatic_capture=True, raw_retained=False,
                  raw_removed_reason='AUTOMATIC_TEMPORARY_IQ_DECODED_OR_ABORTED',
                  removed_raw_files=record.get('removed_raw_files') or record.get('raw_files', []))
    record['privacy'] = {'device_identifiers_collected': False,
        'retention': 'Automatic temporary IQ removed; bounded automatic metadata and reports only'}
    from experiment_engine import record_experiment
    record_experiment(folder, record)
    return removed


def _retain_automatic_artifacts(report, folders, job_id):
    # Session-owned paths only. Never inspect or purge historical/manual runs.
    AUTO_ARTIFACTS.append((Path(report) if report is not None else None, tuple(Path(p) for p in folders), job_id))
    while len(AUTO_ARTIFACTS) > 30:
        old_report, old_folders, old_job = AUTO_ARTIFACTS.popleft()
        if old_report is not None and old_report.parent == ROOT / 'data' / 'validation' and old_report.name == 'USRP_BLE_' + old_job + '.json':
            old_report.unlink(missing_ok=True)
        for folder in old_folders:
            if folder.is_symlink() or folder.parent.resolve() != RUNS.resolve():
                continue
            request = folder / 'request.json'
            if request.is_file() and json.loads(request.read_text()).get('config', {}).get('automatic_capture_job_id') == old_job:
                # All contents came from this automatic job. Raw IQ was removed already.
                shutil.rmtree(folder)


def _automatic_ai(record):
    global AUTO_AI_CHECKED_AT, AI_LAST_RESULT
    now = time.monotonic()
    if now - AUTO_AI_CHECKED_AT < AUTO_AI_INTERVAL_S:
        return
    AUTO_AI_CHECKED_AT = now
    try:
        model = rf_ai()
        if not model.status().get('available'):
            AUTO_STATE['ai_status'] = 'UNAVAILABLE'
            return
        AUTO_STATE['ai_status'] = 'ANALYZING_RF_REGIONS'
        config = record.get('actual_hardware') or record.get('config') or {}
        result = model.analyze(safe_data_path(record['raw_path']), mode='REAL',
            center_hz=config.get('frequency_hz'), sample_rate_sps=config.get('sample_rate_sps'))
        result.update(run_id=record['id'], created_utc=utc(), source_created_utc=record.get('created_utc'),
                      automatic=True, source='USRP_RX2')
        with GUARD:
            AI_LAST_RESULT = result
            AUTO_STATE.update(ai_status='RF_REGIONS_ANALYZED_NOT_DEVICES', ai_error=None)
    except Exception as error:
        with GUARD:
            AUTO_STATE.update(ai_status='FAILED', ai_error=str(error)[:500])


def scan_ble(job, automatic=False):
    global BLE_LAST_RESULT
    captures, folders = [], []
    report = None
    try:
        for index, frequency in enumerate((2403e6, 2427e6, 2479e6)):
            if job['stop_event'].is_set():
                break
            config = capture_config({'mode': 'REAL', 'frequency_hz': frequency, 'sample_rate_sps': 4e6,
                'bandwidth_hz': 4e6, 'gain_db': 35, 'duration_s': 2, 'antenna_port': 'RX2',
                'antenna_label': 'ANTENNE_RX2_NON_CARACTERISEE',
                'experiment': {'objective': 'Décoder des annonces BLE depuis les I/Q USRP RX2',
                               'conditions': 'Trois bandes successives ; aucune émission SDR ; aucune attribution à un téléphone'}})
            before = set(RUNS.iterdir()) if automatic else set()
            if automatic:
                config['automatic_capture_job_id'] = job['id']
            try:
                record = acquire(config, job)
            finally:
                if automatic:
                    folders.extend(p for p in RUNS.iterdir() if p not in before and p not in folders)
            if job['stop_event'].is_set():
                break
            captures.append(decode_ble_record(record['id']))
            if automatic and index == 0 and not job['stop_event'].is_set():
                _automatic_ai(record)
            if automatic:
                _remove_automatic_raw(RUNS / record['id'], job['id'])
                captures[-1]['raw_retained'] = False
            job['progress'] = (index + 1) / 3
        result = aggregate_ble(captures)
        result['automatic'] = automatic
        result['status'] = 'STOPPED_PARTIAL' if job['stop_event'].is_set() else (
            'BLE_ADVERTISING_OBSERVED' if result['advertising_packets'] else 'NO_VALIDATED_ADVERTISING')
        directory = ROOT / 'data' / 'validation'
        directory.mkdir(exist_ok=True)
        report = directory / ('USRP_BLE_' + job['id'] + '.json')
        result['report_path'] = str(report.relative_to(ROOT))
        result['raw_retained'] = not automatic
        write_json(report, result)
        with GUARD:
            BLE_LAST_RESULT = result
        callback = globals().get('on_auto_radio_result')
        if callable(callback):
            callback(result)
        return result
    finally:
        if automatic:
            for folder in folders:
                try:
                    _remove_automatic_raw(folder, job['id'])
                except (OSError, ValueError) as error:
                    log('Nettoyage I/Q automatique : ' + str(error), 'WARN')
            if report is not None or folders:
                _retain_automatic_artifacts(report, folders, job['id'])


def automation_status():
    with GUARD:
        value = dict(AUTO_STATE)
    value['next_scan_in_s'] = max(0, round(value['next_scan_at_s'] - time.time())) if value['enabled'] else None
    value.update(automatic_enabled=value['enabled'], interval_s=AUTO_INTERVAL_S,
        native_scan_status=('STOPPING' if NATIVE_SCAN_CANCEL.is_set() else 'SCANNING') if NATIVE_SCAN_ACTIVE.is_set()
                           else ('PAUSED' if not MONITOR_ENABLED or NATIVE_SCAN_CANCEL.is_set() else 'WAITING'),
        native_scan_cancel_requested=NATIVE_SCAN_CANCEL.is_set(),
        native_pause_note='Le helper natif reçoit une demande d’arrêt ; les résultats d’un scan annulé ne sont pas publiés.',
        raw_iq_retention='TEMPORARY_AUTOMATIC_ONLY', automatic_reports_retained=30,
        automatic_storage_scope='CURRENT_SERVER_SESSION',
        transmission={'sdr': False, 'wifi_injection': False, 'bluetooth_injection': False,
                      'native_ble_active_requests_possible': native_assist_enabled()},
        limits=['Réception et décodage BLE successifs, pas une couverture simultanée.',
                'Les annonces valides ne sont pas des téléphones ou des personnes identifiés.',
                'L’IA signale des régions RF ; elle ne fournit aucune position ni probabilité humaine.'])
    value['active_receiver'] = ACTIVE_RECEIVER
    if ACTIVE_RECEIVER == 'pluto':
        radio = pluto_observer().snapshot()
        value.update(enabled=radio['running'], automatic_enabled=radio['running'],
                     status=radio['status'], error=radio['last_error'],
                     completed_passes=radio['completed_captures'],
                     last_completed_utc=radio['last_success_utc'],
                     last_packet_count=None, last_source_group_count=None,
                     interval_s=radio['interval_s'], next_scan_at_s=None, next_scan_in_s=None,
                     limits=['Captures SDR Pluto intermittentes, sans décodage de protocole.',
                             'Ni appareil, ni distance, ni présence humaine identifiés.'])
    return value


def _run_automatic_pass(job):
    with GUARD:
        AUTO_STATE.update(status='CAPTURING_DECODING', error=None)
    try:
        result = scan_ble(job, automatic=True)
        with GUARD:
            AUTO_STATE.update(status='WAITING', last_completed_utc=utc(),
                completed_passes=AUTO_STATE['completed_passes'] + 1,
                last_packet_count=result['decoded_crc_packets'],
                last_source_group_count=result['source_group_count'])
        return result
    except Exception as error:
        with GUARD:
            AUTO_STATE.update(status='FAILED_RETRY_SCHEDULED', error=str(error)[:500])
        raise
    finally:
        with GUARD:
            AUTO_STATE['next_scan_at_s'] = time.time() + AUTO_INTERVAL_S


def automatic_tick(now=None):
    """One bounded scheduler decision; tests use mocks, no hardware on import."""
    if ACTIVE_RECEIVER != 'usrp':
        return None
    now = time.time() if now is None else now
    with GUARD:
        if not AUTO_STATE['enabled'] or not MONITOR_ENABLED:
            AUTO_STATE['status'] = 'PAUSED'
            return None
        active = JOBS.get(ACTIVE)
        if active and active.get('status') in ('queued', 'running'):
            if active.get('kind') == AUTO_BLE_KIND:
                AUTO_STATE['status'] = 'CAPTURING_DECODING'
            else:
                AUTO_STATE['status'] = 'WAITING_FOR_RADIO_JOB'
            return None
        if now < AUTO_STATE['next_scan_at_s']:
            return None
    try:
        from ble_decoder import doctor
        if not doctor().get('available'):
            with GUARD:
                AUTO_STATE.update(status='DECODER_UNAVAILABLE', next_scan_at_s=now + AUTO_INTERVAL_S)
            return None
        ident = create_job(AUTO_BLE_KIND, _run_automatic_pass)
        with GUARD:
            AUTO_STATE.update(last_job_id=ident, next_scan_at_s=now + AUTO_INTERVAL_S)
        return ident
    except BlockingIOError:
        return None
    except Exception as error:
        with GUARD:
            AUTO_STATE.update(status='FAILED_RETRY_SCHEDULED', error=str(error)[:500],
                              next_scan_at_s=now + AUTO_INTERVAL_S)
        return None


def _start_automatic_thread():
    global AUTO_THREAD
    if AUTO_THREAD is not None and AUTO_THREAD.is_alive():
        return
    with GUARD:
        AUTO_STATE['next_scan_at_s'] = time.time() + 8
    def observe():
        while not SERVICES_STOP.is_set():
            automatic_tick()
            AUTO_WAKE.wait(1)
            AUTO_WAKE.clear()
    AUTO_THREAD = threading.Thread(target=observe, name='doram-auto-ble-analysis', daemon=True)
    AUTO_THREAD.start()


def ble_range_observations(requested):
    """Resolve power from saved USRP reports; never trust a browser-supplied RSSI."""
    if not isinstance(requested, list) or not 1 <= len(requested) <= 60:
        raise ValueError('Entre 1 et 60 mesures enregistrées requises')
    observations, reports, seen = [], {}, set()
    for ref in requested:
        if not isinstance(ref, dict):
            raise ValueError('Référence de mesure invalide')
        relative = ref.get('report_path')
        if not isinstance(relative, str) or not re.fullmatch(r'data/validation/USRP_BLE_[a-f0-9]{32}\.json', relative):
            raise ValueError('Rapport de capture BLE USRP requis')
        if relative not in reports:
            file = safe_data_path(relative)
            if file.stat().st_size > 8 * 1024 * 1024:
                raise ValueError('Rapport BLE trop volumineux')
            reports[relative] = json.loads(file.read_text())
        report = reports[relative]
        if report.get('mode') != 'REAL' or report.get('source') != 'USRP_RX2':
            raise ValueError('Seules les observations USRP RX2 réelles sont acceptées')
        run, source_id = ref.get('run_id'), ref.get('source_id')
        if not isinstance(run, str) or not isinstance(source_id, str):
            raise ValueError('Capture et groupe reçus requis')
        key = (run, source_id)
        if key in seen:
            raise ValueError('Une même capture ne compte pas comme plusieurs mesures')
        seen.add(key)
        capture = next((c for c in report.get('captures', []) if c.get('run_id') == run), None)
        if not capture or capture.get('mode') != 'REAL' or capture.get('antenna_port') != 'RX2':
            raise ValueError('Capture réelle RX2 absente du rapport')
        source = next((s for s in capture.get('sources', []) if s.get('id') == source_id), None)
        if not source or source.get('packet_count', 0) < 1:
            raise ValueError('Groupe absent de cette capture')
        observations.append({
            'mode': 'REAL', 'source_id': source_id, 'run_id': run,
            'frequency_hz': round(capture['frequency_hz']), 'gain_db': capture.get('gain_db'),
            'relative_power_db': source.get('relative_power_db_median'),
            'x_m': ref.get('x_m'), 'y_m': ref.get('y_m'),
            'known_distance_m': ref.get('known_distance_m'),
            'report_path': relative, 'source_created_utc': capture.get('source_created_utc'),
            'quality': capture.get('quality', {})})
    return observations


def persist_mission():
    # One bounded snapshot, no fabricated trajectory or historical archive edits.
    with MISSION_STORE_LOCK:
        result = mission_evidence().snapshot()
        result['session_id'] = MISSION_SESSION
        directory = ROOT / 'data' / 'missions'
        directory.mkdir(exist_ok=True)
        write_json(directory / (MISSION_SESSION + '.json'), result)
        write_json(ROOT / 'data' / 'mission_current.json', result)
    return result


def journal_mission_input(kind, value):
    with MISSION_STORE_LOCK:
        directory = ROOT / 'data' / 'missions'
        directory.mkdir(exist_ok=True)
        with (directory / (MISSION_SESSION + '_inputs.jsonl')).open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'created_utc': utc(), 'kind': kind, 'value': value},
                                    ensure_ascii=False, allow_nan=False) + '\n')


def declared_receiver_matches_role(value, role=None):
    # Legacy declarations were made at the Mac station. They cannot follow a
    # deployment to a remote onboard receiver without an explicit new declaration.
    if role is None:
        role = 'LOCAL_SENSOR' if platform.system() == 'Darwin' else 'REMOTE_SENSOR'
        saved = ROOT / 'data' / 'receiver_positioning.json'
        if saved.is_file():
            try:
                role = json.loads(saved.read_text()).get('receiver_role', role)
            except (OSError, ValueError, AttributeError):
                pass
    return value.get('receiver_role', 'LOCAL_SENSOR') == role


def search_evidence():
    global SEARCH
    with GUARD:
        if SEARCH is None:
            from search_evidence import SearchEvidence
            SEARCH = SearchEvidence()
            saved = ROOT / 'data' / 'search_fixed_receiver.json'
            if saved.is_file():
                try:
                    value = json.loads(saved.read_text())
                    if (value.get('provenance') == 'OPERATOR_DECLARED' and value.get('fixed_station') is True
                            and declared_receiver_matches_role(value)):
                        SEARCH.set_receiver(value)
                except (OSError, ValueError, TypeError):
                    log('Position fixe déclarée illisible ; nouvelle position requise', 'WARN')
        return SEARCH


def receiver_positioning():
    global POSITIONING
    with GUARD:
        if POSITIONING is None:
            from receiver_positioning import ReceiverPositioning
            saved = ROOT / 'data' / 'receiver_positioning.json'
            config = None
            if saved.is_file():
                try:
                    config = json.loads(saved.read_text())
                except (OSError, ValueError):
                    log('Configuration de position illisible ; source système sélectionnée', 'WARN')
            try:
                POSITIONING = ReceiverPositioning(lambda value: search_evidence().set_receiver(value), config=config)
            except ValueError:
                POSITIONING = ReceiverPositioning(lambda value: search_evidence().set_receiver(value))
                log('Configuration de position invalide ; source système sélectionnée', 'WARN')
        return POSITIONING


def on_auto_radio_result(result):
    # Map processing cannot turn a successful physical capture into a failed job.
    try:
        with GUARD:
            ai = AI_LAST_RESULT
        search_evidence().ingest(ble=result, ai=ai)
    except Exception as error:
        log('Carte des observations : ' + str(error), 'WARN')


def search_snapshot():
    collector = search_evidence()
    with GUARD:
        ble, ai = BLE_LAST_RESULT, AI_LAST_RESULT
    collector.ingest(ble=ble, ai=ai, monitor=MONITOR.snapshot() if MONITOR else None)
    automation = automation_status()
    automation['last_error'] = automation.get('error')
    due = automation.get('next_scan_at_s')
    automation['next_scan_utc'] = datetime.fromtimestamp(due, timezone.utc).isoformat() if due else None
    if MONITOR is not None:
        radio = MONITOR.snapshot()
        automation['radio_status'] = radio.get('status')
        if radio.get('status') == 'UNAVAILABLE' and automation.get('status') not in ('CAPTURING_DECODING', 'WAITING_FOR_RADIO_JOB'):
            automation['status'] = 'UNAVAILABLE'
            automation['last_error'] = radio.get('last_error') or radio.get('error')
    positioning = receiver_positioning().snapshot()
    track = positioning.pop('receiver_track', [])
    return {**collector.snapshot(), 'automation': automation, 'positioning': positioning,
            'receiver_track': track, 'updated_utc': utc()}


def observe_mission(snapshot):
    try:
        search_evidence().ingest(monitor=snapshot)
    except Exception as error:
        log('Observation cartographique : ' + str(error), 'WARN')
    if mission_evidence().observe_monitor(snapshot):
        persist_mission()


def pause_native_observations():
    """Cancel an in-flight OS scan without changing the user's assistance choice."""
    global PROTOCOL_STATE
    with GUARD:
        BLE_LAB_CANCEL.set()
        NATIVE_SCAN_CANCEL.set()
        PROTOCOL_STATE = {**PROTOCOL_STATE, 'status': 'PAUSED',
                          'native_requests_enabled': False, 'paused_utc': utc()}
    PROTOCOL_WAKE.set()


def _resume_native_observations():
    global NATIVE_SCAN_CANCEL
    with GUARD:
        # An older helper retains its cancelled event even after a rapid resume.
        if NATIVE_SCAN_CANCEL.is_set():
            NATIVE_SCAN_CANCEL = threading.Event()
    PROTOCOL_WAKE.set()


def native_assist_enabled():
    return OPERATION_RUN is None and ACTIVE_RECEIVER != 'b200mini' and NATIVE_ASSIST


def operation_timestamp(value):
    from mission_sensors import _timestamp
    stamp = _timestamp(value)
    return stamp.timestamp() if stamp else 0


def operation_recent(value, since, age=45):
    stamp = operation_timestamp(value)
    return stamp >= since and -2 <= time.time() - stamp <= age


def operation_pose(receiver):
    if (receiver and receiver.get('status') == 'CURRENT' and receiver.get('mode') == 'REAL'
            and abs(receiver['latitude_deg']) <= 85):
        return receiver
    return None


DEFAULT_PLANNING_RADIUS_M = 250


def operation_planning_radius(obj):
    radius = obj.get('planning_radius_m', DEFAULT_PLANNING_RADIUS_M)
    if set(obj) - {'planning_radius_m'} or type(radius) is not int or not 25 <= radius <= 5000:
        raise ValueError('Le rayon de planification doit être un entier de 25 à 5 000 m')
    return radius


def proposed_operation_area(fix, radius_m):
    """Freeze a planning center independently of coverage and localization."""
    if fix is None:
        return None
    return {'kind': 'PLANNING_AREA', 'radius_m': radius_m,
            'center': {key: fix[key] for key in ('mode', 'latitude_deg', 'longitude_deg',
                                               'accuracy_m', 'provenance', 'timestamp_s')}}


def operation_local_pose(fix, anchor):
    # Same tangent plane as the map. Longitude continuity at the dateline.
    delta = (fix['longitude_deg'] - anchor['longitude_deg'] + 180) % 360 - 180
    x = delta * 111320 * math.cos(math.radians(anchor['latitude_deg']))
    y = (fix['latitude_deg'] - anchor['latitude_deg']) * 111320
    return {'x_m': x, 'y_m': y, 'accuracy_m': fix['accuracy_m']}


def operation_cycle(cancel):
    """Use the native observation worker; never open a second SDR stream."""
    from protocol_sensors import measure_connected_wifi, scan_lab_ble
    with GUARD:
        run = OPERATION_RUN
        if not run or not MONITOR_ENABLED or cancel.is_set():
            return
        authorized = OPERATION_BLE_ALLOWED
    collector = search_evidence()
    before = operation_pose(collector.snapshot()['receiver'])
    with GUARD:
        if (OPERATION_RUN is run and MONITOR_ENABLED and not cancel.is_set()
                and before and not run.get('planning_area')):
            run['planning_area'] = proposed_operation_area(before, run['planning_radius_m'])
    started = time.time()
    wifi = measure_connected_wifi(ROOT)
    end = operation_pose(collector.snapshot()['receiver'])
    recent_fixes = [p for p in receiver_positioning().snapshot()['receiver_track']
                    if p['timestamp_s'] >= started]
    # An entire RSSI batch must belong to a position. A fresher but overlapping
    # position fix is accepted only at essentially the same reported location.
    stable = False
    if before and end and before['provenance'] == end['provenance']:
        offsets = [operation_local_pose(point, before) for point in (end, *recent_fixes)]
        stable = (all(point['provenance'] == before['provenance'] for point in recent_fixes)
                  and all(math.hypot(p['x_m'], p['y_m']) <= 0.5 for p in offsets))
    with GUARD:
        if OPERATION_RUN is not run or cancel.is_set() or not MONITOR_ENABLED:
            return
        run['wifi'] = {key: wifi.get(key) for key in
                       ('status', 'ended_utc', 'rssi_dbm', 'frequency_hz', 'reason', 'guidance_eligible')}
        if not stable:
            run['position_binding'] = 'INSUFFICIENT'
        else:
            run['position_binding'] = 'STABLE'
    if stable and before['accuracy_m'] <= 1000 and SEARCH_MEASUREMENT_LOCK.acquire(blocking=False):
        try:
            ident = run.get('mission_id')
            if not ident:
                anchor = {**{key: before[key] for key in ('latitude_deg', 'longitude_deg', 'accuracy_m')},
                          'x_axis_bearing_deg': 90}
                mission = search_missions().create({'mode': 'REAL', 'label': 'Recherche opérationnelle',
                    'anchor': anchor, 'bounds': dict(min_x_m=-10000, max_x_m=10000, min_y_m=-10000, max_y_m=10000)})
                with GUARD:
                    if OPERATION_RUN is not run or cancel.is_set() or not MONITOR_ENABLED:
                        return
                    run.update(mission_id=mission['id'], anchor=anchor)
                ident = mission['id']
            pose = operation_local_pose(before, run['anchor'])
            if max(abs(pose['x_m']), abs(pose['y_m'])) < 10000 and not cancel.is_set():
                wifi_data = wifi if operation_recent(wifi.get('ended_utc'), started) else None
                with GUARD:
                    calibration = run.get('calibration')
                calibrating = bool(calibration and calibration['requested_s'] <= started
                                   <= calibration['expires_s'] and calibration['status'] == 'PENDING'
                                   and wifi_data and wifi_data.get('guidance_eligible') is True)
                store = search_missions()
                state = store.collect(ident, {'position': pose, 'modules': ['WIFI'],
                                      'purpose': 'CALIBRATION' if calibrating else 'VALIDATION'},
                    wifi=wifi_data, receiver_provenance=before['provenance'],
                    sensor_states={'WIFI': {'status': wifi.get('status') if wifi_data else 'STALE'}})
                if calibrating:
                    row = next((r for r in reversed(state['events']) if r['purpose'] == 'CALIBRATION'
                                and r['captured_utc'] == wifi['ended_utc'] and r['quality'].get('eligible') is True), None)
                    if row and not cancel.is_set():
                        store.calibrate(ident, {'observation_id': row['id'],
                                                'known_distance_m': calibration['known_distance_m']})
                        with GUARD:
                            if run.get('calibration') is calibration:
                                run['calibration'] = {**calibration, 'status': 'RECORDED'}
        finally:
            SEARCH_MEASUREMENT_LOCK.release()
    if authorized and not cancel.is_set() and BLE_LAB_LOCK.acquire(blocking=False):
        try:
            with GUARD:
                if OPERATION_RUN is not run or not MONITOR_ENABLED or not OPERATION_BLE_ALLOWED:
                    return
            scoped = scan_lab_ble(stop_event=cancel)
            with GUARD:
                if OPERATION_RUN is run and not cancel.is_set() and OPERATION_BLE_ALLOWED:
                    run['ble'] = scoped
        finally:
            BLE_LAB_LOCK.release()


def operational_snapshot():
    with GUARD:
        run = dict(OPERATION_RUN or {})
        active = bool(run and MONITOR_ENABLED)
        permit = OPERATION_BLE_ALLOWED
        protocols = PROTOCOL_STATE
    since = run.get('started_s', time.time())
    native = (protocols.get('sensors') or {}).get('ble') or {}
    native = {key: native.get(key) for key in ('status', 'authorization', 'powered_on', 'note')}
    if native['status'] == 'OBSERVED' and not operation_recent(protocols.get('ended_utc'), since):
        native['status'] = 'STALE'
    wifi, ble = run.get('wifi') or {}, run.get('ble') or {}
    if not active or not operation_recent(wifi.get('ended_utc'), since):
        wifi = {'status': 'STALE' if wifi else 'WAITING', 'reason': wifi.get('reason')}
    if not active or not operation_recent(ble.get('ended_utc'), since):
        ble = {}
    evidence = search_snapshot()
    from antenna_coverage import coverage_for_observation
    from protocol_sensors import lab_ble_scope
    windows = [w for w in evidence['rf_coverage']['windows'] if active
               and w['mode'] == 'REAL' and w['capture_started_s'] >= since]
    selected = ACTIVE_RECEIVER
    expected_backend = {'b200mini': 'UHD', 'pluto': 'GNU_RADIO_IIO'}.get(selected)
    windows = [window for window in windows if window.get('backend') == expected_backend]
    observer = b200mini_observation().snapshot() if selected == 'b200mini' else {}
    if selected == 'b200mini':
        controlled = controlled_b200mini().snapshot()
        capture = controlled.get('latest') or {}
        radio_running = bool(observer['running'])
        if (not controlled['connected'] or capture.get('connection_id') != controlled.get('connection_id')
                or capture.get('mode') != 'REAL'):
            capture = {}
        radio_status = controlled.get('status')
        if active and radio_status != 'DISCONNECTED':
            radio_status = observer.get('status')
        error = observer.get('error')
    else:
        radio = pluto_observer().snapshot() if selected == 'pluto' else monitor_status()['monitor']
        radio_running = bool(radio.get('running')) if selected == 'pluto' else active and not radio.get('stale')
        capture = (radio.get('latest') or {}) if radio_running and not radio.get('stale') else {}
        radio_status, error = radio.get('status'), radio.get('last_error')
    if not active or not radio_running or not operation_recent(capture.get('captured_utc'), since, 10):
        capture = {}
    analysis = observer.get('analysis') or {}
    if not b200_window_digest_matches(capture, analysis, analysis=True):
        analysis = {}
    model_state = run['model_consumer'].snapshot() if active and run.get('model_consumer') else {}
    model = model_state.get('latest')
    if model and (not operation_recent(model.get('captured_utc'), since, 12)
                  or not any(w['iq_sha256'] == model.get('iq_sha256') for w in windows)):
        model = None
    transitions = []
    if capture and capture.get('quality', {}).get('clipping_detected') is False:
        temporal = capture.get('temporal') or {}
        events = sorted((e for e in temporal.get('events', []) if e.get('width_valid') is True
                         and all(isinstance(e.get(k), (int, float)) for k in ('start_s', 'end_s', 'center_hz'))),
                        key=lambda e: e['start_s'])
        transitions = [{'from_hz': a['center_hz'], 'to_hz': b['center_hz'], 'offset_s': b['start_s']}
                       for a, b in zip(events, events[1:])
                       if a['end_s'] <= b['start_s'] and abs(a['center_hz']-b['center_hz'])
                       > 2 * temporal.get('frequency_resolution_hz', 0)]
    advertising = None
    decoded_state = run['ble_consumer'].snapshot() if active and run.get('ble_consumer') else {}
    decoded = decoded_state.get('result')
    if (decoded and operation_recent(decoded.get('source_capture_utc'), since, 24)
            and any(w['iq_sha256'] == decoded.get('source_iq_sha256') for w in windows)):
        advertising = decoded
    if selected == 'pluto' and capture.get('iq_sha256') and PLUTO_BLE is not None:
        from capture_binding import bound_ble_advertising
        advertising = bound_ble_advertising(PLUTO_BLE.snapshot(), capture, capture['iq_sha256'])
    setup = antenna_profiles().setup(b200mini_antenna_hardware())
    positioned = next((w for w in reversed(windows) if w['receiver'] and w['band_eligible']), None)
    conditional = coverage_for_observation(ROOT, setup, positioned)
    mission = {}
    calibration = run.get('calibration')
    if calibration and calibration['status'] == 'PENDING' and calibration['expires_s'] < time.time():
        calibration = {**calibration, 'status': 'EXPIRED'}
    if active and run.get('mission_id'):
        state = search_missions().snapshot(run['mission_id'])
        if state.get('mode') == 'REAL':
            mission = {key: state[key] for key in ('id', 'mode', 'anchor', 'bounds', 'sources', 'map_guidance')}
            # An invalid current batch must immediately invalidate cached guidance.
            if run.get('position_binding') != 'STABLE' or wifi['status'] != 'OBSERVED':
                mission['map_guidance']['sources'] = []
                mission['sources'] = []
            mission['events'] = [{k: row.get(k) for k in ('id', 'position', 'captured_utc', 'quality',
                                 'sensor', 'power_db', 'power_unit', 'frequency_hz')}
                                 for row in state['events'][-120:] if row.get('mode') == 'REAL'
                                 and row.get('power_db') is not None
                                 and operation_recent(row.get('captured_utc'), since, 120)]
    return {'active': active, 'receiver': evidence['receiver'], 'positioning': evidence['positioning'],
            'planning_area': run.get('planning_area') if active else None,
            'track': [p for p in evidence['receiver_track'] if active and p.get('timestamp_s', 0) >= since],
            'rf': {'receiver': selected, 'status': radio_status, 'error': error, 'running': radio_running,
                   'capture': {k: capture.get(k) for k in ('captured_utc', 'settings', 'quality', 'spectrum', 'temporal',
                                                         'candidates', 'iq_sha256', 'iq_samples_sha256',
                                                         'iq_retained')} if capture else None,
                   'analysis': analysis or None, 'frequency_transitions': transitions,
                   'bluetooth_advertising': advertising,
                   'profile_metrics': {key: observer.get(key) for key in
                       ('adaptive', 'window_count', 'profile_windows', 'sampled_by_profile_s', 'profile_errors',
                        'profile_changes_s', 'discontinuities', 'clipped_windows', 'elapsed_s',
                        'fast_bursts_discarded', 'fast_recoveries', 'retain_baseline_every',
                        'raw_iq_windows', 'metadata_only_windows', 'raw_iq_file_bytes')} if active else {},
                   'ble_decoder_metrics': {k: v for k, v in decoded_state.items() if k != 'result'},
                   'temporal_fraction': observer.get('duty_cycle') if selected == 'b200mini' and active else None,
                   'gap_s': (observer.get('latest_window') or {}).get('gap_s') if selected == 'b200mini' and capture else None,
                   'channel_coverage': observer.get('channel_coverage') if selected == 'b200mini' and active else None},
            'antenna': {'id': setup['antenna_id'], 'status': setup['status'],
                        'port': (setup.get('receiver') or {}).get('rx_port')},
            'wifi': wifi, 'bluetooth': native, 'lab_ble': ble, 'lab_ble_available': lab_ble_scope() is not None,
            'lab_ble_allowed': permit, 'model': model, 'model_metrics': {k: v for k, v in model_state.items()
                if k != 'latest'}, 'windows': windows[-120:],
            'reception': [z for z in evidence['zones'] if active and z.get('status') == 'CURRENT'
                          and operation_timestamp(z.get('first_seen_utc')) >= since],
            'coverage': conditional, 'mission': mission, 'calibration': calibration, 'human_presence': 'UNKNOWN'}


def _native_observation_loop():
    global PROTOCOL_STATE
    from protocol_sensors import scan
    while not SERVICES_STOP.is_set():
        with GUARD:
            cancel = NATIVE_SCAN_CANCEL
            enabled = MONITOR_ENABLED and not cancel.is_set()
            assisted = native_assist_enabled()
        if not enabled:
            PROTOCOL_WAKE.wait(1)
            PROTOCOL_WAKE.clear()
            continue
        NATIVE_SCAN_ACTIVE.set()
        try:
            result = scan(duration_s=8 if assisted else 1, stop_event=cancel,
                          allow_native_requests=assisted)
        except Exception as error:
            result = {'mode': 'REAL', 'status': 'UNAVAILABLE', 'error': str(error),
                      'sensors': {}, 'devices': []}
        finally:
            NATIVE_SCAN_ACTIVE.clear()
        with GUARD:
            if MONITOR_ENABLED and cancel is NATIVE_SCAN_CANCEL and not cancel.is_set() and not SERVICES_STOP.is_set():
                PROTOCOL_STATE = result
        if cancel.is_set():
            continue
        if OPERATION_RUN is not None:
            try:
                operation_cycle(cancel)
            except Exception as error:
                log('Mesure opérationnelle : ' + str(error), 'WARN')
        PROTOCOL_WAKE.wait(5 if OPERATION_RUN is not None else 22 if assisted else 30)
        PROTOCOL_WAKE.clear()


def pluto_observer():
    global PLUTO
    with GUARD:
        if PLUTO is None:
            from pluto_observer import PlutoObserver
            PLUTO = PlutoObserver(ROOT, radio_lock=RADIO_LOCK, max_consecutive_errors=1,
                                  on_capture=collect_pluto_guidance,
                                  on_error=fail_pluto_collections)
        return PLUTO


def field_session():
    global FIELD_SESSION
    with GUARD:
        if FIELD_SESSION is None:
            from field_session import FieldSession
            FIELD_SESSION = FieldSession()
        return FIELD_SESSION


def pluto_ble():
    global PLUTO_BLE
    with GUARD:
        if PLUTO_BLE is None or PLUTO_BLE.stopped:
            from pluto_ble import PlutoBLE
            PLUTO_BLE = PlutoBLE(ROOT)
        return PLUTO_BLE


def persist_field():
    with FIELD_STORE_LOCK:
        snapshot = field_session().snapshot()
        write_json(ROOT / 'data' / 'experiments' / ('field_' + snapshot['id'] + '.json'), snapshot)


def fail_pluto_collections(reason):
    if PLUTO_GUIDANCE is not None:
        PLUTO_GUIDANCE.fail(reason)
    if FIELD_SESSION is not None:
        FIELD_SESSION.fail(reason)


def field_snapshot():
    radio = pluto_observer().snapshot()
    latest = radio.get('latest') or {}
    with GUARD:
        native = dict(PROTOCOL_STATE)
    sensors, counts = native.get('sensors', {}), native.get('counts', {})
    ended = native.get('ended_utc')
    native_age = None
    if ended:
        try:
            native_age = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(ended.replace('Z', '+00:00'))).total_seconds())
        except (ValueError, TypeError):
            pass
    wifi_status = sensors.get('wifi', {}).get('status', 'UNAVAILABLE')
    ble_status = sensors.get('ble', {}).get('status', 'UNAVAILABLE')
    if not MONITOR_ENABLED or native.get('stopped') or native.get('status') == 'PAUSED' or native_age is None or native_age > 30:
        if ble_status == 'OBSERVED':
            ble_status = 'STALE'
        if wifi_status == 'OBSERVED':
            wifi_status = 'STALE'
    session = field_session().snapshot()
    if not radio.get('running') or radio.get('stale') or radio.get('last_error'):
        if session['collection']['status'] == 'WAITING_FOR_CAPTURE':
            field_session().fail('Réception interrompue ; relancer l’écoute puis recommencer la mesure')
            session = field_session().snapshot()
    settings = latest.get('settings') or {}
    decoded = pluto_ble().snapshot()
    decoded_result = decoded.get('result') or {}
    decoded_status = decoded['status'] if radio.get('running') and not radio.get('stale') else 'STALE'
    return {'mode': 'REAL', 'updated_utc': utc(),
            'receiver': {**{k: radio.get(k) for k in ('running', 'status', 'stale', 'last_error', 'completed_captures', 'sampling_mode', 'interval_s', 'age_s', 'acquisition')},
                         'capture_duration_s': latest.get('nominal_duration_s')},
            'modules': {'sdr': {'status': 'OBSERVED' if radio.get('running') and not radio.get('stale') and latest else 'UNAVAILABLE', 'label': 'Pluto SDR'},
                        'wifi': {'status': wifi_status, 'age_s': native_age, 'count': counts.get('wifi_access_point_records', 0), 'cached': True},
                        'bluetooth': {'status': ble_status, 'count': counts.get('ble_advertisers', 0), 'age_s': native_age},
                        'sdr_ble': {'status': decoded_status, 'decoded_crc_packets': decoded_result.get('decoded_crc_packets') if decoded_status == 'READY' else None, 'age_s': decoded.get('age_s')}},
            'latest': {'captured_utc': latest.get('captured_utc'), 'power_relative_db': latest.get('power_relative_db'),
                       'candidate_count': len(latest.get('candidates', [])), 'frequency_hz': settings.get('frequency_hz'),
                       'bandwidth_hz': settings.get('rf_bandwidth_hz')},
            'session': session,
            'limitations': ['Les points indiquent où l’antenne a reçu les signaux, pas où se trouve une personne.',
                            'Puissance relative non étalonnée ; plusieurs émetteurs peuvent contribuer au niveau.',
                            'Captures rapprochées mais intermittentes ; continuité radio non vérifiée.',
                            'Wi-Fi : enregistrements de points d’accès en cache, sans fraîcheur connue.']}


def pluto_guidance():
    global PLUTO_GUIDANCE
    with GUARD:
        if PLUTO_GUIDANCE is None:
            from radio_guidance import RadioGuidance
            PLUTO_GUIDANCE = RadioGuidance()
        return PLUTO_GUIDANCE


def collect_pluto_guidance(latest):
    try:
        search_evidence().ingest_coverage(latest)
    except Exception as error:
        log('Géoréférencement GNU Radio : ' + str(error), 'WARN')
    try:
        pluto_ble().schedule(latest)
    except Exception as error:
        log('Décodage BLE Pluto indisponible : ' + str(error), 'WARN')
    if FIELD_SESSION is not None:
        try:
            if FIELD_SESSION.collect(latest):
                persist_field()
        except Exception as error:
            FIELD_SESSION.fail(str(error))
    guide = PLUTO_GUIDANCE
    if guide is None or guide.snapshot()['collection']['status'] != 'WAITING_FOR_CAPTURE':
        return
    try:
        import hashlib
        import io
        import numpy as np
        folder = (ROOT / 'data' / 'pluto').resolve()
        file = (ROOT / latest['iq_path']).resolve()
        if not file.is_relative_to(folder) or file.name != 'iq.npy':
            raise ValueError('Provenance I/Q Pluto invalide')
        data = file.read_bytes()
        if hashlib.sha256(data).hexdigest() != latest.get('iq_sha256'):
            raise ValueError('Empreinte de la capture incohérente')
        values = np.load(io.BytesIO(data), allow_pickle=False)
        guide.collect(latest, values)
        write_json(ROOT / 'data' / 'experiments' / ('guidance_' + uuid.uuid4().hex + '.json'),
                   {'created_utc': utc(), 'result': guide.snapshot()})
    except Exception as error:
        guide.fail(str(error))


def start_background_services(receiver='usrp', *, adaptive=False):
    global MONITOR, MONITOR_ENABLED, PROTOCOL_THREAD, ACTIVE_RECEIVER
    if receiver not in ('usrp', 'pluto', 'b200mini'):
        raise ValueError('Récepteur inconnu')
    ACTIVE_RECEIVER = receiver
    if NATIVE_ONLY:
        SERVICES_STOP.clear()
        MONITOR_ENABLED = True
        _resume_native_observations()
        if PROTOCOL_THREAD is None or not PROTOCOL_THREAD.is_alive():
            PROTOCOL_THREAD = threading.Thread(target=_native_observation_loop, name='doram-native-observations', daemon=True)
            PROTOCOL_THREAD.start()
        return
    if receiver in ('pluto', 'b200mini'):
        SERVICES_STOP.clear()
        MONITOR_ENABLED = True
        _resume_native_observations()
        receiver_positioning().start()
        if PROTOCOL_THREAD is None or not PROTOCOL_THREAD.is_alive():
            PROTOCOL_THREAD = threading.Thread(target=_native_observation_loop, name='doram-native-observations', daemon=True)
            PROTOCOL_THREAD.start()
        if receiver == 'b200mini':
            if adaptive:
                b200mini_observation().start(adaptive=True)
            else:
                b200mini_observation().start()
        return
    from live_monitor import LiveMonitor
    if MONITOR is None:
        from weak_signals import WeakSignalDetector
        detectors = collections.OrderedDict()
        previous_channel = None
        def process_samples(samples, center_hz, sample_rate_sps, gain_db):
            nonlocal previous_channel
            key = round(center_hz)
            if key not in detectors:
                if len(detectors) >= 6:
                    detectors.popitem(last=False)
                detectors[key] = WeakSignalDetector(mode='REAL')
            detector = detectors[key]
            if previous_channel != key:
                detector.mark_discontinuity()
            previous_channel = key
            return detector.process(samples, center_hz, sample_rate_sps, gain_db)
        MONITOR = LiveMonitor(ROOT, radio_lock=RADIO_LOCK, radio_requested=RADIO_REQUESTED,
                              sample_processor=process_samples, on_update=observe_mission)
    SERVICES_STOP.clear()
    MONITOR_ENABLED = True
    _resume_native_observations()
    MONITOR.start()
    receiver_positioning().start()
    _start_automatic_thread()
    if PROTOCOL_THREAD is None or not PROTOCOL_THREAD.is_alive():
        PROTOCOL_THREAD = threading.Thread(target=_native_observation_loop, name='doram-native-observations', daemon=True)
        PROTOCOL_THREAD.start()


def stop_background_services(wait=True):
    global MONITOR_ENABLED
    MONITOR_ENABLED = False
    SERVICES_STOP.set()
    if B200MINI_OBSERVATION is not None:
        B200MINI_OBSERVATION.stop(wait=wait)
    if CONTROLLED_PLUTO is not None:
        CONTROLLED_PLUTO.stop(wait=wait)
    if CONTROLLED_B200MINI is not None:
        CONTROLLED_B200MINI.stop(wait=wait)
    pause_native_observations()
    PROTOCOL_WAKE.set()
    AUTO_WAKE.set()
    if MONITOR is not None:
        MONITOR.stop(wait=wait)
    if PLUTO is not None:
        PLUTO.stop(wait=wait)
    if PLUTO_BLE is not None:
        PLUTO_BLE.stop(wait=wait)
    if OPERATION_RUN:
        for key in ('model_consumer', 'ble_consumer'):
            if OPERATION_RUN.get(key):
                OPERATION_RUN[key].stop()
    if POSITIONING is not None:
        POSITIONING.stop(wait=wait)
    if wait and PROTOCOL_THREAD is not None:
        PROTOCOL_THREAD.join(timeout=5)
    if wait and AUTO_THREAD is not None:
        AUTO_THREAD.join(timeout=5)


def monitor_status():
    global DECODER_CACHE, DECODER_CHECKED
    snapshot = MONITOR.snapshot() if MONITOR else {'mode': 'REAL', 'status': 'STOPPED', 'channels': []}
    snapshot['enabled'] = MONITOR_ENABLED
    with GUARD:
        protocols = PROTOCOL_STATE
    with GUARD:
        if DECODER_CACHE is None or time.monotonic() - DECODER_CHECKED > 60:
            try:
                from wifi_decoder import doctor as decoder_doctor
                DECODER_CACHE = decoder_doctor()
            except (ImportError, OSError) as error:
                DECODER_CACHE = {'status': 'UNAVAILABLE', 'reason': str(error)}
            DECODER_CHECKED = time.monotonic()
        decoder = DECODER_CACHE
    return {'monitor': snapshot, 'protocols': protocols, 'decoder': decoder,
            'native_assisted_enabled': native_assist_enabled(), 'prior_phone_information_required': False}


def acquire(config, job):
    # Continuous monitoring yields the shared radio to an explicit recording.
    RADIO_REQUESTED.set()
    try:
        with RADIO_LOCK:
            return _acquire_unlocked(config, job)
    finally:
        RADIO_REQUESTED.clear()


def _acquire_unlocked(config, job):
    from isolated_capture import capture_stream_isolated as capture_stream
    from runtime import digest
    folder = RUNS / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '_' + config['mode'])
    folder.mkdir(mode=0o700)
    write_json(folder / 'request.json', {'config': config, 'created_utc': utc(), 'state': 'acquiring'})
    def frame(value):
        if isinstance(value, dict):
            job['progress'] = value
    record = capture_stream(config, folder, job['stop_event'], on_frame=frame)
    record['id'] = folder.name
    record.setdefault('created_utc', utc())
    record['mode'] = config['mode']
    record.setdefault('config', config)
    record['state'] = 'stopped' if job['stop_event'].is_set() else 'complete'
    record['experiment'] = config.get('experiment', {})
    from detection_engine import analyze_spectrum
    record.setdefault('analysis', {})['mode'] = config['mode']
    actual = record.get('actual_hardware', config)
    record['detection'] = analyze_spectrum(record['analysis'], center_hz=actual['frequency_hz'], rate_sps=actual['sample_rate_sps']) if len(record['analysis'].get('power_db', [])) >= 16 else {'status': 'UNKNOWN', 'mode': config['mode'], 'methods': [], 'reason': 'No complete spectral window before stop'}
    record['raw_path'] = str((folder / record.get('raw_file', 'capture.iq.complex64')).relative_to(ROOT))
    from experiment_engine import record_experiment
    import numpy as np
    record['hardware'] = record.get('actual_hardware', 'none (simulation)')
    record['software_versions'] = {'python': platform.python_version(), 'numpy': np.__version__, 'uhd': record.get('actual_hardware', {}).get('uhd_version', 'NOT_USED')}
    return record_experiment(folder, record)


class Handler(SimpleHTTPRequestHandler):
    server_version = 'DORaM/1'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'strict-origin-when-cross-origin')
        policy = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if urlsplit(self.path).path in ('/api/rescue-os/report/file', '/api/search-missions/report'):
            # Generated reports escape all observations and contain only static inline CSS/SVG.
            policy = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        self.send_header('Content-Security-Policy', policy)
        super().end_headers()

    def respond(self, value, status=200):
        encode_started = time.monotonic()
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(payload)))
        if urlsplit(self.path).path in ('/api/lab', '/api/rescue-os'):
            self.send_header('Server-Timing', f'json_encode;dur={(time.monotonic()-encode_started)*1000:.3f}')
        self.end_headers()
        self.wfile.write(payload)

    def boundary(self):
        port = self.server.server_port
        hosts = (f'127.0.0.1:{port}', f'localhost:{port}')
        if self.headers.get('Host') not in hosts:
            self.respond({'error': 'Hôte local requis'}, 403)
            return False
        origin = self.headers.get('Origin')
        if origin is not None and origin not in tuple('http://' + host for host in hosts):
            self.respond({'error': 'Origine refusée'}, 403)
            return False
        # A safe top-level visit may originate from another site (e.g. a link).
        # Cross-site API access and mutations remain forbidden.
        navigation = (self.command == 'GET' and urlsplit(self.path).path in ('/', '/index.html', '/simple.html', '/rescue-os.html')
                      and self.headers.get('Sec-Fetch-Mode') == 'navigate'
                      and self.headers.get('Sec-Fetch-Dest') == 'document')
        if self.headers.get('Sec-Fetch-Site') == 'cross-site' and not navigation:
            self.respond({'error': 'Requête intersite refusée'}, 403)
            return False
        return True

    def do_GET(self):
        if not self.boundary():
            return
        try:
            self.get_route()
        except FileNotFoundError as error:
            self.respond({'error': str(error)}, 404)
        except (ValueError, TypeError, KeyError) as error:
            self.respond({'error': str(error)}, 400)
        except Exception as error:
            log(error, 'ERROR')
            self.respond({'error': str(error)}, 500)

    def get_route(self):
        url = urlsplit(self.path)
        path = url.path
        if path == '/api/operation':
            return self.respond(operational_snapshot())
        if path == '/api/rescue-os':
            lab = lab_snapshot()
            return self.respond({'lab': lab, 'health': rescue_dashboard_health(lab), **rescue_workflow().snapshot()})
        if path == '/api/rescue-os/report':
            return self.respond(rescue_workflow().snapshot()['report'])
        if path == '/api/rescue-os/report/file':
            query = parse_qs(url.query)
            ident, fmt = query.get('id', [''])[0], query.get('format', [''])[0]
            if not re.fullmatch(r'rescue_[0-9a-f]{32}', ident) or fmt not in ('html', 'pdf'):
                raise ValueError('Rapport ou format invalide')
            file = ROOT / 'data' / 'rescue_os' / 'reports' / ident / ('report.' + fmt)
            if not file.is_file():
                raise FileNotFoundError('Rapport absent')
            payload = file.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8' if fmt == 'html' else 'application/pdf')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if path == '/api/lab':
            return self.respond(lab_snapshot())
        if path == '/api/lab/model-status':
            return self.respond({'models': research_model_status()})
        if path == '/api/lab/spies-validation':
            from autonomous_validation import spies_matrix
            return self.respond(spies_matrix(ROOT))
        if path == '/api/observation/state':
            from electronic_observation import ObservationModeController, DEVICE_OBSERVABILITY_MATRIX, NON_CONVENTIONAL_TECH_MATRIX
            global _OBS_MODE_CTRL
            try:
                ctrl = _OBS_MODE_CTRL
            except NameError:
                _OBS_MODE_CTRL = ObservationModeController()
                ctrl = _OBS_MODE_CTRL
            return self.respond({
                **ctrl.snapshot(),
                'device_matrix_count': len(DEVICE_OBSERVABILITY_MATRIX),
                'non_conventional_count': len(NON_CONVENTIONAL_TECH_MATRIX),
            })
        if path == '/api/zones':
            from potential_zones import build_potential_zones
            lab = lab_snapshot()
            b200 = lab.get('b200mini_observation') or {}
            obs = []
            win = b200.get('latest_window')
            if isinstance(win, dict) and win.get('captured_utc'):
                obs.append({
                    'id': str(win.get('iq_sha256') or win.get('captured_utc'))[:16],
                    'sensor': 'b200mini',
                    'provenance': 'REAL_LIVE' if b200.get('running') else 'REAL_REPLAY',
                    'timestamp_utc': win['captured_utc'],
                    'frequency_hz': win.get('frequency_hz'),
                    'signal_type': 'RF_ENERGY',
                    'source_key': 'UNKNOWN',
                    'quality': 0.8 if b200.get('running') else 0.5,
                    'cached': not bool(b200.get('running')),
                })
            live = live_torchsig_evidence()
            if live and (live['model_region_count'] or live['dsp_candidate']):
                obs.append({
                    'id': live['iq_sha256'],
                    'sensor': 'b200mini',
                    'provenance': 'REAL_LIVE',
                    'timestamp_utc': live['captured_utc'],
                    'frequency_hz': live['center_hz'],
                    'signal_type': 'UNATTRIBUTED_RF_CANDIDATE',
                    'source_key': 'UNKNOWN',
                    'validation_level': 'RESEARCH_ONLY',
                })
            return self.respond(build_potential_zones(obs))
        if path == '/api/lab/nvidia-isac':
            return self.respond(nvidia_isac_report())
        if path == '/api/pedestrian-route':
            from pedestrian_routing import route_status
            return self.respond(route_status())
        if path == '/api/search-missions':
            query = parse_qs(url.query)
            if query.get('list') == ['1']:
                return self.respond({'missions': search_missions().list_missions()})
            ident = query.get('id', [None])[0]
            return self.respond(search_map_snapshot(ident))
        if path == '/api/search-missions/report':
            query = parse_qs(url.query)
            ident = query.get('id', [''])[0]
            fmt = query.get('format', ['json'])[0]
            if fmt not in ('json', 'html', 'svg'):
                raise ValueError('Format de rapport invalide')
            report = search_missions().report(ident)
            if fmt == 'json':
                return self.respond(report)
            payload = report[fmt].encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8' if fmt == 'html' else 'image/svg+xml')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if path == '/api/guided-search':
            ident = parse_qs(url.query).get('id', [None])[0]
            return self.respond(guided_search().snapshot(ident) if ident else guided_search().latest())
        if path == '/api/guided-search/report':
            ident = parse_qs(url.query).get('id', [''])[0]
            return self.respond(guided_search().report(ident))
        if path == '/api/lab/gnuradio':
            return self.respond(gnuradio_jobs().snapshot())
        if path == '/api/lab/antenna-profiles':
            query = parse_qs(url.query)
            return self.respond(antenna_profiles().snapshot(
                float(query.get('frequency_hz', ['2400000000'])[0]),
                query.get('mission', ['DIRECTION_SEARCH'])[0], hardware=b200mini_antenna_hardware()))
        if path == '/api/lab/sessions':
            return self.respond(physical_experiments().list_sessions())
        if path == '/api/lab/session':
            return self.respond(physical_experiments().snapshot(parse_qs(url.query).get('id', [''])[0]))
        flowgraphs = {
            '/api/lab/flowgraph': 'pluto_rx_spectrum.grc',
            '/api/lab/recording-flowgraph': 'pluto_rx_recording.grc',
            '/api/lab/b200mini-flowgraph': 'b200mini_rx_slice.grc',
        }
        if path in flowgraphs:
            name = flowgraphs[path]
            file = ROOT / 'experiments' / 'gnuradio' / name
            data = file.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Disposition', f'attachment; filename="{name}"')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return
        if path == '/api/status':
            active = JOBS.get(ACTIVE)
            return self.respond({'active_job': {key: active[key] for key in ('id', 'status', 'kind', 'error')} if active else None, 'runs': run_records(),
                'active_receiver': ACTIVE_RECEIVER,
                'capabilities': {'native_only': NATIVE_ONLY, 'receive_only': not native_assist_enabled(), 'sdr_receive_only': True, 'native_ble_requests_possible': native_assist_enabled(), 'phone_identification': False, 'distance': 'UNKNOWN', 'gps': 'UNKNOWN', 'provenance': ['REAL', 'SIMULATED', 'ESTIMATED', 'UNKNOWN']}})
        if path == '/api/search':
            return self.respond(search_snapshot())
        if path == '/api/field':
            return self.respond(field_snapshot())
        if path == '/api/pluto/ble':
            return self.respond(pluto_ble().snapshot())
        if path == '/api/mission':
            return self.respond(mission_evidence().snapshot())
        if path == '/api/rescue':
            return self.respond(rescue_navigation().snapshot(mission_evidence().snapshot()))
        if path == '/api/ai/status':
            with GUARD:
                last = AI_LAST_RESULT
            return self.respond({**rf_ai().status(), 'last_analysis': last})
        if path == '/api/automation':
            return self.respond(automation_status())
        if path == '/api/ble/status':
            from ble_decoder import doctor
            with GUARD:
                active = JOBS.get(ACTIVE)
                current = {key: active[key] for key in ('id', 'status', 'kind')} if active and active.get('kind') in ('BLE USRP RX2', AUTO_BLE_KIND) and active['status'] in ('queued', 'running') else None
                last = BLE_LAST_RESULT
            return self.respond({**doctor(), 'last_analysis': last, 'active_job': current})
        if path == '/api/monitor':
            return self.respond(monitor_status())
        if path == '/api/pluto/guidance':
            return self.respond(pluto_guidance().snapshot())
        if path == '/api/pluto':
            return self.respond(pluto_observer().snapshot())
        if path == '/api/hardware':
            from hardware_manager import doctor
            return self.respond(doctor())
        if path == '/api/data':
            return self.respond(inventory())
        if path == '/api/logs':
            return self.respond({'entries': list(LOGS)})
        if path == '/api/settings':
            return self.respond(json.loads(SETTINGS_FILE.read_text()) if SETTINGS_FILE.exists() else {'retention_days': 30, 'automatic_deletion': False, 'bind': '127.0.0.1', 'transmit_enabled': False})
        if path.startswith('/api/jobs/'):
            ident = path.rsplit('/', 1)[-1]
            if ident not in JOBS:
                raise FileNotFoundError('Tâche inconnue')
            return self.respond(job_public(JOBS[ident]))
        if path.startswith('/api/runs/'):
            ident = path.rsplit('/', 1)[-1]
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', ident):
                raise ValueError('Identifiant invalide')
            return self.respond(json.loads((RUNS / ident / 'record.json').read_text()))
        if path == '/api/download':
            relative = parse_qs(url.query).get('path', [''])[0]
            file = safe_data_path(relative)
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + __import__('urllib.parse', fromlist=['quote']).quote(file.name))
            self.send_header('Content-Length', str(file.stat().st_size))
            self.end_headers()
            with file.open('rb') as stream:
                shutil.copyfileobj(stream, self.wfile, 1024 * 1024)
            return
        if path.startswith('/api/'):
            raise FileNotFoundError('Route inconnue')
        # Explicit local assets only; no directory browsing or arbitrary static paths.
        if path not in ('/', '/index.html', '/app.js', '/style.css',
                        '/simple.html', '/simple.js', '/simple.css', '/lab.js', '/lab.css',
                        '/rescue-camera.js', '/rescue-operation.js', '/rescue-operation.css', '/rescue-pedestrian-route.js', '/rescue-search-map.js', '/rescue-search-map.css', '/rescue-os.html', '/rescue-os.js', '/rescue-os.css', '/rescue-lab.js', '/rescue-guided.js', '/rescue-isac.js', '/rescue-spies.js', '/rescue-clean.css', '/rescue-clean.js', '/manifest.webmanifest', '/rescue-icon.svg',
                        '/field-ui.js', '/science.js', '/mission-map.js', '/rescue-ui.js', '/usrp-ble-ui.js', '/ble-ranging-ui.js', '/ble-ranging.css', '/search-map-ui.js', '/search-map.css', '/rescue.css', '/webapp.css', '/demo.css', '/pluto-ui.js', '/pluto.css', '/pluto-guidance.js', '/pluto-guidance.css', '/nvidia-reference.html',
                        '/vendor/leaflet-fullscreen/Leaflet.fullscreen.js', '/vendor/leaflet-fullscreen/leaflet.fullscreen.css', '/vendor/leaflet-fullscreen/fullscreen.png', '/vendor/leaflet-fullscreen/fullscreen@2x.png',
                        '/vendor/leaflet/leaflet.js', '/vendor/leaflet/leaflet.css'):
            raise FileNotFoundError('Ressource inconnue')
        return super().do_GET()

    def do_POST(self):
        if not self.boundary():
            return
        try:
            self.connection.settimeout(10)
            if self.headers.get('Transfer-Encoding'):
                raise ValueError('Transfer-Encoding refusé')
            length = int(self.headers.get('Content-Length', '0'))
            if not 1 <= length <= 1024 * 1024:
                raise ValueError('Corps requis, maximum 1 Mio')
            if self.headers.get_content_type() != 'application/json':
                raise ValueError('Content-Type application/json requis')
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError('Corps incomplet')
            def finite_float(value):
                parsed = float(value)
                if not math.isfinite(parsed):
                    raise ValueError('Nombre non fini refusé')
                return parsed
            obj = json.loads(body, parse_float=finite_float, parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nombre non fini refusé')))
            if not isinstance(obj, dict):
                raise ValueError('Objet JSON requis')
            return self.post_route(urlsplit(self.path).path, obj)
        except BlockingIOError as error:
            return self.respond({'error': str(error)}, 409)
        except FileNotFoundError as error:
            return self.respond({'error': str(error)}, 404)
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            return self.respond({'error': str(error)}, 400)
        except Exception as error:
            log(error, 'ERROR')
            return self.respond({'error': str(error)}, 500)

    def post_route(self, path, obj):
        global MONITOR_ENABLED, NATIVE_ASSIST, BLE_LAB_RESULT, AI_LAST_RESULT, BLE_LAST_RESULT
        if NATIVE_ONLY and (
            path in ('/api/pluto/start', '/api/automation/start', '/api/ble/scan', '/api/search')
            or (path in ('/api/campaign', '/api/capture') and obj.get('mode') == 'REAL')
            or (path == '/api/lab/gnuradio' and obj.get('action') == 'run')
        ):
            raise BlockingIOError('Acquisition SDR désactivée pour ce démarrage')
        global OPERATION_RUN, OPERATION_BLE_ALLOWED
        if path == '/api/operation/calibration':
            distance = obj.get('known_distance_m')
            if set(obj) != {'known_distance_m'} or type(distance) not in (int, float) or not .05 <= distance <= 10000:
                raise ValueError('Indiquer une distance de référence mesurée entre 0,05 et 10 000 m')
            with GUARD:
                if not OPERATION_RUN or not MONITOR_ENABLED:
                    raise BlockingIOError('Démarrer la recherche avant d’étalonner')
                now = time.time()
                prior = OPERATION_RUN.get('calibration')
                if prior and prior['status'] == 'PENDING' and prior['expires_s'] >= now:
                    raise BlockingIOError('Un relevé d’étalonnage est déjà en attente')
                calibration = {'status': 'PENDING', 'known_distance_m': distance,
                               'requested_s': now, 'expires_s': now + 45}
                OPERATION_RUN['calibration'] = calibration
            PROTOCOL_WAKE.set()
            return self.respond(calibration)
        if path == '/api/operation/ble':
            from protocol_sensors import lab_ble_scope
            if set(obj) != {'consent'} or type(obj['consent']) is not bool:
                raise ValueError('Consentement explicite requis')
            if obj['consent'] and lab_ble_scope() is None:
                raise ValueError('Périphérique de laboratoire non configuré')
            with GUARD:
                OPERATION_BLE_ALLOWED = obj['consent']
                if not OPERATION_BLE_ALLOWED and OPERATION_RUN:
                    OPERATION_RUN.pop('ble', None)
                    pause_native_observations()
                    _resume_native_observations()
            PROTOCOL_WAKE.set()
            return self.respond({'allowed': OPERATION_BLE_ALLOWED})
        if path == '/api/operation/start':
            planning_radius = operation_planning_radius(obj)
            with RECEIVER_SELECT_LOCK:
                if OPERATION_RUN and MONITOR_ENABLED:
                    return self.respond({'active': True})
                if any(c is not None and c.running for c in (CONTROLLED_B200MINI, CONTROLLED_PLUTO)
                       ) and not (B200MINI_OBSERVATION and B200MINI_OBSERVATION.running):
                    raise BlockingIOError('Une capture manuelle utilise le récepteur')
                if B200MINI_OBSERVATION is not None and B200MINI_OBSERVATION.running:
                    B200MINI_OBSERVATION.stop(wait=True)
                    if B200MINI_OBSERVATION.running:
                        raise BlockingIOError('Le précédent flux UHD se termine')
                pause_native_observations()
                consumers = {}
                if ACTIVE_RECEIVER == 'b200mini' and not NATIVE_ONLY:
                    from b200mini_ble import B200miniBLE
                    from live_torchsig_consumer import LiveTorchSigConsumer
                    consumers = {'model_consumer': LiveTorchSigConsumer(ROOT), 'ble_consumer': B200miniBLE(ROOT)}
                with GUARD:
                    OPERATION_RUN = {'started_s': time.time(), 'planning_radius_m': planning_radius, **consumers}
                start_background_services(receiver=ACTIVE_RECEIVER, adaptive=True)
                if ACTIVE_RECEIVER == 'pluto' and not NATIVE_ONLY:
                    pluto_observer().start()
                return self.respond({'active': True})
        if path == '/api/operation/stop':
            if obj:
                raise ValueError('Aucun paramètre attendu')
            return self.post_route('/api/monitor/stop', obj)
        if path == '/api/observation/mode':
            from electronic_observation import ObservationModeController
            global _OBS_MODE_CTRL
            try:
                ctrl = _OBS_MODE_CTRL
            except NameError:
                _OBS_MODE_CTRL = ObservationModeController()
                ctrl = _OBS_MODE_CTRL
            try:
                return self.respond(ctrl.set_mode(
                    obj.get('mode'),
                    authorized_by_operator=obj.get('authorized_by_operator', False),
                ))
            except ValueError as err:
                return self.respond({'error': str(err)}, 400)
        if path == '/api/sdr/receiver':
            if OPERATION_RUN is not None and MONITOR_ENABLED:
                raise BlockingIOError('Arrêter la recherche avant de changer de récepteur')
            if set(obj) != {'receiver'} or obj['receiver'] not in ('pluto', 'b200mini'):
                raise ValueError('Sélectionner PlutoSDR ou B200mini')
            select_controlled_receiver(obj['receiver'])
            return self.respond({'active_receiver': ACTIVE_RECEIVER})
        if path == '/api/b200mini/observation':
            action = obj.get('action')
            if set(obj) != {'action'} or action not in ('enable', 'disable', 'pause', 'resume'):
                raise ValueError('Action d’observation B200mini inconnue')
            with RECEIVER_SELECT_LOCK:
                if NATIVE_ONLY or ACTIVE_RECEIVER != 'b200mini':
                    raise BlockingIOError('Sélectionner le B200mini et activer les acquisitions SDR')
                observer = b200mini_observation()
                if action in ('enable', 'resume') and CONTROLLED_B200MINI is not None and not observer.running and CONTROLLED_B200MINI.running:
                    raise BlockingIOError('Attendre la fin de l’opération UHD manuelle')
                if action in ('enable', 'disable'):
                    observer.set_enabled(action == 'enable')
                elif action == 'pause':
                    observer.stop(wait=True)
                else:
                    if not observer.enabled:
                        raise BlockingIOError('Activer d’abord l’observation automatique')
                    observer.start()
                return self.respond(observer.snapshot())
        if path == '/api/pedestrian-route':
            from pedestrian_routing import pedestrian_route
            ident = obj.get('mission_id')
            if not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', ident):
                raise ValueError('Mission de recherche requise')
            return self.respond(pedestrian_route(obj, session=search_missions().snapshot(ident),
                                                 receiver=search_snapshot().get('receiver')))
        if path == '/api/b200mini/controlled':
            action = obj.get('action')
            expected = {'action', 'frequency_hz', 'sample_rate_sps', 'gain_db'} if action == 'capture' else {'action'}
            if set(obj) != expected or action not in ('diagnose', 'capture', 'stop'):
                raise ValueError('Action UHD ou paramètres RX invalides')
            with RECEIVER_SELECT_LOCK:
                controller = controlled_b200mini()
                if action == 'stop':
                    if B200MINI_OBSERVATION is not None:
                        B200MINI_OBSERVATION.stop(wait=True)
                    controller.stop()
                    return self.respond(controller.snapshot())
                if NATIVE_ONLY or ACTIVE_RECEIVER != 'b200mini':
                    raise BlockingIOError('Sélectionner le B200mini et activer les acquisitions SDR')
                if B200MINI_OBSERVATION is not None and B200MINI_OBSERVATION.running:
                    raise BlockingIOError('Mettre l’observation automatique en pause avant une opération manuelle')
                return self.respond(controller.start(action, {key: obj[key] for key in expected - {'action'}}), 202)
        if path == '/api/pluto/controlled':
            if set(obj) != {'action'} or obj['action'] not in ('diagnose', 'capture', 'stop'):
                raise ValueError('Action Pluto : diagnose, capture ou stop')
            controller = controlled_pluto()
            if obj['action'] == 'stop':
                controller.stop()
                return self.respond(controller.snapshot())
            with RECEIVER_SELECT_LOCK:
                if NATIVE_ONLY or ACTIVE_RECEIVER == 'b200mini' or (PLUTO is not None and PLUTO.snapshot()['running']):
                    raise BlockingIOError('Sélectionner la Pluto et arrêter la réception SDR existante')
                return self.respond(controller.start(capture=obj['action'] == 'capture'), 202)
        if path == '/api/search-missions':
            return self.respond(search_missions().create(obj))
        if path in ('/api/search-missions/measure', '/api/search-missions/calibration',
                    '/api/search-missions/truth', '/api/search-missions/confirmation'):
            if 'id' not in obj:
                raise ValueError('Identifiant de mission requis')
            ident = obj['id']
            payload = {key: value for key, value in obj.items() if key != 'id'}
            store = search_missions()
            if path.endswith('/calibration'):
                return self.respond(store.calibrate(ident, payload))
            if path.endswith('/truth'):
                return self.respond(store.set_truth(ident, payload))
            if path.endswith('/confirmation'):
                return self.respond(store.confirm(ident, payload))
            request = store.validate_collect(ident, payload)
            if not SEARCH_MEASUREMENT_LOCK.acquire(blocking=False):
                raise BlockingIOError('Une mesure cartographique est déjà en cours')
            try:
                readings, states = {}, {}
                if request['mode'] == 'REAL':
                    automatic = 'modules' not in payload
                    if automatic:
                        payload['modules'] = ['WIFI', 'BLUETOOTH', 'SDR']
                    readings, states = measure_search_pose(ident, payload['modules'], automatic)
                return self.respond(store.collect(ident, payload, **readings, sensor_states=states))
            finally:
                SEARCH_MEASUREMENT_LOCK.release()
        if path == '/api/guided-search/wifi-permission':
            if obj != {'action': 'request'}:
                raise ValueError('Demande explicite d’autorisation Wi-Fi requise')
            from protocol_sensors import request_wifi_location
            return self.respond(request_wifi_location())
        if path == '/api/lab/nvidia-isac':
            if obj == {'action': 'compare'}:
                return self.respond(nvidia_isac_report(compare=True))
            if obj == {'action': 'run'}:
                return self.respond(nvidia_isac_report(run=True))
            raise ValueError('Actions locales autorisées : run ou compare')
        if path == '/api/guided-search':
            return self.respond(guided_search().create(obj))
        if path in ('/api/guided-search/source', '/api/guided-search/arrive',
                    '/api/guided-search/advance', '/api/guided-search/measure'):
            expected = {'id', 'physical_session_id'} if path.endswith('/source') else {'id'}
            if set(obj) != expected:
                raise ValueError('Champs de recherche guidée invalides')
            search = guided_search()
            if path.endswith('/source'):
                result = search.select_source(obj['id'], obj['physical_session_id'])
            elif path.endswith('/arrive'):
                result = search.arrive(obj['id'])
            elif path.endswith('/advance'):
                result = search.advance(obj['id'])
            else:
                if search.snapshot(obj['id']).get('measurement_source') == 'NATIVE_WIFI':
                    from protocol_sensors import measure_connected_wifi
                    return self.respond(search.record_wifi_measurement(obj['id'], measure_connected_wifi(ROOT)))
                from capture_binding import capture_observation
                payload = search.measurement_request(obj['id'])
                radio = pluto_observer().snapshot()
                sha = (radio.get('latest') or {}).get('iq_sha256')
                existing = physical_experiments().snapshot(payload['session_id'])['observations']
                if sha and any(row.get('capture_sha256') == sha for row in existing):
                    return self.respond({**search.snapshot(obj['id']), 'pending_capture': True})
                capture_observation(physical_experiments(), rescue_workflow(),
                                    radio, payload, decoded_evidence=pluto_ble().snapshot())
                result = search.snapshot(obj['id'])
                if result.get('captures_here', 0) >= 3:
                    result = search.advance(obj['id'])
            return self.respond(result)
        if path == '/api/lab/gnuradio':
            if set(obj) != {'action'}:
                raise ValueError('action seulement')
            return self.respond(gnuradio_jobs().action(obj['action']))
        if path == '/api/lab/antenna-touchstone':
            return self.respond(antenna_profiles().import_touchstone(obj))
        if path == '/api/lab/antenna-setup':
            return self.respond(antenna_profiles().confirm_setup(obj, b200mini_antenna_hardware()))
        if path == '/api/lab/antenna-profile':
            return self.respond(antenna_profiles().select(obj))
        if path == '/api/lab/session':
            return self.respond(physical_experiments().create(obj))
        if path == '/api/lab/session/observation':
            if set(obj) != {'session_id', 'observation'}:
                raise ValueError('session_id et observation requis')
            return self.respond(physical_experiments().append(obj['session_id'], obj['observation']))
        if path == '/api/lab/session/capture':
            from capture_binding import capture_observation
            return self.respond(capture_observation(physical_experiments(), rescue_workflow(),
                                pluto_observer().snapshot(), obj, decoded_evidence=pluto_ble().snapshot()))
        if path == '/api/lab/session/evaluate':
            if set(obj) != {'session_id'}:
                raise ValueError('session_id seulement')
            return self.respond(physical_experiments().evaluate(obj['session_id']))
        if path == '/api/lab/session/guidance':
            if set(obj) - {'session_id', 'strategy'} or 'session_id' not in obj:
                raise ValueError('session_id et stratégie A/B/C requis')
            return self.respond(physical_experiments().guidance(obj['session_id'], obj.get('strategy', 'A')))
        if path == '/api/lab/session/trilateration':
            if set(obj) != {'session_id', 'measurements', 'range_reference'}:
                raise ValueError('Session, distances et référence métrique requises')
            return self.respond(physical_experiments().trilateration(obj['session_id'],
                {key: obj[key] for key in ('measurements', 'range_reference')}))
        if path == '/api/lab/session/compare':
            if set(obj) != {'session_ids'}:
                raise ValueError('session_ids seulement')
            return self.respond(physical_experiments().compare_runs(obj['session_ids']))
        if path == '/api/rescue-os/demo':
            if set(obj) != {'mode'}:
                raise ValueError('Un mode explicite SIMULATED ou REPLAY est requis')
            workflow = rescue_workflow()
            latest = workflow.report_radio(lab_snapshot()).get('latest') if obj['mode'] == 'REPLAY' else None
            return self.respond(workflow.demo(obj['mode'], latest))
        if path == '/api/rescue-os/report':
            if set(obj) - {'mode'}:
                raise ValueError('Seul le mode du rapport est accepté')
            lab = lab_snapshot()
            if obj.get('mode', 'REAL') == 'REAL':
                store = physical_experiments()
                lab['physical_experiments'] = {'sessions': [
                    {'session': item, 'evaluation': store.evaluate(item['id'])}
                    for item in store.list_sessions()[:10]],
                    'selection': 'LATEST_TEN_SESSIONS_BY_CREATION_TIME',
                    'provenance_note': 'Each session retains its own REAL/REPLAY/SIMULATED label.'}
            return self.respond(rescue_workflow().report(lab, obj.get('mode', 'REAL')))
        if path == '/api/lab/trilateration':
            from lab_experiments import trilaterate
            result = trilaterate(obj)
            write_json(ROOT / 'data' / 'experiments' / ('trilateration_' + uuid.uuid4().hex + '.json'), result)
            return self.respond(result)
        if path == '/api/lab/antenna-measurement':
            from antenna_profiles import validate_measurement
            result = validate_measurement(obj, json.loads(ANTENNAS_FILE.read_text()))
            with GUARD:
                records = json.loads(ANTENNA_MEASUREMENTS_FILE.read_text()) if ANTENNA_MEASUREMENTS_FILE.exists() else []
                if len(records) >= 500:
                    raise ValueError('500 mesures enregistrées ; archiver les mesures avant de continuer')
                write_json(ANTENNA_MEASUREMENTS_FILE, [*records, result])
            return self.respond(result)
        if path == '/api/field/measure':
            state = pluto_observer().snapshot()
            if state.get('mode') != 'REAL' or state.get('running') is not True or state.get('stale'):
                raise ValueError('Attendre une réception SDR récente avant de mesurer ici')
            result = field_session().begin(obj)
            persist_field()
            return self.respond(result)
        if path in ('/api/field/reset', '/api/field/cancel'):
            if obj:
                raise ValueError('Aucun paramètre attendu')
            result = field_session().reset() if path.endswith('/reset') else field_session().cancel()
            persist_field()
            return self.respond(result)
        if path == '/api/field/origin':
            result = field_session().set_origin(obj)
            persist_field()
            return self.respond(result)
        if path == '/api/pluto/guidance/configure':
            result = pluto_guidance().configure(obj)
            write_json(ROOT / 'data' / 'experiments' / ('guidance_' + uuid.uuid4().hex + '.json'),
                       {'created_utc': utc(), 'result': result})
            return self.respond(result)
        if path == '/api/pluto/guidance/point':
            state = pluto_observer().snapshot()
            if state.get('mode') != 'REAL' or state.get('running') is not True:
                raise ValueError('Démarrer la réception Pluto avant de mesurer un point')
            result = pluto_guidance().begin_collection(obj)
            write_json(ROOT / 'data' / 'experiments' / ('guidance_' + uuid.uuid4().hex + '.json'),
                       {'created_utc': utc(), 'result': result})
            return self.respond(result)
        if path == '/api/pluto/guidance/cancel':
            if obj:
                raise ValueError('Aucun paramètre attendu')
            return self.respond(pluto_guidance().cancel())
        if path == '/api/pluto/start':
            if obj:
                raise ValueError('Aucun réglage RF accepté par cette route ; les réglages matériels sont préservés')
            with RECEIVER_SELECT_LOCK:
                if controlled_pluto().running:
                    raise BlockingIOError('Une opération Pluto explicite est déjà en cours')
                if ACTIVE_RECEIVER != 'pluto':
                    select_controlled_receiver('pluto')
                    start_background_services(receiver='pluto')
                pluto_observer().start()
            return self.respond(pluto_observer().snapshot())
        if path == '/api/pluto/stop':
            if obj:
                raise ValueError('Aucun paramètre attendu')
            pluto_observer().stop()
            fail_pluto_collections('Réception arrêtée ; relancer l’écoute puis recommencer la mesure')
            return self.respond(pluto_observer().snapshot())
        if path == '/api/search/positioning':
            positioning = receiver_positioning()
            before = positioning.snapshot()
            state = positioning.configure(obj)
            changed = any(before[key] != state[key] for key in ('source_mode', 'receiver_role'))
            role_changed = before['receiver_role'] != state['receiver_role']
            collector = search_evidence()
            current = collector.snapshot().get('receiver')
            keep_local_declaration = (not role_changed and state['receiver_role'] == 'LOCAL_SENSOR'
                                      and current and current.get('fixed_station') is True
                                      and current.get('provenance') == 'OPERATOR_DECLARED')
            if changed and not keep_local_declaration:
                collector.clear_receiver()
            write_json(ROOT / 'data' / 'receiver_positioning.json',
                       {key: state[key] for key in ('source_mode', 'receiver_role')})
            if state['source_mode'] == 'DECLARED_FIXED' and not role_changed:
                saved = ROOT / 'data' / 'search_fixed_receiver.json'
                if saved.is_file():
                    declaration = json.loads(saved.read_text())
                    if declared_receiver_matches_role(declaration, state['receiver_role']):
                        collector.set_receiver(declaration)
            return self.respond(state)
        if path == '/api/search/receiver':
            positioning = receiver_positioning()
            if obj.get('provenance') == 'BROWSER_STATION_GEOLOCATION' and not positioning.accepts_browser():
                raise ValueError('Le navigateur de la station ne peut pas positionner ce capteur : choisir une source locale compatible')
            if obj.get('provenance') == 'MEASURED_TELEMETRY':
                if positioning.snapshot()['source_mode'] != 'EXTERNAL_TELEMETRY':
                    raise ValueError('Sélectionner la télémétrie mesurée du capteur avant de fournir une position distante')
                # Moving remote sensor fixes must not silently remain valid for two minutes.
                obj = dict(obj, freshness_limit_s=5)
            position = search_evidence().set_receiver(obj)
            positioning.record_receiver(position)
            if position.get('fixed_station') is True and position.get('provenance') == 'OPERATOR_DECLARED':
                role = positioning.snapshot()['receiver_role']
                declaration = dict(obj, receiver_role=role) if role == 'REMOTE_SENSOR' else obj
                write_json(ROOT / 'data' / 'search_fixed_receiver.json', declaration)
                state = positioning.configure({'source_mode': 'DECLARED_FIXED',
                                               'receiver_role': positioning.snapshot()['receiver_role']})
                write_json(ROOT / 'data' / 'receiver_positioning.json',
                           {key: state[key] for key in ('source_mode', 'receiver_role')})
            else:
                # A browser fix supersedes a previous operator declaration.
                (ROOT / 'data' / 'search_fixed_receiver.json').unlink(missing_ok=True)
            return self.respond(position)
        if path == '/api/automation/start':
            with GUARD:
                AUTO_STATE.update(enabled=True, status='STARTING', next_scan_at_s=0)
            start_background_services(receiver=ACTIVE_RECEIVER)
            AUTO_WAKE.set()
            return self.respond(automation_status())
        if path == '/api/automation/stop':
            with GUARD:
                AUTO_STATE.update(enabled=False, status='PAUSED')
                active = JOBS.get(ACTIVE)
                if active and active.get('kind') == AUTO_BLE_KIND and active.get('status') in ('queued', 'running'):
                    active['stop_event'].set()
            MONITOR_ENABLED = False
            pause_native_observations()
            if MONITOR is not None:
                MONITOR.stop(wait=True)
            if PLUTO is not None:
                PLUTO.stop(wait=True)
            return self.respond(automation_status())
        if path == '/api/ble/ranging':
            from ble_ranging import analyze
            observations = ble_range_observations(obj.get('observations'))
            result = analyze(observations)
            return self.respond({**result, 'mode': 'ESTIMATED', 'measurement_mode': 'REAL',
                'source': 'USRP_RX2', 'observations': observations,
                'coordinates_basis': 'OPERATOR_DECLARED_LOCAL_METERS',
                'limits': result.get('assumptions', []) + [
                    'Coordonnées et distances de calibration déclarées par l’opérateur, non mesurées par l’USRP.',
                    'Groupe radio supposé immobile et stable ; aucune personne identifiée.',
                    'Le niveau du décodeur est relatif et peut être transformé par son AGC.',
                    'Les pertes RX peuvent biaiser les paquets disponibles.']})
        if path == '/api/ble/scan':
            from ble_decoder import doctor
            if not doctor().get('available'):
                raise ValueError('Décodeur BLE USRP non installé ou incompatible')
            return self.respond({'job_id': create_job('BLE USRP RX2', scan_ble)}, 202)
        if path == '/api/ble/decode':
            capture = decode_ble_record(obj.get('run_id'))
            result = aggregate_ble([capture])
            with GUARD:
                BLE_LAST_RESULT = result
            return self.respond(result)
        if path == '/api/rescue/origin':
            return self.respond(rescue_navigation().set_origin(obj))
        if path == '/api/rescue/team':
            return self.respond(rescue_navigation().set_team(obj))
        if path == '/api/rescue/plan':
            requested = obj.get('fetch_route', False)
            if type(requested) is not bool:
                raise ValueError('fetch_route: booléen requis')
            return self.respond(rescue_navigation().plan(obj.get('source_key'), mission_evidence().snapshot(), fetch_route=requested))
        if path == '/api/ai/radio':
            ident = obj.get('run_id')
            if not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', ident):
                raise ValueError('Identifiant de capture requis')
            folder = RUNS / ident
            record = json.loads((folder / 'record.json').read_text())
            relative = record.get('raw_path')
            if not isinstance(relative, str):
                raise ValueError('Capture sans fichier I/Q enregistré')
            file = safe_data_path(relative)
            if not file.is_relative_to(folder.resolve()):
                raise ValueError('Le fichier I/Q doit appartenir à la capture sélectionnée')
            config = record.get('actual_config') or record.get('config') or {}
            result = rf_ai().analyze(file, mode=record.get('mode', 'UNKNOWN'),
                                     center_hz=config.get('frequency_hz'), sample_rate_sps=config.get('sample_rate_sps'))
            result = {**result, 'run_id': ident, 'created_utc': utc(),
                      'source_created_utc': record.get('created_utc', record.get('created'))}
            with GUARD:
                AI_LAST_RESULT = result
            return self.respond(result)
        if path == '/api/mission/pose':
            result = mission_evidence().ingest_pose(obj)
            journal_mission_input('pose', result)
            persist_mission()
            return self.respond({'pose': result, 'status': 'POSE_ACCEPTED', 'human_presence': 'UNKNOWN'})
        if path == '/api/mission/bearings':
            result = mission_evidence().ingest_bearings(obj)
            journal_mission_input('bearings', obj)
            persist_mission()
            folder = ROOT / 'data' / 'experiments'
            folder.mkdir(exist_ok=True)
            write_json(folder / ('mission_bearings_' + uuid.uuid4().hex + '.json'),
                       {'created_utc': utc(), 'request': obj, 'result': result})
            return self.respond(result)
        if path == '/api/sensors/ble-lab':
            from protocol_sensors import scan_lab_ble
            if set(obj) != {'consent'} or obj.get('consent') is not True:
                raise ValueError('Confirmer le scan du périphérique BLE de laboratoire')
            with RECEIVER_SELECT_LOCK:
                if ACTIVE_RECEIVER != 'b200mini' or not MONITOR_ENABLED:
                    raise BlockingIOError('Activer DORaM avec le profil B200mini pour le scan BLE de laboratoire')
                if not BLE_LAB_LOCK.acquire(blocking=False):
                    raise BlockingIOError('Un scan BLE de laboratoire est déjà en cours')
                BLE_LAB_CANCEL.clear()
            try:
                BLE_LAB_RESULT = scan_lab_ble(stop_event=BLE_LAB_CANCEL)
                return self.respond(BLE_LAB_RESULT)
            finally:
                BLE_LAB_LOCK.release()
        if path == '/api/sensors/mode':
            enabled = obj.get('allow_native_requests')
            if type(enabled) is not bool:
                raise ValueError('allow_native_requests: booléen requis')
            if ACTIVE_RECEIVER == 'b200mini':
                if enabled:
                    raise BlockingIOError('Utiliser le scan BLE ciblé du laboratoire dans le profil B200mini')
            else:
                NATIVE_ASSIST = enabled
            PROTOCOL_WAKE.set()
            return self.respond({'native_assisted_enabled': native_assist_enabled(),
                                 'effective_next_cycle': True, 'sdr_transmit_enabled': False})
        if path == '/api/monitor/start':
            with RECEIVER_SELECT_LOCK:
                start_background_services(receiver=ACTIVE_RECEIVER)
                return self.respond(monitor_status())
        if path == '/api/monitor/stop':
            with RECEIVER_SELECT_LOCK:
                with GUARD:
                    run = OPERATION_RUN or {}
                    OPERATION_RUN = None
                    MONITOR_ENABLED = False
                if B200MINI_OBSERVATION is not None:
                    B200MINI_OBSERVATION.stop(wait=True)
                if CONTROLLED_PLUTO is not None:
                    CONTROLLED_PLUTO.stop()
                if CONTROLLED_B200MINI is not None:
                    CONTROLLED_B200MINI.stop()
                pause_native_observations()
                with GUARD:
                    auto = JOBS.get(ACTIVE, {})
                    if auto.get('kind') == AUTO_BLE_KIND and auto.get('status') in ('queued', 'running'):
                        auto['stop_event'].set()
                if MONITOR is not None:
                    MONITOR.stop(wait=True)
                if PLUTO is not None:
                    PLUTO.stop(wait=True)
                if PLUTO_BLE is not None:
                    PLUTO_BLE.stop(wait=False)
                for key in ('model_consumer', 'ble_consumer'):
                    if run.get(key):
                        run[key].stop()
                return self.respond(monitor_status())
        if path == '/api/search':
            # Simple receive-only field workflow. Energy components are not devices.
            config = capture_config({'mode': 'REAL', 'duration_s': .5, 'sample_rate_sps': 1e6,
                                     'frequency_hz': 2412e6, 'gain_db': 20, 'bandwidth_hz': 1e6,
                                     'antenna_port': 'RX2', 'antenna_label': 'ANTENNE_VERTICALE_NON_CARACTERISEE',
                                     'experiment': {'objective': 'Observer passivement des composantes énergétiques dans six tranches de la bande 2,4 GHz',
                                                    'conditions': 'Antenne à 90 degrés du sol, information déclarée par l’opérateur; orientation non mesurée. Antenne non caractérisée.',
                                                    'hypothesis': 'Exploratoire; aucune hypothèse d’identification de téléphone ou de présence humaine.'}})
            def search(job):
                ident = 'search_' + uuid.uuid4().hex
                slices = []
                last = None
                manifest = {'id': ident, 'created_utc': utc(), 'mode': 'REAL', 'status': 'RUNNING', 'runs': []}
                output = ROOT / 'data' / 'experiments' / (ident + '.json')
                try:
                    for group, frequency in (('Wi-Fi 1', 2412e6), ('Wi-Fi 6', 2437e6), ('Wi-Fi 11', 2462e6), ('BLE 37', 2402e6), ('BLE 38', 2426e6), ('BLE 39', 2480e6)):
                        if job['stop_event'].is_set():
                            break
                        last = acquire(dict(config, frequency_hz=frequency), job)
                        manifest['runs'].append(last['id'])
                        method = next((m for m in last['detection'].get('methods', []) if m['method'] == 'robust_5sigma'), {})
                        slices.append({'band_label': group, 'frequency_hz': frequency,
                                       'energy_candidates': method.get('event_count', 0),
                                       'events': method.get('events', []), 'noise_db': last['analysis'].get('noise_db'),
                                       'samples': last['samples'], 'run_id': last['id'], 'quality': last['quality']})
                        manifest['slices'] = slices
                        write_json(output, manifest)
                    manifest['status'] = 'STOPPED' if job['stop_event'].is_set() else 'COMPLETE'
                except Exception as error:
                    manifest['status'] = 'FAILED'
                    manifest['error'] = str(error)
                    raise
                finally:
                    write_json(output, manifest)
                summary = {'mode': 'REAL', 'created_utc': utc(), 'slices': slices,
                           'energy_candidates': sum(row['energy_candidates'] for row in slices),
                           'devices': None, 'persons': None,
                           'antenna_orientation': '90° du sol (verticale, déclaré par opérateur; non mesuré)',
                           'limits': ['Composantes spectrales, pas nombre d’appareils.',
                                      'Six tranches étroites successives de 1 MHz, pas une surveillance exhaustive Wi-Fi/BLE.',
                                      'Un téléphone peut rester silencieux. Aucun signal ne prouve pas absence de personne.',
                                      'L’orientation verticale de l’antenne ne donne pas la direction d’un émetteur.',
                                      'Les composantes détectées peuvent être des interférences ou des artefacts.']}
                manifest['summary'] = summary
                write_json(output, manifest)
                result = dict(last or {'mode': 'REAL', 'samples': 0, 'analysis': {}, 'config': config})
                result['search_summary'] = summary
                result['campaign_id'] = ident
                result['campaign_runs'] = manifest['runs']
                if last:
                    from experiment_engine import record_experiment
                    result = record_experiment(RUNS / last['id'], result)
                return result
            return self.respond({'job_id': create_job('recherche radio réelle', search)}, 202)
        if path == '/api/campaign':
            config = capture_config(obj)
            groups = {'fm': [99.8e6, 100e6, 100.2e6], 'wifi': [2412e6, 2437e6, 2462e6], 'ble': [2402e6, 2426e6, 2480e6]}
            group = obj.get('group')
            if group not in groups:
                raise ValueError('Groupe fm, wifi ou ble requis')
            def campaign(job):
                ident = 'campaign_' + uuid.uuid4().hex
                metadata = {'id': ident, 'created_utc': utc(), 'mode': config['mode'], 'group': group,
                            'config': config, 'runs': [], 'status': 'RUNNING',
                            'limits': 'Sequential narrowband slices; no full-channel protocol capture or device identification'}
                metadata_path = ROOT / 'data' / 'experiments' / (ident + '.json')
                last = None
                try:
                    for frequency in groups[group]:
                        if job['stop_event'].is_set():
                            break
                        tuned = dict(config, frequency_hz=frequency)
                        last = acquire(tuned, job)
                        metadata['runs'].append(last['id'])
                        write_json(metadata_path, metadata)
                    metadata['status'] = 'STOPPED' if job['stop_event'].is_set() else 'COMPLETE'
                except Exception as error:
                    metadata['status'] = 'FAILED'
                    metadata['error'] = str(error)
                    raise
                finally:
                    write_json(metadata_path, metadata)
                result = dict(last or {'mode': config['mode'], 'samples': 0, 'analysis': {}, 'config': config})
                result['campaign_id'] = ident
                result['campaign_runs'] = metadata['runs']
                return result
            return self.respond({'job_id': create_job('campaign', campaign)}, 202)
        if path == '/api/capture':
            config = capture_config(obj)
            return self.respond({'job_id': create_job('capture', lambda job: acquire(config, job))}, 202)
        if path.startswith('/api/jobs/') and path.endswith('/stop'):
            job = JOBS.get(path.split('/')[-2])
            if job is None:
                raise FileNotFoundError('Tâche inconnue')
            job['stop_event'].set()
            return self.respond({'ok': True, 'status': job['status']})
        if path == '/api/replay':
            file = safe_data_path(obj.get('path'))
            if file.suffix not in ('.bin', '.complex64'):
                raise ValueError('Fichier I/Q complex64 requis')
            config = {'frequency_hz': __import__('runtime').finite(obj.get('frequency_hz'), 'frequency_hz', 1, 6e9),
                      'sample_rate_sps': __import__('runtime').finite(obj.get('sample_rate_sps'), 'sample_rate_sps', 1e3, 56e6), 'mode': provenance(file)}
            def replay(job):
                from signal_processing import analyze_file
                analysis = analyze_file(file, config, stop_event=job['stop_event'])
                ident = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '_REPLAY'
                folder = RUNS / ident
                folder.mkdir(mode=0o700)
                from detection_engine import analyze_spectrum
                record = {'id': ident, 'created_utc': utc(), 'mode': provenance(file), 'replayed': True,
                          'raw_path': str(file.relative_to(ROOT)), 'config': config, 'analysis': analysis,
                          'metadata_source': 'operator_replay_settings_verify_original_metadata', 'distance_m': None,
                          'source_path': str(file.relative_to(ROOT)), 'samples': analysis.get('samples'), 'quality': analysis.get('quality'),
                          'detection': analyze_spectrum(analysis, center_hz=config['frequency_hz'], rate_sps=config['sample_rate_sps']) if len(analysis.get('power_db', [])) >= 16 else {'status': 'UNKNOWN', 'mode': config['mode'], 'methods': [], 'reason': 'No complete spectral window before stop'},
                          'status': 'STOPPED' if job['stop_event'].is_set() else 'COMPLETE',
                          'raw_files': [{'path': str(file.relative_to(ROOT)), 'bytes': file.stat().st_size, 'sha256': __import__('runtime').digest(file)}],
                          'software_versions': {'python': platform.python_version()}}
                write_json(folder / 'record.json', record)
                write_json(folder / 'manifest.json', {'source': record['raw_files'], 'record_sha256': __import__('runtime').digest(folder / 'record.json')})
                return record
            return self.respond({'job_id': create_job('replay', replay)}, 202)
        if path == '/api/benchmark':
            from runtime import finite
            trials = int(finite(obj.get('trials', 20), 'trials', 5, 200))
            seed = int(finite(obj.get('seed', 20261105), 'seed', 0, 2**32-1))
            def evaluate(job):
                from detection_engine import benchmark
                result = benchmark(seed=seed, trials=trials)
                experiment_id = 'benchmark_' + uuid.uuid4().hex
                result['id'] = experiment_id
                result['created_utc'] = utc()
                write_json(ROOT / 'data' / 'experiments' / (experiment_id + '.json'), result)
                write_json(ROOT / 'data' / 'benchmark.json', result)
                return result
            return self.respond({'job_id': create_job('benchmark', evaluate)}, 202)
        if path == '/api/tracking':
            from localization_engine import track
            if not isinstance(obj.get('observations'), list) or len(obj['observations']) > 10000:
                raise ValueError('Liste observations requise, maximum 10000')
            result = track(obj['observations'], obj.get('reference', {}))
            folder = ROOT / 'data' / 'experiments'
            folder.mkdir(exist_ok=True)
            write_json(folder / ('tracking_' + uuid.uuid4().hex + '.json'), {'created_utc': utc(), 'request': obj, 'result': result})
            return self.respond(result)
        if path == '/api/triangulate':
            from localization_engine import triangulate
            bearings = obj.get('bearings')
            if not isinstance(bearings, list) or not 2 <= len(bearings) <= 100:
                raise ValueError('2 à 100 relèvements requis')
            result = triangulate(bearings)
            write_json(ROOT / 'data' / 'experiments' / ('bearing_' + uuid.uuid4().hex + '.json'), {'created_utc': utc(), 'request': obj, 'result': result})
            return self.respond(result)
        if path == '/api/reports':
            from report_engine import generate_report
            ident = obj.get('run_id', '')
            if not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', ident):
                raise ValueError('Identifiant invalide')
            record = json.loads((RUNS / ident / 'record.json').read_text())
            folder = REPORTS / (ident + '_' + uuid.uuid4().hex[:8])
            folder.mkdir(mode=0o700)
            files = generate_report(record, folder)
            return self.respond({'files': [str(Path(file).relative_to(ROOT)) for file in files]})
        if path == '/api/antennas':
            from runtime import finite
            label = obj.get('label')
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
                raise ValueError('Libellé antenne requis (100 caractères maximum)')
            antenna = {'id': uuid.uuid4().hex, 'created_utc': utc(), 'label': label.strip(), 'calibrated': False}
            for key in ('connector', 'polarization', 'notes'):
                value = obj.get(key, 'UNKNOWN')
                if not isinstance(value, str) or len(value) > 2000:
                    raise ValueError(key + ': texte limité à 2000 caractères')
                antenna[key] = value
            for key, low, high in (('frequency_min_hz', 1, 100e9), ('frequency_max_hz', 1, 100e9), ('gain_dbi', -100, 100)):
                antenna[key] = None if obj.get(key) in (None, '') else finite(obj[key], key, low, high)
            if antenna['frequency_min_hz'] and antenna['frequency_max_hz'] and antenna['frequency_min_hz'] > antenna['frequency_max_hz']:
                raise ValueError('Bande de fréquence inversée')
            with GUARD:
                antennas = json.loads(ANTENNAS_FILE.read_text()) if ANTENNAS_FILE.exists() else []
                if len(antennas) >= 1000:
                    raise ValueError('Inventaire limité à 1000 antennes')
                antennas.append(antenna)
                write_json(ANTENNAS_FILE, antennas)
            return self.respond({'antenna': antenna}, 201)
        if path == '/api/settings':
            from runtime import finite
            days = int(finite(obj.get('retention_days'), 'retention_days', 1, 3650))
            settings = {'retention_days': days, 'automatic_deletion': False, 'bind': '127.0.0.1', 'transmit_enabled': False}
            write_json(SETTINGS_FILE, settings)
            log('Politique de conservation mise à jour : ' + str(days) + ' jours; suppression manuelle uniquement')
            return self.respond(settings)
        raise FileNotFoundError('Route inconnue')


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(10)
        return request, address


def main():
    global ACTIVE_RECEIVER
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=int(os.environ.get('DORAM_PORT', '8765')))
    parser.add_argument('--receiver', choices=('usrp', 'pluto', 'b200mini'), default=os.environ.get('DORAM_RECEIVER', 'usrp'))
    args = parser.parse_args()
    os.umask(0o077)
    server = LocalServer(('127.0.0.1', args.port), Handler)
    import signal
    def stop(signum, frame):
        for job in JOBS.values():
            job['stop_event'].set()
        stop_background_services(wait=False)
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    ACTIVE_RECEIVER = args.receiver
    receiver_positioning().start()
    log(f'Plateforme locale http://127.0.0.1:{args.port} · SDR en réception seule')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for job in JOBS.values():
            job['stop_event'].set()
        stop_background_services()
        server.server_close()
        POOL.shutdown(wait=True, cancel_futures=True)


if __name__ == '__main__':
    main()
