"""Kinematic USD replay. The discrete route plan owns motion and transfer events."""
from pathlib import Path
import os
import math

from twin_wire import check, digest, boundary
from warehouse.routes import plan, Timeline
from warehouse.sources import DEFAULT_DATA, PROJECT


def blocks(grid):
    for r, row in enumerate(grid):
        c = 0
        while c < len(row):
            start, value = c, row[c]
            while c < len(row) and row[c] == value:
                c += 1
            if value in (-1,0,-3,-4):
                yield value, (start+c)*.55, (61.5-r)*1.1, (c-start)*1.1


class Replay:
    def __init__(self, cfg):
        c = cfg["config"]
        root = Path(os.environ.get("MT_DATASETS", DEFAULT_DATA))
        self.scene = plan(root, c["fleet"], c["jobs"], c["people"], c.get("assets","procedural"))
        check(digest(self.scene) == cfg["scene_sha256"], "Warehouse data or plan mismatch")
        self.timeline = Timeline(self.scene)
        self.start, self.hz = c["start_s"], cfg["physics_hz"]
        self.base = self.tick = 0
        self.app = self.camera = None
        self.capture = c.get("capture")
        if cfg["engine"] == "isaac":
            from isaacsim import SimulationApp
            self.app = SimulationApp({"headless": not c["view"], "multi_gpu": False})
            try:
                self.setup(c["view"])
            except BaseException:
                self.close()
                raise

    def setup(self, view):
        from isaacsim.core.api import World
        import omni.usd
        from pxr import Gf, UsdGeom, UsdPhysics, UsdLux
        self.view = view
        self.world = World(stage_units_in_meters=1., physics_dt=1/self.hz,
                           rendering_dt=1/self.hz, backend="numpy", device="cpu")
        stage = omni.usd.get_context().get_stage()
        UsdLux.DomeLight.Define(stage,"/World/Sky").CreateIntensityAttr(900.)
        if view:
            from isaacsim.core.utils.viewports import set_camera_view
            set_camera_view(eye=[48., 31., 110.], target=[48.,34.,0.])

        def box(path, p, size, color, collision=False):
            cube = UsdGeom.Cube.Define(stage, path)
            cube.CreateSizeAttr(1.)
            cube.AddTranslateOp().Set(Gf.Vec3d(*p))
            cube.AddScaleOp().Set(Gf.Vec3f(*size))
            cube.CreateDisplayColorAttr([Gf.Vec3f(*color)])
            if collision:
                UsdPhysics.CollisionAPI.Apply(cube.GetPrim())

        library = PROJECT/"assets/warehouse"
        external = "asset_hashes" in self.scene
        def reference(path, file, z=0.):
            prim = UsdGeom.Xform.Define(stage,path)
            check(prim.GetPrim().GetReferences().AddReference(str(library/file)), "USD reference")
            if z:
                prim.AddTranslateOp().Set((0.,0.,z))
            check(prim.GetPrim().GetChildren(), f"Missing geometry {file}")

        if external:
            reference("/World/Facility","A03.usda")
            for child in ("Vehicle_01","Inspector_01","Inventory","Sky","Sun"):
                prim = stage.GetPrimAtPath("/World/Facility/"+child)
                if prim:
                    prim.SetActive(False)
        else:
            box("/World/Floor", (48.95,34.1,-.05), (97.9,68.2,.1), (.32,.36,.42), True)
            colors = {-1:(.12,.16,.19),0:(.15,.22,.25),-3:(.08,.78,.6),-4:(.95,.55,.12)}
            for i,(code,x,y,w) in enumerate(blocks(self.scene["grid"])):
                h = 2.4 if code == -1 else .012
                box(f"/World/Cell{i}",(x,y,h/2),(w,1.08,h),colors[code],code == -1)

        self.transforms = {}
        def group(name):
            path = "/World/"+name
            obj = UsdGeom.Xform.Define(stage, path)
            self.transforms[name] = obj.AddTranslateOp(), obj.AddRotateZOp()
            return path

        for name in self.scene["tracks"]:
            path = group(name)
            if external:
                is_truck = name.startswith("forklift")
                reference(path+"/Model","library/"+("Forklift" if is_truck else "Worker")+".usda",
                          -.75 if is_truck else -.9)
                continue
            if name.startswith("forklift"):
                box(path+"/Base",(0,0,-.35),(1.45,.83,.65),(.94,.52,.08))
                box(path+"/Cab",(-.12,0,.28),(.84,.76,.65),(.16,.21,.26))
                box(path+"/Mast",(.64,0,.28),(.1,.7,1.42),(.12,.14,.19))
                for j, y in enumerate((-.24,.24)):
                    box(path+f"/Fork{j}",(1.05,y,-.54),(.81,.10,.07),(.2,.2,.2))
            else:
                box(path+"/Body",(0,0,-.15),(.42,.45,1.35),(.09,.65,.86))
                box(path+"/Head",(0,0,.68),(.32,.32,.32),(.99,.78,.55))
        for cargo in {e["cargo"] for e in self.scene["events"]}:
            path = group("cargo"+str(cargo))
            if external:
                reference(path+"/Model","library/Freight.usda")
                continue
            box(path+"/Pallet",(0,0,.08),(.9,.8,.16),(.62,.39,.16))
            box(path+"/Load",(0,0,.51),(.82,.74,.70),(.78,.60,.33))
        if self.capture:
            from warehouse.camera import ReplayCamera
            self.camera = ReplayCamera(stage)
        self.world.reset()
        self.base = int(self.world.current_time_step_index)

    def sample(self):
        now = self.start + self.tick/self.hz
        poses = {}
        for name in self.scene["tracks"]:
            p,q = self.timeline.at(name,now)
            if self.app:
                pos, rot = self.transforms[name]
                pos.Set(tuple(p))
                rot.Set(math.degrees(2*math.atan2(q[3],q[0])))
                p = list(pos.Get())
                angle = math.radians(rot.Get())/2
                q = [math.cos(angle),0.,0.,math.sin(angle)]
            poses[name] = (p,q)
        if self.app:
            cargo = self.timeline.cargo(now)
            for name,(pos,rot) in self.transforms.items():
                if not name.startswith("cargo"):
                    continue
                owner,x,y = cargo.get(name[5:], ("hidden",0,0))
                z = -5. if owner in ("hidden","shipped") else .02
                if owner in poses:
                    p,q = poses[owner]
                    x,y,z = p[0]+1.1*(1-2*q[3]**2),p[1]+2.2*q[0]*q[3],.24
                pos.Set((x,y,z))
                rot.Set(self.transforms[owner][1].Get() if owner in poses else 0.)
        return [dict(tick=self.tick, time_ns=boundary(self.tick,self.hz), body_id=name,
                     p_m=p, q_wxyz=q) for name,(p,q) in poses.items()]

    def advance(self, n):
        poses = self.sample()
        image = {}
        if self.camera:
            k = self.tick // n
            if k % self.capture["stride"] == 0 or k == self.capture["last"]:
                position = next(p["p_m"] for p in poses if p["body_id"] == "forklift1")
                image = {"camera_tick": self.tick, "jpeg": self.camera.capture(self.world, position)}
        for _ in range(n):
            self.tick += 1
            poses.extend(self.sample())
            if self.app:
                self.world.step(render=self.view)
                check(int(self.world.current_time_step_index) == self.base + self.tick, "Engine clock")
        return dict(end_tick=self.base+self.tick,poses=poses,**image)

    def close(self):
        if self.app:
            try:
                if self.camera:
                    self.camera.close()
            finally:
                self.app.close()
