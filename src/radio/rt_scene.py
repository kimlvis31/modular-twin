"""Convert the project's authored warehouse primitives and motion into RF meshes."""
from dataclasses import dataclass
from math import cos, sin, radians
from pxr import Usd, UsdGeom
import numpy as np

from environments.warehouse.base import ROOF, SITES
from environments.warehouse.hour import pose_at
from environments.warehouse.hour_export import load_hour
from environments.warehouse.usd_assets import LIB, HIDE, hashes, load_pose, stock_poses, tag_mount, cargo_asset, FPS, SWING, Gait

# Assumed thin-layer equivalents in metres. Body is a lossy sensitivity proxy.
MATERIALS = {"floor": ("concrete", .2), "wall": ("concrete", .14),
             "partition": ("plasterboard", .055), "window": ("glass", .01),
             "ceiling": ("concrete", .15), "steel": ("metal", .02),
             "load": ("wood", .08), "body": ("proxy", .12)}
QUAD = ((0, 1, 2), (0, 2, 3))
CUBE = ((0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7))


@dataclass
class Mesh:
    vertices: np.ndarray
    faces: np.ndarray
    owners: tuple
    immutable: bool = False


class Builder:
    """Group triangles by material but retain a stable component ID per primitive."""
    def __init__(self):
        self.parts = {}

    def add(self, material, name, center, size, yaw=0):
        x, y, z = center
        a, b, h = (u / 2 for u in size)
        c, s = cos(radians(yaw)), sin(radians(yaw))
        vertices, faces, owners = self.parts.setdefault(material, ([], [], []))
        offset = len(vertices)
        if b == 0:
            corners = [(-a,0,-h), (a,0,-h), (a,0,h), (-a,0,h)]
        else:
            corners = [(i,j,k) for k in ((-h,h) if h else (0,))
                       for i,j in ((-a,-b),(a,-b),(a,b),(-a,b))]
        for i,j,k in corners:
            vertices.append((x+c*i-s*j, y+s*i+c*j, z+k))
        for face in (QUAD if len(corners)==4 else CUBE):
            faces.append(tuple(i+offset for i in face))
            owners.append(name)

    def meshes(self):
        return {k: Mesh(np.asarray(v, 'f'), np.asarray(f, 'uint32'), tuple(ids))
                for k,(v,f,ids) in self.parts.items()}


UNIT = np.array([(x,y,z) for z in (-.5,.5) for x,y in ((-.5,-.5),(.5,-.5),(.5,.5),(-.5,.5))])


def geometry(prim):
    """Local triangles in metres before the composed USD transform."""
    if prim.IsA(UsdGeom.Cube):
        return UNIT * prim.GetAttribute("size").Get(), CUBE
    n = 12
    if prim.IsA(UsdGeom.Cylinder) and prim.GetAttribute("axis").Get()=="Z":
        half = prim.GetAttribute("height").Get()/2
        rings = [(1,-half),(1,half)]
    elif prim.IsA(UsdGeom.Sphere):
        rings = [(cos(a),sin(a)) for a in np.linspace(-np.pi/2,np.pi/2,7)[1:-1]]
    else:
        raise ValueError(f"Unsupported RF primitive {prim.GetPath()}")
    r = prim.GetAttribute("radius").Get()
    points = [(r*w*cos(a),r*w*sin(a),z*r if len(rings)>2 else z)
              for w,z in rings for a in np.arange(n)*(2*np.pi/n)]
    k = len(points)
    h = r if len(rings)>2 else half
    points.extend([(0,0,-h),(0,0,h)])
    faces = []
    for i in range(n):
        j = (i+1)%n
        faces.extend([(k,j,i),(k+1,k-n+i,k-n+j)])
        for a in range(0,k-n,n):
            faces.extend([(a+i,a+j,a+n+j),(a+i,a+n+j,a+n+i)])
    return np.array(points),faces


def parts(path, hidden=(), joints=None, wheels=False):
    stage = Usd.Stage.Open(str(path))
    if UsdGeom.GetStageMetersPerUnit(stage)!=1 or UsdGeom.GetStageUpAxis(stage)!="Z":
        raise ValueError(f"Expected metre-scale Z-up asset {path.name}")
    cache = UsdGeom.XformCache()
    root = stage.GetDefaultPrim()
    with Usd.EditContext(stage,stage.GetSessionLayer()):
        for name in hidden:
            child = root.GetChild(name)
            if child:
                child.SetActive(False)
    for prim in Usd.PrimRange(root,Usd.TraverseInstanceProxies()):
        name = str(prim.GetPath().MakeRelativePath(root.GetPath()))
        group = name.split("/")[0]
        if joints is not None and group=="Body" and name=="Body/"+prim.GetName() and prim.GetName() in SWING:
            joints[prim.GetName()] = np.array(cache.GetLocalToWorldTransform(prim))
        if name=="Body/Tag":
            if not np.allclose(cache.GetLocalToWorldTransform(prim).ExtractTranslation(),
                               tag_mount(),rtol=0,atol=1e-8):
                raise ValueError("Worker tag and controller mount differ")
        wheel = wheels and name.startswith(("Chassis/Steer","Chassis/Drive")) and prim.IsA(UsdGeom.Cylinder)
        if not (prim.GetAttribute("rf:occluder").Get() or
                (wheel and any(p.name=="tyre" for p in prim.GetRelationship("material:binding").GetTargets())) or
                (group=="Slab" and prim.IsA(UsdGeom.Cube))):
            continue
        targets = prim.GetRelationship("material:binding").GetTargets()
        points,faces = geometry(prim)
        mat = np.asarray(cache.GetLocalToWorldTransform(prim))
        yield name,group,targets[0].name if targets else None,points@mat[:3,:3]+mat[3,:3],faces


class Instances:
    def __init__(self):
        self.buckets = {}

    def add(self, material, owner, points, faces):
        vertices,triangles,owners,offset = self.buckets.setdefault(material,[[],[],[],0])
        vertices.append(points)
        triangles.append(np.asarray(faces,dtype="uint32")+offset)
        owners.extend([owner]*len(faces))
        self.buckets[material][3] += len(points)

    def meshes(self):
        return {key:Mesh(np.concatenate(v).astype("f"),np.concatenate(f),tuple(ids))
                for key,(v,f,ids,_) in self.buckets.items()}


def model(asset,joints=None):
    meshes = list(parts(LIB/"library"/(asset+".usda"),joints=joints))
    if not meshes:
        raise ValueError(f"Missing RF geometry for {asset}")
    return [(name,points,faces) for name,_,_,points,faces in meshes]


def place(batch,geometry,material,owner,origin,yaw=0,lift=0):
    c,s = cos(radians(yaw)),sin(radians(yaw))
    rot = np.array(((c,s,0),(-s,c,0),(0,0,1)))
    for name,points,faces in geometry:
        vertices = points@rot+origin
        if lift and name.startswith("Chassis/Lift/"):
            vertices[:,2] += lift
        key = owner if material=="body" else owner+"."+name
        batch.add(material,key,vertices,faces)


class WorkerMesh:
    """Cache the bind pose and joint-local vertices, preserving triangle IDs."""
    def __init__(self):
        transforms = {}
        pieces = model("Worker",transforms)
        points,triangles = [],[]
        indices = {joint:[] for joint in SWING}
        offset = 0
        for name,vertices,faces in pieces:
            points.append(vertices)
            triangles.append(np.asarray(faces,dtype="uint32")+offset)
            joint = name.split("/")[1]
            if joint in indices:
                indices[joint].extend(range(offset,offset+len(vertices)))
            offset += len(vertices)
        self.bind = np.concatenate(points)
        self.faces = np.concatenate(triangles)
        self.joints = []
        for joint,ids in indices.items():
            if not ids or joint not in transforms:
                raise ValueError(f"Missing RF geometry for {joint}")
            matrix = transforms[joint]
            ids = np.asarray(ids)
            basis,pivot = matrix[:3,:3],matrix[3,:3]
            local = (self.bind[ids]-pivot)@np.linalg.inv(basis)
            self.joints.append((ids,local,basis,pivot,SWING[joint]))

    def pose(self,phase):
        if not phase:
            return self.bind
        points = self.bind.copy()
        for ids,local,basis,pivot,angle in self.joints:
            a = radians(angle*phase)
            c,s = cos(a),sin(a)
            # USD row vectors, local Y rotation before the joint's parent transform.
            rotation = np.array(((c,0,-s),(0,1,0),(s,0,c)))
            points[ids] = local@(rotation@basis)+pivot
        return points

    def add(self,batch,worker,p,phase):
        c,s = cos(radians(p[2])),sin(radians(p[2]))
        yaw = np.array(((c,s,0),(-s,c,0),(0,0,1)))
        batch.add("body",worker,self.pose(phase)@yaw+(p[0],p[1],0.),self.faces)


def facility(source,usd,split=False):
    batch = Instances()
    slabs = []
    roof = 0.
    for name,group,shade,points,faces in parts(usd,HIDE[source["site"]]):
        if group=="Slab" and shade=="concrete":
            slabs.append((name,points[4:]))
        elif group in ("Shell","Building"):
            material = {"trim":"partition","mint":"window"}.get(shade,"wall")
            # Thin-layer RT materials have their own thickness. Use one mid-plane.
            a,b = points[1]-points[0],points[3]-points[0]
            indices = ([0,1,5,4],[3,2,6,7]) if a@a>b@b else ([1,2,6,5],[0,3,7,4])
            batch.add(material,name,(points[indices[0]]+points[indices[1]])/2,QUAD)
            roof = max(roof,points[:,2].max())
        elif group in ("Docks","Shelves"):
            batch.add("steel",name,points,faces)
        else:
            raise ValueError(f"Unmapped RF component {name}")
    if not slabs or not roof:
        raise ValueError("Missing warehouse floor or perimeter")
    for name,top in slabs:
        batch.add("floor",name,top,QUAD)
        # No roof mesh in the open-top visual asset.
        lid = top.copy()
        lid[:,2] = roof
        batch.add("ceiling","roof_"+name,lid,QUAD)
    stock = {}
    for cell,asset,xyz in stock_poses(source):
        if asset not in stock:
            stock[asset] = model(asset)
        for part in stock[asset]:
            material = "payload" if split and not part[0].startswith("Base/") else "load"
            place(batch,[part],material,cell,xyz)
    return batch.meshes()


def mounted(pose, xyz):
    x,y,heading,_ = pose
    c,s = cos(radians(heading)),sin(radians(heading))
    u,v,z = xyz
    return (x+c*u-s*v, y+s*u+c*v, z)


class MovingGroup:
    """One topology per visible object list. Never mutate an earlier frame."""
    def __init__(self, pieces, body=None):
        self.body = body
        self.bind = np.concatenate([points for _,points,_ in pieces])
        indices, labels, lift = [], [], []
        offset = 0
        for name,points,faces in pieces:
            indices.append(np.asarray(faces,dtype="uint32")+offset)
            labels.extend([name]*len(faces))
            lift.extend([name.startswith("Chassis/Lift/")]*len(points))
            offset += len(points)
        self.indices = np.concatenate(indices)
        self.labels = tuple(labels)
        self.lift = np.asarray(lift)
        self.names = None

    def mesh(self, poses):
        # Values are immutable (x, y, z, yaw, phase or lift) tuples.
        names = tuple(poses)
        if names != self.names:
            self.faces = np.concatenate([self.indices+i*len(self.bind) for i in range(len(names))])
            self.owners = tuple(n if self.body else n+"."+label for n in names for label in self.labels)
            self.previous = {}
            self.names = names
        changed = [i for i,n in enumerate(names) if self.previous.get(n)!=poses[n]]
        if not changed:
            return self.last
        values = [poses[names[i]] for i in changed]
        points = np.broadcast_to(self.bind,(len(changed),*self.bind.shape))
        if self.body:
            points = points.copy()
            for i,p in enumerate(values):
                if p[4]:
                    points[i] = self.body.pose(p[4])
        angles = [radians(p[3]) for p in values]
        matrices = np.array([((cos(a),sin(a),0),(-sin(a),cos(a),0),(0,0,1)) for a in angles])
        vertices = points @ matrices + np.asarray([p[:3] for p in values])[:,None,:]
        if self.lift.any():
            vertices[:,self.lift,2] += np.asarray([p[4] for p in values])[:,None]
        if len(changed)==len(names):
            full = vertices.astype("f")
        else:
            full = self.last.vertices.reshape(len(names),-1,3).copy()
            full[changed] = vertices
        self.previous = poses.copy()
        full.setflags(write=False)
        self.faces.setflags(write=False)
        self.last = Mesh(full.reshape(-1,3),self.faces,self.owners,immutable=True)
        return self.last


class Warehouse:
    def __init__(self, folder, source=None, detailed=False):
        self.source = s = load_hour(folder) if source is None else source
        if s["site"] != SITES[folder.name] or not np.allclose(s['anchors_m'],ROOF):
            raise ValueError("Expected a four-anchor base schedule")
        asset = LIB / (s["site"]+'.usda')
        from common.protocol import digest
        self.hashes = dict(schedule=digest(s),assets=hashes(s["site"]),openusd=list(Usd.GetVersion()))
        self.static = facility(s,asset,detailed)
        self.truck = model("Forklift")
        self.worker = WorkerMesh()
        self.gaits = {name:Gait(track) for name,track in s["people"].items()}
        self.hashes["gait"] = "usd-walk-v1"
        self.load = model(cargo_asset(s["site"]))
        self.tag = tag_mount()
        self.fleet = MovingGroup(self.truck)
        self.humans = MovingGroup([("",self.worker.bind,self.worker.faces)],self.worker)
        self.cargo = {"load":MovingGroup(self.load)}
        if detailed:
            self.cargo = {}
            for kind in ("load","payload"):
                pieces = [p for p in self.load if p[0].startswith("Base/")==(kind=="load")]
                if pieces:
                    self.cargo[kind] = MovingGroup(pieces)

    def frame(self, ns, motion=None):
        t = ns / 1e9
        if not 0 <= t < self.source['duration_s']:
            raise ValueError("Outside schedule")
        trucks,people,loads,radios = {},{},{},{}
        for truck,frames in self.source['tracks'].items():
            p = motion["actors"][truck] if motion is not None else pose_at(frames,t)
            for i,pos in enumerate(self.source['anchors_m'],1):
                radios[f"{truck}.A{i}"] = (mounted(p,pos), radians(p[2]))
            trucks[truck] = (p[0],p[1],0.,p[2],p[3])
        for worker,frames in self.source["people"].items():
            p = motion["actors"][worker] if motion is not None else pose_at(frames,t)
            radios[worker+".T1"] = (mounted(p,self.tag),radians(p[2]))
            # Absolute TX time, independent of vehicle clocks and processing order.
            people[worker] = (p[0],p[1],0.,p[2],self.gaits[worker].phase(ns*FPS/1e9))
        for name,track in self.source["load_tracks"].items():
            pose = load_pose(track,motion["loads"][name] if motion is not None else t)
            if pose:
                loads["cargo_"+name] = (*pose,0.)
        meshes = {"steel":self.fleet.mesh(trucks),"body":self.humans.mesh(people)}
        if loads:
            meshes.update({k:g.mesh(loads) for k,g in self.cargo.items()})
        return meshes,radios
