"""Standalone physics worker. Run locally via main.py or listen with mutual TLS."""

import argparse
import socket
import ssl
import sys

from twin_wire import boundary, check, digest, serve

# Metric coordinates, full box sizes and velocities in m/s.
SCENE = {
    "forklift": ([-3., 0., .75], [1.6, .8, 1.5], [3., 0., 0.]),
    "worker": ([0., 2., .9], [.45, .45, 1.8], [0., -.5, 0.]),
}
MOUNTS = {"front": [.45, 0., .35], "tag": [0., 0., .2]}
FRAME = dict(id="map", up="+Z", handedness="right", length="m", angle="rad", quaternion="wxyz")
SCENE_HASH = digest([SCENE, MOUNTS, FRAME])
VERSIONS = {"isaac": "6.3.0", "linear": "1"}


class Motion:
    def __init__(self, cfg):
        self.hz = cfg["physics_hz"]
        self.tick = self.base = 0

    def read(self, name):
        p, size, v = SCENE[name]
        return [x + speed * self.tick / self.hz for x, speed in zip(p, v)], [1., 0., 0., 0.]

    def step(self):
        self.tick += 1

    def sample(self):
        for name in SCENE:
            p, q = self.read(name)
            yield dict(body_id=name, tick=self.tick, time_ns=boundary(self.tick, self.hz),
                       p_m=p, q_wxyz=q)

    def advance(self, n):
        records = list(self.sample())
        for _ in range(n):
            self.step()
            records.extend(self.sample())
        return dict(end_tick=self.base + self.tick, poses=records)

    def close(self):
        pass


class Isaac(Motion):
    def __init__(self, cfg):
        super().__init__(cfg)
        from isaacsim import SimulationApp
        self.app = SimulationApp({"headless": True, "multi_gpu": False})
        try:
            self.setup()
        except BaseException:
            self.close()
            raise

    def setup(self):
        import numpy as np
        from isaacsim.core.api import World
        from isaacsim.core.api.objects import DynamicCuboid

        self.world = World(stage_units_in_meters=1.0, physics_dt=1 / self.hz,
                           rendering_dt=1 / self.hz, backend="numpy", device="cpu")
        self.world.get_physics_context().set_gravity(0.0)
        self.boxes = {}
        for name, (p, size, v) in SCENE.items():
            box = DynamicCuboid(prim_path="/World/" + name, name=name, size=1.0,
                                position=np.array(p), scale=np.array(size))
            self.boxes[name] = self.world.scene.add(box)
        self.world.reset()
        for name, box in self.boxes.items():
            p, size, v = SCENE[name]
            box.set_world_pose(position=np.array(p))
            box.set_linear_velocity(np.array(v))
        self.base = int(self.world.current_time_step_index)

    def read(self, name):
        p, q = self.boxes[name].get_world_pose()
        return p.tolist(), q.tolist()

    def step(self):
        self.world.step(render=False)
        self.tick += 1
        check(self.world.current_time_step_index == self.base + self.tick, "Tick mismatch")

    def close(self):
        self.app.close()


def worker_signature():
    from pathlib import Path
    base = Path(__file__).resolve().parent
    return digest([(name,(base/name).read_text(encoding="utf8")) for name in
                   ("physics_worker.py","twin_wire.py","warehouse/stage.py","warehouse/routes.py",
                    "warehouse/camera.py","warehouse/sources.py","warehouse/motion.py","warehouse/geometry.py")])


def factory(engine):
    def create(data):
        check(data["engine"] == engine and data["engine_version"] == VERSIONS[engine], "Engine")
        check(data["frame"] == FRAME, "Frame")
        if engine == "isaac":
            from pathlib import Path
            import os
            version = (Path(os.environ["ISAAC_PATH"]) / "VERSION").read_text().strip()
            check(version.split("-")[0] == VERSIONS[engine], "Isaac version")
        if data["config"].get("scene_id") == "a03":
            check(data["config"].get("worker_signature")==worker_signature(),"Worker code mismatch")
            from warehouse.stage import Replay
            return Replay(data)
        check(data["scene_sha256"] == SCENE_HASH and data["config"] == {"scene_id": "crossing"}, "Scene")
        return Isaac(data) if engine == "isaac" else Motion(data)
    return create


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--engine", choices=VERSIONS, required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--connect", type=int)
    group.add_argument("--listen")
    p.add_argument("--port", type=int, default=5607)
    p.add_argument("--ca")
    p.add_argument("--cert")
    p.add_argument("--key")
    p.add_argument("--client-name")
    p.add_argument("--sessions",type=int,default=1)
    args = p.parse_args()
    sys.argv[:] = [sys.argv[0]]
    if args.connect:
        token = sys.stdin.buffer.read(32)
        check(len(token) == 32, "Missing token")
        with socket.create_connection(("127.0.0.1", args.connect), timeout=15) as sock:
            sock.sendall(token)
            sock.settimeout(300)
            try:
                serve(sock, factory(args.engine))
            except ConnectionError as exc:
                print("Local controller disconnected:",type(exc).__name__,file=sys.stderr)
    else:
        check(all([args.ca, args.cert, args.key, args.client_name]), "mTLS settings required")
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=args.ca)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_cert_chain(args.cert, args.key)
        with socket.create_server((args.listen, args.port)) as listener:
            check(args.sessions>=1,"Expected positive session count")
            print("Worker listening",listener.getsockname()[1],flush=True)
            for _ in range(args.sessions):
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(300)
                    peer.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
                    try:
                        with ctx.wrap_socket(peer, server_side=True) as sock:
                            check(("DNS", args.client_name) in sock.getpeercert()["subjectAltName"], "Client identity")
                            serve(sock, factory(args.engine))
                    except (ConnectionError,TimeoutError,ssl.SSLError) as exc:
                        print("Session interrupted:",type(exc).__name__,file=sys.stderr)


if __name__ == "__main__":
    main()
