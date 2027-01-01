"""Shared USD inputs for replay, kinematic execution and propagation."""
from bisect import bisect_right
import re

from common.protocol import check
from environments.warehouse.hour import OFFSET, pose_at, unit
from environments.warehouse.sources import PROJECT, fingerprint

LIB = PROJECT / "assets" / "warehouse"
HIDE = {"A02": ("Vehicle_01","Inventory"),
        "A03": ("Vehicle_01","Inspector_01","Inventory"),
        "A05": ("Picker","PickingCart","Replenishment")}


# Signed local Y rotations at the peak of a step, shared with the USD clips.
FPS = 60
SWING = {"LegR":17, "LegL":-17, "ArmR":-13, "ArmL":13}


class Gait:
    """Seekable replay keys. The scene clock never resets at a control window."""
    def __init__(self, frames):
        keys = {0:0}
        for a,b in zip(frames,frames[1:]):
            distance = abs(a[1]-b[1])+abs(a[2]-b[2])
            if distance:
                steps = max(1,round(distance/.57))
                for j in range(steps):
                    t = a[0]+(b[0]-a[0])*(j+.5)/steps
                    keys[round(t*FPS)] = 1 if j%2 else -1
            # Stop or turn in place with the limbs at rest.
            keys[round(b[0]*FPS)] = 0
        self.ticks = tuple(keys)
        self.values = tuple(keys.values())

    def phase(self, timecode):
        """Interpolate at fractional USD time codes, including off-tick transmissions."""
        i = bisect_right(self.ticks,timecode)
        if not i or i==len(self.ticks):
            return 0.
        left,right = self.ticks[i-1],self.ticks[i]
        a,b = self.values[i-1],self.values[i]
        return a+(b-a)*((timecode-left)/(right-left))

    def samples(self):
        return list(zip(self.ticks,self.values))


def cargo_asset(site):
    return "Paper" if site=="A02" else "Freight"


def stock_poses(source):
    for r,c,n in source.get("stock",[]):
        check(n in (1,2,3) and type(n) is int,"Unsupported stock asset")
        yield f"Cell_{r}_{c}",f"Stack{n}",(round(c*1.4+.7,1),round(102.9-r*1.4,1),0.)


def asset_paths(site):
    """Include transitive references, even inside instanceable prims."""
    check(site in HIDE,"Unknown USD warehouse")
    todo = [LIB/(site+".usda")]
    models = ["Worker","Forklift",cargo_asset(site)]
    if site=="A02":
        models.extend(["Stack1","Stack2","Stack3"])
    todo.extend(LIB/"library"/(m+".usda") for m in models)
    paths = set()
    while todo:
        p = todo.pop().resolve()
        check(p.is_relative_to(LIB.resolve()) and p.suffix==".usda","Invalid warehouse reference")
        if p in paths:
            continue
        paths.add(p)
        todo.extend(p.parent/ref for ref in re.findall(r"@([^@]+)@",p.read_text(encoding="utf8")))
    return sorted(paths)


def hashes(site):
    return {p.relative_to(LIB).as_posix():fingerprint(p) for p in asset_paths(site)}


def tag_mount():
    # Controller-only installs do not need OpenUSD. RT validates the composed transform.
    text = (LIB/"library/Worker.usda").read_text(encoding="utf8")
    match = re.search(r'def Xform "Tag"\s*\{\s*double3 xformOp:translate = \(([^)]+)\)',text)
    check(match,"Missing worker tag")
    return tuple(map(float,match.group(1).split(",")))


def load_pose(track,t):
    keys,begin,end = track
    if t<begin or (end is not None and t>=end):
        return None
    x,y,yaw,z = pose_at(keys,t)
    u,v = unit(yaw)
    return x+u*OFFSET,y+v*OFFSET,z,yaw


def load_legs(events):
    legs = {}
    for e in events:
        if e["leg"]!="pick":
            legs.setdefault(str(e["cargo"]),[]).append(e)
    return {key:sorted(rows,key=lambda e:e["picked_s"]) for key,rows in legs.items()}


def load_time(legs,clocks):
    active = legs[0]
    for e in legs[1:]:
        if clocks[e["truck"]]>=e["picked_s"]:
            active = e
    return clocks[active["truck"]]
