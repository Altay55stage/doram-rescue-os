"""Native protocol observation, independent of SDR energy and device attribution.

Default: read macOS Wi-Fi cache only, never start Bluetooth discovery.
BLE discovery requires explicit allow_native_requests=True because the operating
system can send protocol scan requests. scan() exports no raw identifiers/payloads.
The explicitly selected connected-AP adapter separately retains its BSSID to
verify source continuity for a personal-network warm/cold experiment.
"""
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import secrets
import shutil
import subprocess
import threading
import time
from typing import Protocol

HERE = Path(__file__).resolve().parent
_BUILD_LOCK = threading.Lock()
MAX_RESULT_BYTES = 1024 * 1024


def wifi_frequency_hz(channel, band):
    """Derived primary-channel frequency; not an RF measurement or AP centre."""
    if type(channel) is not int:
        return None
    if band == '2GHZ':
        return (2407 + 5 * channel) * 1_000_000 if 1 <= channel <= 13 else 2_484_000_000 if channel == 14 else None
    if band == '5GHZ' and 1 <= channel <= 200:
        return (5000 + 5 * channel) * 1_000_000
    if band == '6GHZ':
        return 5_935_000_000 if channel == 2 else (5950 + 5 * channel) * 1_000_000 if 1 <= channel <= 233 else None
    return None


class ProtocolSensorAdapter(Protocol):
    """Future Linux/BlueZ and monitor-capable sensor boundary; no implicit fallback."""
    def scan(self, duration_s=8, stop_event=None, allow_native_requests=False): ...


def _base_result(status, note):
    return {'mode': 'REAL', 'created_utc': datetime.now(timezone.utc).isoformat(),
            'status': status, 'devices': [],
            'sensors': {key: {'status': status, 'observation_count': 0, 'note': note}
                        for key in ('ble', 'wifi')},
            'counts': {'ble_advertisers': 0, 'wifi_access_point_records': 0},
            'native_requests_enabled': False, 'sdr_transmit_enabled': False,
            'count_scope': 'Protocol observations, never a census of phones, people, or physical devices.'}


def build_helper():
    """Build one local native helper with existing Apple tools; no system installs."""
    if platform.system() != 'Darwin':
        return {'status': 'UNAVAILABLE', 'note': 'Native macOS adapter requires Darwin; Linux adapter not implemented', 'dependencies_installed': []}
    compiler = shutil.which('swiftc')
    if not compiler:
        return {'status': 'UNAVAILABLE', 'note': 'Apple Swift compiler missing; existing Xcode Command Line Tools required', 'dependencies_installed': []}
    source = HERE/'NativeSensors.swift'
    plist = HERE/'Info.plist'
    build = HERE/'.build'
    executable = build/'DORaMSensors.app/Contents/MacOS/DORaMSensors'
    signature = hashlib.sha256(source.read_bytes()+plist.read_bytes()+platform.machine().encode()).hexdigest()
    manifest_path = build/'build.json'
    with _BUILD_LOCK:
        try:
            prior = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
            if executable.is_file() and prior.get('source_sha256') == signature:
                return {**prior, 'status': 'READY', 'executable': str(executable), 'dependencies_installed': []}
            executable.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(plist, executable.parent.parent/'Info.plist')
            module_cache = build/'ModuleCache'
            module_cache.mkdir(exist_ok=True)
            command = [compiler, str(source), '-O', '-module-cache-path', str(module_cache),
                       '-framework', 'Foundation', '-framework', 'CoreBluetooth',
                       '-framework', 'CoreWLAN', '-framework', 'CryptoKit',
                       '-framework', 'CoreLocation', '-framework', 'AppKit',
                       '-Xlinker', '-sectcreate', '-Xlinker', '__TEXT', '-Xlinker', '__info_plist',
                       '-Xlinker', str(plist), '-o', str(executable)]
            compiled = subprocess.run(command, capture_output=True, text=True, timeout=120)
            if compiled.returncode:
                return {'status': 'ERROR', 'note': 'Native Swift compilation failed',
                        'compiler_diagnostic': compiled.stderr[-8000:], 'dependencies_installed': []}
            record = {'status': 'READY', 'source_sha256': signature,
                      'built_utc': datetime.now(timezone.utc).isoformat(),
                      'executable': str(executable), 'compiler': compiler,
                      'frameworks': ['Foundation', 'CoreBluetooth', 'CoreWLAN', 'CryptoKit', 'CoreLocation', 'AppKit'],
                      'dependencies_installed': []}
            manifest_path.write_text(json.dumps(record, indent=2))
            return record
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return {'status': 'ERROR', 'note': 'Native build unavailable: '+str(exc), 'dependencies_installed': []}


def _sanitize_result(result):
    """Reject malformed native output; explicitly whitelist fields across boundary."""
    if not isinstance(result, dict) or result.get('mode') != 'REAL':
        raise ValueError('Native result must be REAL object')
    sensors = result.get('sensors')
    if not isinstance(sensors, dict) or not all(isinstance(sensors.get(k),dict) for k in ('ble','wifi')):
        raise ValueError('Missing native sensor statuses')
    rows = result.get('devices')
    if not isinstance(rows, list) or len(rows) > 1024:
        raise ValueError('Invalid native observation array')
    safe = []
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError('Malformed observation')
        kind = row.get('kind')
        ident = row.get('id')
        if kind not in ('BLE_ADVERTISER','WIFI_ACCESS_POINT') or not isinstance(ident,str) or len(ident)!=20 or any(c not in '0123456789abcdef' for c in ident):
            raise ValueError('Invalid pseudonymous observation')
        rssi = row.get('rssi_dbm')
        if rssi is not None and (type(rssi) not in (int,float) or not math.isfinite(rssi) or not -127 <= rssi <= -1):
            raise ValueError('Invalid native RSSI')
        observation = {key: row.get(key) for key in ('id','kind','type_label','rssi_dbm','last_seen_utc',
                     'observed_at_utc','confidence','freshness','identity_redacted_by_os','attribution')} | {'distance_m': None}
        if kind == 'WIFI_ACCESS_POINT':
            channel, band = row.get('channel'), row.get('channel_band', 'UNKNOWN')
            width = row.get('announced_width_hz')
            if channel is not None and (type(channel) is not int or not 1 <= channel <= 233):
                raise ValueError('Invalid native Wi-Fi channel')
            if band not in ('2GHZ', '5GHZ', '6GHZ', 'UNKNOWN'):
                raise ValueError('Invalid native Wi-Fi channel band')
            if width is not None and (type(width) is not int or width not in (20_000_000, 40_000_000, 80_000_000, 160_000_000)):
                raise ValueError('Invalid native announced channel width')
            frequency = wifi_frequency_hz(channel, band)
            if row.get('frequency_hz') is not None and row['frequency_hz'] != frequency:
                raise ValueError('Native channel frequency mismatch')
            observation.update(channel=channel, channel_band=band, frequency_hz=frequency,
                               announced_width_hz=width,
                               metadata_source='CoreWLAN cachedScanResults',
                               bandwidth_scope='OS_REPORTED_NOT_SDR_MEASURED',
                               frequency_scope='DERIVED_PRIMARY_CHANNEL_NOT_MEASURED',
                               last_seen_utc=None, freshness='UNKNOWN_CACHED_OBSERVATION')
        safe.append(observation)
    # Sensors contain fixed native-generated messages, never OS identifiers or payloads.
    result = {key: result.get(key) for key in ('mode','created_utc','ended_utc','platform','status',
              'native_requests_enabled','sdr_transmit_enabled','privacy','count_scope')}
    result['devices'] = safe
    result['sensors'] = {name: {key: value for key,value in sensors[name].items() if key in
        ('status','authorization','source','observation_count','note','cache_freshness','identifiers_redacted_by_os','powered_on')}
        for name in ('ble','wifi')}
    native_ble = sensors['ble']
    ble = result['sensors']['ble']
    scan_started = native_ble.get('scan_started_utc')
    if isinstance(scan_started, str):
        started = datetime.fromisoformat(scan_started)
        if started.utcoffset() is not None:
            ble['scan_started_utc'] = started.isoformat()
    elapsed = native_ble.get('scan_elapsed_s')
    if type(elapsed) in (int, float) and math.isfinite(elapsed) and 0 <= elapsed <= 40:
        ble['scan_elapsed_s'] = elapsed
        discovered = native_ble.get('first_lab_discovery_after_scan_s')
        if type(discovered) in (int, float) and math.isfinite(discovered) and 0 <= discovered <= elapsed:
            ble['first_lab_discovery_after_scan_s'] = discovered
    result['counts'] = {'ble_advertisers': sum(r['kind']=='BLE_ADVERTISER' for r in safe),
                        'wifi_access_point_records': sum(r['kind']=='WIFI_ACCESS_POINT' for r in safe)}
    return result


def _stopped_result():
    return {**_base_result('STOPPED', 'Native observation cancelled'), 'stopped': True}


def _run(duration_s, stop_event, allow_native_requests, check_only=False, *, identity_salt=None, lab_scope=None):
    if identity_salt is not None and (not isinstance(identity_salt, str) or len(identity_salt) != 64 or any(c not in '0123456789abcdef' for c in identity_salt)):
        raise ValueError('identity_salt must be 64 lowercase hexadecimal characters')
    if stop_event is not None and stop_event.is_set():
        return _stopped_result()
    build = build_helper()
    if build['status'] != 'READY':
        result = _base_result(build['status'],build.get('note','Native sensor unavailable'))
        result['build'] = build
        return result
    arguments = [build['executable'], '--duration', str(duration_s)]
    if check_only:
        arguments.append('--doctor')
    elif allow_native_requests:
        arguments.append('--native-requests')
    env = os.environ.copy()
    if lab_scope is not None:
        arguments.append('--lab-scope')
        env['DORAM_BLE_LAB_SERVICE'], env['DORAM_BLE_LAB_PERIPHERAL'] = lab_scope
    env['DORAM_SENSOR_SALT'] = identity_salt if identity_salt is not None else secrets.token_hex(32)
    if stop_event is not None and stop_event.is_set():
        return _stopped_result()
    try:
        process = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    except OSError as exc:
        return _base_result('ERROR','Cannot launch native sensor helper: '+str(exc))
    started = time.monotonic()
    stopped = False
    deadline = duration_s+5 if allow_native_requests else 8
    try:
        while True:
            try:
                output, _ = process.communicate(timeout=.1)
                break
            except subprocess.TimeoutExpired:
                if stop_event is not None and stop_event.is_set():
                    stopped = True
                    process.terminate()
                    try:
                        output, _ = process.communicate(timeout=1)
                    except subprocess.TimeoutExpired:
                        process.kill(); output, _ = process.communicate()
                    break
                if time.monotonic()-started > deadline:
                    process.kill(); process.communicate()
                    return _base_result('ERROR','Native sensor deadline exceeded; no results invented')
        if len(output) > MAX_RESULT_BYTES:
            return _base_result('ERROR','Native output exceeded bounded result size')
        if process.returncode != 0 or not output.strip():
            if stopped:
                return _stopped_result()
            result = _base_result('PERMISSION_REQUIRED' if process.returncode in (-6,-9,-15) else 'ERROR',
                'Native helper ended without results; macOS privacy authorization or runtime diagnostics required. No permission settings changed.')
            result['native_returncode'] = process.returncode
            return result
        result = _sanitize_result(json.loads(output))
        result['stopped'] = stopped
        result['duration_s'] = time.monotonic()-started
        result['dependencies_installed'] = []
        return result
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return _base_result('ERROR','Native protocol observation failed: '+str(exc))
    finally:
        if process.poll() is None:
            process.kill(); process.communicate()


def scan(duration_s=8, stop_event=None, allow_native_requests=False, *, identity_salt=None):
    """Read real Wi-Fi AP cache; BLE discovery requires explicit native-scan opt-in.

    RSSI is a protocol adapter's reported dBm. No distance can be inferred here.
    Cached AP timestamps remain unknown. Results are not persisted by this module.
    identity_salt is an optional trusted mission-scoped secret, never exported.
    Default scans retain a fresh random salt for every invocation.
    """
    if identity_salt is not None and (not isinstance(identity_salt, str) or len(identity_salt) != 64 or any(c not in '0123456789abcdef' for c in identity_salt)):
        raise ValueError('identity_salt must be 64 lowercase hexadecimal characters')
    if type(duration_s) not in (int,float) or not math.isfinite(duration_s) or not 1 <= duration_s <= 30:
        raise ValueError('duration_s must be finite in [1,30]')
    if type(allow_native_requests) is not bool:
        raise ValueError('allow_native_requests must be boolean')
    return _run(float(duration_s),stop_event,allow_native_requests,identity_salt=identity_salt)


def lab_ble_scope():
    """Only locally configured custom service and one operator-owned peripheral."""
    import uuid

    scope = tuple(os.environ.get(key, '') for key in ('DORAM_BLE_LAB_SERVICE', 'DORAM_BLE_LAB_PERIPHERAL'))
    try:
        values = tuple(uuid.UUID(value) for value in scope)
    except ValueError:
        return None
    if any(str(value) != raw.lower() or value.version != 4 for value, raw in zip(values, scope)):
        return None
    return tuple(str(value) for value in values)


def scan_lab_ble(*, stop_event=None):
    """Explicit, finite CoreBluetooth discovery. Export only the scoped result."""
    scope = lab_ble_scope()
    if scope is None:
        raise ValueError('Configurer les deux UUID du périphérique BLE de laboratoire')
    result = _run(4, stop_event, True, lab_scope=scope)
    sensor = result.get('sensors', {}).get('ble', {})
    observations = [item for item in result.get('devices', []) if item.get('kind') == 'BLE_ADVERTISER']
    observed = observations[0] if observations else {}
    status = 'STOPPED' if result.get('stopped') else result.get('status', 'UNKNOWN')
    if status == 'OBSERVED' and not observations:
        status = 'NO_RESPONSE'
    return {'configured': True, 'status': status, 'mode': 'REAL', 'source': 'CoreBluetooth',
            'scope': 'DEDICATED_LAB_SERVICE_AND_PERIPHERAL',
            'lab_service_sha256': hashlib.sha256(scope[0].encode('ascii')).hexdigest(),
            'started_utc': result.get('created_utc'),
            'observation_count': len(observations), 'last_seen_utc': observed.get('last_seen_utc'),
            'rssi_dbm': observed.get('rssi_dbm'), 'authorization': sensor.get('authorization'),
            'scan_started_utc': sensor.get('scan_started_utc'),
            'scan_elapsed_s': sensor.get('scan_elapsed_s'),
            'first_discovery_after_scan_s': sensor.get('first_lab_discovery_after_scan_s') if observed else None,
            'timing_scope': 'COREBLUETOOTH_CALLBACK_NOT_RF_PACKET',
            'causal_response_confirmed': None,
            'ended_utc': result.get('ended_utc'), 'stopped': result.get('stopped', False),
            'error': sensor.get('note') if status not in ('OBSERVED', 'NO_RESPONSE', 'STOPPED') else None}


def doctor():
    """No BLE scan or active Wi-Fi scan, no authorization requests."""
    return _run(1,None,False,check_only=True)



_CONNECTED_WIFI_LOCK = threading.Lock()


def _connected_wifi_result(status, note, samples=None):
    return {'mode': 'REAL', 'source': 'NATIVE_CONNECTED_WIFI', 'status': status,
            'guidance_eligible': False, 'reason': note, 'samples': samples or [],
            'rf_timestamp_known': False, 'rf_observed_utc': None,
            'freshness': 'UNKNOWN', 'active_scan_requested': False,
            'sdr_transmit_enabled': False,
            'timestamp_scope': 'GETTER_READ_TIME_NOT_RF_SAMPLE_TIME',
            'identity_scope': 'CURRENT_CONNECTED_ACCESS_POINT_ONLY',
            'bandwidth_scope': 'OS_REPORTED_NOT_SDR_MEASURED'}


def summarize_connected_wifi(payload, now=None):
    """Validate a fresh native getter batch, conservatively refuse unchanged RSSI.

    Value variation is evidence that getters did not all return one identical
    value. It is not proof of a new radio frame at each getter invocation.
    Raw BSSID is retained only for this explicitly selected connected-AP mode;
    ordinary scan() continues to export salted pseudonyms only.
    """
    import re
    import statistics
    if not isinstance(payload, dict) or payload.get('mode') != 'REAL' or payload.get('source') != 'NATIVE_CONNECTED_WIFI':
        raise ValueError('Connected Wi-Fi must originate from the native REAL helper')
    rows = payload.get('samples')
    if not isinstance(rows, list) or not 5 <= len(rows) <= 15:
        raise ValueError('Five to fifteen explicit connected Wi-Fi reads required')
    safe = []
    dates = []
    now = now or datetime.now(timezone.utc)
    for row in rows:
        if not isinstance(row, dict) or type(row.get('connected')) is not bool:
            raise ValueError('Invalid connected Wi-Fi sample')
        try:
            at = datetime.fromisoformat(row['read_utc'].replace('Z', '+00:00'))
            if at.tzinfo is None: raise ValueError('Timezone required')
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError('Invalid Wi-Fi getter timestamp') from exc
        if dates and (at - dates[-1]).total_seconds() < 0.45:
            raise ValueError('Connected Wi-Fi reads must be separated in time')
        dates.append(at)
        bssid = row.get('bssid')
        after = row.get('bssid_after_read', bssid)
        for value in (bssid, after):
            if value is not None and (not isinstance(value, str) or not re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}', value)):
                raise ValueError('Invalid connected BSSID')
        channel = row.get('channel')
        if channel is not None and (type(channel) is not int or not 1 <= channel <= 233):
            raise ValueError('Invalid connected channel')
        band = row.get('channel_band', 'UNKNOWN')
        if band not in ('2GHZ','5GHZ','6GHZ','UNKNOWN'):
            raise ValueError('Invalid connected channel band')
        frequency = wifi_frequency_hz(channel, band)
        if row.get('frequency_hz') is not None and row['frequency_hz'] != frequency:
            raise ValueError('Connected frequency/channel mismatch')
        width = row.get('announced_width_hz')
        if width is not None and (type(width) is not int or width not in (20_000_000,40_000_000,80_000_000,160_000_000)):
            raise ValueError('Invalid connected announced width')
        for key in ('rssi_dbm','noise_dbm'):
            value = row.get(key)
            if value is not None and (type(value) not in (int,float) or not math.isfinite(value) or not -127 <= value <= -1):
                raise ValueError('Invalid connected signal level')
        safe.append({'read_utc': at.isoformat(), 'bssid': bssid.lower() if bssid else None,
            'bssid_after_read': after.lower() if after else None,
            'connected': row['connected'], 'channel': channel, 'channel_band': band,
            'frequency_hz': frequency, 'announced_width_hz': width,
            'rssi_dbm': row.get('rssi_dbm'), 'noise_dbm': row.get('noise_dbm'),
            'rf_observed_utc': None,
            'identity_changed_during_read': bssid != after or row.get('identity_changed_during_read') is True,
            'interface_name': row.get('interface_name') if isinstance(row.get('interface_name'), str) and len(row['interface_name']) <= 32 else None,
            'phy_mode_raw': row.get('phy_mode_raw') if type(row.get('phy_mode_raw')) is int else None})
    result = _connected_wifi_result('INCONCLUSIVE', 'Mesures à contrôler.', safe)
    last = safe[-1]
    result.update(started_utc=safe[0]['read_utc'], ended_utc=last['read_utc'],
        bssid=last['bssid'], channel=last['channel'], channel_band=last['channel_band'],
        frequency_hz=last['frequency_hz'], announced_width_hz=last['announced_width_hz'],
        sample_count=len(safe))
    levels = [r['rssi_dbm'] for r in safe if r['rssi_dbm'] is not None]
    if levels:
        median = statistics.median(levels)
        result.update(rssi_dbm=median, scatter_db=1.4826*statistics.median(abs(x-median) for x in levels),
                      rssi_min_dbm=min(levels), rssi_max_dbm=max(levels))
    noises = [r['noise_dbm'] for r in safe if r['noise_dbm'] is not None]
    if noises:
        result['noise_dbm'] = statistics.median(noises)
        if levels: result['snr_db'] = result['rssi_dbm']-result['noise_dbm']
    status, note = 'OBSERVED', 'Lectures explicites renouvelées avec variation RSSI ; horodatage RF non fourni par macOS.'
    if any(not r['connected'] or r['rssi_dbm'] is None or r['channel'] is None for r in safe):
        status, note = 'DISCONNECTED', 'Connexion Wi-Fi interrompue ; guidage refusé.'
    elif any(r['identity_changed_during_read'] for r in safe) or len({r['bssid'] for r in safe}) > 1:
        status, note = 'ROAMING', 'Changement de point d’accès pendant la mesure ; guidage refusé.'
    elif any(not r['bssid'] for r in safe):
        status, note = 'IDENTITY_UNAVAILABLE', 'BSSID indisponible ou masqué par macOS ; attribution non vérifiée.'
    elif len({(r['channel'],r['channel_band'],r['announced_width_hz']) for r in safe}) > 1:
        status, note = 'CHANNEL_CHANGED', 'Canal ou largeur annoncée modifiés ; comparaison refusée.'
    elif any(not -1 <= (now-at).total_seconds() <= 45 for at in dates):
        status, note = 'STALE', 'Lectures obsolètes ou horloge incohérente ; guidage refusé.'
    elif len(set(levels)) == 1:
        status, note = 'MEASUREMENT_NOT_RENEWED', 'Mesure non renouvelée : RSSI identiques, cache possible ou signal stable ; guidage refusé.'
    elif result.get('scatter_db', 100) > 3 or max(levels)-min(levels) > 12:
        status, note = 'UNSTABLE', 'Dispersion RSSI excessive ; rester immobile et recommencer.'
    elif len(noises) != len(safe) or result.get('snr_db', -100) < 6:
        status, note = 'LOW_QUALITY', 'Bruit inconnu ou signal trop proche du bruit ; guidage refusé.'
    result.update(status=status, reason=note, guidance_eligible=status == 'OBSERVED',
        freshness='VALUE_VARIATION_OBSERVED_RF_TIMESTAMP_UNKNOWN' if status == 'OBSERVED' else 'UNKNOWN')
    return result


def measure_connected_wifi(root=None, samples=5, interval_s=0.8):
    """Perform new associated-interface reads; no cache, scan, BLE or RF setters.

    root is accepted for the application's adapter contract; build output remains
    next to the existing native helper. The caller persists the returned batch.
    """
    if type(samples) is not int or not 5 <= samples <= 15:
        raise ValueError('samples must be an integer in [5,15]')
    if type(interval_s) not in (int,float) or not math.isfinite(interval_s) or not .5 <= interval_s <= 2:
        raise ValueError('interval_s must be finite in [.5,2]')
    if not _CONNECTED_WIFI_LOCK.acquire(blocking=False):
        return _connected_wifi_result('BUSY', 'Une lecture Wi-Fi connectée est déjà en cours.')
    try:
        build = build_helper()
        if build.get('status') != 'READY':
            return _connected_wifi_result(build.get('status','ERROR'), build.get('note','Adaptateur natif indisponible.'))
        # Keep the same LaunchServices application identity as the permission
        # prompt. Direct CLI execution may inherit the host's TCC attribution.
        app = Path(build['executable']).parents[2]
        folder = app.parent / 'connected_reads'
        folder.mkdir(exist_ok=True)
        result_path = folder / ('measurement_' + secrets.token_hex(16) + '.json')
        try:
            completed = subprocess.run(['/usr/bin/open', '-g', '-n', str(app), '--args',
                '--connected-wifi', '--samples', str(samples), '--interval', str(interval_s),
                '--measurement-result', str(result_path)], capture_output=True, timeout=8)
            if completed.returncode != 0:
                return _connected_wifi_result('ERROR', 'La lecture native a échoué au démarrage.')
            deadline = time.monotonic() + samples*interval_s + 8
            while time.monotonic() < deadline:
                if result_path.is_file():
                    if result_path.stat().st_size > MAX_RESULT_BYTES:
                        raise ValueError('Connected Wi-Fi output exceeds bounded size')
                    return summarize_connected_wifi(json.loads(result_path.read_text()))
                time.sleep(.1)
            return _connected_wifi_result('ERROR', 'Délai de lecture Wi-Fi dépassé ; aucune valeur inventée.')
        finally:
            result_path.unlink(missing_ok=True)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return _connected_wifi_result('ERROR', 'Lecture Wi-Fi indisponible : '+str(exc))
    finally:
        _CONNECTED_WIFI_LOCK.release()


_WIFI_PERMISSION_LOCK = threading.Lock()


def request_wifi_location(root=None):
    """Explicit supported system prompt in the foreground helper app.

    LaunchServices supplies app identity to macOS. This does not read coordinates,
    alter privacy settings, bypass a denial, or request permission during reads.
    """
    if not _WIFI_PERMISSION_LOCK.acquire(blocking=False):
        return {'status': 'BUSY', 'reason': 'Une demande macOS est déjà en cours.'}
    try:
        build = build_helper()
        if build.get('status') != 'READY':
            return {'status': build.get('status', 'ERROR'), 'reason': build.get('note', 'Adaptateur indisponible.')}
        app = Path(build['executable']).parents[2]
        folder = app.parent / 'permissions'
        folder.mkdir(exist_ok=True)
        result_path = folder / ('permission_' + secrets.token_hex(16) + '.json')
        opened = subprocess.run(['/usr/bin/open', '-n', str(app), '--args',
            '--request-wifi-location', '--permission-result', str(result_path)],
            capture_output=True, timeout=8)
        if opened.returncode:
            return {'status': 'ERROR', 'reason': 'Impossible d’ouvrir l’assistant d’autorisation macOS.'}
        deadline = time.monotonic() + 33
        while time.monotonic() < deadline:
            if result_path.is_file():
                if result_path.stat().st_size > 8192:
                    raise ValueError('Permission response too large')
                result = json.loads(result_path.read_text())
                if result.get('status') not in ('AUTHORIZED','DENIED','RESTRICTED','SERVICES_DISABLED','PENDING','UNKNOWN'):
                    raise ValueError('Invalid native permission status')
                return result
            time.sleep(.2)
        return {'status': 'PENDING', 'reason': 'Répondre à la demande macOS, puis reprendre la mesure.'}
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {'status': 'ERROR', 'reason': 'Autorisation Wi-Fi indisponible : '+str(exc)}
    finally:
        _WIFI_PERMISSION_LOCK.release()

if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build',action='store_true')
    parser.add_argument('--doctor',action='store_true')
    parser.add_argument('--connected-wifi',action='store_true')
    parser.add_argument('--allow-native-requests',action='store_true',help='Explicitly permit ordinary native BLE discovery scan requests; no connection')
    parser.add_argument('--duration',type=float,default=8)
    options=parser.parse_args()
    result=measure_connected_wifi() if options.connected_wifi else build_helper() if options.build else doctor() if options.doctor else scan(options.duration,allow_native_requests=options.allow_native_requests)
    print(json.dumps(result,ensure_ascii=False,indent=2))
