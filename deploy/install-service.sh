#!/bin/sh
# Install a user-scoped Linux systemd unit; no sudo, no dependency changes.
set -eu
if [ "$(uname -s)" != Linux ]; then
    echo 'This installer targets Linux with systemd. On macOS use ./doram start.' >&2
    exit 1
fi
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
python_bin=${DORAM_PYTHON:-$(command -v python3)}
if [ ! -x "$python_bin" ]; then
    echo 'Set DORAM_PYTHON to a Python environment containing NumPy and the UHD bindings.' >&2
    exit 1
fi
config_dir=${XDG_CONFIG_HOME:-"$HOME/.config"}/systemd/user
mkdir -p "$config_dir"
# Quote paths with systemd syntax using Python; literal shell substitution is never executed.
"$python_bin" - "$project_dir" "$python_bin" "$config_dir/doram.service" <<'PY'
import pathlib,sys
project,python,output=sys.argv[1:]
def quote(value):
    if '\n' in value or '\r' in value:
        raise SystemExit('Newlines in service paths are not supported')
    return '"'+value.replace('\\','\\\\').replace('"','\\"').replace('%','%%')+'"'
unit='''[Unit]
Description=DORaM receive-only scientific observatory
After=network.target

[Service]
Type=simple
WorkingDirectory={project}
ExecStart={python} {server}
Environment=PYTHONUNBUFFERED=1
UMask=0077
Restart=on-failure
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=30
NoNewPrivileges=true
PrivateTmp=true
MemoryMax=768M
TasksMax=64

[Install]
WantedBy=default.target
'''.format(project=quote(project),python=quote(python),server=quote(str(pathlib.Path(project)/'apps/api/server.py')))
pathlib.Path(output).write_text(unit)
print('Installed '+output)
PY
systemctl --user daemon-reload
systemctl --user enable --now doram.service
systemctl --user status --no-pager doram.service
