"""Versioned, atomic experiment records; raw acquisitions are never rewritten."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
RAW_SUFFIXES = ('.complex64', '.cfile', '.iq', '.bin')


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, 'tolist'):
        return value.tolist()
    raise TypeError(f'Unsupported experiment value: {type(value).__name__}')


def atomic_json(path: Path, value: dict) -> None:
    """Replace metadata atomically on the same filesystem; reject invalid JSON floats."""
    encoded = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False,
                         default=_json_default).encode('utf-8')
    temporary = path.with_name(path.name + '.tmp')
    try:
        with temporary.open('wb') as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def record_experiment(folder: Path, record: dict) -> dict:
    """Persist a record and raw-file hashes. No claim of hardware validation is added.

    A cancelled acquisition remains STOPPED; explicit errors remain FAILED. A record
    with fewer than the requested samples is INCOMPLETE, never silently COMPLETE.
    Existing raw files are read in 1 MiB blocks, and symlinks outside the run are refused.
    """
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    obj = dict(record)
    obj['schema_version'] = SCHEMA_VERSION
    obj.setdefault('id', folder.name)
    obj.setdefault('created_utc', datetime.now(timezone.utc).isoformat())
    obj.setdefault('mode', 'UNKNOWN')
    config = obj.get('config') or {}
    requested = obj.get('samples_requested', obj.get('requested_samples'))
    if requested is None and config.get('duration_s') is not None and config.get('sample_rate_sps') is not None:
        requested = int(float(config['duration_s']) * float(config['sample_rate_sps']))
    samples = obj.get('samples')
    supplied_status = str(obj.get('status', '')).upper()
    if supplied_status in ('FAILED', 'ERROR') or obj.get('error'):
        status = 'FAILED'
    elif supplied_status in ('STOPPED', 'CANCELLED') or obj.get('stopped'):
        status = 'STOPPED'
    elif supplied_status == 'INCOMPLETE' or (requested is not None and (samples is None or int(samples) < int(requested))):
        status = 'INCOMPLETE'
    else:
        status = 'COMPLETE' if samples is not None else 'UNKNOWN'
    obj['status'] = status
    if requested is not None:
        obj['samples_requested'] = requested
    raw = []
    for path in sorted(folder.rglob('*')):
        if not path.is_file() or not path.name.endswith(RAW_SUFFIXES):
            continue
        if not path.resolve().is_relative_to(folder):
            raise ValueError('Raw-file symlink leaves experiment directory')
        raw.append({'path': str(path.relative_to(folder)), 'bytes': path.stat().st_size,
                    'sha256': sha256_file(path)})
    obj['raw_files'] = raw
    obj['raw_sha256'] = {item['path']: item['sha256'] for item in raw}
    obj.setdefault('privacy', {'device_identifiers_collected': False,
                               'retention': 'Operator-defined local policy; no automatic deletion'})
    atomic_json(folder / 'record.json', obj)
    atomic_json(folder / 'manifest.json', {
        'schema_version': SCHEMA_VERSION, 'id': obj['id'], 'mode': obj['mode'],
        'status': status, 'files': raw + [{
            'path': 'record.json', 'bytes': (folder / 'record.json').stat().st_size,
            'sha256': sha256_file(folder / 'record.json')}],
        'verification': 'SHA256 records content integrity, not calibration or source identity',
    })
    return obj
