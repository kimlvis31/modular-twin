"""Site execution. One server, one process model per vehicle, one program per UWB endpoint."""
from collections import Counter
from copy import deepcopy
from time import perf_counter
import math

from common.protocol import check,boundary
from core.domains import engine
from evaluation import metrics
from controller.propagation import execute
from hardware.deployment import Deployment
from hardware.firmware import load
from network.packets import account
from simulation.computers import Computers
from radio.device import AIR_NS


class System(Deployment):
    def __init__(self,cfg,specs,policy,seed,scene,stack,measure,channel):
        self.cfg,self.measure,self.channel = cfg,measure,channel
        self.seed,self.policy = seed,policy
        self.frames,self.book = [],[]
        self.stats,self.tags = Counter(initial=0),Counter()
        self.grid,self.last,self.wait = {"counts":{"samples":0,"max_gap_ns":0}},{},{}
        self.elapsed,self.decision_s = 0,0.
        self.budget = cfg.get("attempt_budget",cfg["slots"])
        self.inventory = {}
        for i,(n,module) in enumerate(sorted(scene["radio_scene"]["modules"].items()),1):
            owner = module["device"]
            self.tags[n] = 0.
            self.inventory[n] = dict(address=i,host=owner,
                role="anchor" if owner.startswith("forklift") else "tag")
        self.roles = {n:int(item["role"]=="tag") for n,item in self.inventory.items()}
        self.host,self.programs = load(cfg["firmware"],self.inventory)
        self.memory = {}
        self.pending = []
        self.computers = Computers(cfg,self.inventory,self.programs,policy,seed,stack)
        self.mcu = engine(cfg,"mcu")
        self.ports = self.computers.wire
        self.links = [(a,t) for a in self.computers.links for t in self.roles if self.roles[t]]
        self.pairs = {}
        self.server_inbox = []

    def instances(self):
        return dict(firmware=len(self.programs),controller=len(self.computers.hosts),server=1)

    def describe(self):
        return dict(instances=self.instances(),roles=dict(Counter(r["role"] for r in self.inventory.values())),
                    pair_count=len(self.links),ports={name:dict(status=status,ready_ns=ready)
                        for name,(status,ready) in self.ports.state["opened"].items()})

    def save_devices(self):
        return dict(memory=self.memory,host=self.host.state,computers=self.computers.checkpoint(),
                    inbox=self.server_inbox,pending=self.pending)

    def restore_devices(self,state):
        self.memory,self.host.state = state["memory"],state["host"]
        self.computers.restore(state["computers"])
        self.server_inbox = state["inbox"]
        self.pending = state["pending"]

    def prepare_devices(self,plans,ports,now,nodes=None):
        serial = []
        for plan in plans:
            for n,settings in plan["devices"].items():
                settings.update(self.inventory[n])
                if n in plan.get("commands",{}):
                    check(not self.roles[n],"Tag has no wired port")
                    app = (nodes or self.computers.nodes)[settings["host"]]
                    command = app.encode(n,plan["commands"][n])
                    sent = ports.transfer(n,"down",now,command)
                    sent.update(id=plan["id"]+"/down/"+n,parent=None)
                    serial.append(sent)
                    if sent["status"]=="ok" and sent["done_ns"]<=plan["begin"]:
                        settings["command"] = ports.receive(sent).hex()
        return serial

    def calendar(self,windows):
        host = deepcopy(self.host)
        wire = engine(self.cfg,"wired").create(self.cfg,self.computers.links)
        wire.state["opened"] = deepcopy(self.ports.state["opened"])
        nodes = {n:deepcopy(self.computers.nodes[n]) for n in self.computers.hosts}
        state = {}
        remaining = self.cfg.get("run_attempt_budget")
        for k in range(windows):
            now,end = [boundary(i,self.cfg["rate_hz"]) for i in (k,k+1)]
            wire.prune(now)
            check(all(app.calendar() for app in nodes.values()),
                  "No independent controller calendar")
            requests = self.computers.offers(k,now,nodes)
            plans = host.build_schedule((now,end,k),deepcopy(self.inventory),requests,self.options(remaining))
            self.prepare_devices(plans,wire,now,nodes)
            if remaining is not None:
                remaining -= sum(bool(p.get("pair")) for p in plans)
                check(remaining>=0,"Exceeded session budget")
            last = now
            entries = []
            for plan in plans:
                check(last<=plan["begin"]<plan["end"]<=end,"Overlapping sessions")
                last = plan["end"]
                initial = host.dependencies(plan,state)
                check(set(initial)==set(plan["devices"]),"Unresolved session dependencies")
                entries.append(dict(plan={n:v for n,v in plan.items() if n!="commands"},initial=deepcopy(initial)))
            yield entries

    def step(self,ctx,world):
        cfg,s = self.cfg,self.stats
        k,now,end = ctx["step_id"],ctx["t0_ns"],ctx["t1_ns"]
        self.elapsed = end
        pc = self.computers
        started = perf_counter()
        pc.begin(ctx)
        requests = pc.offers(k,now)
        self.decision_s += perf_counter()-started
        s["generated"] += len(requests)
        limit = cfg.get("run_attempt_budget")
        options = self.options(None if limit is None else limit-s["attempts"])
        plans = self.host.plan((now,end,k),deepcopy(self.inventory),requests,options)
        serial = self.prepare_devices(plans,self.ports,now)
        def build(plan):
            return self.mcu.create(cfg,self.seed,world.start_s*10**9,plan,self.programs,self.memory,self.roles)
        horizon = getattr(self,"horizon",None)
        results = horizon.read(k,plans) if horizon else execute(plans,build,self.measure,now,end)
        events,attempts = [],[]
        issued = 0
        for plan,item in zip(plans,results,strict=True):
            logs = item.pop("events")
            events.extend(logs)
            if not logs and not item["legs"]:
                continue
            s["transmissions"] += item["tx_count"]
            s["offered_ns"] += item["tx_count"]*AIR_NS
            occupied_until = plan["begin"]
            for event in logs:
                if event["kind"]=="tx":
                    finish = event["ns"]+AIR_NS
                    s["occupied_ns"] += finish-max(occupied_until,event["ns"])
                    occupied_until = finish
            pair = plan.get("pair")
            if pair:
                issued += 1
                key = "/".join(pair)
                s["grant/"+key] += 1
                s["gap/"+key] = max(s["gap/"+key],plan["begin"]-self.last.get(key,0))
                self.last[key] = plan["begin"]
            for event in logs:
                if event["kind"]!="serial_write":
                    continue
                n = event["device"]
                check(not self.roles[n],"Tag cannot send a server report")
                record = self.ports.transfer(n,"up",event["ns"],bytes.fromhex(event["payload"]))
                record.update(device=n,id=event["id"]+"/up",parent=event["id"])
                serial.append(record)
                if record["status"]=="ok":
                    self.pending.append(dict(record=record,source=item["id"],start=plan["begin"]))
            if not pair and not item["tx_count"]:
                continue
            item.update(status="unreported",retry=0,pair=list(pair) if pair else None,
                        request_id=plan.get("request_id"),reading_m=None,measurement_valid=False)
            account(s,item)
            attempts.append(item)
        s["rejected"] += len(requests)
        s["attempts"] += issued
        remaining = []
        by_id = {a["id"]:a for a in attempts}
        for msg in sorted(self.pending,key=lambda x:x["record"]["done_ns"]):
            record = msg["record"]
            done = record["done_ns"]
            if done>=end:
                remaining.append(msg)
                continue
            n = record["device"]
            payload = self.ports.receive(record)
            controller = pc.nodes[record["host"]]
            data = controller.decode(n,payload,self.host.read,self.inventory)
            frame = dict(source=n,payload=payload.hex(),serial_id=record["id"],
                         exchange_id=msg["source"],measured_ns=msg["start"],done_ns=done,data=data)
            pc.enqueue(done,record["host"],"wire",dict(frame=frame))
            if msg["source"] in by_id:
                a = by_id[msg["source"]]
                a["status"] = "wired"
                if "range_m" in data:
                    a.update(reading_m=data["range_m"],measurement_valid=True,status="ok")
            if "range_m" in data:
                s["ok"] += 1
                s["success/"+"/".join(data["pair"])] += 1
            s["serial_frames"] += 1
        self.pending = remaining
        for item in attempts:
            if item["status"]=="unreported":
                if any(m["source"]==item["id"] for m in remaining):
                    item["status"] = "serial_pending"
                elif item["pair"]:
                    item["failure"] = next((leg["status"] for leg in item["legs"] if leg["status"]!="ok"),"no_report")
                    s["failure_"+item["failure"]] += 1
                    s["lost"] += 1
                else:
                    item["status"] = "broadcast"
        started = perf_counter()
        commands = pc.finish(ctx)
        self.decision_s += perf_counter()-started
        self.evaluate(pc.decisions,world,ctx)
        consumed,self.frames = self.frames,pc.frames
        self.server_inbox = pc.reports
        return dict(decisions=pc.decisions,attempts=attempts,devices=self.energy(events,now,end),
                    events=events,serial=serial,server_frames=pc.frames,consumed=consumed,reports=pc.reports,
                    system_events=pc.events,commands=commands,
                    publications=[p for p in pc.publications if p["topic"]!="links"])

    def evaluate(self,rows,world,ctx):
        now,end = ctx["t0_ns"],ctx["t1_ns"]
        if rows:
            truth = world.at(now)[0]
            for row in rows:
                pair = row["pair"]
                metrics.evaluate(self.grid,pair,now,end,row,math.dist(*(truth[n] for n in pair)),self.cfg["threshold_m"])
                self.stats["delivered"] += len(row["received"])

    def consume(self,ctx,world,record):
        # Inject only payloads that actually reached the server. Never replay TX as reception.
        pc = self.computers
        self.elapsed = ctx["t1_ns"]
        pc.begin(ctx)
        received = {e["packet"]["seq"]:dict(e["packet"],parent=e["id"]) for e in record["system_events"]
                    if e["kind"]=="wifi" and e["packet"]["target"]=="server" and e["status"]=="ok"}
        for packet in received.values():
            pc.enqueue(packet["done_ns"],"server","wifi",packet)
        pc.finish(ctx)
        self.evaluate(pc.decisions,world,ctx)
        self.server_inbox = pc.reports
        consumed,self.frames = self.frames,pc.frames
        return dict(record,decisions=pc.decisions,recorded_radio=True,server_frames=pc.frames,
                    consumed=consumed,reports=pc.reports,
                    publications=[p for p in pc.publications if p["topic"]!="links"])

    def summary(self):
        result = super().summary()
        result.update(instances=self.instances(),
                      wifi_packets=self.computers.wifi.state["sequence"],pending_reports=len(self.pending))
        return result
