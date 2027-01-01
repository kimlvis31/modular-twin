"""Whole-horizon propagation for an immutable, periodic, single-grant radio schedule."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import closing
from functools import lru_cache
from heapq import heappush, heappop
from time import perf_counter, perf_counter_ns
from threading import Condition, Event
import sqlite3

from common.protocol import check, boundary, digest
from controller.temporal import fixed_contract, forecast
from network.packets import ideal_times
from storage.journal import pack, unpack


def schedule(net, steps):
    """Generate all three physical transmissions without consulting radio observations."""
    contract = fixed_contract(net,0,{},net.budget)
    check(contract and contract[0]==contract[1], "Ideal requires a periodic fixed schedule adapter")
    _,period,lifetime = contract
    origin = net.cfg["start_s"]*10**9
    wait_age,last = {},{}
    seq = 0
    for k in range(0,steps,period):
        now = boundary(k,net.cfg["rate_hz"])
        entries = [(p,"scheduled",0,now+lifetime,1) for p in net.pairs]
        for t,pair in forecast(net,{0:entries},now,net.budget,wait_age,last):
            for phase,at in enumerate(ideal_times(net.cfg,t)):
                i = phase%2
                yield seq,k,origin+at,pair[i],pair[1-i]
                seq += 1


def lookup(db,k):
    table = {}
    for t,tx,rx,blob,checksum in db.execute(
            "SELECT scene_ns,tx,rx,paths,checksum FROM propagation WHERE k=? ORDER BY seq",(k,)):
        value = unpack(blob)
        check(digest([k,t,tx,rx,value])==checksum,"Corrupt precomputed path")
        table[t,(tx,),(rx,)] = {(tx,rx):value}
    return table


def solve(worker,job):
    _,_,t,tx,rx = job
    start = perf_counter_ns()
    result = worker.trace(t,[tx],[rx])[tx,rx]
    finish = perf_counter_ns()
    span = getattr(worker,"last_interval",None) or (start,finish)
    return result,span,getattr(worker,"solve_intervals",())


class Overlap:
    """Sweep finished intervals up to the oldest still-running submission."""
    def __init__(self):
        self.pending = []
        self.active = {}
        self.last = self.shared = self.total = 0

    def add(self,interval,stamp):
        start,end = interval
        heappush(self.pending,(start,1,stamp))
        heappush(self.pending,(end,-1,stamp))
        self.total += end-start

    def advance(self,limit):
        while self.pending and self.pending[0][0]<=limit:
            at,delta,stamp = heappop(self.pending)
            if len(self.active)>1:
                self.shared += at-self.last
            self.last = at
            count = self.active.get(stamp,0)+delta
            if count:
                self.active[stamp] = count
            else:
                self.active.pop(stamp,None)


def solve_many(worker,jobs):
    if len(jobs)==1:
        return [solve(worker,jobs[0])]
    return worker.trace_batch(jobs)


def run_workers(db,paths,count,cancel,progress,publish=None):
    """Each process owns one scene and a different part of the full timeline."""
    width = len(paths.workers)
    spans,solves = Overlap(),Overlap()
    loads = [0]*width
    pending = {}
    cached = lru_cache(2*width)(paths.recorded)
    hits = done = 0
    def commit(job,result):
        nonlocal done
        seq,k,t,tx,rx = job
        db.execute("UPDATE propagation SET paths=?,checksum=? WHERE seq=?",
                   (pack(result),digest([k,t,tx,rx,result]),seq))
        done += 1
        if done%128==0:
            db.commit()
        if done%32==0 or done==count:
            progress(done,count)

    def partition(lo,hi):
        while lo<hi:
            rows = db.execute("SELECT seq,k,scene_ns,tx,rx FROM propagation "
                              "WHERE seq>=? AND seq<? AND paths IS NULL ORDER BY seq LIMIT 128",
                              (lo,hi)).fetchall()
            if not rows:
                break
            yield from rows
            lo = rows[-1][0]+1

    queue = partition(0,count)
    done = db.execute("SELECT count(*) FROM propagation WHERE paths IS NOT NULL").fetchone()[0]
    resumed = done
    with ThreadPoolExecutor(width,thread_name_prefix="ideal-rt") as pool:
        def dispatch(i):
            nonlocal hits
            worker = paths.workers[i]
            jobs = []
            limit = 4 if hasattr(worker,"trace_batch") and not paths.source else 1
            for job in queue:
                cancel()
                _,k,t,tx,rx = job
                if paths.source:
                    hit = cached(k).get((t,(tx,),(rx,)))
                    if hit is not None:
                        commit(job,hit[tx,rx])
                        hits += 1
                        continue
                jobs.append(job)
                if len(jobs)==limit:
                    break
            if jobs:
                submitted = perf_counter_ns()
                pending[pool.submit(solve_many,worker,jobs)] = (i,jobs,submitted)
        for i in range(width):
            dispatch(i)
        while pending:
            for future in wait(pending,return_when=FIRST_COMPLETED).done:
                i,jobs,_ = pending.pop(future)
                for job,(value,span,intervals) in zip(jobs,future.result(),strict=True):
                    loads[i] += 1
                    spans.add(span,job[2])
                    for interval in intervals:
                        solves.add(interval,job[2])
                    commit(job,value)
                if publish:
                    db.commit()
                    publish(db)
                dispatch(i)
            limit = min((entry[2] for entry in pending.values()),default=float("inf"))
            spans.advance(limit)
            solves.advance(limit)
    db.commit()
    check(done==count,"Incomplete propagation phase")
    return dict(transmissions=count,worker_queries=loads,reused=hits,resumed=resumed,
                rt_overlap_s=spans.shared/1e9,solve_overlap_s=solves.shared/1e9,
                solve_sum_s=solves.total/1e9)


class Pipeline:
    """One RT producer publishes contiguous, durable windows to the controller."""
    def __init__(self,stack,path,paths,count,cancel,progress):
        self.condition = Condition()
        self.stop = Event()
        self.front = self.low = 0
        self.wait_s = 0.
        pool = stack.enter_context(ThreadPoolExecutor(1,thread_name_prefix="rt-producer"))
        stack.callback(self.stop.set)

        def check_stop():
            check(not self.stop.is_set(),"Stopped propagation producer")
            cancel()

        def produce():
            begin = perf_counter()
            with closing(sqlite3.connect(path,timeout=30)) as db:
                db.execute("PRAGMA synchronous=FULL")
                self.publish(db)
                stats = run_workers(db,paths,count,check_stop,progress,self.publish)
                seal(db)
                stats["trace_s"] = perf_counter()-begin
                return stats

        self.future = pool.submit(produce)
        self.future.add_done_callback(self.wake)

    def wake(self,future):
        with self.condition:
            self.condition.notify_all()

    def publish(self,db):
        first = db.execute("SELECT seq,k FROM propagation WHERE seq>=? AND paths IS NULL "
                           "ORDER BY seq LIMIT 1",(self.low,)).fetchone()
        with self.condition:
            if first:
                self.low,self.front = first
            else:
                self.front = float("inf")
            self.condition.notify_all()

    def wait(self,k):
        start = perf_counter()
        with self.condition:
            self.condition.wait_for(lambda: self.front>k or self.future.done())
            if self.future.done():
                self.future.result()
            check(self.front>k,"Missing propagation window")
        self.wait_s += perf_counter()-start


def seal(db):
    check(not db.execute("SELECT 1 FROM propagation WHERE paths IS NULL LIMIT 1").fetchone(),
          "Incomplete propagation table")
    with db:
        db.execute("UPDATE propagation_meta SET sealed=1")


def precompute(net,steps,paths,args,identity,cancel):
    """Persist the complete plan before allowing any receiver work."""
    start = perf_counter()
    def progress(done,total):
        if getattr(args,"viewer_run",False):
            print(f"TRACE {done} {total}",flush=True)

    if args.resume:
        check(args.journal.is_file(),"Missing journal to resume")
    else:
        args.journal.touch(exist_ok=False)
    with closing(sqlite3.connect(args.journal)) as db:
        if not args.resume:
            with db:
                db.execute("BEGIN")
                db.execute("CREATE TABLE propagation_meta(identity TEXT,planned INTEGER,sealed INTEGER)")
                db.execute("INSERT INTO propagation_meta VALUES(?,0,0)",(identity,))
                db.execute("CREATE TABLE propagation(seq INTEGER PRIMARY KEY,k INTEGER,scene_ns INTEGER UNIQUE,"
                           "tx TEXT,rx TEXT,paths BLOB,checksum TEXT)")
                db.execute("CREATE INDEX propagation_window ON propagation(k)")
        check(db.execute("SELECT 1 FROM sqlite_master WHERE name='propagation_meta'").fetchone(),
              "Resume manifest mismatch")
        key,planned,sealed = db.execute("SELECT * FROM propagation_meta").fetchone()
        check(key==identity,"Resume manifest mismatch")
        if not planned:
            with db:
                for row in schedule(net,steps):
                    if row[0]%256==0:
                        cancel()
                    db.execute("INSERT INTO propagation VALUES(?,?,?,?,?,NULL,NULL)",row)
                db.execute("UPDATE propagation_meta SET planned=1")
        count = db.execute("SELECT count(*) FROM propagation").fetchone()[0]
        check(count>0,"No planned radio events")
        ready = perf_counter()
        progress(0,count)
        exists = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='run'").fetchone())
        if getattr(args,"pipeline",False):
            check(not paths.source,"Pipelining requires fresh propagation")
            paths.start_pipeline = lambda stack: Pipeline(stack,args.journal,paths,count,cancel,progress)
            return exists,dict(plan_s=ready-start,elapsed_s=ready-start,pipeline=True)
        result = run_workers(db,paths,count,cancel,progress)
        seal(db)
        progress(count,count)
        result.update(plan_s=ready-start,trace_s=perf_counter()-ready,elapsed_s=perf_counter()-start)
    return exists,result
