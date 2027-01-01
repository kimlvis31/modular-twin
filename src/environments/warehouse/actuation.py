"""Kinematic time scaling along the recorded routes. One private clock per truck."""
import math

from common.protocol import check
from environments.warehouse.hour import pose_at


def route_time(event, clocks, now):
    return clocks.get(event["truck"], now)


def inventory_at(events, clocks, now, poses):
    result = {}
    for e in events:
        if e["leg"] == "pick":
            continue
        t = route_time(e, clocks, now)
        if t < e["present_s"]:
            continue
        key = str(e["cargo"])
        if t >= e["dropped_s"]:
            result[key] = ["stored" if e["leg"]=="in" else "shipped", *e["to_m"]]
        elif t >= e["picked_s"]:
            result[key] = [e["truck"], *poses[e["truck"]][:2]]
        elif key not in result:
            result[key] = ["waiting", *e["from_m"]]
    return result


class Drive:
    def __init__(self, scene, start, hz, ramp):
        self.start, self.hz = start,hz
        self.events = scene["events"]
        src = scene["schedule"]
        self.tracks = {scene["actor_ids"][key]:track for key,track in
                       {**src["tracks"],**src["people"]}.items()}
        self.trucks = sorted(scene["actor_ids"][key] for key in src["tracks"])
        check(type(ramp) is int and 1<=ramp<=hz*10, "Invalid brake ramp")
        self.ramp = ramp
        self.speed = dict.fromkeys(self.trucks,ramp)
        self.progress = dict.fromkeys(self.trucks,0)
        self.dependencies = []
        stored = {}
        for e in sorted(self.events,key=lambda e:e["picked_s"]):
            if e["leg"]=="in":
                stored[e["cargo"]] = e
            if e["leg"]=="out" and e["cargo"] in stored:
                self.dependencies.append((stored[e["cargo"]],e))
        self.held = set()

    def checkpoint(self,tick):
        return dict(tick=tick,progress=self.progress.copy(),speed=self.speed.copy(),held=sorted(self.held))

    def restore(self,state,tick):
        names = set(self.trucks)
        check(state["tick"]==tick and set(state["progress"])==set(state["speed"])==names
              and set(state["held"])<=names, "Drive checkpoint identity")
        for name in names:
            speed,progress = state["speed"][name],state["progress"][name]
            check(type(speed) is int and type(progress) is int and 0<=speed<=self.ramp
                  and 0<=progress<=tick*self.ramp and (name not in state["held"] or speed==0),
                  "Invalid route state")
        self.speed = state["speed"].copy()
        self.progress = state["progress"].copy()
        self.held = set(state["held"])

    def clock(self,name):
        return self.start+self.progress[name]/(self.hz*self.ramp)

    def at(self,name,now):
        point = pose_at(self.tracks[name], self.clock(name) if name in self.progress else now)
        a = math.radians(point[2])/2
        return [point[0],point[1],.75 if name in self.progress else .9],[math.cos(a),0.,0.,math.sin(a)]

    def cargo(self,now):
        return inventory_at(self.events,{n:self.clock(n) for n in self.trucks},now,
                            {n:self.at(n,now)[0] for n in self.trucks})

    def advance(self,brakes):
        # Progress is integer ramp units. A release never catches up to wall time.
        proposed = {}
        for name,speed in self.speed.items():
            self.speed[name] = min(self.ramp,max(0,speed+(-1 if brakes[name] else 1)))
            proposed[name] = self.clock(name)+self.speed[name]/(self.hz*self.ramp)
        self.held = set()
        for inbound,outbound in self.dependencies:
            name = outbound["truck"]
            if (self.clock(inbound["truck"])<inbound["dropped_s"]
                    and proposed[name]>=outbound["picked_s"]):
                self.held.add(name)
        # Do not let a delayed vehicle or its followers enter an occupied
        # clearance circle. Only intervene when the separation is decreasing.
        current = {n:pose_at(self.tracks[n],self.clock(n))[:2] for n in self.trucks}
        target = {n:pose_at(self.tracks[n],proposed[n])[:2] for n in self.trucks}
        for i,name in enumerate(self.trucks):
            for other in self.trucks[i+1:]:
                if self.progress[name]==self.progress[other] and self.speed[name]==self.speed[other]:
                    continue
                distance = math.dist(current[name],current[other])
                if distance>3.0:
                    continue
                for a,b in ((name,other),(other,name)):
                    if math.dist(target[a],current[b]) < min(2.4,distance)-1e-9:
                        self.held.add(a)
        for name in self.trucks:
            if name in self.held:
                self.speed[name] = 0
            self.progress[name] += self.speed[name]

    def annotate(self,rows):
        for row in rows:
            name = row["body_id"]
            if name in self.progress:
                t = self.clock(name)
                row.update(route_s=t, speed_scale=self.speed[name]/self.ramp,
                           held=name in self.held, lift_m=pose_at(self.tracks[name],t)[3])
