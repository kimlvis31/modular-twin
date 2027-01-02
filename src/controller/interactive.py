"""Causal actuation and scene samples for one live warehouse interval."""
from bisect import bisect_left
import math

from common.protocol import check
from environments.warehouse.actuation import inventory_at
from environments.warehouse.geometry import interpolate
from environments.warehouse.people import MountedWindow
from environments.warehouse.usd_assets import load_legs, load_time


def commands(names, step, stamp, stops):
    return [dict(body=n, seq=step, effective_ns=stamp, brake=n in stops) for n in sorted(names)]


class Control:
    """Map the existing risk port to a brake request at the following boundary."""
    def __init__(self, scene, settings):
        self.settings = settings
        self.devices = scene["radio_scene"]["modules"]
        self.names = sorted(n for n in scene["tracks"] if n.startswith("forklift"))
        self.current = commands(self.names,0,0,set())
        self.closest = None
        self.episodes = []
        self.active = {}
        self.contacts = set()
        self.braking = dict.fromkeys(self.names,0)
        self.wait = dict.fromkeys(self.names,0)

    def next(self,ctx,results):
        first = next(iter(results.values()))
        if "commands" in first:
            from common.protocol import validate_commands
            self.current = first["commands"]
            validate_commands(self.current,self.names,ctx["step_id"]+1,ctx["t1_ns"])
            return [d["pair"] for d in first["decisions"] if d["risk"]=="high"]
        signals = []
        for item in next(iter(results.values()))["decisions"]:
            if item["risk"]!="high" or item["stale"]:
                continue
            for risk in item["risks"]:
                if (risk["level"]=="high" and risk["evaluated_ns"]<=ctx["t0_ns"]
                        and risk["valid_until_ns"]>=ctx["t1_ns"]):
                    signals.append(item["pair"])
        stops = {self.devices[a]["device"] for a,_ in signals} if self.settings["policy"]=="risk" else set()
        self.current = commands(self.names,ctx["step_id"]+1,ctx["t1_ns"],stops)
        return signals

    def observe(self,rows,applied):
        # Evaluation only. Proximity never supplies a control signal.
        for cmd in applied:
            name = cmd["body"]
            if not cmd["brake"]:
                if name in self.active:
                    self.active.pop(name)["released_ns"] = cmd["effective_ns"]
                continue
            self.braking[name] += 1
            if name not in self.active:
                episode = dict(body=name,start_ns=cmd["effective_ns"],distance_m=0.,
                               route_stopped_ns=None,released_ns=None)
                self.episodes.append(episode)
                self.active[name] = episode
            episode = self.active[name]
            track = rows[name]
            for a,b in zip(track,track[1:]):
                if episode["route_stopped_ns"] is not None:
                    break
                episode["distance_m"] += math.dist(a["p_m"][:2],b["p_m"][:2])
                if b["speed_scale"]==0:
                    episode["route_stopped_ns"] = b["time_ns"]
        for n in self.names:
            truck = rows[n]
            self.wait[n] += sum(int(r["held"]) for r in truck[1:])
            for other,track in rows.items():
                if not other.startswith("worker"):
                    continue
                for r,p in zip(truck,track,strict=True):
                    gap = math.dist(r["p_m"][:2],p["p_m"][:2])
                    if self.closest is None or gap<self.closest:
                        self.closest = gap
                    # Disc vs oriented chassis and fork envelope, not a PhysX contact.
                    w,_,_,z = r["q_wxyz"]
                    x,y = (a-b for a,b in zip(p["p_m"][:2],r["p_m"][:2]))
                    u,v = 1-2*z*z,2*w*z
                    along,across = x*u+y*v,y*u-x*v
                    if math.hypot(max(-1.14-along,0,along-2.24),max(0,abs(across)-.52))<=.22:
                        self.contacts.add((n,other))

    def checkpoint(self,drive):
        return dict(drive=drive,commands=self.current,braking=self.braking,wait=self.wait,
                    closest=self.closest,contacts=sorted(self.contacts),episodes=self.episodes)

    def restore(self,state,step,stamp):
        from common.protocol import validate_commands
        validate_commands(state["commands"],self.names,step,stamp)
        check(set(state["braking"])==set(state["wait"])==set(self.names),"Control checkpoint identity")
        self.current = state["commands"]
        self.braking,self.wait = state["braking"],state["wait"]
        self.closest = state["closest"]
        self.contacts = {tuple(pair) for pair in state["contacts"]}
        self.episodes = state["episodes"]
        self.active = {e["body"]:e for e in self.episodes if e["released_ns"] is None}

    def summary(self,window,events):
        clocks = {n:window.rows[n][-1]["route_s"] for n in self.names}
        end = window.start_s+window.times[-1]/1e9
        return dict(brake_windows=self.braking,brake_episodes=self.episodes,
                    held_ticks=self.wait,minimum_center_m=self.closest,
                    envelope_pairs=sorted(self.contacts),route_delay_s={n:end-t for n,t in clocks.items()},
                    completed=sum(e["dropped_s"]<=clocks.get(e["truck"],end) for e in events))


class LiveWindow(MountedWindow):
    def __init__(self,scene,rows,start_s,index):
        super().__init__(scene,rows,start_s,index)
        self.timeline = self
        self.events = scene["events"]
        self.ids = scene["actor_ids"]
        self.loads = load_legs(self.events)
        self.cached_state = None

    def state(self,t):
        if self.cached_state and self.cached_state[0]==t:
            return self.cached_state[1]
        check(self.times[0]<=t<=self.times[-1],"Outside the committed motion interval")
        i = max(0,bisect_left(self.times,t)-1)
        f = (t-self.times[i])/(self.times[i+1]-self.times[i])
        actors,clocks = {},{}
        for key,name in self.ids.items():
            a,b = self.rows[name][i:i+2]
            p = interpolate(a,b,t)
            w,_,_,z = p["q_wxyz"]
            lift = 0.
            if "route_s" in a:
                clocks[name] = a["route_s"]+f*(b["route_s"]-a["route_s"])
                lift = a["lift_m"]+f*(b["lift_m"]-a["lift_m"])
            actors[key] = [*p["p_m"][:2],math.degrees(2*math.atan2(z,w)),lift]
        self.cached_state = t,(actors,clocks)
        return actors,clocks

    def cargo(self,now):
        t = round((now-self.start_s)*1e9)
        actors,clocks = self.state(t)
        return inventory_at(self.events,clocks,now,{v:actors[k] for k,v in self.ids.items()})

    def snapshot(self,scene_ns):
        actors,clocks = self.state(scene_ns-self.start_s*10**9)
        loads = {key:load_time(legs,clocks) for key,legs in self.loads.items()}
        return dict(actors=actors,loads=loads)
