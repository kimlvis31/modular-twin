"""Reference linear and Isaac Sim motion backends."""
from common.contracts import SCENE
from common.protocol import boundary, check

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
