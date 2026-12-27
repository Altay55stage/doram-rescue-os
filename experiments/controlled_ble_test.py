"""Bounded OFF/ON/OFF/ON test of this Mac's BLE beacon and the live Pluto API.

Run with the project's NumPy Python and --run-controlled-source. The SDR stays RX.
CoreBluetooth acknowledgement is not proof of over-the-air reception. Results are
exploratory band energy, never device identity, distance, or human probability.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import selectors
import statistics
import subprocess
import time
import urllib.request

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def utc():
    return datetime.now(timezone.utc).isoformat()


def state():
    with urllib.request.urlopen('http://127.0.0.1:8765/api/pluto', timeout=10) as response:
        return json.load(response)


def band_metrics(capture):
    settings = capture['settings']
    if settings['gain_mode'] != 'manual' or capture['quality']['clipping_detected']:
        raise ValueError('Fixed manual gain and unclipped IQ required')
    rate = settings['sample_rate_sps']
    center = settings['frequency_hz']
    if abs(2402000000 - center) + 1000000 > .45 * settings['rf_bandwidth_hz']:
        raise ValueError('2402 MHz test band outside usable receiver window')
    path = (ROOT / capture['iq_path']).resolve()
    if not path.is_relative_to((ROOT / 'data/pluto').resolve()):
        raise ValueError('IQ outside capture directory')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != capture['iq_sha256']:
        raise ValueError('IQ digest mismatch')
    values = np.load(io.BytesIO(raw), allow_pickle=False)
    if values.ndim != 1 or not np.isfinite(values).all():
        raise ValueError('Invalid IQ')
    values = values[32768:]
    size = 2048
    frames = values[:values.size // size * size].reshape(-1, size)
    window = np.hanning(size)
    spectrum = np.abs(np.fft.fft(frames * window, axis=1)) ** 2
    frequencies = center + np.fft.fftfreq(size, 1 / rate)
    selected = np.abs(frequencies - 2402000000) <= 1000000
    powers = spectrum[:, selected].sum(axis=1) / (size * (window ** 2).sum())
    db = 10 * np.log10(np.maximum(powers, 1e-30))
    return {'frame_count': len(db), 'band_center_hz': 2402000000,
            'bandwidth_hz': 2000000, 'unit': 'UNCALIBRATED_RELATIVE_DB',
            'median_db': float(np.median(db)), 'p95_db': float(np.quantile(db, .95)),
            'max_db': float(db.max()), 'frame_power_relative_db': db.tolist()}


def event(process, selector, expected, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('Test beacon exited')
        if selector.select(min(1, max(0, deadline - time.monotonic()))):
            item = json.loads(process.stdout.readline())
            print('BEACON', json.dumps(item), flush=True)
            if item.get('event') == expected:
                if expected == 'on' and item.get('advertising') is not True:
                    raise RuntimeError('Advertising was not acknowledged')
                if expected == 'off' and item.get('advertising') is not False:
                    raise RuntimeError('Advertising did not stop')
                return item
            if item.get('event') in ('error', 'unavailable'):
                raise RuntimeError(str(item))
    raise TimeoutError('No beacon acknowledgement: ' + expected)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-controlled-source', action='store_true', required=True)
    parser.parse_args()
    initial = state()
    if initial.get('running') is not True or initial.get('stale'):
        raise RuntimeError('Fresh running Pluto receiver required')
    settings = initial['latest']['settings']
    binary = ROOT / 'experiments/.build/DORaMTestBeacon.app/Contents/MacOS/DORaMTestBeacon'
    report = {'created_utc': utc(), 'experiment': 'Mac BLE beacon OFF/ON/OFF/ON',
              'settings': settings, 'source_identified_by_sdr': False,
              'distance_m': None, 'phases': [], 'status': 'RUNNING',
              'limits': ['Intermittent short captures can miss advertising bursts',
                         'Other emitters uncontrolled; band energy is not a decoded beacon identity',
                         'macOS acknowledges advertising on a best-effort basis',
                         'Antenna pose is not measured; no localization test performed',
                         'Receiver retains only recent IQ; per-frame band powers retained here']}
    destination = ROOT / 'data/experiments' / ('controlled_ble_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.json')
    process = subprocess.Popen([str(binary), '--run-controlled-source'], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    seen = {initial['latest']['capture_id']}
    try:
        event(process, selector, 'ready')
        for label in ('off', 'on', 'off', 'on'):
            process.stdin.write(label + '\n')
            process.stdin.flush()
            ack = event(process, selector, label)
            time.sleep(2)
            started = utc()
            phase = {'state': label, 'started_utc': started, 'ack': ack, 'captures': []}
            report['phases'].append(phase)
            print('PHASE', len(report['phases']), label, flush=True)
            deadline = time.monotonic() + 55
            while len(phase['captures']) < 3 and time.monotonic() < deadline:
                current = state()
                if current.get('last_error') or not current.get('running'):
                    raise RuntimeError('Receiver error or stopped')
                capture = current.get('latest') or {}
                identity = capture.get('capture_id')
                if (identity and identity not in seen and not current.get('stale')
                        and datetime.fromisoformat(capture['captured_utc']) >= datetime.fromisoformat(started)):
                    seen.add(identity)
                    if capture['settings'] != settings:
                        raise RuntimeError('Receiver settings changed during experiment')
                    metrics = band_metrics(capture)
                    phase['captures'].append({'capture_id': identity, 'captured_utc': capture['captured_utc'],
                                              'iq_sha256': capture['iq_sha256'], 'metrics': metrics})
                    print('CAPTURE', json.dumps({'phase': len(report['phases']), 'state': label,
                          'n': len(phase['captures']), **{k: metrics[k] for k in ('median_db', 'p95_db', 'max_db')}}), flush=True)
                    destination.write_text(json.dumps(report, indent=2))
                if len(phase['captures']) < 3:
                    time.sleep(1)
            if len(phase['captures']) != 3:
                raise TimeoutError('Incomplete phase: ' + label)
            phase['summary'] = {key: statistics.median(c['metrics'][key] for c in phase['captures'])
                                for key in ('median_db', 'p95_db', 'max_db')}
        report['status'] = 'COMPLETED_OBSERVATION'
        report['on_minus_preceding_off_db'] = [
            {key: report['phases'][index]['summary'][key] - report['phases'][index - 1]['summary'][key]
             for key in ('median_db', 'p95_db', 'max_db')} for index in (1, 3)]
    except Exception as error:
        report['status'] = 'ERROR'
        report['error'] = str(error)
    finally:
        try:
            process.communicate('quit\n', timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
        selector.close()
        report['ended_utc'] = utc()
        destination.write_text(json.dumps(report, indent=2))
        print('RESULT', json.dumps({k: v for k, v in report.items() if k != 'phases'}), flush=True)
        print('REPORT', destination, flush=True)
    return 0 if report['status'] == 'COMPLETED_OBSERVATION' else 1


if __name__ == '__main__':
    raise SystemExit(run())
