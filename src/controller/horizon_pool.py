"""Bounded execution of an implicit DAG of independent radio reservations."""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, wait
from time import perf_counter_ns
from heapq import heappush, heappop
from common.protocol import check


def prioritized(begin,end):
    """Keep three out of four admissions near the ordered commit frontier."""
    distant = spread(begin,end)
    pending = set()
    k = begin
    while k<end:
        for _ in range(3):
            while k in pending:
                pending.remove(k)
                k += 1
            if k>=end:
                return
            yield k
            k += 1
        for i in distant:
            if i>=k:
                pending.add(i)
                yield i
                break


def spread(begin,end):
    """Visit widely separated control windows first, including both endpoints."""
    if begin>=end:
        return
    yield begin
    if end-begin>1:
        yield end-1
    ranges = deque([(begin+1,end-1)])
    while ranges:
        lo,hi = ranges.popleft()
        if lo>=hi:
            continue
        mid = (lo+hi)//2
        yield mid
        ranges.extend(((lo,mid),(mid+1,hi)))


class Pool:
    """One scheduler thread owns all generators, caches, journal writes and dependencies."""
    def __init__(self,timeline,cancel):
        self.timeline = timeline
        self.cancel = cancel
        self.stats = timeline.stats
        self.batches = {"trace":deque(),"receive":deque()}
        self.limit = {"trace":len(timeline.paths.workers),"receive":len(timeline.engines)}
        self.running = dict.fromkeys(self.limit,0)
        self.pending = {}
        self.intervals = []
        self.overlaps = []
        self.covered = {"trace":0,"receive":0}
        self.union_end = 0

    def advance(self,node,reply=None):
        while True:
            try:
                kind,job = node.stream.send(reply)
            except StopIteration as done:
                node.finish(done.value)
                return
            check(kind in self.batches,"Invalid hardware dependency")
            if kind=="trace":
                t,tx,rx = job
                self.timeline.paths.stats["requested"] += 1
                key = (t,tuple(tx),tuple(rx))
                if key in node.cache:
                    self.timeline.paths.stats["reused"] += 1
                    reply = node.cache[key]
                    continue
            self.batches[kind].append((node,job))
            return

    def work(self,kind,jobs):
        devices = self.timeline.rt if kind=="trace" else self.timeline.rx
        device = devices.get()
        try:
            begin = perf_counter_ns()
            if kind=="receive":
                results = device.packets(jobs)
            else:
                results = [device.trace(*jobs[0])]
            end = perf_counter_ns()
            if kind=="trace" and getattr(device,"last_interval",None):
                begin,end = device.last_interval
            check(len(results)==len(jobs),"Incomplete hardware response")
            return results,begin,end
        finally:
            devices.put(device)

    def submit(self):
        for kind,q in self.batches.items():
            while q and self.running[kind]<self.limit[kind]:
                group = [q.popleft()]
                if kind=="receive":
                    while q and len(group)<self.timeline.width:
                        group.append(q.popleft())
                jobs = [x for _,job in group for x in ([job] if kind=="trace" else job)]
                submitted = perf_counter_ns()
                future = self.timeline.pool.submit(self.work,kind,jobs)
                self.pending[future] = kind,group,submitted
                self.running[kind] += 1
        self.stats["peak_queued"] = max(self.stats["peak_queued"],len(self.pending))

    def collect(self):
        complete = wait(self.pending,timeout=.5,return_when=FIRST_COMPLETED).done
        for future in complete:
            kind,group,submitted = self.pending.pop(future)
            results,begin,end = future.result()
            self.running[kind] -= 1
            self.stats[kind+"_worker_s"] += (end-begin)/1e9
            self.stats[kind+"_calls"] += 1
            self.stats[kind+"_jobs"] += sum(1 if kind=="trace" else len(job) for _,job in group)
            self.stats[kind+"_dispatch_s"] += max(0,begin-submitted)/1e9
            windows = {node.k for node,_ in group}
            heappush(self.intervals,(begin,end,kind,min(windows),max(windows)))
            offset = 0
            for node,job in group:
                count = 1 if kind=="trace" else len(job)
                self.advance(node,results[offset] if kind=="trace" else results[offset:offset+count])
                offset += count

    def measure(self):
        # Count actual intersecting calls, never just submissions or a single batched call.
        watermark = min((item[2] for item in self.pending.values()),default=perf_counter_ns())
        while self.intervals and self.intervals[0][0]<=watermark:
            begin,end,kind,first,last = heappop(self.intervals)
            # Sweep start times in order. Include concurrent calls only once per resource.
            self.stats[kind+"_busy_s"] += max(0,end-max(begin,self.covered[kind]))/1e9
            self.covered[kind] = max(end,self.covered[kind])
            self.stats["busy_s"] += max(0,end-max(begin,self.union_end))/1e9
            self.union_end = max(end,self.union_end)
            self.stats["overlap_s"] = max(0.,self.stats["trace_busy_s"]+self.stats["receive_busy_s"]-self.stats["busy_s"])
            self.overlaps = [x for x in self.overlaps if x[0]>begin]
            for finish,other,a,b in self.overlaps:
                gap = max(b-first,last-a)
                if gap>0:
                    key = kind if kind==other else "mixed"
                    self.stats[key+"_cross_window"] += 1
                    self.stats[key+"_max_gap"] = max(self.stats[key+"_max_gap"],gap)
            self.overlaps.append((end,kind,first,last))

    def run(self,windows,active):
        for _ in self.pump(windows,active):
            pass

    def pump(self,windows,active):
        # Keep a bounded number of windows resident. Producers can refill without
        # waiting for a slow reservation from another part of the schedule.
        high = max(8,2*sum(self.limit.values()))
        source = iter(windows)
        more = True
        try:
            while more or active or self.pending:
                self.cancel()
                new = []
                while more and len(active)<high:
                    nodes = next(source,None)
                    if nodes is None:
                        more = False
                    else:
                        new.append(deque(nodes))
                while new:
                    for q in new:
                        self.advance(q.popleft())
                    new = [q for q in new if q]
                self.submit()
                if self.pending:
                    yield None
                    self.collect()
                    self.measure()
                elif active:
                    raise RuntimeError("Unresolved radio dependency")
        finally:
            for future in self.pending:
                future.cancel()
            if self.pending:
                wait(self.pending)
        self.measure()
