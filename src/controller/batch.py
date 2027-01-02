"""Execution adapters for immutable motion, measured input and independent MACs."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
from copy import deepcopy
from time import perf_counter

from common.protocol import check, digest, boundary
from environments.warehouse.base import SITES
from evaluation import metrics
from network.server import Network
from radio.event_rt import open_tracer
from radio.rt_options import normalized
from radio.profile import SCHEMAS, OBS
from storage.journal import read_db, read_header, unpack
from storage.physical import load


class RecordedMotion:
    """Control cannot modify an immutable recording. Requests remain in the step journal."""
    def __init__(self, timeline, origin_s, ticks, source=None):
        self.source,self.observed = source,None
        self.timeline, self.origin_s, self.ticks = timeline, origin_s, ticks

    def advance(self, ctx, commands):
        check(not commands, "Recorded motion cannot apply actuator commands")
        if self.source:
            self.observed = self.source.step(ctx["step_id"])
            return self.observed["poses"]
        return self.timeline.poses(self.origin_s,ctx["step_id"],self.ticks)

    def commit(self):
        pass


class WorkerMotion:
    """Send a control frame only to a live worker."""
    observed = None

    def __init__(self, worker):
        self.worker = worker

    def advance(self, ctx, commands):
        check(not commands or self.worker.interactive,"Actuation requires an interactive worker")
        self.worker.on_boundary(ctx)
        return self.worker.step(commands)["poses"]

    def commit(self):
        self.worker.commit()


class Source:
    """Read one validated communication window at a time, independent of run length."""
    def __init__(self, path, stack):
        self.db = stack.enter_context(closing(read_db(path)))
        self.db.execute("BEGIN")
        head,end = read_header(self.db)
        self.meta,self.scene = head["manifest"],head["scene"]
        self.cfg = self.meta["config"]
        check(end and self.meta["clock"].get("radio_trigger") in ("mac_tx","fixed-tx-v1","firmware_tx")
              and self.cfg.get("schedule_id") in SITES
              and head["manifest_id"]=="m"+digest(self.meta)==end["manifest_id"]
              and digest(self.scene)==self.meta["scene_hash"]
              and head["run_id"]==end["run_id"]
              and end["steps"]==self.meta["clock"]["windows"]==self.db.execute(
                  "SELECT count(*) FROM steps").fetchone()[0], "Expected a complete base event journal")
        self.end = end
        self.identity = {key:end[key] for key in ("run_id","manifest_id","path_sha256","decisions_sha256")}

    def step(self,k):
        record = self.db.execute("SELECT payload,checksum FROM steps WHERE k=?",(k,)).fetchone()
        check(record,"Missing source window")
        row = unpack(record[0])
        hz = self.cfg["rate_hz"]
        check(digest(row)==record[1] and row["step_id"]==k and row["run_id"]==self.end["run_id"]
              and row["t0_ns"]==boundary(k,hz) and row["t1_ns"]==boundary(k+1,hz),
              "Invalid source window")
        return row


def prepare(args,cfg,stack):
    from environments.warehouse.people import select_schedule
    if args.batch=="physical":
        meta,source = load(args.input)
        select_schedule(cfg,meta["site"],source)
        if "live_interval" in source:
            begin,end = source["live_interval"]
            cfg.update(start_s=int(begin),seconds=int(end))
            start = args.start_s if args.start_s is not None else begin
            check(begin<=start<end and (args.seconds is None or start+args.seconds<=end),
                  "Outside the committed Interactive interval")
        args.motion_source = source
        args.physical_meta = meta
    else:
        src = args.sensor_source = Source(args.input,stack)
        labels = src.end["runs"]
        label = args.condition or (next(iter(labels)) if len(labels)==1 else None)
        check(label in labels,"Choose --condition from "+", ".join(labels))
        seed,policy = label.split("/")
        check(labels[label].get("delivered",0)>0 or labels[label].get("serial_frames",0)>0,"No delivered sensor measurements in this condition")
        args.condition = label
        args.receiver = src.meta["receiver"]
        cfg = deepcopy(src.cfg)
        # Historical policy flags remain in the source manifest only.
        for legacy in ("ideal_schedule","reception_model"):
            cfg.pop(legacy,None)
        cfg["seeds"],cfg["policies"] = [int(seed)],[policy]
    return cfg


class SensorNetwork(Network):
    """Recompute only decisions. The source MAC is immutable, including its failed attempts."""
    def consume(self,ctx,world,record):
        self.elapsed = ctx["t1_ns"]
        now = ctx["t0_ns"]
        self.seen = {key:t for key,t in self.seen.items() if t>now}
        self.book.clear()
        budget = self.budget
        limit = self.cfg.get("run_attempt_budget")
        if limit:
            budget = min(budget,max(0,limit-self.stats["attempts"]))
        decisions = self.decide(ctx,world,budget)
        self.frames = record.get("server_frames",[])
        received = {tuple(d["pair"]):d["received"] for d in record["decisions"]}
        check(len(received)==len(decisions) and all(
            received.get(d["pair"])==d["received"] for d in decisions),"Recorded receipt mismatch")
        self.book.clear()
        for r in record.get("reports",[]):
            SCHEMAS[OBS][1]([r])
            check(r["measured_ns"]<=r["completed_ns"]<=self.elapsed and
                  r["completed_ns"]<=r["available_ns"],"Invalid serial arrival")
            self.pairs[tuple(r["pair"])].inbox.append(r)
        for item in record["attempts"]:
            if "reports" not in record and item.get("report"):
                r = item["report"]
                SCHEMAS[OBS][1]([r])
                check(item["status"]=="ok" and r["pair"]==item["pair"]
                      and now<=r["measured_ns"]<=r["completed_ns"]<=r["available_ns"]
                      and r["completed_ns"]<=self.elapsed, "Invalid recorded report")
                self.pairs[tuple(r["pair"])].inbox.append(r)
        self.stats["attempts"] += len(record["attempts"])
        return dict(record,decisions=decisions,recorded_radio=True)

    def summary(self):
        values = metrics.summary(self.grid,self.stats,0,self.elapsed)
        for key in ("mj_per_hour","mj_per_success","success_rate"):
            values.pop(key)
        return dict(recorded_radio=True,attempts=self.stats["attempts"],delivered=self.stats["delivered"],
                    proposed_requests=self.stats["generated"],evaluation=values,
                    pending_reports=sum(len(p.inbox) for p in self.pairs.values()))


def key(job):
    t,tx,rx = job
    return t,tuple(tx),tuple(rx)


class Paths:
    """Bound cache to one control window. One CUDA process owns each scene."""
    def __init__(self,cfg,scene,args,stack,code):
        from core.domains import engine
        tracer = engine(cfg,"propagation").create if cfg.get("system") else open_tracer
        self.serial = getattr(args,"serial",False)
        count = getattr(args,"rt_workers",1)
        check(count==1 or getattr(args,"time_parallel",False) or getattr(args,"concurrent_radio",False) or len(cfg["policies"])*len(cfg["seeds"])>1,
              "Two workers need independent conditions. Select --sensing both.")
        if count>1:
            # Context stacks are isolated, including cleanup if a startup fails.
            owners = [stack.enter_context(ExitStack()) for _ in range(count)]
            with ThreadPoolExecutor(count) as startup:
                self.workers = list(startup.map(
                    lambda owner: owner.enter_context(tracer(cfg,scene)), owners))
            check(all(worker.runtime==self.workers[0].runtime for worker in self.workers),
                  "Inconsistent RT workers")
        else:
            self.workers = [stack.enter_context(tracer(cfg,scene)) for _ in range(count)]
        self.pool = stack.enter_context(ThreadPoolExecutor(count)) if count>1 and not (getattr(args,"time_parallel",False) or getattr(args,"concurrent_radio",False)) else None
        self.runtime = self.workers[0].runtime
        self.cache = {}
        self.stats = Counter()
        self.source = None
        self.origin = cfg["start_s"]
        self.hz = cfg["rate_hz"]
        if getattr(args,"reuse_channels",None):
            src = self.source = Source(args.reuse_channels,stack)
            check(not src.cfg.get("interactive"),"Live motion cannot supply fixed schedule channels")
            files = ("src/radio/rt_scene.py","src/radio/rt_backend.py","src/radio/event_rt.py",
                     "src/environments/warehouse/usd_assets.py",
                     "src/environments/warehouse/hour.py","src/environments/warehouse/hour_export.py")
            check(src.scene["schedule_hash"]==scene["schedule_hash"]
                  and src.scene["radio_scene"]["modules"]==scene["radio_scene"]["modules"]
                  and src.cfg["device"]["channel"]==cfg["device"]["channel"]
                  and src.cfg.get("fidelity")==cfg.get("fidelity")
                  and normalized(src.cfg["rt_events"])==normalized(cfg["rt_events"])
                  and src.cfg["rate_hz"]==self.hz
                  and src.meta["runtime"]["rt"]==self.runtime
                  and all(src.meta["code"].get(f)==code[f] for f in files),
                  "Channel source has incompatible motion, antennas, solver, frequency or material inputs")

    @property
    def profile(self):
        out = self.stats.copy()
        out["queries"] = 0
        for worker in self.workers:
            out.update(worker.profile)
        return out

    def begin(self,k):
        self.cache = self.recorded(k)

    def recorded(self,k):
        table = {}
        if not self.source:
            return table
        idx = k+(self.origin-self.source.cfg["start_s"])*self.hz
        if not 0<=idx<self.source.end["steps"]:
            return table
        start = perf_counter()
        row = self.source.step(idx)
        for data in row["results"].values():
            for attempt in data["attempts"]:
                by_time = {}
                for leg in attempt["legs"]:
                    tx,rx = leg["tx"],leg["rx"]
                    t = leg["scene_ns"]
                    check(t==self.source.cfg["start_s"]*10**9+leg["tx_ns"],"Mismatched TX origin")
                    # A stored desired path alone cannot replace a multi-radio interference query.
                    if self.source.cfg.get("firmware") or self.source.cfg["mac"].get("parallel_limit")==1:
                        value = leg["tx_m"],leg["rx_m"],leg["propagation"]
                        table.setdefault((t,(tx,),(rx,)),{(tx,rx):value})
                        if self.source.cfg.get("firmware"):
                            by_time.setdefault(t,{})[tx,rx] = value
                for t,links in by_time.items():
                    senders = tuple(dict.fromkeys(tx for tx,_ in links))
                    listeners = tuple(dict.fromkeys(rx for _,rx in links))
                    if len(links)==len(senders)*len(listeners):
                        table.setdefault((t,senders,listeners),links)
        self.stats["read_s"] += perf_counter()-start
        return table

    def many(self,jobs):
        start = perf_counter()
        keys = [key(job) for job in jobs]
        missing = list(dict.fromkeys(k for k in keys if k not in self.cache))
        self.stats["requested"] += len(keys)
        self.stats["reused"] += len(keys)-len(missing)
        for offset in range(0,len(missing),len(self.workers)):
            group = missing[offset:offset+len(self.workers)]
            if len(group)>1:
                futures = [self.pool.submit(worker.trace,*k) for worker,k in zip(self.workers,group)]
                for k,future in zip(group,futures):
                    self.cache[k] = future.result()
                self.stats["parallel_groups"] += 1
            else:
                self.cache[group[0]] = self.workers[0].trace(*group[0])
        result = [self.cache[k] for k in keys]
        if self.serial and not self.source:
            self.cache.clear()
        self.stats["dispatch_s"] += perf_counter()-start
        return result


def decisions(networks,ctx,window,args,measure,observed=None):
    src = getattr(args,"sensor_source",None)
    if src:
        record = observed["results"][args.condition]
        return {label:net.consume(ctx,window,record) for label,net in networks.items()}
    tracer = getattr(measure,"tracer",None)
    if isinstance(tracer,Paths):
        tracer.begin(ctx["step_id"])
    return {label:net.step(ctx,window) for label,net in networks.items()}
