"""Build the pinned offline BLE decoder locally, without changing UHD or drivers."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / '.local/src/blue-dragon'
PIN = 'f2e5a88fa609e4ef08253a272f141a556857c923'
URL = 'https://github.com/alphafox02/blue-dragon.git'


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    for command in ('git', 'cargo', 'protoc'):
        if not shutil.which(command):
            raise RuntimeError(f'{command} requis pour compiler le décodeur hors ligne')
    SOURCE.parent.mkdir(parents=True, exist_ok=True)
    if not SOURCE.exists():
        SOURCE.mkdir()
        subprocess.run(['git', 'init', str(SOURCE)], check=True)
        subprocess.run(['git', '-C', str(SOURCE), 'remote', 'add', 'origin', URL], check=True)
        subprocess.run(['git', '-C', str(SOURCE), 'fetch', '--depth', '1', 'origin', PIN], check=True, timeout=120)
        subprocess.run(['git', '-C', str(SOURCE), 'checkout', '--detach', PIN], check=True)
    current = subprocess.check_output(['git', '-C', str(SOURCE), 'rev-parse', 'HEAD'], text=True).strip()
    if current != PIN:
        raise RuntimeError('Source existante à une autre révision ; aucun changement forcé effectué')
    expected_lock = ROOT / 'deploy/blue-dragon-Cargo.lock'
    lock = SOURCE / 'Cargo.lock'
    if not lock.exists():
        shutil.copyfile(expected_lock, lock)
    if sha256(lock) != sha256(expected_lock):
        raise RuntimeError('Cargo.lock diffère du verrou livré ; compilation refusée')
    subprocess.run(['cargo', 'build', '--release', '--locked', '-p', 'blue-dragon', '--no-default-features'],
                   cwd=SOURCE, check=True, timeout=600)
    binary = SOURCE / 'target/release/blue-dragon'
    receipt = {'source_url': URL, 'source_commit': current, 'binary_sha256': sha256(binary),
               'lock_sha256': sha256(lock), 'license': 'GPL-2.0-or-later', 'features': [],
               'offline_only': True, 'built_utc': datetime.now(timezone.utc).isoformat(),
               'rustc': subprocess.check_output(['rustc', '--version'], text=True).strip()}
    destination = ROOT / '.local/receipts/ble-build.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))


if __name__ == '__main__':
    main()
