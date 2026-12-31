#!/usr/bin/env sh
set -eu
here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
python=${MODULAR_TWIN_PYTHON:-python3}
for local in "$here/../.venv/bin/python" "$here/../.venv/Scripts/python.exe"; do
    if [ -x "$local" ]; then python="$local"; break; fi
done
exec "$python" -I -B "$here/setup_certs.py" "$@"
