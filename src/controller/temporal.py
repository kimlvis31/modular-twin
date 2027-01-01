"""Confirmed and optional predictive scheduling for isolated warehouse slots."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import Queue
from time import perf_counter_ns
from types import SimpleNamespace

from common.protocol import boundary, check
from network import packets


def forecast(net, slots, now, budget, wait, last):
    """Predict just the success branch. Never change the live request queue or MAC."""
    waiting, plan = [], []
    for slot in range(net.cfg["slots"]):
        t = now+(slot+1)*1_000_000
        waiting.extend(slots.get(slot,()))
        waiting = [e for e in waiting if t<e[3]]
        if not waiting or len(plan)>=budget:
            continue
        entry = min(waiting,key=lambda e:net.rank(e,wait,last))
        waiting.remove(entry)
        plan.append((t,entry[0]))
        last["/".join(entry[0])] = t
    for pair in {e[0] for e in waiting}:
        key = "/".join(pair)
        wait[key] = wait.get(key,0)+1
    for _,pair in plan:
        wait.pop("/".join(pair),None)
    return plan


def queue_for(items):
    queue = Queue()
    for item in items:
        queue.put(item)
    return queue


@contextmanager
def borrow(queue):
    item = queue.get()
    try:
        yield item
    finally:
        queue.put(item)


class Exchange:
    """One private packet stream. Submit each reply only after its own RX succeeded."""
    def __init__(self, pool, paths):
        self.pool,self.paths = pool,paths
        self.tracer = self
        self.spans = []
        self.hits = 0

    def trace(self,t,tx,rx):
        entry = self.paths.get((t,tuple(tx),tuple(rx)))
        if entry is not None:
            self.hits += 1
            return entry
        check(not hasattr(self.pool.paths,"sealed"),"TX is outside the sealed propagation schedule")
        with borrow(self.pool.solvers) as worker:
            value = worker.trace(t,tx,rx)
            start,end = worker.last_interval
            self.spans.append((start,end,t,"rt"))
            return value

    def packets(self,jobs):
        check(len(jobs)==1,"Only isolated time slots can be predicted")
        with borrow(self.pool.receivers) as receiver:
            start = perf_counter_ns()
            result = receiver.packets(jobs)
            self.spans.append((start,perf_counter_ns(),jobs[0][2]["scene_ns"],"rx"))
            return result


def overlap(intervals):
    """Wall ns with work on at least two distinct simulation times, counted once."""
    points = sorted((t,delta,tx) for start,end,tx,_ in intervals
                    for t,delta in ((start,1),(end,-1)))
    active = Counter()
    total = prev = 0
    for t,delta,tx in points:
        if len(active)>1:
            total += t-prev
        active[tx] += delta
        if not active[tx]:
            del active[tx]
        prev = t
    return total


class Timeline:
    def __init__(self,paths,receivers,steps,stack):
        self.paths,self.steps = paths,steps
        self.solvers = queue_for(paths.workers)
        self.receivers = queue_for(receivers)
        self.engines = receivers
        self.executor = stack.enter_context(ThreadPoolExecutor(
            len(paths.workers)+len(receivers),thread_name_prefix="time-phy"))
        self.stats = Counter(matched=0,discarded=0,fallbacks=0,cross_window=0)
        self.jobs = {}
        self.tables = {}
        self.previous = []
        self.submitted = {}
        self.example = None
        self.accepted = []

    def calculate(self,t,pair,paths):
        exchange = Exchange(self,paths)
        # The radio reads only immutable options, clock origin and deterministic seeds.
        shadow = SimpleNamespace(cfg=self.cfg,seed=self.seed,channel="auto",
                                 measure=exchange,stats=Counter())
        item = dict(at_ns=t,pair=pair)
        packets.transmit(shadow,SimpleNamespace(start_s=self.origin),[item],t)
        return item,exchange

    def submit(self,k,key):
        if key not in self.jobs:
            self.submitted.setdefault(k,perf_counter_ns())
            self.jobs[key] = (k,self.executor.submit(self.calculate,*key,self.tables[k]))

    def prepare(self,net,ctx,slots,budget,origin):
        k = ctx["step_id"]
        if not hasattr(self,"cfg"):
            self.cfg,self.seed,self.origin = net.cfg,net.seed,origin
        check(net.cfg is self.cfg and net.seed==self.seed and origin==self.origin,
              "Time executor cannot span conditions")
        wait,last = net.wait.copy(),net.last.copy()
        plan = forecast(net,slots,ctx["t0_ns"],budget,wait,last)
        if k not in self.tables:
            self.tables[k] = self.paths.recorded(k)
        for key in plan:
            self.submit(k,key)
        # These requests already exist. Do not run a future policy or expose future RX.
        if k+1>=self.steps or not net.book:
            return
        now = ctx["t1_ns"]
        upcoming = {}
        for pair,qid,retry,earliest,deadline,priority in net.book:
            slot = max(0,(earliest-now+999999)//1000000-1)
            if slot<net.cfg["slots"] and deadline>now:
                upcoming.setdefault(slot,[]).append((pair,qid,retry,deadline,priority))
        limit = net.cfg.get("run_attempt_budget")
        remaining = net.budget
        if limit:
            remaining = min(remaining,max(0,limit-net.stats["attempts"]-len(plan)))
        ahead = forecast(net,upcoming,now,remaining,wait,last)
        if ahead:
            self.tables[k+1] = self.paths.recorded(k+1)
            for key in ahead:
                self.submit(k+1,key)
            self.stats["lookahead"] += len(ahead)

    def collect(self,key,accepted):
        k,task = self.jobs.pop(key)
        if not accepted and task.cancel():
            self.stats["cancelled"] += 1
            return
        item,exchange = task.result()
        self.paths.stats["requested"] += len(item["legs"])
        self.paths.stats["reused"] += exchange.hits
        if not accepted:
            self.stats["discarded"] += 1
            self.stats["discarded_packets"] += len(item["legs"])
            return
        check(key==(item["at_ns"],item["pair"]),"Mismatched temporal result")
        self.accepted.extend(exchange.spans)
        self.stats["committed_packets"] += len(item["legs"])
        return item

    def resolve(self,k,t,pair):
        key = t,pair
        if key in self.jobs:
            self.stats["matched"] += 1
        else:
            self.stats["fallbacks"] += 1
            self.submit(k,key)
        return self.collect(key,True)

    def finish(self,k):
        for key,(window,_) in list(self.jobs.items()):
            if window==k:
                self.collect(key,False)
        del self.tables[k]
        # Confirmed plans can run many windows ahead, including across idle ticks.
        # Retain every span that could still intersect an outstanding submission.
        self.submitted.pop(k,None)
        cutoff = min(self.submitted.values(),default=perf_counter_ns())
        curr,prev = self.accepted,[span for _,span in self.previous]
        for kind,label in ((None,"overlap_s"),("rt","rt_overlap_s"),("rx","receiver_overlap_s")):
            a = [s for s in prev if not kind or s[3]==kind]
            b = [s for s in curr if not kind or s[3]==kind]
            self.stats[label] += (overlap(a+b)-overlap(a))/1e9
        for window,(a,b,t,phase) in self.previous:
            for c,d,u,next_phase in curr:
                shared = min(b,d)-max(a,c)
                if shared>0 and t!=u:
                    self.stats["cross_window"] += 1
                    if not self.example or shared>self.example["overlap_ns"]:
                        self.example = dict(windows=[window,k],scene_ns=[t,u],
                                            operations=[phase,next_phase],overlap_ns=shared)
        self.previous.extend((k,span) for span in curr)
        self.previous = [(window,span) for window,span in self.previous if span[1]>cutoff]
        self.accepted = []
        if k+1==self.steps:
            check(not self.jobs,"Undrained time workers")

    def summary(self,performance):
        calls,profile,cache = Counter(),Counter(),Counter()
        for engine in self.engines:
            calls.update(engine.calls)
            profile.update(engine.profile)
            cache.update(engine.cache_info()._asdict())
        performance.update(temporal=dict(self.stats,example=self.example),packet_calls=dict(calls),
                           matlab=dict(profile),packet_cache=dict(cache))

class BatchExchange(Exchange):
    """Several independent exchanges can share one MATLAB call per radio leg."""
    def packets(self,jobs):
        with borrow(self.pool.receivers) as receiver:
            start = perf_counter_ns()
            result = receiver.packets(jobs)
            self.spans.append((start,perf_counter_ns(),jobs[0][2]["scene_ns"],"rx"))
            return result


def fixed_contract(net, k, slots, budget):
    """Only adapters explicitly promising periodic requests can cross future decisions."""
    if (net.policy!="fixed" or net.cfg.get("run_attempt_budget") or
            budget!=net.cfg["slots"] or not net.pairs or net.cfg["slots"]>14):
        return None
    contracts = set()
    for pair in net.pairs.values():
        pipe = pair.pipeline
        node = pipe.graph["outputs"]["requests"].split(".")[0]
        planner = getattr(pipe.nodes[node][0],"fixed_schedule",None)
        if not planner:
            return None
        contracts.add(planner())
    if len(contracts)!=1 or None in contracts:
        return None
    last,period,lifetime = contracts.pop()
    if period<1 or lifetime<=budget*1_000_000 or last>k+1:
        return None
    if any(slots.values()):
        entries = slots.get(0,())
        if (len(entries)!=len(net.pairs) or set(e[0] for e in entries)!=net.pairs.keys()
                or any(e[2] or e[4]!=1 for e in entries)):
            return None
    return (k+1 if last==k+1 else last+period),period,lifetime


def confirmed_prefix(net, entries, at, limit, busy):
    """A retry must never outrank the next grant, even if every pending reply fails."""
    waiting = list(entries)
    plan,possible = [],[]
    last = net.last.copy()
    held = busy.copy()
    for offset in range(limit):
        t = at+offset*1_000_000
        waiting = [entry for entry in waiting if entry[3]>t]
        if not waiting:
            break
        rank = lambda e: net.rank(e,net.wait,last)
        winner = min(waiting,key=rank)
        pair,qid,retry,deadline,priority = winner
        if (any(held.get(n,0)>t for n in pair) or
                any(e[3]>t and rank(e)<=rank(winner) for e in possible)):
            break
        waiting.remove(winner)
        plan.append((t,pair))
        last["/".join(pair)] = t
        if retry<net.cfg["retries"]:
            possible.append((pair,qid,retry+1,deadline,priority))
        # Even an unsuccessful Final can hold the radio for its timeout.
        for n in pair:
            held[n] = t+net.cfg["mac"]["timeout_us"]*1000+1_000_000
    return plan


class ConfirmedTimeline(Timeline):
    """Stream the full independent schedule in bounded groups. Commit on the MAC clock."""
    def __init__(self,*args):
        super().__init__(*args)
        self.batch_size = 2
        self.groups = {}
        self.plans = {}
        self.cursor = None

    def group(self,keys,paths):
        exchange = BatchExchange(self,paths)
        shadow = SimpleNamespace(cfg=self.cfg,seed=self.seed,channel="auto",
                                 measure=exchange,stats=Counter())
        world = SimpleNamespace(start_s=self.origin)
        items = [dict(at_ns=t,pair=pair) for t,pair in keys]
        streams = [packets.events(shadow,world,[item],item["at_ns"]) for item in items]
        packets.drive(streams,exchange)
        return items,exchange

    def enqueue(self,k,plan):
        if not plan:
            return
        self.stats["multi_grant_batches"] += int(len(plan)>1)
        if k not in self.tables:
            self.tables[k] = self.paths.recorded(k)
        self.submitted.setdefault(k,perf_counter_ns())
        for i in range(0,len(plan),self.batch_size):
            keys = plan[i:i+self.batch_size]
            future = self.executor.submit(self.group,keys,self.tables[k])
            for j,key in enumerate(keys):
                self.groups[key] = future,j
        self.stats["peak_queued"] = max(self.stats["peak_queued"],len(self.groups))
        self.stats["planned"] += len(plan)

    def prepare(self,net,ctx,slots,budget,origin):
        k,now = ctx["step_id"],ctx["t0_ns"]
        self.cfg,self.seed,self.origin = net.cfg,net.seed,origin
        if k not in self.tables:
            self.tables[k] = self.paths.recorded(k)
        if net.cfg["reception_model"]!="ideal":
            self.stats["causal_windows"] += 1
            return
        wait,last = net.wait.copy(),net.last.copy()
        live = forecast(net,slots,now,budget,wait,last)
        if k in self.plans:
            check(self.plans.pop(k)==live,"Fixed schedule contract violated")
        else:
            self.enqueue(k,live)
        if self.cursor is None:
            contract = fixed_contract(net,k,slots,budget)
            if contract is None:
                self.stats["causal_windows"] += 1
                return
            self.cursor,self.period,self.lifetime = contract
            self.wait,self.last = wait,last
        # Stream directly between scheduled windows, including gaps and resumed runs.
        # The committed controller, energy and RNG state never enter the planner.
        while self.cursor<self.steps and len(self.groups)<32 and len(self.plans)<16:
            tick = self.cursor
            t = boundary(tick,net.cfg["rate_hz"])
            entries = [(p,"scheduled",0,t+self.lifetime,1) for p in net.pairs]
            plan = forecast(net,{0:entries},t,budget,self.wait,self.last)
            self.plans[tick] = plan
            self.enqueue(tick,plan)
            self.stats["lookahead"] += len(plan)
            self.stats["max_lead_windows"] = max(self.stats["max_lead_windows"],tick-k)
            self.cursor += self.period

    def ready(self,net,k,slots,slot,t,remaining,busy):
        if self.cfg["reception_model"]=="ideal" or not slots[slot]:
            return
        if any((t,e[0]) in self.groups for e in slots[slot]):
            return
        # Stop before any new arrival can change the queue.
        width = min(remaining,self.cfg["slots"]-slot)
        for j in range(1,width):
            if slots.get(slot+j):
                width = j
                break
        plan = confirmed_prefix(net,slots[slot],t,width,busy)
        self.enqueue(k,plan)
        if len(plan)<width:
            self.stats["barriers"] += 1

    def resolve(self,k,t,pair):
        key = t,pair
        if key not in self.groups:
            self.enqueue(k,[key])
            self.stats["fallbacks"] += 1
        future,j = self.groups.pop(key)
        started = perf_counter_ns()
        items,exchange = future.result()
        self.stats["commit_wait_s"] += (perf_counter_ns()-started)/1e9
        if j==0:
            self.paths.stats["requested"] += sum(len(item["legs"]) for item in items)
            self.paths.stats["reused"] += exchange.hits
            self.accepted.extend(exchange.spans)
        item = items[j]
        check((item["at_ns"],item["pair"])==key,"Wrong grant")
        self.stats["committed_packets"] += len(item["legs"])
        self.stats["matched"] += 1
        return item

    def finish(self,k):
        super().finish(k)
        check(not self.groups or min(self.groups)[0]>=boundary(k+1,self.cfg["rate_hz"]),
              "A scheduled grant was not committed")
        if k+1==self.steps:
            check(not self.groups and not self.plans,"Incomplete schedule")
