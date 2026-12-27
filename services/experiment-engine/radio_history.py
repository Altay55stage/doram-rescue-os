"""Bounded observation journal; event counts never stand for physical devices."""
import copy
import hashlib
import json
from pathlib import Path
import threading

from runtime import write_json


class RadioHistory:
    def __init__(self, root):
        self.root = Path(root)
        self.folder = self.root / 'data/radio_history'
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / 'recent.json'
        self.lock = threading.RLock()
        self.events = []
        if self.path.is_file():
            try:
                self.events = json.loads(self.path.read_text())[-300:]
            except (ValueError, OSError, TypeError):
                pass

    def last_sdr(self):
        """Display fallback only. Never modify capture UTC or label it live."""
        files = list((self.root / 'data/pluto').glob('capture-*/analysis.json'))
        files += list((self.root / 'data/rescue_os/replay').glob('*/metadata.json'))
        for path in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            try:
                obj = json.loads(path.read_text())
                if obj.get('captured_utc') and obj.get('spectrum'):
                    return {**obj, 'display_provenance': 'ARCHIVED_REAL_NOT_LIVE'}
            except (OSError, ValueError):
                continue
        return None

    def observe(self, radio, protocols):
        latest = radio.get('latest') or {}
        rows = []
        for index, event in enumerate(latest.get('candidates') or []):
            stamp = latest.get('captured_utc')
            key = f"SDR:{latest.get('iq_sha256') or latest.get('capture_id') or stamp}:{index}"
            rows.append({'id': hashlib.sha256(key.encode()).hexdigest()[:20], 'sensor': 'SDR',
                'first_seen_utc': stamp, 'last_seen_utc': stamp, 'repetitions': 1,
                'frequency_hz': event.get('center_hz'), 'measured_width_hz': event.get('width_hz'),
                'width_valid': event.get('bandwidth_valid'), 'relative_power_db': event.get('above_floor_db'),
                'power_reference': 'ABOVE_ESTIMATED_NOISE_FLOOR', 'rssi_dbm': None,
                'duration_s': event.get('duration_s'), 'protocol': 'UNKNOWN', 'confidence': 'UNCLASSIFIED',
                'reason': 'Énergie RF ; largeur insuffisante pour identifier le protocole.',
                'quality': latest.get('quality'), 'capture_sha256': latest.get('iq_sha256'),
                'mode': latest.get('mode', 'REAL'), 'source_selectable': False})
        for event in protocols.get('devices') or []:
            stamp = event.get('last_seen_utc') or event.get('observed_at_utc')
            key = f"{event.get('kind')}:{event.get('id')}:{stamp}"
            rows.append({'id': hashlib.sha256(key.encode()).hexdigest()[:20],
                'sensor': 'WIFI' if event.get('kind') == 'WIFI_ACCESS_POINT' else 'BLE_NATIVE',
                'first_seen_utc': event.get('last_seen_utc'), 'last_seen_utc': event.get('last_seen_utc'),
                'retrieved_utc': event.get('observed_at_utc'), 'freshness': event.get('freshness'),
                'frequency_hz': event.get('frequency_hz'), 'channel': event.get('channel'),
                'announced_width_hz': event.get('announced_width_hz'), 'measured_width_hz': None,
                'relative_power_db': None, 'rssi_dbm': event.get('rssi_dbm'), 'duration_s': None,
                'protocol': event.get('kind'), 'confidence': 'NATIVE_PROTOCOL_OBSERVATION',
                'repetitions': 1, 'source_selectable': False, 'mode': 'REAL',
                'reason': 'Cache système ; date RF inconnue.' if event.get('kind') == 'WIFI_ACCESS_POINT'
                          else 'Annonce native ; connexion et identité non établies.'})
        with self.lock:
            known = {event['id'] for event in self.events}
            added = [event for event in rows if event['id'] not in known]
            if added:
                self.events = (self.events + added)[-300:]
                write_json(self.path, self.events)
            return copy.deepcopy(self.events)
