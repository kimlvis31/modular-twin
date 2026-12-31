"""Warehouse dimensions shared by USD replay, radio geometry and evaluation."""
import bisect
import math
from common.protocol import check
from environments.warehouse.motion import footprint
from environments.warehouse.routes import Timeline


def blocks(grid):
    for r, row in enumerate(grid):
        c = 0
        while c < len(row):
            start, value = c, row[c]
            while c < len(row) and row[c] == value:
                c += 1
            if value in (-1,0,-3,-4):
                yield value, (start+c)*.55, (61.5-r)*1.1, (c-start)*1.1


def attach(scene, cfg):
    from common.contracts import MOUNTS
    scene["radio_scene"] = dict(screens=cfg["screens"],planes=cfg.get("propagation",{}).get("planes",[]),
        mounts={"front":[.62,0,1.40],"tag":[.168,0,.41]} if "asset_hashes" in scene else MOUNTS)


def pallet(owner,x,y,poses,library):
    if owner not in poses:
        return x,y,-5. if owner in ("hidden","shipped") else .02
    p,q = poses[owner]
    offset = 1.69 if library else 1.1
    return p[0]+offset*(1-2*q[3]**2),p[1]+2*offset*q[0]*q[3],.24


def interpolate(a,b,t):
    if a["time_ns"]==t:
        return a
    f = (t-a["time_ns"])/(b["time_ns"]-a["time_ns"])
    check(0<=f<=1,"Packet outside physics samples")
    def angle(row):
        w,_,_,z = row["q_wxyz"]
        return 2*math.atan2(z,w)
    yaw = angle(a)+f*math.remainder(angle(b)-angle(a),2*math.pi)
    return dict(body_id=a["body_id"],time_ns=t,
                p_m=[x+f*(y-x) for x,y in zip(a["p_m"],b["p_m"])],
                q_wxyz=[math.cos(yaw/2),0.,0.,math.sin(yaw/2)])


def scene_index(scene):
    """Share immutable geometry across decision intervals, never packet state."""
    walls = {f"screen{i}":box for i,box in enumerate(scene["radio_scene"]["screens"])}
    for i,(code,x,y,w) in enumerate(blocks(scene["grid"])):
        if code==-1:
            walls[f"wall{i}"] = [x-w/2,y-.54,0,x+w/2,y+.54,2.4]
    return Timeline(scene),walls


class Window:
    """A read-only physical interval shared across conditions. No policy state."""
    def __init__(self,scene,rows,start_s,index=None):
        self.library = "asset_hashes" in scene
        self.start_s = start_s
        self.timeline,self.static = index if index is not None else scene_index(scene)
        self.mounts = scene["radio_scene"]["mounts"]
        self.rows = {name:[] for name in scene["tracks"]}
        for row in rows:
            self.rows[row["body_id"]].append(row)
        self.times = [r["time_ns"] for r in next(iter(self.rows.values()))]
        self.cache = {}

    def at(self,t):
        from common.contracts import antenna
        if t in self.cache:
            return self.cache[t]
        i = max(0,bisect.bisect_left(self.times,t)-1)
        bodies = {n:interpolate(v[i],v[i+1],t) for n,v in self.rows.items()}
        obstacles = dict(self.static)
        points,poses = {},{}
        for name,row in bodies.items():
            poses[name] = row["p_m"],row["q_wxyz"]
            truck = name.startswith("forklift")
            points[name] = antenna(row,self.mounts["front" if truck else "tag"])
            center,axes,half = footprint(row)
            obstacles[name] = (center,axes,half,0.,1.75 if truck else 1.74)
        for key,(owner,x,y) in self.timeline.cargo(self.start_s+t/1e9).items():
            x,y,z = pallet(owner,x,y,poses,self.library)
            if z>=0:
                axes = obstacles[owner][1] if owner in bodies else ((1.,0.),(0.,1.))
                obstacles["pallet"+key] = ((x,y),axes,(.45,.4),z,z+.86)
        self.cache[t] = points,obstacles
        return points,obstacles
