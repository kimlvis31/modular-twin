"""Manage one local child or one mutually authenticated remote connection."""

from contextlib import contextmanager
import math
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys

from physics_worker import SCENE, SCENE_HASH, VERSIONS, worker_signature
from twin_wire import Client, boundary, check, read_exact, digest


@contextmanager
def connection(engine, remote=None):
    if remote:
        host, port = remote
        ctx = ssl.create_default_context(cafile=os.environ["MT_CA"])
        ctx.load_cert_chain(os.environ["MT_CERT"], os.environ["MT_KEY"])
        with socket.create_connection((host, port), timeout=30) as raw:
            raw.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
            with ctx.wrap_socket(raw, server_hostname=host) as sock:
                yield sock
        return

    python = sys.executable
    if engine == "isaac":
        python = str(Path(os.environ.get("ISAAC_ROOT", r"C:\isaacsim")) /
                     ("python.bat" if os.name == "nt" else "python.sh"))
        check(Path(python).is_file(), "Set ISAAC_ROOT to a standalone Isaac Sim installation")
    token = secrets.token_bytes(32)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(30)
        args = [python, "-B", "physics_worker.py", "--engine", engine,
                "--connect", str(listener.getsockname()[1])]
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, cwd=Path(__file__).parent,
                                stdout=subprocess.DEVNULL, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            proc.stdin.write(token)
            proc.stdin.close()
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(10)
                check(secrets.compare_digest(read_exact(peer, 32), token), "Worker authentication")
                yield peer
        finally:
            try:
                proc.wait(timeout=45)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=10)
        check(proc.returncode == 0, f"Worker exit {proc.returncode}")


class Physics:
    def __init__(self, sock, run, worker, cfg, engine, manifest, scene=None):
        self.rpc = Client(sock, run, worker)
        self.n = cfg["clock"]["ticks_per_window"]
        self.hz = cfg["clock"]["physics_hz"]
        self.names = list(scene["tracks"] if scene else SCENE)
        scene_hash = digest(scene) if scene else SCENE_HASH
        sock.settimeout(240)
        ready = self.rpc.call("open", payload=dict(
            manifest_id=manifest, scene_sha256=scene_hash, engine=engine, engine_version=VERSIONS[engine],
            physics_hz=self.hz, ticks_per_window=self.n, frame=cfg["frame"], seed=cfg["seed"],
            config=dict(cfg["profile"],worker_signature=worker_signature()) if scene else {"scene_id": cfg["profile"]["scene_id"]}))
        self.base = ready["base_tick"]
        check(ready["manifest_id"] == manifest and type(self.base) is int and self.base >= 0, "Handshake")
        sock.settimeout(120 if cfg["profile"].get("render_only") else 15)
        self.last = None

    def heartbeat(self, expected):
        import time
        t = time.perf_counter()
        state = self.rpc.call("ping")
        check(state==dict(next=expected,pending=False),"Worker out of sync")
        return (time.perf_counter()-t)*1000

    def render(self, frame):
        result = self.rpc.call("render",payload={k:frame[k] for k in ("k","poses","cargo")})
        check(result["tick"]==frame["k"]*self.n and result["jpeg"].startswith("/9j/"),"Camera response")
        return result["jpeg"]

    def on_boundary(self, context):
        self.interval = tuple(context[k] for k in ("step_id", "t0_ns", "t1_ns"))

    def step(self, inputs):
        result = self.rpc.call("advance", self.interval, {"ticks": self.n, "commands": []})
        start = self.interval[0] * self.n
        check(result["end_tick"] == self.base + start + self.n, "Engine step")
        rows = result["poses"]
        expected = [(i, name) for i in range(start, start + self.n + 1) for name in self.names]
        check([(r["tick"], r["body_id"]) for r in rows] == expected, "Pose sequence")
        for r in rows:
            check(r["time_ns"] == boundary(r["tick"], self.hz) and len(r["p_m"]) == 3
                  and len(r["q_wxyz"]) == 4 and abs(math.hypot(*r["q_wxyz"]) - 1) < 1e-5, "Pose")
        if self.last is not None:
            check(self.last == rows[:len(self.names)], "Inconsistent endpoint")
        self.last = rows[-len(self.names):]

        return {"poses": rows}

    def commit(self):
        self.rpc.call("commit", self.interval)

    def finish_session(self,exc_type,exc,tb):
        # ExitStack closes the socket next. A broken transport cannot acknowledge
        # a close RPC, and a second failure would obscure the original error.
        if isinstance(exc,(ConnectionError,TimeoutError,ssl.SSLError)):
            return
        try:
            self.close()
        except (OSError,RuntimeError,ValueError) as close_error:
            if exc is None:
                raise
            exc.add_note(f"Worker close also failed: {close_error}")

    def close(self):
        self.rpc.call("close")
