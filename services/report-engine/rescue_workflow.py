"""Bounded reproducible demos and reports. Never opens a radio or controls a drone."""
import os
import copy
import hashlib
import io
import json
from pathlib import Path
import threading
import uuid

import numpy as np
from runtime import utc, write_json


class RescueWorkflow:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.base = self.root / 'data' / 'rescue_os'
        self.base.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.last_demo = None
        self.last_report = None
        for attr, filename in (('last_demo', 'last_demo.json'), ('last_report', 'last_report.json')):
            path = self.base / filename
            if path.is_file():
                try:
                    setattr(self, attr, json.loads(path.read_text()))
                except (ValueError, OSError):
                    pass

    def snapshot(self):
        return {'demo': copy.deepcopy(self.last_demo), 'report': copy.deepcopy(self.last_report)}

    @staticmethod
    def report_radio(lab):
        if lab.get('active_receiver') != 'b200mini':
            return lab.get('radio') or {}
        controlled = lab.get('controlled_b200mini') or {}
        latest = controlled.get('latest') or {}
        observation = lab.get('b200mini_observation') or {}
        if latest.get('mode') != 'REAL':
            latest = {}
        running = bool(observation.get('running') or controlled.get('running'))
        same_connection = (controlled.get('connected') and controlled.get('connection_id')
                           and latest.get('connection_id') == controlled['connection_id'])
        return {'receiver': 'USRP B200mini', 'latest': latest, 'running': running,
                'status': observation.get('status') or controlled.get('status', 'UNKNOWN'),
                'stale': not (same_connection and running)}

    def preserve_capture(self, latest):
        """Pin and verify the actual immutable NPY before the observer rotates it."""
        path = (self.root / str(latest.get('iq_path', ''))).resolve()
        pluto = path.is_relative_to(self.root / 'data' / 'pluto')
        b200mini = (path.is_relative_to(self.root / 'data' / 'b200mini')
                    and path.parent.name.startswith('controlled-')
                    and latest.get('mode') == 'REAL' and latest.get('serial') == os.environ.get('DORAM_B200MINI_SERIAL', 'DORAM_UNCONFIGURED'))
        if path.name != 'iq.npy' or not (pluto or b200mini):
            raise ValueError('Capture SDR réelle autorisée requise pour le replay')
        with path.open('rb') as stream:
            payload = stream.read(40 * 1024 * 1024 + 1)
        if len(payload) > 40 * 1024 * 1024:
            raise ValueError('Capture de replay limitée à 40 Mio')
        digest = hashlib.sha256(payload).hexdigest()
        if digest != latest.get('iq_sha256'):
            raise ValueError('Empreinte I/Q invalide')
        values = np.load(io.BytesIO(payload), allow_pickle=False)
        if (values.ndim != 1 or not np.iscomplexobj(values) or values.size != latest.get('sample_count')
                or not np.isfinite(values).all() or not np.any(values)):
            raise ValueError('Échantillons I/Q invalides')
        folder = self.base / 'replay' / digest
        folder.mkdir(parents=True, exist_ok=True)
        iq = folder / 'iq.npy'
        if not iq.exists():
            temporary = folder / ('iq_' + uuid.uuid4().hex + '.tmp')
            temporary.write_bytes(payload)
            temporary.replace(iq)
        elif hashlib.sha256(iq.read_bytes()).hexdigest() != digest:
            raise ValueError('Archive I/Q existante altérée')
        metadata = {**copy.deepcopy(latest), 'iq_path': str(iq.relative_to(self.root)),
                    'original_iq_path': latest['iq_path'], 'mode': 'REPLAY', 'original_mode': 'REAL',
                    'preserved_utc': utc()}
        write_json(folder / 'metadata.json', metadata)
        return metadata, values

    def _archived_capture(self):
        files = sorted((self.base / 'replay').glob('*/metadata.json'), key=lambda p:p.stat().st_mtime, reverse=True)
        if not files:
            raise ValueError('Aucune capture réelle conservée pour le replay')
        meta = json.loads(files[0].read_text())
        path = (self.root / meta['iq_path']).resolve()
        if not path.is_relative_to((self.base / 'replay').resolve()):
            raise ValueError('Chemin de replay invalide')
        with path.open('rb') as stream:
            payload = stream.read(40 * 1024 * 1024 + 1)
        if len(payload) > 40 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != meta['iq_sha256']:
            raise ValueError('Replay altéré ou trop volumineux')
        return meta, np.load(io.BytesIO(payload), allow_pickle=False)

    def demo(self, mode, latest=None):
        if mode not in ('SIMULATED', 'REPLAY'):
            raise ValueError('Choisir SIMULATED ou REPLAY explicitement')
        if not self.lock.acquire(blocking=False):
            raise BlockingIOError('Une expérience ou un rapport est déjà en cours')
        try:
            if mode == 'SIMULATED':
                from guidance_benchmark import run_demo
                result = run_demo()
            else:
                try:
                    metadata, values = self.preserve_capture(latest) if latest else self._archived_capture()
                except FileNotFoundError:
                    metadata, values = self._archived_capture()
                from rf_characterization import compare_detectors
                # Bound CPU/RAM while preserving the original full capture unchanged.
                characterization = compare_detectors(values[:1_048_576], metadata['settings'], provenance='REPLAY')
                characterization['analyzed_sample_selection'] = 'FIRST_UP_TO_1048576_SAMPLES'
                characterization['original_sample_count'] = int(values.size)
                result = {'mode': 'REPLAY', 'original_mode': 'REAL', 'created_utc': utc(),
                          'capture': metadata, 'characterization': characterization,
                          'spectrum': metadata.get('spectrum'), 'temporal': metadata.get('temporal'),
                          'samples': [], 'source_truth': None, 'estimate': None,
                          'limitations': ['Capture historique réelle, pas une observation actuelle.',
                              'Aucune trajectoire ni source de référence mesurée : pas de localisation démontrée.']}
            result = {**result, 'id': 'demo_' + uuid.uuid4().hex, 'created_utc': utc()}
            write_json(self.base / (result['id'] + '.json'), result)
            self.last_demo = result
            self.last_report = self._report_demo(result)
            result['report'] = self.last_report
            write_json(self.base / 'last_demo.json', result)
            return copy.deepcopy(result)
        finally:
            self.lock.release()

    def _write_report(self, record):
        from report_engine import generate_report
        ident = 'rescue_' + uuid.uuid4().hex
        folder = self.base / 'reports' / ident
        write_json(self.base / (ident + '_evidence.json'), record)
        files = generate_report(record, folder)
        prefix = '/api/rescue-os/report/file?id=' + ident + '&format='
        result = {'id': ident, 'created_utc': utc(), 'mode': record['mode'],
                  'html_url': prefix + 'html', 'json_url': '/api/download?path=' + str((self.base / (ident + '_evidence.json')).relative_to(self.root)),
                  'pdf_url': prefix + 'pdf' if any(p.suffix == '.pdf' for p in files) else None}
        write_json(self.base / 'last_report.json', result)
        self.last_report = result
        return result

    def _report_demo(self, result):
        capture = result.get('capture') or {}
        spectrum = result.get('spectrum') or {}
        analysis = {'frequency_hz': spectrum.get('frequency_hz', []),
                    'power_db': spectrum.get('power_relative_db', []),
                    'characterization': result.get('characterization'),
                    'methods': result.get('methods'), 'estimate': result.get('estimate'),
                    'source_truth': result.get('source_truth'), 'metrics': result.get('metrics')}
        return self._write_report({'id': result['id'], 'mode': result['mode'], 'created_utc': result['created_utc'],
            'status': 'COMPLETED', 'analysis': analysis, 'metrics': result.get('metrics', {}),
            'samples': capture.get('sample_count', len(result.get('samples', []))),
            'raw_files': {'iq_path': capture.get('iq_path'), 'sha256': capture.get('iq_sha256')},
            'config': capture.get('settings', {}), 'limitations': result.get('limitations', []),
            'experiment': {'objective': 'Démonstration reproductible ; provenance explicitement séparée du direct.',
                           'protocol': {'mode': result['mode'], 'seed': result.get('seed'), 'source_truth': result.get('source_truth')}}})

    def report(self, lab, mode='REAL'):
        if not self.lock.acquire(blocking=False):
            raise BlockingIOError('Un rapport est déjà en cours')
        try:
            if mode != 'REAL':
                if mode not in ('SIMULATED', 'REPLAY') or not self.last_demo or self.last_demo['mode'] != mode:
                    raise ValueError('Exécuter la démonstration choisie avant son rapport')
                return self._report_demo(self.last_demo)
            radio = self.report_radio(lab)
            latest = radio.get('latest') or {}
            spectrum = latest.get('spectrum') or {}
            protocols = lab.get('protocols') or {}
            raw_files = {'original_path': latest.get('iq_path'), 'sha256': latest.get('iq_sha256'),
                         'preserved': False}
            if latest:
                try:
                    preserved, _ = self.preserve_capture(latest)
                    raw_files.update(preserved=True, preserved_path=preserved['iq_path'])
                except (OSError, ValueError) as error:
                    raw_files['preservation_error'] = str(error)
            return self._write_report({'id': 'live_snapshot_' + uuid.uuid4().hex, 'mode': 'REAL',
                'created_utc': utc(), 'status': radio.get('status', 'UNKNOWN'),
                'hardware': {'receiver': radio.get('receiver'), 'settings': latest.get('settings'),
                             'running': radio.get('running'), 'stale': radio.get('stale'),
                             'last_capture_utc': latest.get('captured_utc')},
                'samples': latest.get('sample_count'), 'config': latest.get('settings', {}),
                'quality': latest.get('quality', {}), 'raw_files': raw_files,
                'analysis': {'frequency_hz': spectrum.get('frequency_hz', []), 'power_db': spectrum.get('power_relative_db', []),
                    'candidate_regions': latest.get('candidates'), 'temporal_events': (latest.get('temporal') or {}).get('events'),
                    'guidance': lab.get('guidance'), 'guided_search': lab.get('guided_search'), 'bluetooth_state': lab.get('bluetooth_state'),
                    'antenna_measurements': lab.get('antenna_measurements'),
                    'physical_experiments': lab.get('physical_experiments')},
                'metrics': {'modules': (lab.get('field') or {}).get('modules'), 'protocol_counts': protocols.get('counts'),
                            'protocol_last_observation': protocols.get('ended_utc')},
                'limitations': ['Un rapport REAL peut documenter une absence de réception ; voir état et horodatages.',
                               'Les nombres d’annonceurs BLE et points d’accès ne sont pas des nombres de personnes.']})
        finally:
            self.lock.release()
