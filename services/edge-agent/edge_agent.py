#!/usr/bin/env python3
"""Bounded local supervision agent for the DORaM API; never transmits RF."""
from __future__ import annotations

import argparse
import ipaddress
import json
import signal
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

STOP = threading.Event()
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def validate_endpoint(endpoint: str) -> str:
    parsed = urlparse(endpoint)
    if parsed.scheme != 'http' or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Use a local http endpoint without credentials, query or fragment')
    try:
        if not ipaddress.ip_address(parsed.hostname or '').is_loopback:
            raise ValueError('The edge supervisor only connects to loopback')
    except ValueError as error:
        raise ValueError('Use a numeric loopback address, e.g. http://127.0.0.1:8765') from error
    return endpoint.rstrip('/')


def probe(endpoint: str, token: str | None = None, timeout_s: float = 3) -> dict:
    endpoint = validate_endpoint(endpoint)
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    health = {'created_utc': datetime.now(timezone.utc).isoformat(),
              'agent': 'DORaM edge supervisor', 'mode': 'UNKNOWN',
              'rf_transmission_enabled': False, 'endpoint': endpoint}
    started = time.monotonic()
    try:
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(Request(endpoint + '/api/status', headers=headers), timeout=timeout_s) as response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError('API response exceeds configured bound')
        status = json.loads(payload)
        if not isinstance(status, dict):
            raise ValueError('API status must be an object')
        health.update({'healthy': True, 'active_job': status.get('active_job'),
                       'recorded_runs': len(status.get('runs', [])),
                       'hardware_validation': 'UNKNOWN — no RF test performed by this agent'})
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
        health.update({'healthy': False, 'error': str(error)})
    health['latency_ms'] = round((time.monotonic() - started) * 1000, 3)
    return health


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--endpoint', default='http://127.0.0.1:8765')
    parser.add_argument('--interval', type=float, default=10)
    parser.add_argument('--health-file', type=Path)
    parser.add_argument('--token-file', type=Path, help='Optional local API token file; never logged')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args(argv)
    if not 1 <= args.interval <= 3600:
        parser.error('--interval must be between 1 and 3600 seconds')
    try:
        validate_endpoint(args.endpoint)
        token = args.token_file.read_text().strip() if args.token_file else None
    except (ValueError, OSError) as error:
        parser.error(str(error))
    STOP.clear()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: STOP.set())
    last = None
    while not STOP.is_set():
        health = probe(args.endpoint, token)
        if args.health_file:
            args.health_file.parent.mkdir(parents=True, exist_ok=True)
            temporary = args.health_file.with_name(args.health_file.name + '.tmp')
            temporary.write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(args.health_file)
        if args.once or health['healthy'] != last:
            print(json.dumps(health, ensure_ascii=False), flush=True)
        last = health['healthy']
        if args.once:
            return 0 if health['healthy'] else 1
        STOP.wait(args.interval)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
