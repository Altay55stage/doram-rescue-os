"""Bounded private native-sensor receipts; cache timestamps remain unknown."""
import hashlib
import json
from pathlib import Path
import re
import threading
import uuid

from protocol_sensors import _sanitize_result


class ProtocolHistory:
    def __init__(self, root):
        self.base = Path(root) / 'data' / 'protocol_observations'
        self.base.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def append(self, native_result):
        # Reapply the privacy boundary even if a caller skipped the adapter.
        safe = _sanitize_result(native_result)
        payload = json.dumps(safe, sort_keys=True, allow_nan=False).encode()
        if len(payload) > 1024 * 1024:
            raise ValueError('Native history receipt exceeds 1 MiB')
        digest = hashlib.sha256(payload).hexdigest()
        path = self.base / ('protocol_' + digest + '.json')
        with self.lock:
            if not path.exists():
                if sum(1 for _ in self.base.glob('protocol_*.json')) >= 1000:
                    raise ValueError('1000 native receipts archived; export before continuing history')
                temporary = self.base / (uuid.uuid4().hex + '.tmp')
                temporary.write_bytes(payload)
                temporary.replace(path)
        return {'id': path.stem, 'sha256': digest, 'mode': 'REAL',
                'count_scope': 'Observations per acquisition; pseudonyms rotate, no cross-scan device identity',
                'path': str(path)}

    def snapshot(self, limit=30):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('History limit must be 1..100')
        records, invalid = [], 0
        with self.lock:
            paths = sorted(self.base.glob('protocol_*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
            for path in paths[:limit]:
                try:
                    if not re.fullmatch(r'protocol_[0-9a-f]{64}', path.stem) or path.stat().st_size > 1024 * 1024:
                        raise ValueError('Invalid native receipt')
                    payload = path.read_bytes()
                    digest = hashlib.sha256(payload).hexdigest()
                    if path.stem != 'protocol_' + digest:
                        raise ValueError('Native receipt hash mismatch')
                    records.append({'id': path.stem, 'sha256': digest, **_sanitize_result(json.loads(payload))})
                except (OSError, ValueError, TypeError, KeyError):
                    invalid += 1
        return {'mode': 'REAL', 'records': records, 'invalid_records': invalid,
                'count_scope': 'Per-acquisition observations; no physical-device cardinality or source attribution',
                'cache_policy': 'Wi-Fi last_seen remains unknown; collection time does not establish freshness',
                'retention_policy': 'At most 1000 immutable receipts, no automatic deletion'}
