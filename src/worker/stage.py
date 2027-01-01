"""Kinematic USD replay. The discrete route plan owns motion and transfer events."""
from pathlib import Path
import os
import math

from common.protocol import check, digest, boundary
from environments.warehouse.routes import plan, Timeline
from environments.warehouse.sources import DEFAULT_DATA, PROJECT
from environments.warehouse.geometry import blocks, pallet
from environments.warehouse.hour import pose_at
from environments.warehouse.usd_assets import HIDE, LIB, hashes, cargo_asset, stock_poses, load_legs, load_time, load_pose, Gait, SWING, FPS


class LimbPose:
    """Drive the existing USD joints without moving the chest tag or collision hull."""
    def __init__(self, stage, path, frames):
        from pxr import UsdGeom
        self.gait = Gait(frames)
        self.ops = {}
        for joint in SWING:
            prim = stage.GetPrimAtPath(f"{path}/Model/Body/{joint}")
            check(prim, f"Missing worker joint {joint}")
            self.ops[joint] = UsdGeom.Xformable(prim).AddRotateYOp()
        self.previous = None

    def apply(self, timecode):
        phase = self.gait.phase(timecode)
        if phase != self.previous:
            for joint,op in self.ops.items():
                op.Set(SWING[joint]*phase)
            self.previous = phase


class Replay:
    def __init__(self, cfg):
        c = cfg["config"]
        root = Path(os.environ.get("MT_DATASETS", DEFAULT_DATA))
        self.drive = None
        self.site = None
        if c.get("interactive"):
            from environments.warehouse.actuation import Drive
            self.scene = c["recorded_scene"]
            check(not c.get("render_only") and
                  all(n.isidentifier() for n in self.scene["tracks"]) and
                  all(type(e.get("cargo",0)) is int for e in self.scene["events"]), "Invalid live scene")
            self.drive = Drive(self.scene,c["start_s"],cfg["physics_hz"],c["interactive"]["ramp_ticks"])
            self.site = self.scene["schedule"].get("site")
            if self.site:
                check(self.scene.get("usd_assets")==hashes(self.site),"Interactive USD mismatch")
                self.legs = load_legs(self.scene["events"])
        elif c.get("render_only"):
            from environments.warehouse.routes import library_hashes
            self.scene = c["recorded_scene"]
            check(all(k.isidentifier() for k in self.scene["tracks"]) and
                  all(type(e["cargo"]) is int for e in self.scene["events"]),"Invalid replay prim name")
            if "asset_hashes" in self.scene:
                check(library_hashes()==self.scene["asset_hashes"],"Changed USD assets")
        else:
            from environments.warehouse.motion import configure
            self.scene = plan(root,c["fleet"],c["jobs"],c["people"],c.get("assets","procedural"),
                              parking_mode=(c.get("motion") or {}).get("parking","original"))
            configure(self.scene,c.get("motion"))
            if "radio_scene" in c:
                self.scene["radio_scene"] = c["radio_scene"]
        check(digest(self.scene) == cfg["scene_sha256"], "Warehouse data or plan mismatch")
        self.timeline = self.drive or Timeline(self.scene)
        self.start, self.hz = c["start_s"], cfg["physics_hz"]
        self.base = self.tick = 0
        self.app = self.camera = None
        self.capture = c.get("render_only",False)
        self.n = cfg["ticks_per_window"]
        self.offset = self.tick = c.get("resume_step",0)*self.n
        if self.drive and self.offset:
            check("drive_state" in c,"Missing Interactive checkpoint")
            self.drive.restore(c["drive_state"],self.offset)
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

        library = LIB
        external = bool(self.site) or (not self.drive and "asset_hashes" in self.scene)
        def reference(path, file, z=0.):
            prim = UsdGeom.Xform.Define(stage,path)
            check(prim.GetPrim().GetReferences().AddReference(str(library/file)), "USD reference")
            if z:
                prim.AddTranslateOp().Set((0.,0.,z))
            check(prim.GetPrim().GetChildren(), f"Missing geometry {file}")

        if external:
            site = self.site or "A03"
            reference("/World/Facility",site+".usda")
            if site=="A02":
                from pxr import Sdf
                # Compose the static instances in a single layer change.
                layer = Sdf.Layer.CreateAnonymous("inventory.usda")
                lines = ['#usda 1.0','over "World" {']
                for cell,model,xyz in stock_poses(self.scene["schedule"]):
                    path = (library/"library"/(model+".usda")).as_posix()
                    lines.extend([f'def Xform "{cell}" (prepend references = @{path}@',
                                  'instanceable = true) {',f'double3 xformOp:translate = {xyz}',
                                  'uniform token[] xformOpOrder = ["xformOp:translate"]','}'])
                check(layer.ImportFromString("\n".join(lines+["}"])),"Invalid stock layer")
                stage.GetRootLayer().subLayerPaths.append(layer.identifier)
                self.stock_layer = layer
            for child in (*HIDE[site],"Sky","Sun"):
                prim = stage.GetPrimAtPath("/World/Facility/"+child)
                if prim:
                    prim.SetActive(False)
        else:
            source = self.scene.get("schedule",{})
            width,height = source.get("width",97.9),source.get("height",68.2)
            box("/World/Floor", (width/2,height/2,-.05), (width,height,.1), (.32,.36,.42), True)
            for i,(x,y,kind) in enumerate(source.get("racks",[])):
                bottom = 2.06 if kind=="Bridge" else 0.
                box(f"/World/Rack{i}",(x,y,(5.64+bottom)/2),(3.66,1.52,5.64-bottom),(.3,.34,.38))
            colors = {-1:(.12,.16,.19),0:(.15,.22,.25),-3:(.08,.78,.6),-4:(.95,.55,.12)}
            for i,(code,x,y,w) in enumerate(blocks(self.scene["grid"])):
                h = 2.4 if code == -1 else .012
                if self.scene["scene_id"]=="a02":
                    x,y,w = x*1.4/1.1,103.6-(68.2-y)*1.4/1.1,w*1.4/1.1
                box(f"/World/Cell{i}",(x,y,h/2),(w,1.08,h),colors[code],code == -1)

        for i,b in enumerate(self.scene.get("radio_scene",{}).get("screens",[])):
            box(f"/World/Screen{i}",[(u+v)/2 for u,v in zip(b,b[3:])],
                [v-u for u,v in zip(b,b[3:])],(.25,.43,.57))
        self.transforms = {}
        self.lifts = {}
        self.limbs = {}
        schedule = self.scene.get("schedule",{})
        walkers = {self.scene["actor_ids"][key]:frames for key,frames in schedule.get("people",{}).items()}
        self.cargo_visibility = {}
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
                if is_truck:
                    lift = stage.GetPrimAtPath(path+"/Model/Chassis/Lift")
                    check(lift and lift.HasAttribute("xformOp:translate"), "Missing fork carriage")
                    self.lifts[name] = lift.GetAttribute("xformOp:translate")
                elif name in walkers:
                    self.limbs[name] = LimbPose(stage,path,walkers[name])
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
        for cargo in {e["cargo"] for e in self.scene["events"] if "cargo" in e}:
            path = group("cargo"+str(cargo))
            if external:
                reference(path+"/Model","library/"+cargo_asset(self.site)+".usda")
                self.cargo_visibility["cargo"+str(cargo)] = UsdGeom.Imageable(stage.GetPrimAtPath(path)).CreateVisibilityAttr()
                continue
            box(path+"/Pallet",(0,0,.08),(.9,.8,.16),(.62,.39,.16))
            box(path+"/Load",(0,0,.51),(.82,.74,.70),(.78,.60,.33))
        if self.capture:
            from worker.camera import ReplayCamera
            self.camera = ReplayCamera(stage)
        self.world.reset()
        self.base = int(self.world.current_time_step_index)

    def sample(self, recorded=None):
        now = self.start + self.tick/self.hz
        poses = {}
        for name in self.scene["tracks"]:
            p,q = recorded[0][name] if recorded else self.timeline.at(name,now)
            if self.app:
                pos, rot = self.transforms[name]
                pos.Set(tuple(p))
                rot.Set(math.degrees(2*math.atan2(q[3],q[0])))
                p = list(pos.Get())
                angle = math.radians(rot.Get())/2
                q = [math.cos(angle),0.,0.,math.sin(angle)]
            poses[name] = (p,q)
        if self.app:
            timecode = self.start*FPS+self.tick*FPS/self.hz
            for pose in self.limbs.values():
                pose.apply(timecode)
            cargo = recorded[1] if recorded else self.timeline.cargo(now)
            loaded = {state for state, _, _ in cargo.values() if state in self.lifts}
            clocks = {n:self.drive.clock(n) for n in self.drive.trucks} if self.site else {}
            for truck, lift in self.lifts.items():
                height = (pose_at(self.drive.tracks[truck],clocks[truck])[3] if self.site
                          else .259 if truck in loaded else 0.)
                lift.Set((0.,0.,float(height)))
            for name,(pos,rot) in self.transforms.items():
                if not name.startswith("cargo"):
                    continue
                if self.site:
                    key = name[5:]
                    track = self.scene["schedule"]["load_tracks"].get(key)
                    item = load_pose(track,load_time(self.legs[key],clocks)) if track else None
                    self.cargo_visibility[name].Set('inherited' if item else 'invisible')
                    pos.Set(item[:3] if item else (0.,0.,-5.))
                    rot.Set(float(item[3]) if item else 0.)
                    continue
                owner,x,y = cargo.get(name[5:], ("hidden",0,0))
                point = pallet(owner,x,y,poses,bool(self.drive) or owner in self.lifts)
                if self.drive and owner in self.drive.trucks:
                    from environments.warehouse.hour import DEAD
                    height = pose_at(self.drive.tracks[owner],self.drive.clock(owner))[3]
                    point = (*point[:2],max(0.,height-DEAD))
                pos.Set(point)
                rot.Set(self.transforms[owner][1].Get() if owner in poses else 0.)
        rows = [dict(tick=self.tick, time_ns=boundary(self.tick,self.hz), body_id=name,
                     p_m=p, q_wxyz=q) for name,(p,q) in poses.items()]

        if self.drive:
            self.drive.annotate(rows)
        return rows

    def render(self, data):
        check(self.capture and self.camera,"Not a rendering session")
        self.tick = data["k"]*self.n
        poses = {p["body_id"]:(p["p_m"],p["q_wxyz"]) for p in data["poses"] if p["tick"]==self.tick}
        check(poses.keys()==self.scene["tracks"].keys(),"Missing recorded pose")
        self.sample((poses,data["cargo"]))
        return dict(tick=self.tick,jpeg=self.camera.capture(self.world,poses["forklift1"][0]))

    def advance(self, n, commands=None):
        check(not self.capture,"Render-only worker")
        poses = self.sample()
        if self.drive:
            brakes = {cmd["body"]:cmd["brake"] for cmd in commands}
        for _ in range(n):
            if self.drive:
                self.drive.advance(brakes)
            self.tick += 1
            poses.extend(self.sample())
            if self.app:
                self.world.step(render=self.view)
                check(int(self.world.current_time_step_index) == self.base + self.tick-self.offset, "Engine clock")
        result = dict(end_tick=self.base+self.tick,poses=poses)
        if self.drive:
            result["applied"] = commands
            result["drive_state"] = self.drive.checkpoint(self.tick)
        return result

    def close(self):
        if self.app:
            try:
                if self.camera:
                    self.camera.close()
            finally:
                self.app.close()
