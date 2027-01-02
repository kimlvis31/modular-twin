"""Manage one local child or one mutually authenticated remote connection."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys

from common.protocol import check, read_exact


def reap(proc):
    """Bound teardown of the specific process we launched."""
    try:
        proc.wait(timeout=45)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)



@contextmanager
def connection(engine, remote=None):
    if remote:
        host, port = remote
        certs = Path(os.getenv("MT_CERT_DIR", Path(__file__).resolve().parents[2] / "certs"))
        ctx = ssl.create_default_context(cafile=os.getenv("MT_CA", certs / "ca.pem"))
        ctx.load_cert_chain(os.getenv("MT_CERT", certs / "controller.pem"),
                            os.getenv("MT_KEY", certs / "controller.key"))
        with socket.create_connection((host, port), timeout=30) as raw:
            raw.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
            with ctx.wrap_socket(raw, server_hostname=host) as sock:
                yield sock
        return

    worker = Path(__file__).resolve().parents[1] / "physics_worker.py"
    check(worker.is_file(),
          "Controller package requires --remote HOST for physics or rendering")
    python = sys.executable
    if engine == "isaac":
        python = str(Path(os.environ.get("ISAAC_ROOT", r"C:\isaacsim")) /
                     ("python.bat" if os.name == "nt" else "python.sh"))
        check(Path(python).is_file(), "Set ISAAC_ROOT to a standalone Isaac Sim installation")
    token = secrets.token_bytes(32)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(30)
        args = [python, "-B", str(worker), "--engine", engine,
                "--connect", str(listener.getsockname()[1])]
        # Keep driver-generated files in the selected scratch directory during tests.
        workdir = os.environ.get("MT_TEST_DIR") or worker.parent
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, cwd=workdir,
                                stdout=subprocess.DEVNULL, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            proc.stdin.write(token)
            proc.stdin.close()
            peer, _ = listener.accept()
            with peer:
                peer.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
                peer.settimeout(10)
                check(secrets.compare_digest(read_exact(peer, 32), token), "Worker authentication")
                yield peer
        finally:
            reap(proc)
        check(proc.returncode == 0, f"Worker exit {proc.returncode}")
