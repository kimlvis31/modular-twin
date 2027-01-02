"""Compile fixed device reservations, run independent sessions, then drain them in order."""
from copy import deepcopy
from time import perf_counter
from types import SimpleNamespace

from common.protocol import check, boundary, digest
from controller.horizon_pool import Pool, spread, prioritized
from hardware.engine import Interval
from hardware.firmware import discover
from hardware.serial import Ports
from storage.horizon import Work, verify


def capability(selection):
    profiles = discover()
    names = set(selection.values())
    if len(names)!=1 or selection["host"] not in profiles:
        return None
    meta = profiles[selection["host"]].metadata
    opt = meta.get("scheduling",{})
    if meta["api"]!=2 or not opt.get("fixed") or not opt.get("independent_sessions"):
        return None
    return "sessions" if opt["conditional_transmissions"] else "full"


def reservation(plan):
    # Downlink commands have already passed through Ports. Only bytes that
    # arrived on time are visible in the per-device ready configuration.
    return {key:value for key,value in plan.items() if key!="commands"}


def schedule(net,windows):
    if hasattr(net,"calendar"):
        yield from net.calendar(windows)
        return
    cfg = net.cfg
    host = deepcopy(net.host)
    ports = Ports(cfg["serial_port"])
    contracts = {}
    for pair,server in net.pairs.items():
        pipeline = server.pipeline
        name = pipeline.graph["outputs"]["requests"].split(".")[0]
        adapter = pipeline.nodes[name][0]
        check(hasattr(adapter,"fixed_plan"),"Selected policy cannot publish a fixed request calendar")
        contract = adapter.fixed_plan()
        check(contract and contract["period"]>0,"Expected a periodic fixed policy")
        contracts.setdefault(tuple(sorted(contract.items())),[]).append(pair)
    check(len(contracts)==1,"Fixed planning requires one request calendar")
    values,pairs = next(iter(contracts.items()))
    calendar = dict(values)
    remaining = cfg.get("run_attempt_budget")
    state = {}
    for k in range(windows):
        now,end = boundary(k,cfg["rate_hz"]),boundary(k+1,cfg["rate_hz"])
        if k==0:
            requests = [(pair,qid,start,deadline,priority)
                        for pair,qid,_,start,deadline,priority in net.book if start<end and deadline>now]
        elif k%calendar["period"]==0:
            qid = calendar["request_id"].format(step=k-1)
            requests = [(p,qid,now,now+calendar["lifetime_ns"],calendar["priority"]) for p in pairs]
        else:
            requests = []
        options = net.options(remaining)
        plans = host.build_schedule((now,end,k),deepcopy(net.inventory),requests,options)
        net.prepare_devices(plans,ports,now)
        if remaining is not None:
            remaining -= sum(bool(p.get("pair")) for p in plans)
            check(remaining>=0,"Exceeded the fixed radio budget")
        last = now
        entries = []
        for plan in plans:
            check(last<=plan["begin"]<plan["end"]<=end,
                  "Overlapping transmissions require a shared reservation")
            last = plan["end"]
            devices = plan["devices"]
            initial = host.dependencies(plan,state)
            check(set(initial)==set(devices) and all(n in net.roles for n in devices),
                  "Firmware did not resolve all device dependencies")
            entries.append(dict(plan=reservation(plan),initial=deepcopy(initial)))
        yield entries


class Horizon:
    def __init__(self,net,journal,cancel,progress):
        self.net = net
        self.work = Work(journal.db)
        self.journal = journal
        self.pump = None
        self.cancel = cancel
        self.progress = progress
        self.timeline = net.measure.temporal
        self.stats = self.timeline.stats
        self.active = {}
        self.report = None

    def finish(self,k,slot,value):
        window = self.active[k]
        window.output[slot] = dict(result=value,state=window.states[slot])
        window.remaining -= 1
        if not window.remaining:
            self.work.complete(k,window.key,window.output)
            del self.active[k]
            self.completed += 1
            self.notify()

    def notify(self):
        if self.report:
            self.report(computed=self.completed,active=len(self.active))
        if self.progress and (self.completed==self.total or self.completed%max(1,self.total//100)==0):
            print("RADIO",self.completed,self.total,flush=True)

    def windows(self,start):
        net = self.net
        order = prioritized if self.timeline.pipeline else spread
        for k in order(start,self.total):
            self.cancel()
            entries,key,done = self.work.tasks(k)
            if done or not entries:
                if not done:
                    self.work.complete(k,key,[])
                else:
                    self.stats["restored_windows"] += 1
                self.completed += 1
                self.notify()
                continue
            states = [x["initial"] for x in entries]
            self.active[k] = SimpleNamespace(remaining=len(entries),states=states,key=key,
                                             output=[None]*len(entries))
            cache = self.timeline.paths.recorded(k)
            nodes = []
            for slot,x in enumerate(entries):
                factory = net.mcu.create if hasattr(net,"mcu") else Interval
                stream = factory(net.cfg,net.seed,net.cfg["start_s"]*10**9,x["plan"],
                                  net.programs,states[slot],net.roles).run()
                nodes.append(SimpleNamespace(k=k,cache=cache,
                    stream=self.work.replay(k,slot,stream,self.stats),
                    finish=lambda value,k=k,slot=slot:self.finish(k,slot,value)))
            yield nodes

    def prepare(self,start,windows):
        self.total,self.completed = windows,start
        began = perf_counter()
        self.work.plan(windows,schedule(self.net,windows),self.cancel)
        staged = self.work.db.execute(
            "SELECT EXISTS(SELECT 1 FROM horizon_jobs) OR EXISTS(SELECT 1 FROM horizon_results)").fetchone()[0]
        if start or staged:
            verify(self.work.db,windows,start)
        self.stats["planning_s"] = perf_counter()-began
        self.stats["scheduled_windows"] = windows
        self.stats["scheduled_sessions"] = self.work.db.execute(
            "SELECT sum(sessions) FROM horizon_plan").fetchone()[0]
        if self.report:
            self.report('radio')
        self.pump = Pool(self.timeline,self.cancel).pump(self.windows(start),self.active)
        self.stats["radio_s"] = 0.
        if not self.timeline.pipeline or start==windows:
            self.advance(None)

    def close(self):
        if self.pump is not None:
            self.pump.close()
            self.work.flush()
            self.pump = None

    def advance(self,k):
        """Yield the SQLite connection to ordered processing while PHY calls run."""
        if self.pump is None:
            return
        last = k is None or k+1==self.total
        if not last and self.work.db.execute("SELECT 1 FROM horizon_results WHERE k=?",(k,)).fetchone():
            return
        self.journal.flush()
        began = perf_counter()
        try:
            for _ in self.pump:
                if not last and self.work.db.execute("SELECT 1 FROM horizon_results WHERE k=?",(k,)).fetchone():
                    self.stats["early_handoffs"] += 1
                    break
            else:
                check(self.completed==self.total,"Missing firmware results")
                self.pump = None
        finally:
            self.work.flush()
            self.stats["radio_s"] += perf_counter()-began

    def read(self,k,plans):
        entries,output = self.work.result(k)
        check(digest([x["plan"] for x in entries])==digest([reservation(p) for p in plans]),
              "Fixed calendar changed during ordered server replay")
        result = []
        for entry,row in zip(entries,output,strict=True):
            check(row["result"]["id"]==entry["plan"]["id"],"Wrong reservation")
            for name,expected in entry["initial"].items():
                current = self.net.memory.get(name,{})
                check(all(current.get(field,0)==v for field,v in expected.items()),
                      "Device state differs from the fixed plan")
            self.net.memory.update(row["state"])
            result.append(row["result"])
        return result
