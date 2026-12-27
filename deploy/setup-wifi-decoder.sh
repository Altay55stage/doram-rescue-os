#!/usr/bin/env bash
# Additive, project-local GNU Radio OOT installation; never installs into Conda.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="${DORAM_PYTHON:-/opt/homebrew/Caskroom/miniconda/base/envs/doram/bin/python}"
CMAKE="${CMAKE:-cmake}"
PREFIX="$ROOT/.local/radio-modules"
RECEIPTS="$ROOT/.local/receipts"
mkdir -p "$ROOT/.local/src" "$ROOT/.local/build" "$RECEIPTS"
RUN="$(date -u +%Y%m%dT%H%M%SZ)"
CONDA_PREFIX_LOCAL="$("$PYTHON" -c 'import sys;print(sys.prefix)')"
"$PYTHON" -c 'from gnuradio import gr; print(gr.version())' > "$RECEIPTS/wifi-runtime-$RUN.log"
# GNU Radio's installed bindings use ABI11; pybind11 3.1 ABI12 is incompatible.
"$PYTHON" -m pip install --target "$ROOT/.local/build-deps" --upgrade --only-binary=:all: pybind11==3.0.1 > "$RECEIPTS/wifi-pybind-$RUN.log" 2>&1
export PYTHONPATH="$ROOT/.local/build-deps${PYTHONPATH:+:$PYTHONPATH}"
for MODULE in gr-foo gr-ieee802-11; do
    case "$MODULE" in
        gr-foo) REV=4c2a471b0453b9dca669b2d9dfcbfba6278741d7 ;;
        gr-ieee802-11) REV=ad0598e4a874f4b8e1f391a1e0323e80df2b34ff ;;
    esac
    SOURCE="$ROOT/.local/src/$MODULE"
    if [[ ! -d "$SOURCE/.git" ]]; then
        git clone --branch maint-3.10 "https://github.com/bastibl/$MODULE.git" "$SOURCE" > "$RECEIPTS/$MODULE-clone-$RUN.log" 2>&1
    fi
    if [[ "$(git -C "$SOURCE" rev-parse HEAD)" != "$REV" ]]; then
        echo "Source revision differs from tested $REV; preserve local checkout and stop." >&2
        exit 1
    fi
    "$CMAKE" -S "$SOURCE" -B "$ROOT/.local/build/$MODULE" \
        -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
        -DCMAKE_INSTALL_PREFIX="$PREFIX" \
        -DCMAKE_PREFIX_PATH="$CONDA_PREFIX_LOCAL;$PREFIX;$ROOT/.local/build-deps/pybind11/share/cmake/pybind11" \
        -DPYTHON_EXECUTABLE="$PYTHON" -DGR_PYTHON_DIR="$PREFIX/python" \
        -DENABLE_DOXYGEN=OFF -DCMAKE_BUILD_TYPE=Release > "$RECEIPTS/$MODULE-configure-$RUN.log" 2>&1
    "$CMAKE" --build "$ROOT/.local/build/$MODULE" --parallel "${BUILD_JOBS:-4}" > "$RECEIPTS/$MODULE-build-$RUN.log" 2>&1
    "$CMAKE" --install "$ROOT/.local/build/$MODULE" > "$RECEIPTS/$MODULE-install-$RUN.log" 2>&1
done
"$PYTHON" "$ROOT/services/wifi-decoder/wifi_decoder.py" > "$RECEIPTS/wifi-doctor-$RUN.json"
"$PYTHON" - "$ROOT" "$RUN" <<'PY'
import json, pathlib, sys
root=pathlib.Path(sys.argv[1]); run=sys.argv[2]
check=json.loads((root/'.local/receipts'/f'wifi-doctor-{run}.json').read_text())
if not check['available']:
    raise SystemExit(check['error'])
receipt={'status':'INSTALLED_IMPORT_VERIFIED','run':run,'conda_modified':False,'prefix':str(root/'.local/radio-modules'),'pybind11':'3.0.1','revisions':{'gr-foo':'4c2a471b0453b9dca669b2d9dfcbfba6278741d7','gr-ieee802-11':'ad0598e4a874f4b8e1f391a1e0323e80df2b34ff'},'hardware_test':'NOT_VALIDATED','runtime':check['runtime']}
(root/'.local/receipts/wifi-build.json').write_text(json.dumps(receipt,indent=2))
print(json.dumps(receipt,indent=2))
PY
