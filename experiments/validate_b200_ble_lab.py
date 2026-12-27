"""Evaluate dedicated BLE lab beacons on existing UHD RX2 archives, offline only."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/ble-decoder'))
import ble_decoder

RATE = 4_000_000
ADV_HZ = (2_402_000_000, 2_426_000_000, 2_480_000_000)
MAX_SAMPLES = 4_000_000
MAX_FILE_BYTES = MAX_SAMPLES * 8 + 8192


def instant(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError('Horodatage avec décalage UTC requis')
    return stamp


def load_iq(folder, metadata):
    path = folder / 'iq.npy'
    if path.is_symlink():
        raise ValueError('Archive I/Q régulière requise')
    with path.open('rb') as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES or hashlib.sha256(raw).hexdigest() != metadata['iq_sha256']:
        raise ValueError('Empreinte I/Q invalide ou budget dépassé')
    iq = np.load(io.BytesIO(raw), allow_pickle=False)
    if (iq.ndim != 1 or iq.dtype.kind != 'c' or iq.dtype.itemsize != 8
            or not 1024 <= iq.size <= MAX_SAMPLES or iq.size != metadata['sample_count']
            or not np.isfinite(iq).all() or not np.any(iq)
            or max(float(np.max(abs(iq.real))), float(np.max(abs(iq.imag)))) > 1.01):
        raise ValueError('I/Q complex64 normalisé, fini et complet requis')
    return iq


def analyze_window(root, relative, phases, marker):
    base = (root / 'data/b200mini').resolve()
    supplied = root / relative
    path = supplied.resolve()
    if supplied.is_symlink() or path.parent.parent != base or path.name != 'capture.json':
        raise ValueError('Métadonnées attendues dans data/b200mini/<capture>/capture.json')
    with path.open() as stream:
        metadata = json.loads(stream.read(128 * 1024))
    settings = metadata['settings']
    if (metadata['mode'] != 'REAL' or metadata['backend'] != 'UHD'
            or metadata['receive_only'] is not True or metadata['status'] != 'COMPLETE'
            or metadata['product'] != 'B200mini' or settings['antenna_port'] != 'RX2'):
        raise ValueError('Capture B200mini UHD RX2 REAL complète requise')
    iq = load_iq(path.parent, metadata)
    # Use the enclosing host operation unless sample-specific timestamps are
    # available. Nominal sample duration alone cannot reconstruct packet UTC.
    start = instant(metadata.get('rx_started_utc') or metadata['started_utc'])
    end = instant(metadata.get('rx_ended_utc') or metadata['ended_utc'])
    if end <= start:
        raise ValueError('Fenêtre hôte invalide')
    rate, center, bandwidth, gain = (float(settings[key]) for key in (
        'sample_rate_sps', 'frequency_hz', 'rf_bandwidth_hz', 'gain_db'))
    if not np.isfinite([rate, center, bandwidth, gain]).all() or min(rate, center, bandwidth) <= 0:
        raise ValueError('Réglages UHD relus invalides')
    # Keep a whole nominal 2 MHz channel in the usable input. The configured
    # PFB exposes DC and lower/upper integer MHz bins, not a 4 MHz RF guarantee.
    frequencies = [freq for freq in ADV_HZ
                   if abs(freq - center) + 1_000_000 <= min(.44 * rate, .45 * bandwidth)]
    phase = next((state for begin, finish, state in phases if begin <= start < end <= finish), None)
    row = {'capture_path': str(path.relative_to(root)), 'iq_sha256': metadata['iq_sha256'],
           'origin': metadata['mode'], 'archived_utc': metadata['captured_utc'],
           'host_interval_utc': [start.isoformat(), end.isoformat()], 'phase': phase,
           'settings': settings, 'sample_count': int(iq.size), 'nominal_rf_seconds': iq.size / rate,
           'potentially_observed_adv_frequencies_hz': frequencies, 'generic_crc_valid_advertisements': None,
           'lab_marker_crc_valid_advertisements': None, 'decoder_elapsed_s': None}
    if rate != RATE:
        row['status'] = 'INCOMPATIBLE_SAMPLE_RATE'
    elif not frequencies:
        row['status'] = 'ADVERTISING_CHANNEL_NOT_COVERED'
    elif settings.get('gain_mode') != 'manual' or np.any((abs(iq.real) >= .999) | (abs(iq.imag) >= .999)):
        row['status'] = 'ABSTAINED_CAPTURE_QUALITY'
    elif metadata.get('rx_continuity_verified') is False:
        row['status'] = 'ABSTAINED_RX_GAPS'
    elif phase is None:
        row['status'] = 'OUTSIDE_DECLARED_LAB_PHASE'
    else:
        with tempfile.TemporaryDirectory(prefix='doram-b200-ble-lab-') as tmp:
            raw = Path(tmp) / 'source.cf32'
            np.asarray(iq, dtype='<c8').tofile(raw)
            decoded = ble_decoder.decode_file(raw, rate, center, metadata['mode'], lab_service_uuid=marker)
        markers = decoded['lab_marker']['matches_by_frequency_hz']
        matched = sum(markers.get(freq, 0) for freq in frequencies)
        row.update(status='EVALUATED', generic_crc_valid_advertisements=decoded['advertising_packets'],
                   lab_marker_crc_valid_advertisements=matched, decoder_elapsed_s=decoded['elapsed_s'],
                   decoder={'name': decoded['decoder'], 'revision': decoded['source_commit'],
                            'decoder_input_sha256': decoded['input_sha256'],
                            'crc_validation': decoded['crc_validation']})
    return row


def evaluate(manifest, root=ROOT):
    root = root.resolve()
    marker = UUID(manifest['lab_service_uuid'])
    if marker.version != 4 or manifest.get('authorized_lab_beacon') is not True:
        raise ValueError('Balise autorisée avec UUID de service dédié v4 requise')
    trials, paths = manifest['phases'], manifest['capture_receipts']
    if not 2 <= len(trials) <= 64 or not 1 <= len(paths) <= 512 or len(set(paths)) != len(paths):
        raise ValueError('Nombre de phases et de captures hors limites')
    phases = [(instant(row['start_utc']), instant(row['end_utc']), row['state']) for row in trials]
    if ({state for _, _, state in phases} != {'ON', 'OFF'}
            or any(end <= start or i > 0 and phases[i - 1][1] > start
                   for i, (start, end, _) in enumerate(phases))):
        raise ValueError('Phases ON/OFF ordonnées, positives et disjointes requises')
    native_checks = []
    native_reads = manifest.get('native_reference_results', [])
    if not isinstance(native_reads, list) or len(native_reads) > 64:
        raise ValueError('64 résultats CoreBluetooth ciblés au maximum')
    marker_hash = hashlib.sha256(str(marker).encode('ascii')).hexdigest()
    for read in native_reads:
        if (not isinstance(read, dict) or read.get('source') != 'CoreBluetooth' or read.get('mode') != 'REAL'
                or read.get('scope') != 'DEDICATED_LAB_SERVICE_AND_PERIPHERAL'
                or read.get('lab_service_sha256') != marker_hash or read.get('stopped') is not False):
            raise ValueError('Résultat CoreBluetooth ciblé sur la même balise requis')
        start, end = instant(read['started_utc']), instant(read['ended_utc'])
        phase = next((state for begin, finish, state in phases if begin <= start < end <= finish), None)
        last_seen = instant(read['last_seen_utc']) if read.get('last_seen_utc') else None
        saw_beacon = read['status'] == 'OBSERVED' and last_seen is not None and start <= last_seen <= end
        native_checks.append({'source': 'CoreBluetooth', 'phase': phase, 'status': read['status'],
                              'host_interval_utc': [start.isoformat(), end.isoformat()],
                              'observed_in_interval': saw_beacon, 'last_seen_utc': read.get('last_seen_utc')})
    windows = []
    strata = defaultdict(list)
    seen_hashes = set()
    status = ble_decoder.doctor()
    for relative in paths:
        try:
            row = analyze_window(root, relative, phases, str(marker))
            if row['iq_sha256'] in seen_hashes:
                raise ValueError('Empreinte I/Q déjà utilisée dans cet essai')
            seen_hashes.add(row['iq_sha256'])
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
            windows.append({'capture_path': relative, 'status': 'UNUSABLE_WINDOW', 'error': str(error)})
            continue
        windows.append(row)
        if row['status'] == 'EVALUATED':
            s = row['settings']
            key = tuple(s[name] for name in ('frequency_hz', 'sample_rate_sps', 'rf_bandwidth_hz', 'gain_db'))
            strata[key].append(row)
    metrics = []
    for key, rows in strata.items():
        on = [row for row in rows if row['phase'] == 'ON']
        off = [row for row in rows if row['phase'] == 'OFF']
        comparable = bool(on and off)
        tp = sum(row['lab_marker_crc_valid_advertisements'] > 0 for row in on)
        fp = sum(row['lab_marker_crc_valid_advertisements'] > 0 for row in off)
        metrics.append({'readback': dict(zip(('frequency_hz', 'sample_rate_sps', 'rf_bandwidth_hz', 'gain_db'), key)),
                        'on_windows': len(on), 'off_windows': len(off),
                        'on_nominal_rf_seconds': sum(row['nominal_rf_seconds'] for row in on),
                        'off_nominal_rf_seconds': sum(row['nominal_rf_seconds'] for row in off),
                        'comparable': comparable,
                        'window_confusion': {'tp': tp, 'tn': len(off) - fp, 'fp': fp, 'fn': len(on) - tp}
                        if comparable else None})
    return {'mode': 'REPLAY', 'iq_origin': 'REAL', 'evaluated_utc': datetime.now(timezone.utc).isoformat(),
            'status': 'WINDOW_COMPARISON_AVAILABLE' if any(row['comparable'] for row in metrics) else 'INDETERMINATE',
            'truth': 'OPERATOR_DECLARED_BEACON_ON_OFF_WINDOWS',
            'decoder': {key: status.get(key) for key in ('status', 'source_commit', 'binary_sha256', 'required_sample_rate_sps')},
            'windows': windows, 'readback_groups': metrics, 'native_reference': native_checks,
            'expected_air_packets': None,
            'packet_recall': None, 'air_detection_latency_s': None, 'protocol_if_incompatible': 'UNKNOWN',
            'limitations': ['ON/OFF décrit l’activation déclarée de la balise. Les horaires d’émission restent inconnus.',
                            'FN compte les fenêtres ON sans marqueur décodé. Il reste impossible de compter les paquets manqués.',
                            'Le marqueur UUID réduit l’ambiguïté dans le laboratoire contrôlé. Il ne prouve pas une identité physique.',
                            'CoreBluetooth est une observation indépendante de découverte. Il ne mesure pas les horaires d’émission.',
                            'Le décodage couvre le BLE legacy advertising uniquement. BLE connecté et Bluetooth Classic restent inconnus.']}


def check_compatibility(manifest, root=ROOT):
    captures = manifest['captures']
    if not 1 <= len(captures) <= 512:
        raise ValueError('1 à 512 captures attendues dans le manifeste')
    windows = [analyze_window(root.resolve(), entry['capture_path'], [], None) for entry in captures]
    if any(row['iq_sha256'] != entry['sha256'] for row, entry in zip(windows, captures)):
        raise ValueError('Empreinte annoncée par le manifeste différente des I/Q')
    if len({row['iq_sha256'] for row in windows}) != len(windows):
        raise ValueError('Empreintes I/Q uniques requises')
    status = ble_decoder.doctor()
    groups = Counter('ELIGIBLE_ON_READBACK' if row['status'] == 'OUTSIDE_DECLARED_LAB_PHASE' else row['status']
                     for row in windows)
    return {'mode': 'REPLAY', 'acquisition_origin': 'REAL', 'radio_opened': False,
            'evaluated_utc': datetime.now(timezone.utc).isoformat(), 'verified_archive_windows': len(windows),
            'nominal_sampled_seconds': sum(row['nominal_rf_seconds'] for row in windows),
            'groups': dict(groups),
            'readback_rates_sps': sorted({row['settings']['sample_rate_sps'] for row in windows}),
            'required_rate_sps': RATE, 'eligible_for_packet_decode': groups['ELIGIBLE_ON_READBACK'],
            'crc_valid_packets': None,
            'authorized_lab_ground_truth': None, 'confusion_matrix': None,
            'decoder_revision': status['source_commit'], 'decoder_binary_sha256': status['binary_sha256']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--compatibility-only', action='store_true',
                        help='Vérifier les captures d’un manifeste existant, sans exécuter Blue Dragon')
    args = parser.parse_args()
    with args.manifest.open() as stream:
        manifest = json.loads(stream.read(512 * 1024))
    result = check_compatibility(manifest) if args.compatibility_only else evaluate(manifest)
    result['manifest'] = str(args.manifest)
    with args.output.open('x') as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
    print(result.get('status', 'COMPATIBILITY_CHECKED'), args.output)


if __name__ == '__main__':
    main()
