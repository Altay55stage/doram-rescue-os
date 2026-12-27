"""Summarize physical B200mini trials and execute TorchSig on exact 10 MS/s tiles."""

import argparse
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
from pathlib import Path
from statistics import median
import re
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/sdr-engine'), str(ROOT / 'services/signal-processing')]
from live_rf_analysis import analyze_b200_window
from pretrained_rf import PretrainedRF, SAMPLES


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def read(path):
    return json.loads(path.read_text())


def write(path, result):
    with path.open('x') as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write('\n')


def relative(path):
    return str(path.resolve().relative_to(ROOT))


def ble(evidence):
    rows = []
    for path in sorted(evidence.glob('ble-*/decoder-results.json')):
        report = read(path)
        for group in report['readback_groups']:
            center = group['readback']['frequency_hz']
            windows = [window for window in report['windows'] if window['settings']['frequency_hz'] == center]
            rows.append({'receipt': relative(path), 'channel_mhz': round(center / 1e6),
                         'marker_crc_packets': sum(w['lab_marker_crc_valid_advertisements'] for w in windows),
                         'median_decoder_s': median(w['decoder_elapsed_s'] for w in windows),
                         **group['window_confusion']})
    return rows


def wifi(evidence):
    rows = []
    for branch in ('grc', 'grc-10', 'grc-repeat'):
        for capture in sorted((evidence / branch).glob('run-*/receipt.json')):
            row = read(capture)
            settings = row['settings_readback']
            path = capture.parent / row['iq_file']
            if digest(path) != row['iq_sha256'] or path.stat().st_size != row['iq_bytes']:
                raise ValueError(f'Raw IQ integrity check failed for {path}')
            log_path = capture.parent.with_suffix('.log')
            log = log_path.read_text() if log_path.is_file() else ''
            overflow = bool(re.search(r'^O+|\d+ overflows? occurred|ERROR_CODE_OVERFLOW', log, flags=re.MULTILINE))
            quality = ('UHD_OVERFLOW_REPORTED' if overflow else
                       'NO_OVERFLOW_IN_LOG_TIMESTAMPS_UNVERIFIED' if log else 'MISSING_UHD_LOG')
            levels = row['frame_power_relative_to_unit_db']
            stats = {f'p{q}_relative_db': float(np.percentile(levels, q)) for q in (20, 50, 95, 99)}
            rows.append({'phase': row['phase'], 'receipt': relative(capture), 'captured_utc': row['started_utc'],
                         'raw': relative(path), 'iq_sha256': row['iq_sha256'], 'sample_count': row['complex_samples'],
                         'nominal_duration_s': row['nominal_sampled_duration_s'],
                         'rx_quality': quality, 'uhd_log': relative(log_path) if log else None,
                         'full_scale_fraction': row['fraction_near_full_scale_component'],
                         'bin_spacing_hz': settings['sample_rate_sps'] / 2048,
                         'occupied_bandwidth_hz': None, 'settings': settings, **stats})
    return rows


def compare(destination, wi):
    engine = PretrainedRF(ROOT)
    output = destination / 'ai'
    output.mkdir()
    rows = []
    for capture in wi:
        settings = capture['settings']
        rate = settings['sample_rate_sps']
        if (rate != 10_000_000 or capture['full_scale_fraction'] > .001
                or capture['rx_quality'] != 'NO_OVERFLOW_IN_LOG_TIMESTAMPS_UNVERIFIED'):
            continue
        settings = {**settings, 'antenna_port': settings['port'], 'rf_bandwidth_hz': settings['analog_filter_hz']}
        source = np.memmap(ROOT / capture['raw'], dtype='<c8', mode='r')
        for fraction in (.25, .75):
            offset = int(len(source) * fraction)
            values = np.asarray(source[offset:offset+SAMPLES])
            if len(values) != SAMPLES:
                raise ValueError('Full physical 10 MS/s input tile required')
            tile = output / f'tile-{len(rows):02d}.complex64'
            raw = values.tobytes()
            tile.write_bytes(raw)
            checksum = sha256(raw).hexdigest()
            started = time.monotonic()
            dsp = analyze_b200_window(values, settings, captured_utc=capture['captured_utc'],
                                      iq_sha256=checksum, mode='REPLAY')
            dsp_wall = time.monotonic() - started
            started = time.monotonic()
            model = engine.analyze(tile, 'REAL', settings['frequency_hz'], rate)
            model_wall = time.monotonic() - started
            rows.append({'phase': capture['phase'], 'capture': capture['receipt'], 'source_sha256': capture['iq_sha256'],
                         'first_sample_index': offset, 'samples': SAMPLES, 'tile': relative(tile),
                         'tile_sha256': checksum, 'dsp_wall_s': dsp_wall, 'model_wall_s': model_wall,
                         'dsp': dsp, 'model': model})
    return {'mode': 'REPLAY', 'iq_origin': 'REAL', 'scope': 'ARCHIVED_REAL_10_MSPS_TILES',
            'field_validated': False, 'model_status': engine.status(),
            'precision': None, 'recall': None, 'false_positive_count': None,
            'limit': 'ICMP phase is not per-packet RF truth. Local background traffic was uncontrolled.',
            'tiles': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', type=Path)
    parser.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    evidence = args.evidence.resolve()
    destination = args.destination.resolve()
    destination.mkdir()
    wi, bluetooth = wifi(evidence), ble(evidence)
    write(destination / 'wifi-summary.json', {'mode': 'REPLAY', 'iq_origin': 'REAL', 'trials': wi})
    write(destination / 'ble-summary.json', {'mode': 'REPLAY', 'iq_origin': 'REAL', 'groups': bluetooth})
    rf = compare(destination, wi)
    write(destination / 'ai-comparison.json', rf)
    tiles = rf['tiles']
    ai = None
    if tiles:
        ai = {'model': 'TorchSig YOLO11n', 'tiles': len(tiles),
              'sample_rate_sps': 10_000_000, 'median_wall_s': median(tile['model_wall_s'] for tile in tiles),
              'field_validated': False, 'receipt': relative(destination / 'ai-comparison.json')}
    summary = {'mode': 'REPLAY', 'iq_origin': 'REAL', 'created_utc': datetime.now(timezone.utc).isoformat(),
               'ble': {'packets': sum(r['marker_crc_packets'] for r in bluetooth),
                       'windows': sum(sum(r[k] for k in ('tp','tn','fp','fn')) for r in bluetooth),
                       'channels_mhz': sorted({r['channel_mhz'] for r in bluetooth if r['marker_crc_packets']}),
                       'receipt': relative(destination / 'ble-summary.json')},
               'ai': ai,
               'wifi': {'trials': len(wi), 'max_rate_sps': max((r['settings']['sample_rate_sps'] for r in wi), default=0),
                        'receipt': relative(destination / 'wifi-summary.json')}}
    write(destination / 'reference-summary.json', summary)
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
