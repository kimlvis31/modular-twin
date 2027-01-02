"""Run independent firmware reservations. Each coroutine must yield at every hardware dependency."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from controller.horizon_pool import Pool
from queue import SimpleQueue
from time import perf_counter_ns
from common.protocol import check


def queue_for(items):
    pool = SimpleQueue()
    for item in items:
        pool.put(item)
    return pool


class Timeline:
    def __init__(self,paths,engines,stack,width=2,pipeline=False):
        self.paths,self.engines = paths,engines
        self.rx = queue_for(engines)
        self.rt = queue_for(paths.workers)
        self.width,self.pipeline = width,pipeline
        self.pool = stack.enter_context(ThreadPoolExecutor(len(engines)+len(paths.workers)))
        self.stats = Counter(matlab_batch_size=width)

    def work(self,kind,jobs):
        devices = self.rt if kind=="trace" else self.rx
        device = devices.get()
        try:
            t = perf_counter_ns()
            if kind=="receive":
                values = device.packets(jobs)
            else:
                values = [device.trace(*job) for job in jobs]
            check(len(values)==len(jobs),"Incomplete hardware response")
            return values,perf_counter_ns()-t
        finally:
            devices.put(device)

    def run(self,streams):
        outputs = [None]*len(streams)
        if self.pipeline:
            # A single scheduler owns the coroutines and only submits jobs to idle
            # engines. No thread is consumed waiting for a second device.
            remaining = len(streams)
            active = {0}
            def finish(i,value):
                nonlocal remaining
                outputs[i] = value
                remaining -= 1
                if not remaining:
                    active.clear()
            nodes = [SimpleNamespace(k=0,cache=self.paths.cache,stream=stream,
                                     finish=lambda value,i=i:finish(i,value))
                     for i,stream in enumerate(streams)]
            if nodes:
                # One control window. Each reservation is disjoint by construction.
                pool = Pool(self,lambda:None)
                pool.run([nodes],active)
            return outputs
        ready = list(range(len(streams)))
        pending = {}
        while ready or pending:
            batches = {"trace":[],"receive":[]}
            for i in ready:
                try:
                    kind,job = streams[i].send(outputs[i])
                except StopIteration as done:
                    outputs[i] = done.value
                    continue
                if kind=="trace":
                    self.paths.stats["requested"] += 1
                    t,tx,rx = job
                    key = (t,tuple(tx),tuple(rx))
                    if key in self.paths.cache:
                        self.paths.stats["reused"] += 1
                        outputs[i] = self.paths.cache[key]
                        batches.setdefault("cached",[]).append(i)
                        continue
                batches[kind].append((i,job))
            ready = batches.pop("cached",[])
            for kind,items in batches.items():
                width = 1 if kind=="trace" else self.width
                for j in range(0,len(items),width):
                    group = items[j:j+width]
                    jobs = [x for _,job in group for x in ([job] if kind=="trace" else job)]
                    pending[self.pool.submit(self.work,kind,jobs)] = kind,group
            if ready or not pending:
                continue
            self.stats["peak_queued"] = max(self.stats["peak_queued"],len(pending))
            completed = list(pending)
            for future in completed:
                kind,group = pending.pop(future)
                results,elapsed = future.result()
                self.stats[kind+"_worker_s"] += elapsed/1e9
                offset = 0
                for i,job in group:
                    ready.append(i)
                    if kind=="trace":
                        outputs[i] = results[offset]
                        offset += 1
                    else:
                        outputs[i] = results[offset:offset+len(job)]
                        offset += len(job)
        return outputs

    def summary(self,performance):
        calls,profile,cache = Counter(),Counter(),Counter()
        for engine in self.engines:
            calls.update(getattr(engine,"calls",{}))
            profile.update(getattr(engine,"profile",{}))
            if hasattr(engine,"cache_info"):
                cache.update(engine.cache_info()._asdict())
        performance.update(temporal=dict(self.stats),packet_calls=dict(calls),
                           matlab=dict(profile),packet_cache=dict(cache))
