"""Kinematic schedule adapter for the warehouse radio experiment."""
import math
from bisect import bisect_left
from common.contracts import antenna
from environments.warehouse.geometry import Window, interpolate
from common.protocol import boundary, check, digest
from environments.warehouse.base import SITES
from environments.warehouse.hour import build_hour, pose_at
from environments.warehouse.hour_export import load_hour
from environments.warehouse.routes import library_hashes
from environments.warehouse.sources import PROJECT


def schedule_folder(storage):
    check(storage in ("COL", "CTD"), "Select COL or CTD")
    return PROJECT / "outputs" / "a03_people" / storage


def schedule_path(key):
    check(key in SITES or key in ("a02_hour","a03_hour","a05_hour","a03_people/COL","a03_people/CTD"),
          "Unsupported schedule")
    return PROJECT / "outputs" / key


def select_schedule(cfg,key,source=None):
    if source is None:
        source = load_hour(schedule_path(key))
    site = SITES.get(key, key[:3].upper())
    check(source.get("site","A03") == site, "Schedule site mismatch")
    cfg.update(jobs="schedule",schedule_id=key,fleet=len(source["tracks"]),
               people=len(source.get("people",{})),start_s=0,seconds=source["duration_s"],
               width_m=source.get("width",97.9),height_m=source.get("height",68.2))
    cfg.pop("storage",None)
    if key in SITES:
        cfg["policies"] = ["adaptive"]
    if key.startswith("a03_people/"):
        cfg["storage"] = key.split("/")[1]
        check(source.get("storage") == cfg["storage"], "Storage policy mismatch")


def people_scene(cfg):
    if cfg.get("schedule_id"):
        source = load_hour(schedule_path(cfg["schedule_id"]))
        return adapt_schedule(cfg,source)
    storage = cfg["storage"]
    folder = schedule_folder(storage)
    if (folder / "schedule.json").is_file():
        source = load_hour(folder)
    else:
        source = build_hour(storage=storage, traffic="priority")
    check(source.get("storage") == storage and source.get("traffic") == "priority"
          and source["format"] == "mt.a03.hour.v1", "Expected an A03 People schedule")
    trucks = {f"F{i}":f"forklift{i}" for i in range(1,5)}
    workers = {f"P{i}":f"worker{i}" for i in range(1,9)}
    check(source["tracks"].keys() == trucks.keys() and source["people"].keys() == workers.keys(),
          "Expected 4 forklifts and 8 workers")
    return adapt_schedule(cfg,source)


def adapt_schedule(cfg,source):
    names = {}
    for group,letter,device in (("tracks","F","forklift"),("people","P","worker")):
        for name in source.get(group,{}):
            check(name.startswith(letter) and name[1:].isdigit(), "Invalid schedule actor")
            names[name] = device+name[1:]
    site = source.get("site","A03")
    check(cfg["start_s"] + cfg["seconds"] <= source["duration_s"],
          f"Selected interval exceeds the {source['duration_s']} s schedule")
    tracks = {names[key]: [p[:3] for p in track]
              for key,track in {**source["tracks"], **source.get("people",{})}.items()}
    events = [dict(e,truck=names[e["truck"]]) for e in source["events"]]
    for event in events:
        if "worker" in event:
            event["worker"] = names[event["worker"]]
    hashes = library_hashes() if site == "A03" else {}
    return dict(scene_id=site.lower(), revision=1, jobs=cfg["jobs"], fleet=cfg["fleet"], people=cfg["people"],
                input_sha256=source["input_sha256"], asset_hashes=hashes,
                grid=source.get("grid",[]), tracks=tracks, events=events, duration_s=source["duration_s"],
                schedule=source, schedule_hash=digest(source), actor_ids=names)


class PeopleTimeline:
    """Use the original unwrapped orientations, including turns while stopped."""
    def __init__(self, scene):
        self.scene = scene
        source = scene["schedule"]
        self.stock = {(r,c):n for r,c,n in source.get("stock",[])}
        self.racks = {f"rack{i}":[x-1.83,y-.76,2.06 if kind=="Bridge" else 0.,x+1.83,y+.76,5.64]
                      for i,(x,y,kind) in enumerate(source.get("racks",[]))}
        self.tracks = {scene["actor_ids"][k]:v
                       for k,v in {**source["tracks"], **source.get("people",{})}.items()}

    def obstacles(self, a, b):
        # Direct and floor-reflected rays share the same horizontal projection.
        if not self.stock:
            return self.racks
        count = max(1,math.ceil(math.dist(a[:2],b[:2])/1.4))
        cells = set()
        for i in range(count+1):
            r = math.floor((103.6-a[1]-(b[1]-a[1])*i/count)/1.4)
            c = math.floor((a[0]+(b[0]-a[0])*i/count)/1.4)
            cells.update((r+dr,c+dc) for dr in (-1,0,1) for dc in (-1,0,1))
        boxes = {}
        for r,c in sorted(cells & self.stock.keys()):
            x,y = c*1.4+.7,102.9-r*1.4
            boxes[f"stack{r*125+c}"] = [x-.5,y-.48,0.,x+.5,y+.48,1.15*self.stock[r,c]]
        return boxes

    def at(self, name, t):
        x,y,yaw,_ = pose_at(self.tracks[name], t)
        angle = math.radians(yaw)/2
        return [x,y,.75 if name.startswith("forklift") else .9], [math.cos(angle),0.,0.,math.sin(angle)]

    def poses(self, start, k, n):
        return [dict(tick=i, time_ns=boundary(i,60), body_id=name, p_m=p, q_wxyz=q)
                for i in range(k*n, (k+1)*n+1)
                for name in self.tracks
                for p,q in [self.at(name,start+i/60)]]

    def cargo(self, t):
        states = {}
        for event in self.scene["events"]:
            if event["leg"] == "pick" or t < event["present_s"]:
                continue
            key = str(event["cargo"])
            if t >= event["dropped_s"]:
                state = "stored" if event["leg"] == "in" else "shipped"
                states[key] = [state, *event["to_m"]]
            elif t >= event["picked_s"]:
                name = event["truck"]
                states[key] = [name, *self.at(name,t)[0][:2]]
            elif key not in states:
                states[key] = ["waiting", *event["from_m"]]
        return states


class MountedWindow(Window):
    """Transform each radio's local phase center at the exact packet time."""
    def __init__(self,scene,rows,start_s,index):
        super().__init__(scene,rows,start_s,index)
        self.modules = scene["radio_scene"]["modules"]
        self.owners = {key:info["device"] for key,info in self.modules.items()}

    def at(self,t):
        if t not in self.cache:
            _,boxes = super().at(t)
            i = max(0,bisect_left(self.times,t)-1)
            poses = {name:interpolate(v[i],v[i+1],t) for name,v in self.rows.items()}
            points = {key:antenna(poses[info["device"]],info["mount_m"])
                      for key,info in self.modules.items()}
            self.cache[t] = points,boxes
        return self.cache[t]
