#!/usr/bin/env python3
"""Exercise DORaM through authenticated local HTTPS, with optional read-only live evidence."""
import argparse
import csv
import hashlib
import http.client
import json
import shutil
import ssl
import statistics
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from socketserver import BaseRequestHandler, TCPServer
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'apps/api'), str(ROOT / 'services/mobile-access')]
import server as application
from secure_mobile import start_mobile

from b200mini_backend import SERIAL


def utc(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat()


class DroppedConnection(BaseRequestHandler):
    def handle(self):
        # Close the upstream connection before producing any HTTP response.
        return


def run(output):
    rows = []
    with tempfile.TemporaryDirectory(prefix='doram-test-transport-') as name:
        root = Path(name)
        (root / 'data').mkdir()
        shutil.copyfile(ROOT / 'data/antennas.json', root / 'data/antennas.json')
        with patch.multiple(application, ROOT=root, ACTIVE_RECEIVER='b200mini', SEARCH=None,
                            SEARCH_MISSIONS=None, POSITIONING=None, ANTENNA_PROFILES=None,
                            MONITOR_ENABLED=True, OPERATION_RUN={'started_s': time.time() - 3},
                            PROTOCOL_STATE={}, MONITOR=None, AI_LAST_RESULT=None, BLE_LAST_RESULT=None), \
                patch.object(application, 'start_background_services',
                             side_effect=AssertionError('RF forbidden in the transport test')), \
                patch.object(application, 'controlled_b200mini') as controlled, \
                patch.object(application, 'b200mini_observation') as receiver:
            controlled.return_value.snapshot.return_value = {'connected': False, 'status': 'DISCONNECTED'}
            receiver.return_value.snapshot.return_value = {'running': False}
            backend = application.LocalServer(('127.0.0.1', 0), application.Handler)
            worker = threading.Thread(target=backend.serve_forever, daemon=True)
            worker.start()
            access = start_mobile(root, '127.0.0.1', port=0, upstream_port=backend.server_port, _test_loopback=True)
            trust = ssl.create_default_context(cafile=str(access.certificate_path))

            def call(phase, path, *, body=None, headers=None, status=200):
                conn = http.client.HTTPSConnection('127.0.0.1', access.server.server_port, timeout=5, context=trust)
                start = time.monotonic()
                sent_at = time.time()
                try:
                    conn.request('POST' if body is not None else 'GET', path, body=body, headers=headers or {})
                    response = conn.getresponse()
                    payload = response.read()
                    received_at = time.time()
                    length = int(response.getheader('Content-Length'))
                    server_date = parsedate_to_datetime(response.getheader('Date')).timestamp()
                    rows.append({'utc': utc(received_at), 'phase': phase, 'path': path,
                                 'http_status': response.status, 'expected_status': status,
                                 'rtt_ms': round((time.monotonic() - start) * 1000, 3),
                                 'bytes': len(payload), 'length_match': len(payload) == length,
                                 'sha256': hashlib.sha256(payload).hexdigest(),
                                 'http_date_compatible': sent_at - 1 <= server_date <= received_at})
                    if response.status != status or len(payload) != length:
                        raise AssertionError(f'{phase}: {path} returned {response.status}, {len(payload)} bytes')
                    return response, payload
                finally:
                    conn.close()

            def ingest(sequence):
                stamp = time.time() - .02
                digest = hashlib.sha256(f'DORAM_TRANSPORT_FIXTURE_{sequence}'.encode()).hexdigest()
                accepted = application.search_evidence().ingest_coverage({
                    'backend': 'UHD', 'serial': SERIAL, 'status': 'COMPLETE', 'operation': 'CAPTURE',
                    'mode': 'REAL', 'receive_only': True, 'captured_utc': utc(stamp),
                    'ended_utc': utc(stamp + .01), 'iq_sha256': digest, 'sample_count': 1000,
                    'settings': {'frequency_hz': 2.44e9, 'sample_rate_sps': 1e6,
                                 'rf_bandwidth_hz': 0.9e6, 'antenna_port': 'RX2'},
                    'quality': {'clipping_detected': False, 'uhd_metadata_errors': 0},
                })
                if not accepted:
                    raise AssertionError('The fixture did not enter the real evidence buffer')
                return digest

            def check(phase, expected):
                _, raw_operation = call(phase, '/api/operation', headers=authenticated)
                _, raw_map = call(phase, '/api/search-missions', headers=authenticated)
                operation, search_map = json.loads(raw_operation), json.loads(raw_map)
                assert operation['rf']['status'] == 'DISCONNECTED'
                assert operation['receiver'] == search_map['receiver'] or all(
                    operation['receiver'][key] == search_map['receiver'][key] for key in
                    ('provenance', 'latitude_deg', 'longitude_deg', 'timestamp_s', 'status'))
                assert operation['receiver']['provenance'] == 'OPERATOR_DECLARED'
                assert operation['receiver']['status'] == 'CURRENT'
                for windows in (operation['windows'], search_map['rf_coverage']['windows']):
                    assert [window['iq_sha256'] for window in windows] == expected
                    assert all(window['receiver']['provenance'] == 'OPERATOR_DECLARED' for window in windows)
                assert operation['human_presence'] == 'UNKNOWN' and search_map['rf_coverage']['human_presence'] == 'UNKNOWN'

            try:
                call('unauthenticated', '/api/operation', status=401)
                response, _ = call('pair', '/mobile/pair',
                                   body=urlencode({'code': access.pairing_code}), status=303,
                                   headers={'Origin': access.url, 'Content-Type': 'application/x-www-form-urlencoded'})
                authenticated = {'Cookie': response.getheader('Set-Cookie').split(';', 1)[0]}

                # A non-private bench reference, posted to the real receiver API.
                call('position', '/api/search/receiver', headers={
                    **authenticated, 'Origin': access.url, 'Content-Type': 'application/json',
                }, body=json.dumps({'mode': 'REAL', 'provenance': 'OPERATOR_DECLARED',
                                    'latitude_deg': 0, 'longitude_deg': 0, 'accuracy_m': 5,
                                    'timestamp_s': time.time(), 'fixed_station': True}))
                time.sleep(.025)
                expected = [ingest(0)]
                for _ in range(10):
                    check('nominal', expected)

                with TCPServer(('127.0.0.1', 0), DroppedConnection) as offline:
                    dropper = threading.Thread(target=offline.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
                    dropper.start()
                    try:
                        access.server.upstream_port = offline.server_address[1]
                        interrupted_at = time.monotonic()
                        call('interrupted', '/api/operation', headers=authenticated, status=502)
                        expected += [ingest(1), ingest(2)]
                        call('interrupted', '/api/search-missions', headers=authenticated, status=502)
                        access.server.upstream_port = backend.server_port
                        resume_started = time.monotonic()
                        check('resume', expected)
                        resume_ms = round((time.monotonic() - resume_started) * 1000, 3)
                    finally:
                        offline.shutdown()
                        dropper.join(timeout=3)
                disruption_ms = round((resume_started - interrupted_at) * 1000, 3)
                for _ in range(10):
                    check('recovered', expected)
                application.start_background_services.assert_not_called()
            finally:
                access.stop()
                backend.shutdown()
                backend.server_close()
                worker.join(timeout=3)

    output.mkdir(parents=True, exist_ok=True)
    with (output / 'transport.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    normal = [row for row in rows if row['phase'] in ('nominal', 'resume', 'recovered')]
    per_endpoint = {}
    for path in ('/api/operation', '/api/search-missions'):
        values = sorted(row['rtt_ms'] for row in normal if row['path'] == path)
        per_endpoint[path] = {'n': len(values), 'p50_ms': statistics.median(values),
                              'p95_ms': statistics.quantiles(values, n=20, method='inclusive')[18],
                              'max_ms': values[-1]}
    summary = {
        'utc': utc(time.time()),
        'scope': 'SOFTWARE_CONTROLLED_LOOPBACK_TLS_NO_RF',
        'tls': 'Server identity verified against certificate generated for the test',
        'ports': 'Loopback only, ephemeral ports',
        'fixtures': 'Synthetic observations and declared location in isolated application state',
        'connected_reads_success': sum(row['http_status'] == 200 for row in normal),
        'connected_reads_attempted': len(normal),
        'interruption_responses_502': sum(row['phase'] == 'interrupted' and row['http_status'] == 502 for row in rows),
        'observations_recovered_exactly_once': 2,
        'interruption_ms': disruption_ms,
        'first_successful_pair_after_restore_ms': resume_ms,
        'clock': {'utc_http_date_matches_host_window': all(row['http_date_compatible'] for row in rows),
                  'latency_measurement': 'Monotonic RTT, includes TLS handshake; no one-way or host clock offset claim'},
        'latency_by_endpoint': per_endpoint,
        'limitations': ['No 4G, Wi-Fi air interface, phone, remote GNSS or browser rendering measured',
                        'Bounded in-process evidence only; not a durable outbox or a guaranteed delivery protocol'],
    }
    (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps({key: summary[key] for key in ('connected_reads_success', 'interruption_responses_502',
          'observations_recovered_exactly_once', 'latency_by_endpoint')}, indent=2))


def run_live(output, upstream_port):
    """Read an already running mission without starting RF or exporting positions."""
    with tempfile.TemporaryDirectory(prefix='doram-live-transport-') as name:
        access = start_mobile(Path(name), '127.0.0.1', port=0,
                              upstream_port=upstream_port, _test_loopback=True)
        trust = ssl.create_default_context(cafile=str(access.certificate_path))
        port = access.server.server_port

        def request(path, status, *, body=None, headers=None):
            started = time.monotonic()
            with_no_redirect = http.client.HTTPSConnection('127.0.0.1', port, context=trust, timeout=5)
            try:
                with_no_redirect.request('GET' if body is None else 'POST', path, body=body, headers=headers or {})
                response = with_no_redirect.getresponse()
                payload = response.read()
                assert response.status == status and len(payload) == int(response.getheader('Content-Length'))
                return payload, response.getheader('Set-Cookie'), (time.monotonic() - started) * 1000
            finally:
                with_no_redirect.close()

        rows = []
        try:
            request('/api/operation', 401)
            _, cookie, _ = request('/mobile/pair', 303, body=urlencode({'code': access.pairing_code}),
                                   headers={'Origin': access.url, 'Content-Type': 'application/x-www-form-urlencoded'})
            for _ in range(12):
                payload, _, latency = request('/api/operation', 200, headers={'Cookie': cookie.split(';', 1)[0]})
                operation = json.loads(payload)
                if not operation['active'] or operation['rf']['status'] != 'MONITORING':
                    raise RuntimeError('A live receive-only mission must already be running')
                windows = operation['windows']
                if not windows or any(window['mode'] != 'REAL' for window in windows):
                    raise RuntimeError('The gateway did not deliver live evidence')
                rows.append({'utc': utc(time.time()), 'rtt_ms': latency, 'payload_bytes': len(payload),
                             'real_windows': len(windows), 'positioned_windows': sum(bool(w['receiver']) for w in windows),
                             'receiver_status': operation['positioning']['status'],
                             'radio_status': operation['rf']['status'], 'wifi_status': operation['wifi']['status']})
                time.sleep(.5)
        finally:
            access.stop()
    values = [row['rtt_ms'] for row in rows]
    report = {'scope': 'LIVE_RF_EVIDENCE_THROUGH_AUTHENTICATED_LOOPBACK_HTTPS',
              'successful_reads': len(rows), 'median_rtt_ms': statistics.median(values),
              'p95_rtt_ms': statistics.quantiles(values, n=20, method='inclusive')[18],
              'observations': rows, 'location_values_exported': False,
              'limits': 'One machine, TLS verified, no external client or transport rating'}
    output.mkdir(parents=True, exist_ok=True)
    (output / 'live-loopback.json').write_text(json.dumps(report, indent=2) + '\n')
    print(f"{len(rows)} live authenticated reads, median {report['median_rtt_ms']:.2f} ms")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'data/validation/v12-remote')
    parser.add_argument('--live-upstream-port', type=int)
    args = parser.parse_args()
    if args.live_upstream_port:
        run_live(args.output, args.live_upstream_port)
    else:
        run(args.output)
