"""Whole-horizon propagation for an immutable, periodic, single-grant radio schedule."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import closing
from functools import lru_cache
from time import perf_counter, perf_counter_ns
import sqlite3

from common.protocol import check, boundary, digest
from controller.temporal import fixed_contract, forecast, overlap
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


def run_workers(db,paths,count,cancel,progress):
    """Each process owns one scene and a different part of the full timeline."""
    width = len(paths.workers)
    spans,solves = [],[]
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

    chunks = [partition(i*count//width,(i+1)*count//width) for i in range(width)]
    done = db.execute("SELECT count(*) FROM propagation WHERE paths IS NOT NULL").fetchone()[0]
    resumed = done
    with ThreadPoolExecutor(width,thread_name_prefix="ideal-rt") as pool:
        def dispatch(i):
            nonlocal hits
            for job in chunks[i]:
                cancel()
                _,k,t,tx,rx = job
                if paths.source:
                    hit = cached(k).get((t,(tx,),(rx,)))
                    if hit is not None:
                        commit(job,hit[tx,rx])
                        hits += 1
                        continue
                pending[pool.submit(solve,paths.workers[i],job)] = (i,job)
                break
        for i in range(width):
            dispatch(i)
        while pending:
            for future in wait(pending,return_when=FIRST_COMPLETED).done:
                i,job = pending.pop(future)
                value,span,intervals = future.result()
                loads[i] += 1
                spans.append((*span,job[2],"rt"))
                solves.extend((*interval,job[2],"solve") for interval in intervals)
                commit(job,value)
                dispatch(i)
    db.commit()
    check(done==count,"Incomplete propagation phase")
    return dict(transmissions=count,worker_queries=loads,reused=hits,resumed=resumed,
                rt_overlap_s=overlap(spans)/1e9,solve_overlap_s=overlap(solves)/1e9,
                solve_sum_s=sum(b-a for a,b,*_ in solves)/1e9)


def precompute(net,steps,paths,args,identity,cancel):
    """Persist the complete plan first. Every receiver lookup after sealing is read-only."""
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
        result = run_workers(db,paths,count,cancel,progress)
        check(not db.execute("SELECT 1 FROM propagation WHERE paths IS NULL LIMIT 1").fetchone(),
              "Incomplete propagation table")
        with db:
            db.execute("UPDATE propagation_meta SET sealed=1")
        progress(count,count)
        exists = bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='run'").fetchone())
        result.update(plan_s=ready-start,trace_s=perf_counter()-ready,elapsed_s=perf_counter()-start)
    return exists,result
