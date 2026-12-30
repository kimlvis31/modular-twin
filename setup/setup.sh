#!/usr/bin/env sh
set -eu

here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
root=$(dirname "$here")
tools="$root/.tools"
uv="$tools/uv/bin/uv"

# Git Bash uses the same Windows interpreter discovery and installation as cmd.
case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
        cd "$here"
        export MSYS2_ARG_CONV_EXCL='*'
        exec cmd.exe /d /c setup.bat
        ;;
esac

if [ -e "$root/.venv" ] || [ -L "$root/.venv" ]; then
    if [ ! -x "$root/.venv/bin/python" ]; then
        echo "Existing .venv is incomplete or for another OS. Check it before retrying." >&2
        exit 1
    fi
    exec "$root/.venv/bin/python" -I "$here/bootstrap.py"
fi
if [ -n "${MODULAR_TWIN_PYTHON:-}" ]; then
    exec "$MODULAR_TWIN_PYTHON" -I "$here/bootstrap.py"
fi

try_python() {
    for python in "$@"; do
        if command -v "$python" >/dev/null 2>&1 && \
           "$python" -I -c 'import sys, venv, ensurepip; sys.exit(sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32)' 2>/dev/null; then
            exec "$python" -I "$here/bootstrap.py"
        fi
    done
}
try_python "$tools"/python/cpython-3.12*/bin/python3.12 python3.12 python3 python

download_uv() (
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64)
            target=x86_64-unknown-linux-musl
            sha=faea6f7a44be208b108a0356a889cad02491e558920276c8622cf8c9d2caca08 ;;
        Linux-aarch64|Linux-arm64)
            target=aarch64-unknown-linux-musl
            sha=b2e6fd5c9810c7a510850c23d53b673c46c38cbdf88c20c20a4e2f2fcc6c699c ;;
        Darwin-x86_64)
            target=x86_64-apple-darwin
            sha=07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45 ;;
        Darwin-arm64)
            target=aarch64-apple-darwin
            sha=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1 ;;
        *)
            echo "Unsupported platform. Set MODULAR_TWIN_PYTHON to a 64-bit Python 3.12 executable." >&2
            exit 1 ;;
    esac
    mkdir -p "$tools/uv/bin"
    tmp=$(mktemp -d "$tools/uv/download.XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    trap 'exit 1' HUP INT TERM
    cd "$tmp"
    url="https://github.com/astral-sh/uv/releases/download/0.14.0/uv-$target.tar.gz"
    curl -fsSL --proto '=https' --retry 2 -o uv.tar.gz "$url"
    if command -v sha256sum >/dev/null 2>&1; then
        printf '%s  uv.tar.gz\n' "$sha" | sha256sum -c -
    else
        printf '%s  uv.tar.gz\n' "$sha" | shasum -a 256 -c -
    fi
    tar -xzf uv.tar.gz "uv-$target/uv"
    mv "uv-$target/uv" "$uv"
)

echo "Installing Python 3.12 in $tools/python..."
if [ ! -x "$uv" ]; then
    download_uv
fi
"$uv" python install 3.12 --install-dir "$tools/python" --no-bin --no-config --cache-dir "$tools/cache"
try_python "$tools"/python/cpython-3.12*/bin/python3.12
echo "Could not find a usable 64-bit Python 3.12 in $tools/python." >&2
exit 1
