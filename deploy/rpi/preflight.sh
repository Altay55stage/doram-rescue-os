#!/bin/sh
# No installation, no sudo, no radio configuration.
set -eu
rpi_project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
rpi_python=${DORAM_PYTHON:-python3}
"$rpi_python" "$rpi_project_dir/deploy/rpi/pi_tools.py" diagnose --require-target
"$rpi_project_dir/doram" doctor
