#!/usr/bin/env python3
"""Read-only edge diagnostics and additive scientific-data snapshots; no RF driver opens."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE_PATHS = ('data/rescue_os', 'data/experiments', 'data/validation', 'data/reports',
                 'data/runs', 'data/physical_experiments', 'data/guided_search', 'data/antenna_sweeps', 'data/antenna_selection.json',
                 'data/antenna_measurements.json', 'data/antennas.json', 'docs/HISTORICAL_MANIFEST.json')
THROTTLE_BITS = {0: 'undervoltage_now', 1: 'frequency_capped_now', 2: 'throttled_now',
                3: 'soft_temperature_limit_now', 16: 'undervoltage_occurred',
                17: 'frequency_capped_occurred', 18: 'throttled_occurred',
                19: 'soft_temperature_limit_occurred'}


def command(args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=3)
        return p.stdout.strip() if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def throttle_flags(text):
    if not isinstance(text, str) or not re.fullmatch(r'throttled=0x[0-9a-fA-F]+', text):
        return {'status': 'UNKNOWN', 'flags': None}
    value = int(text.split('=')[1], 16)
    return {'status': 'OBSERVED', 'raw_hex': hex(value),
            'flags': {name: bool(value & (1 << bit)) for bit, name in THROTTLE_BITS.items()}}


def temperature(path=Path('/sys/class/thermal/thermal_zone0/temp')):
    try:
        value = float(path.read_text().strip()) / 1000
        return value if -20 <= value <= 150 else None
    except (OSError, ValueError):
        return None


def diagnose(root=ROOT):
    versions = {}
    for package in ('numpy', 'pyadi-iio', 'pylibiio'):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = None
    disk = shutil.disk_usage(root)
    linux = platform.system() == 'Linux'
    arm64 = platform.machine().lower() in ('aarch64', 'arm64')
    return {'mode': 'REAL', 'created_utc': datetime.now(timezone.utc).isoformat(),
            'target': 'LINUX_ARM64', 'host_matches_target': linux and arm64,
            'physical_pi_validated': False, 'system': platform.system(),
            'architecture': platform.machine(), 'python': platform.python_version(),
            'versions': versions, 'disk_free_bytes': disk.free,
            'temperature_c': temperature() if linux else None,
            'power': throttle_flags(command(['vcgencmd', 'get_throttled']) if linux else None),
            'ntp_synchronized': command(['timedatectl', 'show', '-p', 'NTPSynchronized', '--value']) if linux else None,
            'gpsd_local_service': command(['systemctl', 'is-active', 'gpsd.socket']) if linux else None,
            'rf_continuity': 'NOT_MEASURED', 'drone_control': False,
            'limits': ['Power and temperature null/UNKNOWN mean unavailable, never healthy.',
                       'Clock synchronization is not sample-clock synchronization.',
                       'No RF device was opened. Run ./doram doctor for USB and receiver diagnostics.']}


def gnss_config(device):
    if not isinstance(device, str) or not re.fullmatch(r'/dev/(?:serial/by-id/[A-Za-z0-9_.:+-]+|tty(?:USB|ACM)[0-9]+)', device):
        raise ValueError('Use an explicit /dev/serial/by-id/... or /dev/ttyUSB0|ttyACM0 device')
    return {'provider': 'GPSD', 'host': '127.0.0.1', 'port': 2947, 'device': device,
            'read_only_client': True, 'fix_max_age_s': 15,
            'cellular_internet_is_position': False,
            'requires_operator_gpsd_configuration': True}


def sha256(path, max_bytes=None):
    h = hashlib.sha256()
    count = 0
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            count += len(block)
            if max_bytes is not None and count > max_bytes:
                raise ValueError('Source exceeds its declared snapshot size')
            h.update(block)
    return h.hexdigest()


def snapshot(destination, root=ROOT, max_bytes=8 * 1024**3):
    """Copy only scientific paths to a NEW directory; no overwrite, no deletion, no network."""
    root = Path(root).resolve()
    destination = Path(destination).resolve()
    if destination == root or destination.is_relative_to(root):
        raise ValueError('Snapshot destination must be outside the project')
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= 1024**4:
        raise ValueError('max_bytes must be an integer from 1 to 1 TiB')
    selected, total = [], 0
    for relative in ARCHIVE_PATHS:
        base = root / relative
        if base.is_symlink():
            raise ValueError('Symlink archive root refused')
        if not base.exists():
            continue
        for path in ([base] if base.is_file() else sorted(base.rglob('*'))):
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError('Symlink or escaped archive path refused')
            if path.is_file():
                declared_size = path.stat().st_size
                total += declared_size
                selected.append((path, declared_size))
                if total > max_bytes:
                    raise ValueError('Snapshot exceeds max_bytes; nothing copied')
    if not selected:
        raise ValueError('No scientific archive files available')
    destination.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(destination).free < total + 16 * 1024**2:
        raise ValueError('Insufficient free destination space')
    out = destination / ('doram-sync-' + uuid.uuid4().hex)
    out.mkdir(mode=0o700)
    manifest = {'status': 'INCOMPLETE', 'created_utc': datetime.now(timezone.utc).isoformat(),
                'mode': 'ARCHIVE_COPY', 'files': [], 'bytes': total,
                'limits': ['Scientific archive only; rolling data/pluto cache and credentials are excluded.',
                           'Pause acquisition/report creation for a consistent multi-file snapshot.']}
    manifest_path = out / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, indent=2))
    for path, declared_size in selected:
        relative = path.relative_to(root)
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.stat().st_size != declared_size:
            raise ValueError('Source changed before copy; INCOMPLETE destination retained')
        before = sha256(path, declared_size)
        copied = 0
        with path.open('rb') as source, target.open('xb') as copy:
            for block in iter(lambda: source.read(1024 * 1024), b''):
                copied += len(block)
                if copied > declared_size:
                    raise ValueError('Source grew during copy; INCOMPLETE destination retained')
                copy.write(block)
        os.chmod(target, 0o600)
        if sha256(target, declared_size) != before or sha256(path, declared_size) != before:
            raise ValueError('Source changed during copy; INCOMPLETE destination retained')
        manifest['files'].append({'path': str(relative), 'sha256': before, 'bytes': target.stat().st_size})
    manifest['status'] = 'COMPLETE'
    manifest_path.write_text(json.dumps(manifest, indent=2))
    os.chmod(manifest_path, 0o600)
    return {'status': 'COMPLETE', 'destination': str(out), 'files': len(manifest['files']), 'bytes': total}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('diagnose'); p.add_argument('--require-target', action='store_true')
    p = sub.add_parser('gnss'); p.add_argument('--device', required=True); p.add_argument('--probe', action='store_true')
    p = sub.add_parser('snapshot'); p.add_argument('destination'); p.add_argument('--max-bytes', type=int, default=8 * 1024**3)
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == 'diagnose':
        result = diagnose()
        print(json.dumps(result, indent=2))
        return int(args.require_target and not result['host_matches_target'])
    if args.command == 'gnss':
        result = gnss_config(args.device)
        if args.probe:
            sys.path.insert(0, str(ROOT / 'services/positioning'))
            from linux_position import get_location
            result['fix'] = get_location(timeout_s=3)
        print(json.dumps(result, indent=2))
    if args.command == 'snapshot':
        print(json.dumps(snapshot(args.destination, max_bytes=args.max_bytes), indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
