#!/usr/bin/env sh
set -eu

root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) python="$root/.venv/Scripts/python.exe" ;;
    *) python="$root/.venv/bin/python" ;;
esac

if [ ! -x "$python" ]; then
    echo "Project environment missing. Run ./setup/setup.sh first." >&2
    exit 1
fi
exec "$python" -E -s "$root/src/main.py" "$@"
