"""Offline diagnostics in the RT interpreter. No sensor or control outputs."""
from collections import Counter
import math

import fcl
import numpy as np
from pxr import Usd, UsdGeom

from radio.rt_scene import (LIB, MATERIALS, FPS, model, parts, pose_at, mounted,
                            load_pose, cargo_asset, HIDE)


def convex(vertices, faces):
    # Each authored piece is convex. Never hull a whole articulated actor.
    polygons = np.c_[np.full(len(faces),3),faces].ravel()
    return fcl.CollisionObject(fcl.Convex(vertices,len(faces),polygons))


def nearest(first,second):
    a,b = first[1],second[1]
    result = fcl.DistanceResult()
    gap = fcl.distance(a,b,fcl.DistanceRequest(enable_nearest_points=True),result)
    if gap > 0:
        return dict(clearance_m=gap,witness_m=[p.tolist() for p in result.nearest_points])
    contact = fcl.CollisionResult()
    fcl.collide(a,b,fcl.CollisionRequest(num_max_contacts=1,enable_contact=True),contact)
    return dict(clearance_m=0.,contact_m=contact.contacts[0].pos.tolist() if contact.contacts else None)


def pieces(mesh):
    bounds = []
    objects = []
    for name,p,f in mesh:
        bounds.append([p.min(0),p.max(0)])
        objects.append((name,convex(p,f)))
    return np.asarray(bounds),objects


def distance(left,right,limit):
    a,objects = left
    b,people = right
    delta = np.maximum(0,np.maximum(a[:,None,0]-b[:,1],b[:,0]-a[:,None,1]))
    lower = np.linalg.norm(delta,axis=-1).ravel()
    best = None
    for k in np.argsort(lower,kind="stable"):
        if lower[k]>limit:
            break
        i,j = divmod(int(k),len(people))
        record = nearest(objects[i],people[j])
        if record["clearance_m"]<=limit:
            limit = record["clearance_m"]
            best = dict(record,part=objects[i][0],body_part=people[j][0])
            if not limit:
                break
    return best


def placed(mesh,pose):
    x,y,z,yaw,lift = pose
    c,s = math.cos(math.radians(yaw)),math.sin(math.radians(yaw))
    rot = np.array(((c,s,0),(-s,c,0),(0,0,1)))
    for name,p,f in mesh:
        dz = lift if name.startswith("Chassis/Lift/") else 0.
        yield name,p@rot+(x,y,z+dz),f


def inventory(asset,hidden,contact):
    stage = Usd.Stage.Open(str(asset))
    usage = {}
    for prim in Usd.PrimRange(stage.GetDefaultPrim(),Usd.TraverseInstanceProxies()):
        if not prim.IsA(UsdGeom.Gprim):
            continue
        key = str(prim.GetPath().MakeRelativePath(stage.GetDefaultPrim().GetPath()))
        enabled = key.split("/")[0] not in hidden
        rf = enabled and (prim.GetAttribute("rf:occluder").Get() or
                          (key.startswith("Slab/") and prim.IsA(UsdGeom.Cube)))
        usage[key] = [int(enabled),int(bool(rf)),int(key in contact),
                      int("PhysicsCollisionAPI" in prim.GetAppliedSchemas())]
    return usage


def audit_mesh(mesh):
    v = mesh.vertices[mesh.faces].astype(float)
    normals = np.cross(v[:,1]-v[:,0],v[:,2]-v[:,0])
    if not np.isfinite(v).all() or np.any(np.linalg.norm(normals,axis=1)<1e-10):
        raise ValueError("Degenerate or non-finite RF geometry")
    keys = Counter(tuple(sorted(map(tuple,points))) for points in v)
    return dict(owners=len(set(mesh.owners)),triangles=len(v),
                duplicate_triangles=sum(n-1 for n in keys.values()))


class Survey:
    def __init__(self,world,detail):
        self.world = world
        self.source = s = world.source
        self.materials = dict(MATERIALS,payload=(detail["cargo_material"],MATERIALS["load"][1]))
        self.truck = [(n,p,f) for n,_,_,p,f in parts(LIB/"library/Forklift.usda",wheels=True)]
        self.body = model("Worker")
        self.cargo = [e for e in s["events"] if e["leg"]!="pick"]
        assets = {name:inventory(LIB/"library"/(name+".usda"),(),{p[0] for p in mesh})
                  for name,mesh in (("Forklift",self.truck),("Worker",self.body),
                                    (cargo_asset(s["site"]),world.load))}
        site = s["site"]
        assets[site] = inventory(LIB/(site+".usda"),HIDE[site],set())
        self.audit = dict(fcl=fcl.__version__,units="m Z-up",artifacts=assets,
            columns=["enabled_visual","rf","part_distance","usd_collision_api"],
            material_layers_m=self.materials,static={k:audit_mesh(m) for k,m in world.static.items()},
            assumptions=["Synthetic ceiling","Wheel dielectric unknown, contact only",
                         "Body proxy epsilon_r 35, conductivity 4 S/m","Unmeasured layer thicknesses"],
            mounts_m=dict(roof=s["anchors_m"],tag=world.tag),binding="USD walk and load clocks",
            interval="60 Hz plus midpoint and refined near-contact samples, not continuous collision detection")
        # Check the local phase centers against composed convex components.
        self.audit["mount_checks"] = self.mounts()

    def human(self,phase):
        points = self.world.worker.pose(phase)
        offset = 0
        for name,p,f in self.body:
            yield name,points[offset:offset+len(p)],f
            offset += len(p)

    def mounts(self):
        result = {}
        for key,point,meshes in [("tag",self.world.tag,[list(self.human(v)) for v in (-1,0,1)])]+[
                (f"A{i}",p,[self.truck]) for i,p in enumerate(self.source["anchors_m"],1)]:
            center = fcl.CollisionObject(fcl.Sphere(1e-7),fcl.Transform(np.array(point,dtype=float)))
            gap,name = min((fcl.distance(center,convex(p,f)),name) for mesh in meshes for name,p,f in mesh)
            result[key] = dict(part=name,gap_m=gap,inside=gap<=0)
        return result

    def velocities(self,event,positions):
        ns = event["scene_ns"]
        delta,frame = event.get("velocity_sample",(-1_000_000 if ns>=1_000_000 else 1_000_000,None))
        result = {}
        for key,pos in positions.items():
            name,radio = key.split(".")
            tag = radio.startswith("T")
            mount = self.world.tag if tag else self.source["anchors_m"][int(radio[1:])-1]
            prev = (frame["actors"][name] if frame else
                    pose_at(self.source["people" if tag else "tracks"][name],(ns+delta)/1e9))
            result[key] = [(a-b)*1e9/delta for a,b in zip(mounted(prev,mount),pos)]
        return result

    def sample(self,ns,actors,clocks,result):
        s = self.source
        t = ns/1e9
        trucks = list(s["tracks"])
        workers = list(s["people"])
        if actors is None:
            actors = {k:pose_at(v,t) for group in ("tracks","people") for k,v in s[group].items()}
        centers = np.asarray([actors[k][:2] for k in trucks+workers])
        d = np.linalg.norm(centers[:len(trucks),None]-centers[len(trucks):],axis=2)
        # Authored vehicle, raised cargo and swinging worker planar radii.
        freight = {}
        for e in self.cargo:
            key = str(e["cargo"])
            clock = clocks[key] if clocks else t
            if e["picked_s"]<=clock<e["dropped_s"]:
                cargo = load_pose(s["load_tracks"][key],clock)
                if cargo:
                    freight[e["truck"]] = (key,cargo)
        cache = {}
        # Offline evaluation may request all pairs within a surface radius.
        radius = getattr(self,"search_radius",None)
        for k in np.argsort(d.ravel(),kind="stable"):
            i,j = divmod(int(k),len(workers))
            best = result.get("minimum",{}).get("clearance_m",math.inf)
            bound = radius if radius is not None else best
            if d[i,j]>bound+4.:
                break
            truck,person = trucks[i],workers[j]
            if truck not in cache:
                x,y,yaw,lift = actors[truck]
                mesh = list(placed(self.truck,(x,y,0,yaw,lift)))
                if truck in freight:
                    key,pose = freight[truck]
                    mesh.extend(("cargo_"+key+"/"+name,p,f) for name,p,f in placed(self.world.load,(*pose,0)))
                cache[truck] = pieces(mesh)
            if person not in cache:
                x,y,yaw,_ = actors[person]
                phase = self.world.gaits[person].phase(ns*FPS/1e9)
                cache[person] = pieces(placed(self.human(phase),(x,y,0,yaw,0)))
            record = distance(cache[truck],cache[person],bound)
            if record is None:
                continue
            record.update(truck=truck,worker=person,scene_ns=ns,lift_m=actors[truck][3],
                          cargo=freight[truck][0] if truck in freight else None)
            if radius is not None:
                self.observe(record)
            if record["clearance_m"]<best or (record["clearance_m"]==best and ns<result["minimum"]["scene_ns"]):
                result["minimum"] = record
            if not record["clearance_m"]:
                result["contacts"].append(record)
        result["samples"] += 1

    def evaluate(self,times,frames):
        result = dict(samples=0,contacts=[])
        def sample(i,f):
            ns = round(times[i]+f*(times[i+1]-times[i]))
            actors = clocks = None
            if frames:
                a,b = frames[i:i+2]
                actors = {}
                for k,p in a["actors"].items():
                    q = b["actors"][k]
                    values = [x+f*(y-x) for x,y in zip(p,q)]
                    values[2] = p[2]+f*((q[2]-p[2]+180)%360-180)
                    actors[k] = values
                clocks = {k:t+f*(b["loads"][k]-t) for k,t in a["loads"].items()}
            self.sample(ns,actors,clocks,result)
        sample(0,0.)
        for i in range(len(times)-1):
            sample(i,.5)
            sample(i,1.)
            if result.get("minimum",{}).get("clearance_m",math.inf)<.1:
                for j in (1,2,3,5,6,7):
                    sample(i,j/8)
        result["contacts"].sort(key=lambda c:c["scene_ns"])
        return result
