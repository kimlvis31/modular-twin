"""Run one already installed worker via SSH, with a direct mutual TLS data channel."""
from contextlib import contextmanager
import ipaddress
from queue import Queue, Empty
from threading import Thread
import re
import subprocess

from common.protocol import check

START = r'''set -eu
umask 077
base="$HOME/modular-twin"
worker="$base/worker"
runtime="$base/replay/runtime"
mkdir -p "$runtime/home" "$runtime/tmp"
cd "$runtime"
ulimit -c 0
export HOME="$runtime/home" TMPDIR="$runtime/tmp" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="$HOME/.cache" XDG_DATA_HOME="$HOME/.local/share" XDG_CONFIG_HOME="$HOME/.config"
export CUDA_CACHE_PATH="$HOME/cuda" __GL_SHADER_DISK_CACHE_PATH="$HOME/gl"
unset PYTHONEXE PYTHONHOME PYTHONPATH
set -- $SSH_CONNECTION
printf 'MT_HOST %s\n' "$3"
exec "$base/.tools/isaacsim/python.sh" -B -u "$worker/src/physics_worker.py" --engine isaac --listen "$3" --port 0 --ca "$base/certs/ca.pem" --cert "$base/certs/worker.pem" --key "$base/certs/worker.key" --client-name controller'''


@contextmanager
def endpoint(alias):
    check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}",alias),"Invalid SSH alias")
    args = ["ssh","-T","-o","BatchMode=yes","-o","ConnectTimeout=12","-o","StrictHostKeyChecking=yes",
            "-o","UpdateHostKeys=no","-o","ServerAliveInterval=15",alias,START]
    proc = subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    ready = Queue()
    def listen():
        host = None
        for line in proc.stdout:
            if line.startswith(b"MT_HOST "):
                host = line.split()[-1].decode("ascii")
            elif host and line.startswith(b"Worker listening "):
                ready.put((host,line.split()[-1]))
        ready.put(None)
    reader = Thread(target=listen,daemon=True)
    reader.start()
    try:
        try:
            pair = ready.get(timeout=60)
        except Empty as exc:
            raise TimeoutError("Timed out starting the registered worker") from exc
        check(pair,"Remote worker did not start. Check SSH, certificates and worker installation.")
        yield str(ipaddress.ip_address(pair[0])),int(pair[1])
    finally:
        try:
            proc.wait(timeout=45)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=10)
        reader.join(3)
        proc.stdout.close()
    check(proc.returncode==0,"Remote worker exited with an error")
