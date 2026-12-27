"""Collect read-only local monitor evidence; RF energy is not device attribution."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SESSION_BYTES = 64 * 1024 * 1024
QUALITY_COUNTS = ('overflow_events', 'timeouts', 'out_of_sequence_events',
                  'estimated_missing_samples')


def utc(timestamp=None):
    return datetime.fromtimestamp(timestamp if timestamp is not None else time.time(),
                                  timezone.utc).isoformat()


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def reject_json_constant(value):
    raise ValueError(f'Non-finite JSON number: {value}')


def summarize(samples, started_s, ended_s):
    """Deduplicate windows, and never combine ephemeral BLE identities across scans."""
    windows, historical, rejected = {}, set(), 0
    statuses, errors, protocol_scans = [], [], []
    for item in samples:
        if item.get('error'):
            errors.append({'collected_utc': item.get('collected_utc'), 'error': item['error']})
            continue
        payload = item.get('snapshot')
        if not isinstance(payload, dict):
            continue
        monitor = payload.get('monitor')
        if isinstance(monitor, dict):
            statuses.append(str(monitor.get('status', 'UNKNOWN')))
            channels = monitor.get('channels', [])
            for channel in channels if isinstance(channels, list) else []:
                if not isinstance(channel, dict):
                    rejected += 1
                    continue
                source = timestamp(channel.get('source_created_utc'))
                frequency = channel.get('frequency_hz')
                if (channel.get('mode') != 'REAL'
                        or channel.get('status') != 'MEASURED_RF_ENERGY'
                        or source is None or not number(frequency) or frequency <= 0
                        or not number(channel.get('samples')) or channel['samples'] <= 0):
                    rejected += 1
                    continue
                key = (source, frequency)
                if source < started_s:
                    historical.add(key)
                    continue
                observed_s = timestamp(item.get('collected_utc'))
                if source > ended_s or observed_s is None or source > observed_s:
                    rejected += 1
                    continue
                windows.setdefault(key, channel)
        protocol = payload.get('protocols')
        if isinstance(protocol, dict):
            created = protocol.get('created_utc')
            scan_s = timestamp(created)
            counts = protocol.get('counts')
            if (scan_s is not None and started_s <= scan_s <= ended_s
                    and isinstance(counts, dict)
                    and not any(scan['created_utc'] == created for scan in protocol_scans)):
                # Per-scan counts only: helpers deliberately rotate pseudonyms.
                protocol_scans.append({'created_utc': created, 'status': protocol.get('status'),
                    'ble_advertiser_observations': counts.get('ble_advertisers'),
                    'wifi_access_point_records': counts.get('wifi_access_point_records')})
    channels = []
    for frequency in sorted({key[1] for key in windows}):
        rows = [row for key, row in windows.items() if key[1] == frequency]
        powers = [row['power_dbfs_rms'] for row in rows if number(row.get('power_dbfs_rms'))]
        quality = {}
        for key in QUALITY_COUNTS:
            values = [row['quality'].get(key) if isinstance(row.get('quality'), dict) else None
                      for row in rows]
            known = [v for v in values if number(v) and v >= 0]
            quality[key] = {'known_sum': sum(known) if known else None,
                            'windows_reporting': len(known), 'windows_total': len(rows)}
        channels.append({'frequency_hz': frequency, 'label': rows[-1].get('label'),
            'observed_unique_windows': len(rows),
            'first_source_utc': min(row['source_created_utc'] for row in rows),
            'last_source_utc': max(row['source_created_utc'] for row in rows),
            'power_dbfs_rms_range': [min(powers), max(powers)] if powers else None,
            'antenna_ports': sorted({str(row.get('antenna_port', 'UNKNOWN')) for row in rows}),
            'lo_locked_windows': sum(row.get('lo_locked') is True for row in rows),
            'quality': quality})
    return {'status': 'FRESH_REAL_RECEPTION_OBSERVED' if windows else 'NO_FRESH_REAL_RECEPTION_OBSERVED',
        'started_utc': utc(started_s), 'ended_utc': utc(ended_s),
        'observed_unique_windows': len(windows),
        'historical_windows_excluded': len(historical),
        'invalid_or_future_channel_records_rejected': rejected,
        'monitor_statuses_seen': sorted(set(statuses)), 'request_errors': errors,
        'channels': channels, 'native_protocol_scans': protocol_scans,
        'device_identification': 'NOT_ESTABLISHED', 'distance_m': None,
        'human_probability': None,
        'limits': ['GET-only validation; no SDR transmission or native discovery command is initiated.',
            'Monitor snapshots sample sequential narrowband reception; not all receiving windows are archived here.',
            'RF energy and detection candidates do not identify a phone or confirm a human.',
            'Counts refer to observed windows or per-scan protocol observations, never physical device totals.',
            'Quality sums cover only the deduplicated windows observed; missing quality stays unknown.',
            'Wall-clock timestamps assume the monitor and validator host clock remains synchronized.']}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Monitor redirects are not allowed')


def collect(port=8765, seconds=30, interval=2, timeout=5):
    if not (type(port) is int and 1 <= port <= 65535):
        raise ValueError('Port must be between 1 and 65535')
    if not all(number(v) for v in (seconds, interval, timeout)):
        raise ValueError('Durations must be finite')
    if not (1 <= seconds <= 600 and .25 <= interval <= 60 and .1 <= timeout <= 30):
        raise ValueError('Expected seconds 1..600, interval .25..60 and timeout .1..30')
    endpoint = f'http://127.0.0.1:{port}/api/monitor'
    opener = build_opener(ProxyHandler({}), NoRedirect())
    started, monotonic_start = time.time(), time.monotonic()
    samples, total_bytes = [], 0
    while time.monotonic() - monotonic_start < seconds:
        item = {}
        try:
            with opener.open(Request(endpoint, headers={'Accept': 'application/json'}),
                             timeout=timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError('Monitor response exceeded 4 MiB')
            total_bytes += len(raw)
            if total_bytes > MAX_SESSION_BYTES:
                raise ValueError('Session snapshot budget exceeded 64 MiB')
            snapshot = json.loads(raw, parse_constant=reject_json_constant)
            if not isinstance(snapshot, dict):
                raise ValueError('Monitor response must be an object')
            item['snapshot'] = snapshot
        except (OSError, ValueError) as error:
            item['error'] = f'{type(error).__name__}: {error}'[:1000]
        item['collected_utc'] = utc()
        samples.append(item)
        if total_bytes > MAX_SESSION_BYTES:
            break
        remaining = seconds - (time.monotonic() - monotonic_start)
        if remaining > 0:
            time.sleep(min(interval, remaining))
    ended = time.time()
    return {'schema_version': 1, 'mode': 'REAL', 'source': endpoint,
        'operation': 'READ_ONLY_EXISTING_MONITOR',
        'requested_duration_s': seconds, 'poll_interval_s': interval,
        'summary': summarize(samples, started, ended), 'raw_snapshots': samples}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--seconds', type=float, default=30)
    parser.add_argument('--interval', type=float, default=2)
    parser.add_argument('--timeout', type=float, default=5)
    args = parser.parse_args(argv)
    try:
        report = collect(args.port, args.seconds, args.interval, args.timeout)
    except ValueError as error:
        parser.error(str(error))
    directory = ROOT / 'data/validation'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '_REAL_live_session.json')
    # Exclusive creation protects any prior evidence from accidental overwrite.
    with path.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    print(json.dumps({'report_path': str(path), **report['summary']}, ensure_ascii=False, indent=2))
    return 0 if report['summary']['observed_unique_windows'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
