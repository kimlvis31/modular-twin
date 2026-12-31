#!/usr/bin/env sh
set -eu
root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
python="${ISAAC_ROOT:-$root/.tools/isaacsim}/python.sh"
if [ ! -x "$python" ]; then
    echo "Set ISAAC_ROOT to an Isaac Sim 6.3.0 standalone installation." >&2
    exit 1
fi
exec "$python" -B "$root/src/physics_worker.py" --engine isaac "$@"
