#!/usr/bin/env sh
set -eu

here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
if [ -n "${MODULAR_TWIN_PYTHON:-}" ]; then
    exec "$MODULAR_TWIN_PYTHON" -I "$here/bootstrap.py"
fi

for python in "$here/../.venv/bin/python" "$here/../.venv/Scripts/python.exe" \
              "$here/../.tools/python/cpython-3.12-windows-x86_64-none/python.exe"; do
    if [ -x "$python" ]; then
        exec "$python" -I "$here/bootstrap.py"
    fi
done
for python in python3.12 python3 python; do
    if command -v "$python" >/dev/null 2>&1 && \
       "$python" -I -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
        exec "$python" -I "$here/bootstrap.py"
    fi
done
if command -v py >/dev/null 2>&1 && py -3.12 -I -c 'import sys' 2>/dev/null; then
    exec py -3.12 -I "$here/bootstrap.py"
fi
echo "Python 3.12 is required. Set MODULAR_TWIN_PYTHON to its executable." >&2
exit 1
