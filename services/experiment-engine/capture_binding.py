"""Bind an operator's lab trial to server-owned, hash-verified measured I/Q."""
from datetime import datetime, timezone
import math
import numpy as np

from radio_guidance import band_level
from rf_characterization import compare_detectors


def bound_ble_advertising(decoded_evidence, latest, capture_sha256):
    """Reduce a trusted PlutoBLE worker snapshot to same-capture BLE evidence.

    The HTTP request never supplies this argument. Worker summaries already use
    independent CRC24 checks; native observations and operator labels cannot
    authorize a protocol classification. Advertising does not establish a
    connection, the laboratory source's identity, or a Bluetooth Classic state.
    """
    if not isinstance(decoded_evidence, dict):
        return None
    if (decoded_evidence.get('status') != 'READY'
            or decoded_evidence.get('stale') is not False
            or decoded_evidence.get('busy') is not False):
        return None
    report = decoded_evidence.get('result')
    if not isinstance(report, dict):
        return None
    from ble_decoder import PIN
    if (report.get('mode') != 'REAL'
            or report.get('source') != 'PLUTO_IQ_DERIVED_OFFLINE'
            or report.get('decoder') != 'alphafox02/blue-dragon'
            or report.get('source_commit') != PIN
            or report.get('source_iq_sha256') != capture_sha256
            or not latest.get('capture_id')
            or report.get('source_capture_id') != latest['capture_id']
            or report.get('source_capture_utc') != latest.get('captured_utc')
            or report.get('crc_validation') != 'DECODER_FLAGS_AND_INDEPENDENT_ADVERTISING_CRC24'
            or report.get('raw_iq_modified') is not False
            or report.get('native_bluetooth_used') is not False):
        return None
    counts = [report.get('decoded_crc_packets'), report.get('advertising_packets')]
    if any(type(n) is not int or n <= 0 for n in counts) or counts[1] > counts[0]:
        return None
    sources = report.get('sources')
    if not isinstance(sources, list):
        return None
    # Current pinned parser supports legacy advertising only, no extended PDU.
    supported = ('ADV_IND', 'ADV_NONCONN_IND', 'ADV_SCAN_IND')
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get('packet_types'), dict):
            continue
        for pdu_type in supported:
            count = source['packet_types'].get(pdu_type)
            if (type(count) is int and 0 < count <= counts[1]
                    and type(source.get('packet_count')) is int
                    and count <= source['packet_count'] <= counts[1]):
                return {'protocol': 'BLE', 'crc_valid': True, 'pdu_type': pdu_type,
                        'capture_sha256': capture_sha256,
                        'decoder': report['decoder'], 'source_commit': PIN,
                        'crc_validation': report['crc_validation'],
                        'scope': 'ADVERTISING_PRESENT_IN_CAPTURE_NOT_SOURCE_IDENTITY',
                        'connection_state': 'UNKNOWN', 'classic_state': 'UNKNOWN'}
    return None


def capture_observation(store, workflow, radio, obj, decoded_evidence=None):
    allowed = {'session_id', 'position', 'truth', 'source_attribution', 'purpose', 'known_distance_m'}
    if not isinstance(obj, dict) or set(obj) - allowed or 'session_id' not in obj:
        raise ValueError('Session et conditions de mesure uniquement ; les niveaux sont calculés par le serveur')
    session = store.snapshot(obj['session_id'])
    if session['mode'] != 'REAL':
        raise ValueError('Une acquisition matérielle exige une session REAL')
    latest = radio.get('latest') or {}
    if radio.get('mode') != 'REAL' or latest.get('mode', 'REAL') != 'REAL':
        raise ValueError('Une capture de provenance REAL est requise')
    if radio.get('status') == 'ERROR' or radio.get('last_error'):
        raise ValueError('Réception en erreur : attendre une nouvelle capture valide')
    try:
        instant = datetime.fromisoformat(latest['captured_utc'])
        age = (datetime.now(timezone.utc) - instant).total_seconds()
    except (KeyError, ValueError, TypeError):
        raise ValueError('Horodatage matériel valide requis') from None
    if not radio.get('running') or radio.get('stale') or not -2 <= age <= 30:
        raise ValueError('Attendre une capture matérielle récente et une réception active')
    if latest.get('quality', {}).get('clipping_detected') is not False:
        raise ValueError('Capture saturée ou qualité inconnue : point refusé')
    metadata, values = workflow.preserve_capture(latest)
    settings = latest['settings']
    tracking = session['config'].get('tracking_band')
    kind = session['config']['kind']
    if kind in ('LOCALIZATION', 'TRILATERATION') and not tracking:
        raise ValueError('Définir une bande suivie pour la localisation, pas le niveau RF global')
    notes = ['BACKEND_COMPUTED_FROM_SHA256_IQ',
             'Truth, position and emitter attribution are operator declarations, not automatic identification.',
             'Capture UTC is a host timestamp; hardware timing and detection latency are not calibrated.']
    if tracking:
        power, noise = band_level(values, latest, tracking)
        chunks = np.array_split(values, 8)
        levels = [band_level(chunk, latest, tracking)[0] for chunk in chunks if len(chunk) >= 65536]
        scatter = max(1.5, 1.4826 * float(np.median(np.abs(np.asarray(levels) - np.median(levels))))) if levels else 100.
        notes.append('Fixed band power; within-capture scatter, not repeat-position uncertainty.')
        if kind in ('LOCALIZATION', 'TRILATERATION'):
            if settings.get('gain_mode') != 'manual' or power - noise < 6:
                raise ValueError('Gain manuel et bande suivie à plus de 6 dB du bruit requis pour le guidage')
    else:
        stable = values[32768:]
        power = float(10 * math.log10(max(float(np.mean(np.abs(stable) ** 2)), 1e-30)))
        scatter = 100.  # Whole-band energy is deliberately ineligible for guidance.
        notes.append('WHOLE_CAPTURE_RF_ENERGY_NOT_SOURCE_ATTRIBUTED; excluded from guidance by scatter gate.')
    characterization = compare_detectors(values[:1_048_576], settings, provenance='REAL')
    record = {'mode': 'REAL', 'source_id': session['config']['source_id'],
              'captured_utc': latest['captured_utc'], 'ended_utc': datetime.now(timezone.utc).isoformat(),
              'capture_sha256': metadata['iq_sha256'], 'capture_path': metadata['iq_path'],
              'settings': settings, 'power_db': power, 'scatter_db': scatter,
              'detectors': {key: {'detected': bool(result['active_frames'])}
                            for key, result in characterization['methods'].items()},
              'note': ' '.join(notes)}
    for key in ('position', 'truth', 'source_attribution', 'purpose', 'known_distance_m'):
        if key in obj:
            record[key] = obj[key]
    decoded = bound_ble_advertising(decoded_evidence, latest, metadata['iq_sha256'])
    if decoded is not None:
        record['decoded'] = decoded
        record['note'] += ' Same-capture CRC-valid BLE advertising; laboratory-source attribution and connection state remain independent.'
    # No decoded evidence is fabricated from energy, native caches or operator truth.
    return store.append(obj['session_id'], record)
