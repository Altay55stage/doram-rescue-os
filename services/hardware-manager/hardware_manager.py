"""Receive-only hardware diagnostics. Hashes without a reference are not proof of trust."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

IMAGE_NAMES = ('usrp_b200_fw.hex', 'usrp_b200mini_fpga.bin')


def inspect_images(directory, trusted_manifest=None):
    path = Path(directory).expanduser()
    result = {'path': str(path), 'structurally_valid': False,
              'integrity_verified': False, 'compatibility': 'UNKNOWN_UNTIL_UHD_INITIALIZATION', 'files': {}, 'errors': []}
    try:
        reference = json.loads(Path(trusted_manifest).read_text()) if trusted_manifest else {}
        for name in IMAGE_NAMES:
            p = path / name
            if not p.is_file() or p.is_symlink() and not p.resolve().is_file():
                raise ValueError('Missing image: ' + name)
            data = p.read_bytes()
            if not 1024 <= len(data) <= 32 * 1024 * 1024:
                raise ValueError('Unexpected image size: ' + name)
            if name.endswith('.hex'):
                eof = False
                for line in data.decode('ascii').splitlines():
                    if not line.startswith(':'):
                        raise ValueError('Invalid Intel HEX record')
                    record = bytes.fromhex(line[1:])
                    if len(record) < 5 or len(record) != record[0] + 5 or sum(record) % 256:
                        raise ValueError('Invalid Intel HEX checksum/length')
                    eof |= record[3] == 1
                if not eof:
                    raise ValueError('Missing Intel HEX end record')
            elif b'\xaa\x99\x55\x66' not in data[:4096]:
                raise ValueError('Missing FPGA configuration sync header')
            digest = hashlib.sha256(data).hexdigest()
            result['files'][name] = {'sha256': digest, 'bytes': len(data)}
            if trusted_manifest and reference.get(name) != digest:
                raise ValueError('Trusted SHA256 mismatch: ' + name)
        result['structurally_valid'] = True
        result['integrity_verified'] = bool(trusted_manifest)
    except (OSError, ValueError, UnicodeError) as exc:
        result['errors'].append(str(exc))
    return result


def select_images():
    """Explicit paths fail closed; never silently replace a user's selection."""
    explicit = os.environ.get('UHD_IMAGES_DIR')
    candidates = [explicit] if explicit else [
        '/opt/homebrew/opt/uhd/share/uhd/images',
        str(Path(sys.prefix) / 'share/uhd/images'), '/usr/share/uhd/images',
        '/usr/local/share/uhd/images']
    reports = [inspect_images(p, os.environ.get('DORAM_IMAGES_SHA256')) for p in candidates]
    for report in reports:
        if report['structurally_valid']:
            return report
    raise RuntimeError('No valid B200mini image pair: ' + json.dumps(reports))


def doctor(discover=False):
    versions = {'python': platform.python_version(), 'platform': platform.platform(), 'architecture': platform.machine()}
    for module in ('numpy', 'uhd', 'gnuradio.gr'):
        try:
            imported = importlib.import_module(module)
            versions[module] = (imported.get_version_string() if module == 'uhd' else
                                imported.version() if module == 'gnuradio.gr' else imported.__version__)
        except (ImportError, AttributeError, RuntimeError) as exc:
            versions[module] = 'UNAVAILABLE: ' + str(exc)
    try:
        images = select_images()
    except RuntimeError as exc:
        images = {'structurally_valid': False, 'error': str(exc)}
    device = {'state': 'UNKNOWN', 'note': 'Not probed; historical captures do not validate current hardware.'}
    if discover:
        executable = shutil.which('uhd_find_devices') or str(Path(sys.executable).parent / 'uhd_find_devices')
        if Path(executable).is_file():
            env = os.environ.copy()
            if images.get('structurally_valid'):
                env['UHD_IMAGES_DIR'] = images['path']
            try:
                process = subprocess.run([executable, '--args', 'type=b200'], capture_output=True, text=True, timeout=12, env=env)
                output = (process.stdout + process.stderr)[-12000:]
                device = {'state': 'DETECTED' if process.returncode == 0 and 'serial:' in output else 'NOT_DETECTED',
                          'output': output, 'returncode': process.returncode, 'reception_validated': False}
            except (OSError, subprocess.TimeoutExpired) as exc:
                device = {'state': 'UNKNOWN', 'error': str(exc), 'reception_validated': False}
    return {'versions': versions, 'images': images, 'device': device, 'receive_only': True,
            'raspberry_pi': 'SOFTWARE_PORTABLE_TARGET_HARDWARE_NOT_VALIDATED'}
