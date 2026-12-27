#!/usr/bin/env python3
"""Generate/install a user service. Default is dry-run; never installs packages or uses sudo."""
import argparse
import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def quote(value):
    if any(c in str(value) for c in ('\n', '\r', '\0')):
        raise ValueError('Control characters refused in service paths')
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def unit(root, python):
    root, python = Path(root).resolve(), Path(python).resolve()
    if not (root / 'packages/shared/cli.py').is_file() or not python.is_file():
        raise ValueError('Existing project and Python executable required')
    if not os.access(python, os.X_OK):
        raise ValueError('Python must be executable')
    return '''[Unit]
Description=DORaM Rescue OS receive-only ARM64 observatory
After=network.target
StartLimitIntervalSec=120
StartLimitBurst=5

[Service]
Type=simple
WorkingDirectory={root}
ExecStart={python} {cli} start --no-browser --receiver auto
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
UMask=0077
Restart=on-failure
RestartSec=10
KillSignal=SIGTERM
KillMode=control-group
TimeoutStopSec=45
NoNewPrivileges=true
MemoryMax=1G
TasksMax=128

[Install]
WantedBy=default.target
'''.format(root=quote(root), python=quote(python), cli=quote(root / 'packages/shared/cli.py'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--install', action='store_true', help='Install user unit, reload only; do not start')
    args = parser.parse_args()
    text = unit(ROOT, args.python)
    if not args.install:
        print(text)
        return 0
    if platform.system() != 'Linux' or platform.machine().lower() not in ('aarch64', 'arm64'):
        raise ValueError('Installation targets Linux ARM64; generate unit without --install on this host')
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        raise ValueError('Run as the unprivileged DORaM operator, not root')
    os.umask(0o077)
    config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'systemd/user'
    config.mkdir(parents=True, exist_ok=True)
    target = config / 'doram-rescue.service'
    if target.exists():
        raise ValueError('Existing doram-rescue.service preserved; review/remove it explicitly before replacement')
    with target.open('x') as stream:
        stream.write(text)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True, timeout=15)
    print('Installed user unit. Start after manual RF validation: systemctl --user enable --now doram-rescue')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
