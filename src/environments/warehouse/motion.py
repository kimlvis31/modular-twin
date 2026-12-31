"""Time-parameterized warehouse motion and footprint diagnostics, SI units."""
from bisect import bisect_right
from itertools import combinations
from math import atan2, cos, hypot, sin, pi, sqrt
from common.protocol import check


def configure(scene, settings):
    if not settings:
        return scene
    check(settings.get("crossing","scripted") in ("scripted","yield"),"Unknown crossing mode")
    check(settings.keys()-{"crossing","parking"}=={"blend_s","speed_mps","loaded_mps","accel_mps2","radius_m",
                            "walk_mps","clearance_m"} and
          all(type(v) in (float,int) and 0<v<100 for k,v in settings.items() if k not in ("crossing","parking")),"Motion parameters")
    r = settings["blend_s"]
    # At constant grid speed v, a quadratic 90-degree blend has minimum radius v*r/sqrt(2).
    check(r<=.5 and settings["radius_m"]<=1.1*r/sqrt(2),"Turn radius exceeds aisle blend")
    scene["motion"] = settings
    times = {}
    for name,track in scene["tracks"].items():
        truck = name.startswith("forklift")
        if truck:
            # Use the same slowed clock for all trucks to preserve route reservations.
            scale = max(1.,1.1/min(settings["speed_mps"],settings["loaded_mps"]),
                        sqrt(1.1/(r*settings["accel_mps2"])))
        else:
            scale = max(1.,1.2/settings["walk_mps"],sqrt(1.2/(r*settings["accel_mps2"])))
        times[name] = scale
        for point in track:
            point[0] = (point[0]+r)*scale
    scene["scales"] = times
    for event in scene["events"]:
        for field in ("start_s","picked_s","dropped_s","returned_s"):
            event[field] = (event[field]+(0 if field=="start_s" else 2*r if field=="returned_s" else r))*times[event["truck"]]
    scene["duration_s"] = (scene["duration_s"]+2*r)*times["forklift1"]
    if settings.get("crossing")=="yield":
        schedule_crossings(scene)
    return scene


def schedule_crossings(scene):
    """Reserve one crossing per worker against the planned A03 traffic at 60 Hz."""
    from environments.warehouse.routes import Timeline
    from functools import lru_cache

    settings = scene["motion"]
    margin = settings["clearance_m"]
    reservations = {}
    trucks = sorted(n for n in scene["tracks"] if n.startswith("forklift"))
    walkers = sorted(n for n in scene["tracks"] if n.startswith("worker"))
    # Avoid the A03 turn pocket while waiting. Shift the second lane two cells north.
    for name in walkers[1::2]:
        for p in scene["tracks"][name]:
            p[2] += 2.2
    timeline = Timeline(scene)

    def body(name,t,loaded=False):
        p,q = timeline.at(name,t)
        return footprint(dict(p_m=p,q_wxyz=q,body_id=name),loaded)

    @lru_cache(maxsize=4096)
    def traffic(tick):
        t = tick/60
        cargo = timeline.cargo(t)
        owners = {row[0] for row in cargo.values()}
        return cargo,[(n,body(n,t,n in owners)) for n in trucks]

    for name in walkers:
        pts = scene["tracks"][name]
        start,end = pts[1][0],pts[-1][0]
        blend = settings["blend_s"]*scene["scales"][name]
        first = int((start-blend)*60)
        last = int((end+blend)*60)+1
        samples = [body(name,tick/60) for tick in range(first,last+1)]
        def conflict(tick,box):
            cargo,vehicles = traffic(tick)
            x,y = box[0]
            for other,obj in vehicles:
                if abs(x-obj[0][0])<3+margin and abs(y-obj[0][1])<3+margin and gap(box,obj)<margin:
                    return other
            for other in walkers:
                if other==name:
                    continue
                obj = body(other,tick/60 if other in reservations else 0)
                if gap(box,obj)<margin:
                    return other
            for obstacle,obj in nearby_obstacles(scene["grid"],cargo,box):
                if gap(box,obj)<margin:
                    return obstacle
            return None
        reasons = set()
        for wait in range(0,60*60+1,15):
            if wait:
                check(not any(conflict(k,samples[0]) for k in range(first+wait-15,first+wait)),
                      f"Unsafe waiting position for {name}")
            for offset,box in enumerate(samples):
                reason = conflict(first+wait+offset,box)
                if reason:
                    reasons.add(reason)
                    break
            else:
                break
        else:
            raise ValueError(f"No clear crossing for {name} within 60 seconds")
        for p in pts[1:]:
            p[0] += wait/60
        timeline.times[name] = [p[0] for p in pts]
        reservations[name] = dict(wait_s=wait/60,depart_s=pts[1][0]-blend,
                                  arrive_s=pts[-1][0]+blend,blocked_by=sorted(reasons))
    scene["crossings"] = reservations
    scene["duration_s"] = max([scene["duration_s"]]+[r["arrive_s"] for r in reservations.values()])


def interpolate(pts,times,t,r):
    # Integrate the piecewise linear velocity ramp centred at each waypoint.
    last = len(pts)-1
    def v(i):
        if not 0<=i<last:
            return (0.,0.)
        dt = times[i+1]-times[i]
        return tuple((pts[i+1][j]-pts[i][j])/dt for j in (1,2))
    i = max(0,bisect_right(times,t)-1)
    if i<last and times[i+1]-t<r:
        i += 1
    u = t-times[i]
    left,right = v(i-1),v(i)
    if i==0 and u<=-r:
        xy,vel = list(pts[0][1:]),(0.,0.)
    elif abs(u)<r:
        a = (u+r)/(2*r)
        xy = [p+l*u+(h-l)*r*a*a for p,l,h in zip(pts[i][1:],left,right)]
        vel = tuple(l+(h-l)*a for l,h in zip(left,right))
    else:
        xy = [p+h*u for p,h in zip(pts[i][1:],right)]
        vel = right
    yaw = atan2(vel[1],vel[0])
    if hypot(*vel)<1e-10:
        before = next((v(j) for j in range(i-1,-1,-1) if any(v(j))),None)
        after = next((v(j) for j in range(i,last) if any(v(j))),None)
        a,b = before or after or (1.,0.),after or before or (1.,0.)
        yaw = atan2(a[1],a[0])
        if before and after:
            j = next(j for j in range(i-1,-1,-1) if any(v(j)))
            k = next(j for j in range(i,last) if any(v(j)))
            f = min(1.,max(0.,(t-times[j+1]-r)/max(1e-9,times[k]-times[j+1]-2*r)))
            yaw += ((atan2(b[1],b[0])-yaw+pi)%(2*pi)-pi)*f
    return [*xy],yaw


def footprint(row,loaded=False):
    w,_,_,z = row["q_wxyz"]
    c,s = 1-2*z*z,2*w*z
    x,y = row["p_m"][:2]
    truck = row["body_id"].startswith("forklift")
    nose,tail,width = ((2.18 if loaded else 1.62),.85,.53) if truck else (.26,.26,.26)
    return ((x+c*(nose-tail)/2,y+s*(nose-tail)/2),((c,s),(-s,c)),((nose+tail)/2,width))


def gap(a,b):
    # Separating axis test. Positive gaps are lower bounds on clearance.
    delta = [x-y for x,y in zip(a[0],b[0])]
    def dot(x,y):
        return abs(x[0]*y[0]+x[1]*y[1])
    return max(dot(delta,n)-sum(length*dot(axis,n) for body in (a,b)
               for axis,length in zip(body[1],body[2])) for n in a[1]+b[1])


def nearby_obstacles(grid,cargo,body):
    x,y = body[0]
    axes = ((1.,0.),(0.,1.))
    c,r = int(x/1.1),61-int(y/1.1)
    for i in range(max(0,r-3),min(len(grid),r+4)):
        for j in range(max(0,c-3),min(len(grid[i]),c+4)):
            if grid[i][j]==-1:
                yield f"wall-{i}-{j}",(((j+.5)*1.1,(61.5-i)*1.1),axes,(.55,.55))
    for key,(owner,cx,cy) in cargo.items():
        if owner in ("stored","waiting") and abs(cx-x)<4 and abs(cy-y)<4:
            yield "pallet-"+str(key),((cx,cy),axes,(.45,.4))


def audit_motion(rows,cargo,settings,hz,grid,cargo_at=None):
    from itertools import groupby
    loaded = {item[0] for item in cargo.values()}
    result = {}
    previous = {}
    for tick,batch in groupby(rows,key=lambda p:p["tick"]):
        if cargo_at:
            cargo = cargo_at(tick)
            loaded = {item[0] for item in cargo.values()}
        boxes = {}
        for row in batch:
            name = row["body_id"]
            boxes[name] = footprint(row,name in loaded)
            xy = row["p_m"][:2]
            if name in previous:
                speed = hypot(*(x-y for x,y in zip(xy,previous[name])))*hz
                peaks = result.setdefault("peak_speed_mps",{})
                peaks[name] = max(peaks.get(name,0.),speed)
            previous[name] = xy
        from itertools import chain
        obstacles = (((a,x),obstacle) for a,x in boxes.items() for obstacle in nearby_obstacles(grid,cargo,x))
        for (a,x),(b,y) in chain(combinations(boxes.items(),2),obstacles):
            d = gap(x,y)
            if d<settings["clearance_m"]:
                key = a+"/"+b
                nearest = result.setdefault("proximity",{})
                if key not in nearest or d<nearest[key]["gap_m"]:
                    nearest[key] = dict(tick=tick,gap_m=d,overlap=d<=0)
    return result
