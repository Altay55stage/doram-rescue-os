"""Sequential bounded GNU Radio/pyadi reception, preserving all RF settings.

Stops the managed observer, verifies it stopped, then holds the shared process
lock. Never resumes it automatically. No acquisition retry or RF setter exists.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REFERENCE_CAPTURE = ROOT/'data/validation/pluto_reconnected_20261209/persistent-stream/stream-validation.json'


def reference_evidence(reference_capture, reference_profile=None):
    """Keep expected settings separate from live readbacks; never apply them."""
    from pluto_pyadi_probe import compare_readbacks
    if reference_profile is not None:
        # Explicit injection is useful for software tests and operator-selected
        # profiles, but is not labelled as a verified physical reference.
        expected = dict(reference_profile)
        compare_readbacks(expected, expected)
        return {'source': 'EXPLICIT_PROFILE_NOT_PHYSICAL_PROOF', 'expected': expected}
    path = Path(reference_capture).resolve()
    content = path.read_bytes()
    record = json.loads(content)
    expected = record['device_readback']
    if (record.get('mode') != 'REAL' or record.get('status') != 'COMPLETED'
            or record.get('settings_check', {}).get('stable') is not True
            or record.get('delivery_quality', {}).get('delivered_count_matches') is not True
            or compare_readbacks(expected, record['device_readback_after'])['stable'] is not True):
        raise ValueError('Reference capture is not completed, stable REAL application-level evidence')
    return {'source': 'COMPLETED_REAL_APPLICATION_CAPTURE', 'capture_path': str(path),
            'capture_sha256': hashlib.sha256(content).hexdigest(), 'expected': expected,
            'scope': 'Application delivery/settings endpoints only; RF continuity not established'}


def observer_request(base_url, path, *, stop=False):
    parsed = urlparse(base_url)
    if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost', '::1') or parsed.username or parsed.password or parsed.path not in ('', '/'):
        raise ValueError('Managed observer must use a loopback HTTP address')
    request = urllib.request.Request(base_url.rstrip('/') + path,
                                     data=b'{}' if stop else None,
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=35 if stop else 5) as response:
        return json.load(response)


def run_cross_validation(folder, *, samples=1_048_576, timeout_s=30,
                         base_url='http://127.0.0.1:8765', runner=None,
                         request=None, dependency_probe=None, lock_path=None,
                         reference_capture=DEFAULT_REFERENCE_CAPTURE, reference_profile=None):
    if type(samples) is not int or not 65536 <= samples <= 4_000_000:
        raise ValueError('Expected 65536..4000000 samples')
    if not 5 <= timeout_s <= 60:
        raise ValueError('Timeout must be 5..60 seconds per backend')
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    runner = runner or subprocess.run
    request = request or observer_request
    result = {'mode': 'REAL', 'kind': 'SEQUENTIAL_BACKEND_CROSS_VALIDATION',
              'created_utc': datetime.now(timezone.utc).isoformat(), 'status': 'STARTING',
              'settings_policy': 'PRESERVE_NO_RF_SETTERS', 'steps': [],
              'observer_resumed': False, 'retries': 0,
              'limitations': ['Application counts do not prove RF continuity.',
                              'Sequential captures see different RF events; no known source supplied.',
                              'No Wi-Fi/Bluetooth identification or distance validation.']}
    target = folder/'cross-validation.json'
    def save():
        temporary = folder/'cross-validation.json.tmp'
        temporary.write_text(json.dumps(result, indent=2, allow_nan=False))
        temporary.replace(target)
    save()
    started = time.monotonic()
    try:
        result['reference_profile'] = reference_evidence(reference_capture, reference_profile)
        # Fail closed if server cannot confirm its receiver has stopped.
        result['observer_stop'] = request(base_url, '/api/pluto/stop', stop=True)
        state = request(base_url, '/api/pluto')
        if state.get('running') is not False:
            raise RuntimeError('Managed observer has not stopped; no probe launched')
        lock_path = Path(lock_path or ROOT/'data/pluto/acquisition.lock')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result['exclusive_lock'] = str(lock_path)
            if dependency_probe is None:
                from pluto_pyadi_probe import dependency_evidence
                dependency_probe = dependency_evidence
            result['dependencies'] = dependency_probe()
            uri = None
            first = None
            for backend, script in (('GNU_RADIO', 'pluto_rx_probe.py'), ('PYADI_IIO', 'pluto_pyadi_probe.py')):
                if request(base_url, '/api/pluto').get('running') is not False:
                    raise RuntimeError('Observer restarted; exclusive comparison aborted')
                output = folder/backend.lower()
                # The GNU child wraps the existing probe only to retain the
                # libraries actually loaded in that acquisition process.
                command = [sys.executable, str(ROOT/'experiments/gnuradio'/
                           ('pluto_cross_validation.py' if backend == 'GNU_RADIO' else script)),
                           '--samples', str(samples), '--output', str(output)]
                if backend == 'GNU_RADIO':
                    command.append('--gnu-probe-child')
                if uri:
                    command += ['--uri', uri]
                step = {'backend': backend, 'command': command, 'status': 'RUNNING'}
                result['steps'].append(step)
                save()
                try:
                    completed = runner(command, capture_output=True, text=True, timeout=timeout_s, check=False)
                    (folder/(backend.lower()+'.log')).write_text((completed.stdout or '')+(completed.stderr or ''))
                    step['exit_code'] = completed.returncode
                    if completed.returncode != 0:
                        raise RuntimeError(f'{backend} process failed, exit {completed.returncode}')
                except subprocess.TimeoutExpired as error:
                    def decode(value):
                        return value.decode(errors='replace') if isinstance(value, bytes) else value or ''
                    (folder/(backend.lower()+'.log')).write_text(decode(error.stdout)+decode(error.stderr))
                    step['status'] = 'TIMEOUT'
                    raise RuntimeError(f'{backend} timed out; no further acquisition launched') from None
                capture = json.loads((output/'capture.json').read_text())
                path = output/'iq.npy'
                step.update(status='RECORDED', capture=capture,
                            iq_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                if capture.get('mode') != 'real_rx' or capture.get('settings_preserved') is not True or capture.get('settings_check',{}).get('stable') is not True or capture.get('sample_count') != samples:
                    raise RuntimeError(f'{backend} capture/settings verification failed')
                from pluto_pyadi_probe import compare_readbacks
                step['reference_profile_check'] = compare_readbacks(
                    result['reference_profile']['expected'], capture['device_readback'])
                if step['reference_profile_check']['stable'] is not True:
                    step['validation'] = 'REFERENCE_PROFILE_MISMATCH'
                    raise RuntimeError(f'{backend} live settings differ from reference profile; no further acquisition launched')
                if first is None:
                    first = capture
                    uri = capture.get('uri')
                    if not uri:
                        raise RuntimeError('GNU Radio did not return a device URI')
                else:
                    result['between_backends'] = compare_readbacks(first['device_readback_after'], capture['device_readback'])
                    if result['between_backends']['stable'] is not True:
                        raise RuntimeError('Settings changed between backends')
                save()
            result['observer_after'] = request(base_url, '/api/pluto')
            if result['observer_after'].get('running') is not False:
                raise RuntimeError('Observer restarted during comparison')
            result['status'] = 'COMPLETED_APPLICATION_LEVEL'
    except Exception as error:
        result.update(status='FAILED', error=str(error))
        if result['steps'] and result['steps'][-1]['status'] == 'RUNNING':
            result['steps'][-1]['status'] = 'FAILED'
    finally:
        result['wall_s'] = time.monotonic() - started
        result['ended_utc'] = datetime.now(timezone.utc).isoformat()
        save()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--samples', type=int, default=1_048_576)
    parser.add_argument('--timeout', type=float, default=30)
    parser.add_argument('--observer-url', default='http://127.0.0.1:8765')
    parser.add_argument('--reference-capture', type=Path, default=DEFAULT_REFERENCE_CAPTURE,
                        help='Completed REAL stable capture JSON providing expected RF settings; never applied')
    parser.add_argument('--gnu-probe-child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.gnu_probe_child:
        # Called only by the parent after it owns the shared process lock. This
        # wrapper itself never opens a context or assigns an RF property.
        import runpy
        from pluto_pyadi_probe import dependency_evidence, loaded_images
        args.output.mkdir(parents=True, exist_ok=False)
        receipt = {'scope': 'GNU_RADIO_ACQUISITION_CHILD', 'dependencies': dependency_evidence()}
        try:
            sys.argv = ['pluto_rx_probe.py', '--samples', str(args.samples), '--output', str(args.output)]
            runpy.run_path(str(ROOT/'experiments/gnuradio/pluto_rx_probe.py'), run_name='__main__')
        finally:
            receipt['loaded_images_after_probe'] = loaded_images()
            (args.output/'runtime.json').write_text(json.dumps(receipt, indent=2))
        return 0
    result = run_cross_validation(args.output, samples=args.samples,
                                  timeout_s=args.timeout, base_url=args.observer_url,
                                  reference_capture=args.reference_capture)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result['status'] == 'COMPLETED_APPLICATION_LEVEL' else 2


if __name__ == '__main__':
    raise SystemExit(main())
