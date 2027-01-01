"""Lockstep session and validation for local and remote physics."""
import math
import ssl
from common.contracts import SCENE, SCENE_HASH
from common.protocol import Client, boundary, check, digest
from common.version import VERSIONS, worker_signature


def restored_pose(saved,current):
    """Allow only floating-point roundoff in heading after a host change."""
    if len(saved)!=len(current):
        return False
    for before,after in zip(saved,current):
        rotation = before["q_wxyz"]
        if (before!=dict(after,q_wxyz=rotation) or
                any(abs(x-y)>1e-14 for x,y in zip(rotation,after["q_wxyz"],strict=True))):
            return False
    return True


class Physics:
    def __init__(self, sock, run, worker, cfg, engine, manifest, scene=None):
        self.rpc = Client(sock, run, worker)
        self.n = cfg["clock"]["ticks_per_window"]
        self.hz = cfg["clock"]["physics_hz"]
        self.names = list(scene["tracks"] if scene else SCENE)
        self.interactive = bool(cfg["profile"].get("interactive"))
        if self.interactive:
            self.names.sort()
        scene_hash = digest(scene) if scene else SCENE_HASH
        sock.settimeout(240)
        ready = self.rpc.call("open", payload=dict(
            manifest_id=manifest, scene_sha256=scene_hash, engine=engine, engine_version=VERSIONS[engine],
            physics_hz=self.hz, ticks_per_window=self.n, frame=cfg["frame"], seed=cfg["seed"],
            worker_signature=worker_signature(),
            config=dict(cfg["profile"]) if scene else {"scene_id": cfg["profile"]["scene_id"]}))
        self.base = ready["base_tick"]
        check(ready["manifest_id"] == manifest and type(self.base) is int and self.base >= 0, "Handshake")
        sock.settimeout(120 if cfg["profile"].get("render_only") or self.interactive else 15)
        self.last = None
        self.restoring = self.interactive and bool(cfg["profile"].get("resume_step"))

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
        commands = inputs if self.interactive else []
        result = self.rpc.call("advance", self.interval, {"ticks": self.n, "commands": commands})
        if self.interactive:
            check(digest(result.get("applied"))==digest(commands),"Missing control acknowledgement")
            self.applied = result["applied"]
            self.drive_state = result["drive_state"]
            check(self.drive_state["tick"]==(self.interval[0]+1)*self.n,"Drive clock mismatch")
        start = self.interval[0] * self.n
        check(result["end_tick"] == self.base + start + self.n, "Engine step")
        rows = result["poses"]
        expected = [(i, name) for i in range(start, start + self.n + 1) for name in self.names]
        check([(r["tick"], r["body_id"]) for r in rows] == expected, "Pose sequence")
        for r in rows:
            check(r["time_ns"] == boundary(r["tick"], self.hz) and len(r["p_m"]) == 3
                  and len(r["q_wxyz"]) == 4 and abs(math.hypot(*r["q_wxyz"]) - 1) < 1e-5, "Pose")
        if self.last is not None:
            current = rows[:len(self.names)]
            if self.restoring:
                check(restored_pose(self.last,current),"Inconsistent restored endpoint")
                rows[:len(self.names)] = self.last
                self.restoring = False
            else:
                check(self.last == current, "Inconsistent endpoint")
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
