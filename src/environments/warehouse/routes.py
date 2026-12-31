"""A03 timed routes. Vehicle envelopes and transfer durations are assumptions."""
from bisect import bisect_right
from collections import deque
from functools import lru_cache
import math

from common.protocol import check
from environments.warehouse.sources import cells, cross, PROJECT, fingerprint


def center(cell):
    r, c = cell
    return [(110*c+55)/100, (110*(61-r)+55)/100]


def neighbors(point):
    r, c = point
    return [(r-1,c), (r+1,c), (r,c-1), (r,c+1)]


def plan(root, fleet=1, jobs="first", people=1, assets="procedural", *, parking_mode="original"):
    grid, docks, ins, outs, hashes = cross(root)
    walk = set(cells(grid,-5) + cells(grid,-2))
    check(parking_mode in ("original","inset"),"Unknown parking mode")
    # Keep the first truck staged for inbound work. Leave room for empty returns.
    row = 58 if parking_mode=="inset" else 60
    bays = [(row,c) for c in range(2,87) if c%4==1 and grid[row][c]==-2 and grid[60][c]==-2]
    parking = [(row,29)] + [b for b in bays if abs(b[1]-29)>2]
    initial = [(60,29)] + parking[1:]
    def vehicle_center(cell):
        x,y = center(cell)
        # Rear corner sweep at the south dock. Cargo remains at the original cell.
        if parking_mode=="inset" and cell[0]==60:
            y += .5
        return [x,y]
    check(1 <= fleet <= 8 and 1 <= people <= 8 and jobs in ("first","hour"), "Fleet or workload")
    walk.difference_update(parking[:fleet])
    units = [f"forklift{i+1}" for i in range(fleet)]
    tracks = {name: [[0, *vehicle_center(initial[i])]] for i, name in enumerate(units)}
    free = [0]*fleet
    reserved, events, releases = set(), [], {}
    available = [(33,30)] + [p for p in cells(grid,0) if p[0] in (29,33,57,4) and p!=(33,30)]
    cargoes = [k for k in ins if (k == 1 if jobs=="first" else ins[k][0] < 3600)]
    stores = dict(zip(sorted(cargoes), available))
    tasks = sorted((t, phase, idx, k, d) for phase, book in enumerate((ins,outs))
                   for k,(t,d,idx) in book.items() if k in stores and (jobs=="first" or t<3600))

    @lru_cache(maxsize=512)
    def route(start, end):
        parent, queue = {start:None}, deque([start])
        while queue:
            u = queue.popleft()
            if u == end:
                path = []
                while u != start:
                    path.append(u)
                    u = parent[u]
                return path[::-1]
            for v in neighbors(u):
                if v in parent or (v not in walk and v != end):
                    continue
                parent[v] = u
                queue.append(v)
        raise ValueError(f"No aisle route {start} -> {end}")

    def approach(p):
        r,c = p
        return (r + (1 if r in (0,29) else -1), c)

    def footprint(t, a, b):
        # Reserve both endpoints for a whole second. This also excludes head-on swaps.
        return ((t,a), (t,b))

    for request, phase, idx, key, dock in tasks:
        store = stores[key]
        src, dst = (store, docks[dock-1]) if phase else (docks[dock-1], store)
        source, target = approach(src), approach(dst)
        ready = max(request, releases[key] if phase else 0)
        i = min(range(fleet), key=lambda j:(max(free[j],ready), free[j], j))
        bay = parking[i]
        origin = bay if free[i] else initial[i]
        path = [origin] + route(origin,source) + [source]*2
        pick = len(path)-1
        path += route(source,target) + [target]*2
        drop = len(path)-1
        path += route(target,bay)
        t = max(ready, free[i])
        while any(mark in reserved for s,(a,b) in enumerate(zip(path,path[1:]))
                  for mark in footprint(t+s,a,b)):
            t += 1
        name = units[i]
        for s,(a,b) in enumerate(zip(path,path[1:])):
            reserved.update(footprint(t+s,a,b))
        if t > free[i]:
            tracks[name].append([t,*vehicle_center(origin)])
        tracks[name].extend([t+s,*vehicle_center(pt)] for s,pt in enumerate(path[1:],1))
        free[i] = t + len(path)-1
        if not phase:
            releases[key] = t + drop
        events.append(dict(cargo=key, leg="out" if phase else "in", source_index=idx,
                           dock=dock, requested_s=request, start_s=t, picked_s=t+pick,
                           dropped_s=t+drop, returned_s=free[i], truck=name, from_m=center(src),
                           to_m=center(dst)))
    for i in range(people):
        # Synthetic patrols cross the central aisle. Start the first near truck arrival.
        t = next((row[0] for row in tracks[units[0]] if row[2] >= 32), 25)
        depart = max(1,t-5) + 8*i
        y = center((31+i%2,32))[1]
        x = center((31,32+6*i))[0]
        tracks[f"worker{i+1}"] = [[0,x-6,y],[depart,x-6,y],[depart+10,x+6,y]]
    desc = dict(scene_id="a03", revision=1, jobs=jobs, fleet=fleet, people=people,
                input_sha256=hashes, grid=grid, tracks=tracks, events=events,
                duration_s=max(free), reserved_cells=len(reserved))
    check(assets in ("procedural","library"),"Unknown asset source")
    if assets=="library":
        desc["asset_hashes"] = library_hashes()
    return desc


def library_hashes():
    base = PROJECT/"assets/warehouse"
    names = ["A03.usda"]+["library/"+name+".usda" for name in
            ("Forklift","Worker","Pallet","Freight","Inbound","Outbound")]
    return {name:fingerprint(base/name) for name in names}


class Timeline:
    def __init__(self, scene):
        self.scene = scene
        self.times = {k: [pt[0] for pt in track] for k, track in scene["tracks"].items()}

    def at(self, name, t):
        pts = self.scene["tracks"][name]
        if "motion" in self.scene:
            from environments.warehouse.motion import interpolate
            xy,yaw = interpolate(pts,self.times[name],t,
                                 self.scene["motion"]["blend_s"]*self.scene["scales"][name])
            return [*xy,.75 if name.startswith("forklift") else .9],[math.cos(yaw/2),0.,0.,math.sin(yaw/2)]
        i = max(0, bisect_right(self.times[name], t)-1)
        t0,x,y = pts[i]
        t1,x1,y1 = pts[min(i+1,len(pts)-1)]
        part = min(1,max(0,(t-t0)/(t1-t0))) if t1>t0 else 0
        yaw = math.atan2(y1-y,x1-x) if x!=x1 or y!=y1 else 0
        return [x+(x1-x)*part,y+(y1-y)*part,.75 if name.startswith("forklift") else .9], [
            math.cos(yaw/2),0.,0.,math.sin(yaw/2)]

    def cargo(self, t):
        states = {}
        for event in self.scene["events"]:
            if event["requested_s"]>t:
                continue
            key = str(event["cargo"])
            if t >= event["dropped_s"]:
                states[key] = ["stored" if event["leg"]=="in" else "shipped", *event["to_m"]]
            elif t >= event["picked_s"]:
                truck = event["truck"]
                states[key] = [truck,*self.at(truck,t)[0][:2]]
            elif key not in states:
                states[key] = ["waiting",*event["from_m"]]
        return states
