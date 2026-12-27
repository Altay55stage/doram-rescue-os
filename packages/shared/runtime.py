"""Shared local runtime. No imports initialize a radio."""
from pathlib import Path
import hashlib
import json
import math
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
for directory in (ROOT / 'services').glob('*'):
    if directory.is_dir():
        sys.path.insert(0, str(directory))
sys.path.insert(0, str(ROOT / 'application' / 'src'))
DATA = ROOT / 'data'
RUNS = DATA / 'runs'
REPORTS = DATA / 'reports'
for directory in (RUNS, REPORTS):
    directory.mkdir(parents=True, exist_ok=True)


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2))
    temporary.replace(path)


def finite(value, name, lower, upper):
    if isinstance(value, bool):
        raise ValueError(name + ': nombre requis')
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(name + ': nombre requis') from None
    if not math.isfinite(number) or not lower <= number <= upper:
        raise ValueError(f'{name}: valeur attendue entre {lower} et {upper}')
    return number


def capture_config(obj):
    if not isinstance(obj, dict):
        raise ValueError('Objet JSON requis')
    mode = obj.get('mode', 'SIMULATED')
    if mode not in ('SIMULATED', 'REAL'):
        raise ValueError('mode: REAL ou SIMULATED requis')
    config = {'mode': mode,
              'frequency_hz': finite(obj.get('frequency_hz', 100e6), 'frequency_hz', 50e6, 6e9),
              'sample_rate_sps': finite(obj.get('sample_rate_sps', 1e6), 'sample_rate_sps', 200000, 4e6),
              'gain_db': finite(obj.get('gain_db', 20), 'gain_db', 0, 76),
              'duration_s': finite(obj.get('duration_s', 1), 'duration_s', .05, 3600),
              'antenna_port': obj.get('antenna_port', 'RX2'),
              'antenna_label': str(obj.get('antenna_label', 'NON_CARACTERISEE')).strip(),
              'seed': int(finite(obj.get('seed', 20261105), 'seed', 0, 2**32-1))}
    config['bandwidth_hz'] = finite(obj.get('bandwidth_hz', config['sample_rate_sps']), 'bandwidth_hz', 200000, 56e6)
    if config['antenna_port'] not in ('RX2', 'TX/RX'):
        raise ValueError('Port RX2 ou TX/RX requis')
    if not 1 <= len(config['antenna_label']) <= 100:
        raise ValueError('Libellé antenne requis (100 caractères maximum)')
    experiment = obj.get('experiment', {})
    if not isinstance(experiment, dict):
        raise ValueError('Métadonnées expérience: objet requis')
    config['experiment'] = {}
    for key in ('objective', 'hypothesis', 'protocol', 'conditions', 'uncertainty', 'conclusion'):
        if key in experiment:
            if not isinstance(experiment[key], str) or len(experiment[key]) > 4000:
                raise ValueError(key + ': texte limité à 4000 caractères')
            config['experiment'][key] = experiment[key]
    # 2 GiB capture ceiling; streaming limits RAM independently.
    if config['sample_rate_sps'] * config['duration_s'] * 8 > 2 * 1024**3:
        raise ValueError('Capture limitée à 2 Gio; réduire durée ou débit')
    return config


ALLOWED_DATA = ('data', 'donnees_originales', 'application/observatory_runs',
                'application/results_v04', 'application/results_v05', 'rapports')


def safe_data_path(relative, must_exist=True):
    if not isinstance(relative, str) or not relative or '\x00' in relative:
        raise ValueError('Chemin de données requis')
    path = (ROOT / relative).resolve()
    if path.is_relative_to((DATA / 'mobile_tls').resolve()):
        raise ValueError('Les certificats et clés TLS ne sont pas des données scientifiques téléchargeables')
    if not any(path.is_relative_to((ROOT / base).resolve()) for base in ALLOWED_DATA):
        raise ValueError('Chemin hors des dossiers de données autorisés')
    if must_exist and not path.is_file():
        raise FileNotFoundError(relative)
    return path
