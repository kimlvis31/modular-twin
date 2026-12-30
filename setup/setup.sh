#!/usr/bin/env sh
set -eu

here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
if [ -n "${MODULAR_TWIN_PYTHON:-}" ]; then
    exec "$MODULAR_TWIN_PYTHON" -I "$here/bootstrap.py"
fi

for python in "$here/../.venv/bin/python" "$here/../.venv/Scripts/python.exe" python3.12 python3 python; do
    if command -v "$python" >/dev/null 2>&1 && \
       "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
        exec "$python" -I "$here/bootstrap.py"
    fi
done
echo "Python 3.12+ required. Set MODULAR_TWIN_PYTHON to the interpreter path." >&2
exit 1
