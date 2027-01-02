"""Post-run metrics only. No references from simulation plugins into the recorded world."""
from collections import Counter,defaultdict
from bisect import bisect_left
import json
import math

from common.contracts import antenna
from common.protocol import check
from environments.warehouse.geometry import interpolate
from evaluation.episodes import Risk,NS,ratio,risk_rows
from evaluation.physical import commands


def quantile(values,q=.95):
    return sorted(values)[max(0,math.ceil(q*len(values))-1)] if values else None


def errors(values):
    return dict(n=len(values),mae_m=ratio(math.fsum(values),len(values)),
                rmse_m=math.sqrt(math.fsum(x*x for x in values)/len(values)) if values else None,
                p95_m=quantile(values))


def packet_ref(packet):
    # The baseline application includes references in its envelope. Opaque
    # payloads stay unlinked rather than joining unrelated events by proximity.
    try:
        frame = json.loads(bytes.fromhex(packet["payload"]))
        if isinstance(frame,dict) and isinstance(frame.get("exchange_id"),str):
            return frame["exchange_id"],frame.get("serial_id")
    except (ValueError,TypeError,KeyError,RecursionError):
        pass
    return None,None


class Measures:
    def __init__(self,scene,condition):
        self.label = condition
        self.body = scene["actor_ids"]
        self.keys = {v:k for k,v in self.body.items()}
        self.mounts = scene["radio_scene"]["modules"]
        self.owners = {k:self.keys[v["device"]] for k,v in self.mounts.items()}
        trucks = list(scene["schedule"]["tracks"])
        people = list(scene["schedule"]["people"])
        self.risk = Risk([a+"/"+b for a in trucks for b in people])
        self.n = Counter()
        self.status = Counter()
        self.times = defaultdict(list)
        self.open_brakes,self.brake_history = {},[]
        self.busy = Counter()
        self.last_valid = Counter()
        self.power = Counter()
        self.links = sum(v in trucks for v in self.owners.values())*sum(v in people for v in self.owners.values())
        self.history = {}
        self.observations = {}
        self.exchanges = {}
        self.server_events = {}
        self.tx = {}
        self.position_slots = 0
        self.age = Counter()
        self.end = 0

    def body_pair(self,pair):
        if not pair:
            return None
        return "/".join(self.owners[x] for x in pair)

    def step(self,row,save):
        now,end,k = row["t0_ns"],row["t1_ns"],row["step_id"]
        self.end = end
        data = row["results"][self.label]
        n = self.n
        commands(row,self.open_brakes,self.brake_history)
        poses = defaultdict(list)
        for p in row["poses"]:
            poses[p["body_id"]].append(p)

        def point(module,t):
            mount = self.mounts[module]
            track = poses[mount["device"]]
            i = max(0,bisect_left(track,t,key=lambda p:p["time_ns"])-1)
            return antenna(interpolate(track[i],track[i+1],t),mount["mount_m"])

        def note(kind,key,t,status,link=None,tx=None,parent=None,pair=None,detail=None):
            save((k,kind,key,t,status,link,tx,parent,pair,json.dumps(detail,separators=(",",":")) if detail else None))

        for key,item in data["devices"].items():
            self.power[key] += item["energy_mj"]
        for attempt in data["attempts"]:
            for leg in attempt["legs"]:
                self.tx[leg["tx_id"]] = attempt["id"]
            self.exchanges[attempt["id"]] = self.body_pair(attempt["pair"])
        for item in data["events"]:
            if item["kind"]=="tx":
                n["tx"] += 1
                uid = self.tx.get(item["id"])
                note("tx",item["id"],item["ns"],item["device"],uid,item["id"],
                     item.get("parent"),self.exchanges.get(uid),dict(size=len(item["payload"])//2))
        for attempt in data["attempts"]:
            uid,pair,t = attempt["id"],attempt["pair"],attempt["at_ns"]
            name = self.body_pair(pair)
            if pair:
                self.history[uid] = (pair,math.dist(*(point(m,t) for m in pair)))
            note("exchange",uid,t,attempt["status"],uid,pair=name,
                 detail=dict(modules=pair,failure=attempt.get("failure"),request=attempt.get("request_id")))
            for leg in attempt["legs"]:
                tx,rx = leg["tx"],leg["rx"]
                radio_pair = [tx,rx] if self.owners[tx].startswith("F") else [rx,tx]
                n["rx_opportunities"] += 1
                n["crc_checked"] += int(leg["crc_checked"])
                n["crc_passed"] += int(leg.get("crc_ok",False))
                self.status[leg["status"]] += 1
                note("path",leg["tx_id"]+"/"+rx,leg["tx_ns"],leg["status"],uid,leg["tx_id"],
                     leg["tx_id"],self.body_pair(radio_pair),
                     dict(tx=tx,rx=rx,arrival_ns=leg.get("arrival_ns"),air_ns=leg.get("air_ns"),
                          crc=leg.get("crc_ok"),paths=len(leg["propagation"]["paths"])))
        wired = {frame["serial_id"]:frame["exchange_id"] for frame in data["server_frames"]}
        for item in data["serial"]:
            n["wired_"+item["status"]] += 1
            self.times["wire"].append(item["done_ns"]-item["ns"])
            uid = wired.get(item["id"])
            note("wire",item["id"],item["ns"],item["status"],uid,parent=item["parent"],
                 pair=self.exchanges.get(uid),
                 detail=dict(direction=item["direction"],done_ns=item["done_ns"],device=item["device"]))
        tick = now
        for event in data["system_events"]:
            kind = event["kind"]
            device = event["device"]
            t = event["ns"]
            if kind=="dispatch":
                self.busy[device] += event["done_ns"]-t
                if device=="server" and event["event"]=="tick":
                    tick = event["done_ns"]
            if kind=="wifi":
                p = event["packet"]
                uid,parent = packet_ref(p)
                self.server_events[event["id"]] = uid
                n["wifi_"+p["status"]] += 1
                n["wifi_bytes"] += len(p["payload"])//2
                if p["status"]=="ok":
                    self.times["wifi"].append(p["done_ns"]-p["ns"])
                note("wifi",event["id"],t,p["status"],uid,parent=parent,pair=self.exchanges.get(uid),
                     detail=dict(source=device,target=p["target"],done_ns=p["done_ns"]))
            elif kind=="actuation":
                note("brake_request",event["id"],t,str(event["brake"]),detail=dict(body=device))
            elif kind=="dispatch" and event["event"] in ("wire","wifi"):
                uid = self.server_events.get(event["parent"]) or wired.get(event["parent"])
                note(kind,event["id"],t,event["event"],uid,parent=event["parent"],pair=self.exchanges.get(uid),
                     detail=dict(device=device,done_ns=event["done_ns"]))
        for frame in data["server_frames"]:
            note("server_frame",frame["serial_id"]+"/read",frame["available_ns"],"read",
                 frame["exchange_id"],parent=frame["serial_id"],pair=self.body_pair(frame["data"].get("pair")))
        for obs in data.get("reports",[]):
            uid,pair = obs["exchange_id"],obs["pair"]
            check(obs["measured_ns"]<=obs["available_ns"],"Negative delivery time")
            self.times["delivery"].append(obs["available_ns"]-obs["measured_ns"])
            if uid in self.history and pair==self.history[uid][0] and obs.get("range_m") is not None:
                self.times["ranging"].append(abs(obs["range_m"]-self.history[uid][1]))
            self.observations[obs["obs_id"]] = uid
            note("observation",obs["obs_id"],obs["available_ns"],obs["status"],uid,
                 pair=self.body_pair(pair),detail=dict(range_m=obs.get("range_m"),measured_ns=obs["measured_ns"]))
        rows = data["decisions"]
        states = risk_rows(rows,self.owners)
        if tick>now:
            self.risk.update(now,min(tick,end),{})
        if tick<end:
            self.risk.update(tick,end,states)
        positioned = set()
        for r in rows:
            a,b = r["pair"]
            if r.get("age_ns") is not None:
                self.age[r["age_ns"]] += 1
            if not r.get("stale") and r["range_m"] is not None:
                n["available"] += 1
                gap = now-self.last_valid[a,b]
                n["max_outage_ns"] = max(n["max_outage_ns"],gap)
                self.last_valid[a,b] = end
                self.times["decision"].append(abs(r["range_m"]-math.dist(point(a,now),point(b,now))))
            for track in r.get("states",[]):
                if track.get("valid") and track.get("frame_id")=="map" and track.get("p_m") is not None:
                    target = self.mounts.get(track["object_id"],{}).get("device",track["object_id"])
                    if target in poses:
                        positioned.add(target)
                        self.times["position"].append(math.dist(track["p_m"],poses[target][0]["p_m"]))
            if r["risk"]=="high" or r["received"]:
                for oid in r["received"]:
                    note("consume",f"{k}/{oid}",tick,r["risk"],self.observations.get(oid),
                         parent=oid,pair=self.body_pair([a,b]))
                note("decision",f"{k}/{a}/{b}",tick,r["risk"],pair=self.body_pair([a,b]),
                     detail=dict(received=r["received"],anchor=a,worker=b,age_ns=r["age_ns"]))
            n["consumed"] += len(r["received"])
        self.position_slots += len(positioned)
        for field in ("issued","applied"):
            for cmd in row.get("actuation",{}).get(field,[]):
                note(field,f"{k}/{field}/"+cmd["body"],cmd["effective_ns"],str(cmd["brake"]),detail=cmd)
        n["windows"] += 1

    def summary(self,episodes,rules,run):
        counts,items,alarms = self.risk.score(episodes,rules.lead_ns)
        t,n = self.times,self.n
        slots = self.links*n["windows"]
        energy = math.fsum(self.power.values())
        count = sum(self.age.values())
        rank = math.ceil(count*.95)
        p95 = None
        for value,freq in sorted(self.age.items()):
            rank -= freq
            if rank<=0:
                p95 = value
                break
        outage = max([n["max_outage_ns"],self.end if len(self.last_valid)<self.links else 0]+
                     [self.end-t for t in self.last_valid.values()])
        return dict(**counts,tx=n["tx"],rx=n["rx_opportunities"],rx_status=dict(self.status),
            pdr=ratio(self.status["ok"],n["rx_opportunities"]),crc_checked=n["crc_checked"],
            crc_passed=n["crc_passed"],crc_failure_rate=ratio(n["crc_checked"]-n["crc_passed"],n["crc_checked"]),
            reports=len(t["delivery"]),consumed=n["consumed"],delivery_p95_ns=quantile(t["delivery"]),
            wire_p95_ns=quantile(t["wire"]),wifi_p95_ns=quantile(t["wifi"]),traffic=dict(n),
            availability=ratio(n["available"],slots),link_windows=slots,max_outage_ns=outage,
            age_n=count,age_p95_ns=p95,mean_age_ns=ratio(sum(k*v for k,v in self.age.items()),count),
            ranging=errors(t["ranging"]),decision_range=errors(t["decision"]),position=errors(t["position"]),
            unpositioned_fraction=1-ratio(self.position_slots,len(self.body)*n["windows"]),
            device_mj=dict(self.power),energy_mj=energy,mj_per_consumed=ratio(energy,n["consumed"]),
            dispatch_budget_ns=dict(self.busy),brake_episodes=len(self.brake_history),
            stopped=sum(b["route_stopped_ns"] is not None for b in self.brake_history),
            completed=run["completed"],route_delay_s=run.get("interactive",{}).get("route_delay_s"),
            simulation_s=self.end/NS,execution_s=run["execution_s"],startup_s=run["startup_s"]),items,alarms
