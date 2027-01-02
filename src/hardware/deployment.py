"""Bridge firmware deployments to simulation time and the server's observation adapter."""
from collections import Counter
from copy import deepcopy
from common.protocol import check
from hardware.engine import Interval
from hardware.serial import Ports
from hardware.firmware import load
from controller.propagation import execute
from network.server import Network
from network.packets import account
from radio.profile import SCHEMAS, OBS
from radio.device import AIR_NS


class Deployment(Network):
    def __init__(self,cfg,specs,policy,seed,scene,stack,measure,channel):
        super().__init__(cfg,specs,policy,seed,scene,stack,measure,channel)
        modules = scene["radio_scene"]["modules"]
        self.inventory = {}
        for i,name in enumerate(sorted(self.tags),1):
            host = modules[name]["device"]
            self.inventory[name] = dict(address=i,role="anchor" if host.startswith("forklift") else "tag",
                                        host=host)
        self.roles = {n:int(item["role"]=="tag") for n,item in self.inventory.items()}
        self.host,self.programs = load(cfg["firmware"],self.inventory)
        if hasattr(self.host,"initial_requests"):
            self.book = self.host.initial_requests(self.pairs.keys())
        self.stats["initial"] = len(self.book)
        self.ports = Ports(cfg["serial_port"])
        self.memory = {}
        self.pending = []

    def save_devices(self):
        return dict(memory=self.memory,serial=self.ports.state,host=self.host.state,pending=self.pending)

    def restore_devices(self,state):
        self.memory = state["memory"]
        self.ports.state = state["serial"]
        self.host.state = state["host"]
        self.pending = state["pending"]

    def energy(self,events,now,end):
        levels = {**self.cfg["energy"],**self.cfg["mac"],"off_ma":0.}
        by_device = {name:[] for name in self.inventory}
        for e in events:
            if e["kind"]=="state":
                by_device[e["device"]].append((e["ns"],e["state"]))
        devices = {}
        for name,changes in by_device.items():
            durations = Counter()
            windows = []
            t,state = now,"sleep"
            for at,new in changes+[(end,"sleep")]:
                check(t<=at<=end,"Device state is not chronological")
                if t<at:
                    windows.append(dict(state=state,start_ns=t,end_ns=at))
                    durations[state] += at-t
                state,t = new,at
            board = levels.get("board_ma",0)*levels["volts"]*(end-now)/1e9
            total = board+sum(ns*levels[state+"_ma"] for state,ns in durations.items())*levels["volts"]/1e9
            self.tags[name] += total
            devices[name] = dict(energy_mj=total,board_mj=board,durations_ns=dict(durations),events=windows)
        return devices

    def options(self,remaining):
        capacity = min(self.cfg["slots"],self.budget)
        if remaining is not None:
            capacity = min(capacity,max(0,remaining))
        return dict(self.cfg.get("firmware_options",{}),slots=capacity)

    def prepare_devices(self,plans,ports,now):
        serial = []
        for plan in plans:
            for n,settings in plan["devices"].items():
                settings.update(self.inventory[n])
                if n in plan.get("commands",{}):
                    check(not self.roles[n],"Tag is not connected to the server")
                    sent = ports.transfer(settings["host"],"down",now,plan["commands"][n])
                    sent.update(device=n,id=plan["id"]+"/down/"+n,parent=None)
                    serial.append(sent)
                    if sent["status"]=="ok" and sent["done_ns"]<=plan["begin"]:
                        settings["command"] = ports.receive(sent).hex()
        return serial

    def step(self,ctx,world):
        cfg,s = self.cfg,self.stats
        k,now,end = ctx["step_id"],ctx["t0_ns"],ctx["t1_ns"]
        self.elapsed = end
        self.seen = {key:t for key,t in self.seen.items() if t>now}
        pending,self.book = self.book,[]
        decisions = self.decide(ctx,world,self.budget)
        requests = []
        for names,qid,_,earliest,deadline,priority in pending:
            if earliest>=end:
                self.book.append((names,qid,0,earliest,deadline,priority))
            elif deadline<=now:
                s["expired"] += 1
            else:
                requests.append((names,qid,earliest,deadline,priority))
        limit = cfg.get("run_attempt_budget")
        options = self.options(None if limit is None else limit-s["attempts"])
        plans = self.host.plan((now,end,k),deepcopy(self.inventory),requests,options)
        serial = self.prepare_devices(plans,self.ports,now)
        def build(plan):
            return Interval(cfg,self.seed,world.start_s*10**9,plan,self.programs,self.memory,self.roles)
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
                record = self.ports.transfer(self.inventory[n]["host"],"up",event["ns"],bytes.fromhex(event["payload"]))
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
        frames = []
        remaining = []
        reports = []
        for msg in sorted(self.pending,key=lambda x:x["record"]["done_ns"]):
            record = msg["record"]
            done = record["done_ns"]
            if done>end:
                remaining.append(msg)
                continue
            data = self.host.read(record["device"],self.ports.receive(record),deepcopy(self.inventory))
            frames.append(dict(source=record["device"],payload=self.ports.receive(record).hex(),
                               serial_id=record["id"],available_ns=done,data=data))
            if "range_m" not in data:
                continue
            pair = tuple(data["pair"])
            check(pair in self.pairs and record["device"] in pair,"Unexpected serial source")
            obs = dict(obs_id="o"+record["id"],exchange_id=msg["source"],pair=list(pair),
                       measured_ns=msg["start"],completed_ns=done,available_ns=done+cfg["delay_ms"]*1000000,
                       range_m=data["range_m"],status="ok")
            SCHEMAS[OBS][1]([obs])
            self.pairs[pair].inbox.append(obs)
            reports.append(obs)
            s["ok"] += 1
            s["success/"+"/".join(pair)] += 1
        consumed,self.frames = self.frames,frames
        self.pending = remaining
        s["serial_frames"] += len(frames)
        by_id = {r["exchange_id"]:r for r in reports}
        for item in attempts:
            if item["id"] in by_id:
                obs = by_id[item["id"]]
                item.update(status="ok",report=obs,completed_ns=obs["completed_ns"],
                            reading_m=obs["range_m"],measurement_valid=True)
            elif any(m["source"]==item["id"] for m in remaining):
                item["status"] = "serial_pending"
            elif not item["pair"]:
                item["status"] = "broadcast"
            else:
                item["failure"] = next((leg["status"] for leg in item["legs"] if leg["status"]!="ok"),"no_report")
                s["failure_"+item["failure"]] += 1
                s["lost"] += 1
        return dict(decisions=decisions,attempts=attempts,devices=self.energy(events,now,end),
                    events=events,serial=serial,server_frames=frames,consumed=consumed,reports=reports)

    def summary(self):
        out = super().summary()
        out["serial_frames"] = self.stats["serial_frames"]
        out["tx_events"] = self.stats["transmissions"]
        out["mae_m"] = out["rmse_m"] = None
        return out
