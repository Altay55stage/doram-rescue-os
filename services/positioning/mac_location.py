"""Bounded native macOS system location; no IP geolocation or invented fallback.

CoreLocation may request ordinary OS permission and may use system-managed
network services. DORaM itself sends no SSID/BSSID or public-IP lookup request.
"""
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import threading
import time

HERE = Path(__file__).resolve().parent
_BUILD_LOCK = threading.Lock()
MAX_RESULT_BYTES = 65536
SOURCE = 'MACOS_CORELOCATION'


def result(status, reason=None):
    value = {'mode': 'REAL', 'source': SOURCE, 'status': status}
    if reason:
        value['reason'] = reason
    return value


def build_helper():
    if platform.system() != 'Darwin':
        return result('UNAVAILABLE', 'CoreLocation requires macOS')
    compiler = shutil.which('swiftc')
    if not compiler:
        return result('UNAVAILABLE', 'Existing Apple Swift compiler unavailable')
    source, plist = HERE/'MacLocation.swift', HERE/'Info.plist'
    directory = HERE/'.build-location'
    executable = directory/'DORaMLocation.app/Contents/MacOS/DORaMLocation'
    stamp = directory/'build.json'
    with _BUILD_LOCK:
        try:
            signature = hashlib.sha256(source.read_bytes()+plist.read_bytes()+platform.machine().encode()).hexdigest()
            prior = json.loads(stamp.read_text()) if stamp.is_file() else {}
            if prior.get('source_sha256') == signature and executable.is_file():
                return {**prior, 'status': 'READY', 'executable': str(executable)}
            executable.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(plist, executable.parent.parent/'Info.plist')
            cache = directory/'ModuleCache'
            cache.mkdir(exist_ok=True)
            command = [compiler, str(source), '-O', '-module-cache-path', str(cache),
                       '-framework', 'Foundation', '-framework', 'CoreLocation', '-framework', 'AppKit',
                       '-Xlinker', '-sectcreate', '-Xlinker', '__TEXT', '-Xlinker', '__info_plist',
                       '-Xlinker', str(plist), '-o', str(executable)]
            built = subprocess.run(command, capture_output=True, text=True, timeout=120)
            if built.returncode:
                return result('UNAVAILABLE', 'Native helper compilation failed') | {'compiler_diagnostic': built.stderr[-4000:]}
            value = {'status': 'READY', 'source_sha256': signature, 'executable': str(executable),
                     'built_utc': datetime.now(timezone.utc).isoformat(), 'dependencies_installed': []}
            stamp.write_text(json.dumps(value, indent=2))
            return value
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return result('UNAVAILABLE', 'Native helper build unavailable: '+type(exc).__name__)


def sanitize(value):
    if not isinstance(value, dict) or value.get('mode') != 'REAL' or value.get('source') != SOURCE:
        raise ValueError('Real native CoreLocation object required')
    status = value.get('status')
    if status not in ('FIX','PERMISSION_REQUIRED','UNAVAILABLE','TIMEOUT'):
        raise ValueError('Unknown native location status')
    clean = result(status)
    if status != 'FIX':
        # Do not echo unknown native diagnostics or possible network identifiers.
        clean['reason'] = {'PERMISSION_REQUIRED': 'macOS Location permission or system service required',
                           'UNAVAILABLE': 'System location unavailable', 'TIMEOUT': 'No recent location before deadline'}[status]
        return clean
    for key, low, high in (('latitude_deg',-90,90), ('longitude_deg',-180,180),
                           ('horizontal_accuracy_m',0,1e6), ('timestamp_s',0,4e9)):
        item = value.get(key)
        if type(item) not in (int,float) or not math.isfinite(item) or not low <= item <= high:
            raise ValueError('Invalid location '+key)
        clean[key] = float(item)
    for key, low, high in (('altitude_m',-10000,100000), ('vertical_accuracy_m',0,1e6)):
        if key in value:
            item = value[key]
            if type(item) not in (int,float) or not math.isfinite(item) or not low <= item <= high:
                raise ValueError('Invalid location '+key)
            clean[key] = float(item)
    clean['accuracy_semantics'] = 'CoreLocation horizontalAccuracy radius; not a calibrated one-sigma value'
    clean['provider_details'] = 'System-fused position; contributing radio technologies are not identified'
    return clean


def get_location(timeout_s=10, stop_event=None):
    if type(timeout_s) not in (int,float) or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 30:
        raise ValueError('timeout_s must be finite in [1,30]')
    if stop_event is not None and stop_event.is_set():
        return result('STOPPED', 'Stopped before native location request')
    built = build_helper()
    if built.get('status') != 'READY':
        return result('UNAVAILABLE', built.get('reason', 'Native location helper unavailable'))
    try:
        process = subprocess.Popen([built['executable'], str(float(timeout_s))], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError:
        return result('UNAVAILABLE', 'Cannot start native location helper')
    deadline = time.monotonic()+timeout_s+3
    try:
        while True:
            try:
                output, _ = process.communicate(timeout=.1)
                break
            except subprocess.TimeoutExpired:
                if stop_event is not None and stop_event.is_set():
                    return result('STOPPED', 'Native location request stopped')
                if time.monotonic() > deadline:
                    return result('TIMEOUT', 'Native location deadline exceeded')
        if process.returncode or not output.strip() or len(output) > MAX_RESULT_BYTES:
            return result('UNAVAILABLE', 'Native helper returned no bounded location result')
        try:
            clean = sanitize(json.loads(output))
        except (ValueError, TypeError, json.JSONDecodeError):
            return result('UNAVAILABLE', 'Invalid native location result rejected')
        if clean['status'] == 'FIX':
            age = time.time()-clean['timestamp_s']
            if not -5 <= age <= 30:
                return result('TIMEOUT', 'Cached system location is stale or future-dated')
        return clean
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


if __name__ == '__main__':
    print(json.dumps(get_location(), ensure_ascii=False, indent=2))
